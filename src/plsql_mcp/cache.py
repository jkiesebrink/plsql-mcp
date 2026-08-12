"""Persistent, self-healing per-file index cache.

The parse is the expensive part (~0.3s/file), so we cache each file's parsed
``Unit`` keyed by its ``mtime_ns`` + size, with a content-hash fallback. On every
:meth:`IndexCache.refresh` we ``stat()`` the tree (cheap) and re-parse only the
files that actually changed; new files are added, deleted files dropped. The
cross-file join (symbol table, call graph) is *not* cached — it is recomputed
from the per-file units each time something changes, so it is always consistent
with what is currently on disk.

Cache granularity is the file: editing one package re-parses one file, not the
whole tree. See ``build_project_index`` for the recompute step.

The cache lives outside the source tree (under ``$XDG_CACHE_HOME`` /
``~/.cache/plsql-mcp/<hash-of-root>``) so it never pollutes the user's repo.

Bump ``CACHE_VERSION`` whenever the parsing/extraction logic changes in a way
that would make previously-cached units wrong — a version mismatch discards the
on-disk cache and forces a clean re-parse.
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict

from . import native
from .analysis.extract import (
    Call,
    ColumnRef,
    Parameter,
    ReadQuery,
    Routine,
    TableAccess,
    Unit,
    build_index,
)
from .analysis.project import (
    DEFAULT_EXTENSIONS,
    ProjectIndex,
    build_project_index,
    iter_source_files,
)
from .parse import parse_text
from .preprocess import strip_sqlplus

CACHE_VERSION = 12  # bump when extract/preprocess output format or semantics change
# v12: Routine gained parser-backed `sql_ranges` statement identities
# v11: Routine gained compact parser-derived `parse_tree` structure
# v10: Routine gained parser-derived `metrics` from ANTLR parse-tree callbacks
# v9: TableAccess gained `sites` (list of {op, line} touch sites per table)


# --- Unit (de)serialization ------------------------------------------------
def _unit_to_json(unit: Unit) -> dict:
    return {
        "packages": list(unit.packages),
        "routines": [asdict(r) for r in unit.routines],
        "table_columns": {t: list(cols) for t, cols in unit.table_columns.items()},
    }


def _unit_from_json(data: dict) -> Unit:
    routines = []
    for rr in data["routines"]:
        rr = dict(rr)
        params = [Parameter(**p) for p in rr.pop("params")]
        call_sites = [Call(**c) for c in rr.pop("call_sites", [])]
        table_access = [TableAccess(**t) for t in rr.pop("table_access", [])]
        read_queries = [
            ReadQuery(
                tables=list(rq.get("tables", [])),
                aliases=dict(rq.get("aliases", {})),
                refs=[ColumnRef(**c) for c in rq.get("refs", [])],
            )
            for rq in rr.pop("read_queries", [])
        ]
        routines.append(
            Routine(
                params=params,
                call_sites=call_sites,
                table_access=table_access,
                read_queries=read_queries,
                **rr,
            )
        )
    return Unit(
        packages=list(data["packages"]),
        routines=routines,
        table_columns={t: list(cols) for t, cols in data.get("table_columns", {}).items()},
    )


def _sha1_file(path: str) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_preprocessed(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            return strip_sqlplus(fh.read())
    except OSError:
        return ""


def _parse_files(paths: list[str]) -> dict[str, Unit]:
    """Parse+extract a batch of files into ``path -> Unit``.

    Uses the fast native (Java) extractor in a single batched invocation when
    available; otherwise falls back to the pure-Python extractor per file. Python
    owns preprocessing either way.
    """
    sources = {p: _read_preprocessed(p) for p in paths}
    if native.available():
        try:
            raw = native.extract_sources(sources)
            return {p: _unit_from_json(raw[p]) for p in raw}
        except Exception:
            pass  # fall through to the Python extractor
    out: dict[str, Unit] = {}
    for p, src in sources.items():
        try:
            out[p] = build_index(parse_text(src, preprocess=False))
        except Exception:
            out[p] = Unit()
    return out


def default_cache_dir(root: str) -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(
        os.path.expanduser("~"), ".cache"
    )
    digest = hashlib.sha1(os.path.abspath(root).encode()).hexdigest()[:16]
    return os.path.join(base, "plsql-mcp", digest)


class IndexCache:
    """A cache-backed project index that stays consistent with files on disk."""

    def __init__(
        self,
        root: str,
        extensions: tuple[str, ...] = DEFAULT_EXTENSIONS,
        exclude_dirs: tuple[str, ...] = (),
        cache_dir: str | None = None,
    ) -> None:
        self.root = os.path.abspath(root)
        self.extensions = extensions
        self.exclude_dirs = exclude_dirs
        self.cache_dir = cache_dir or default_cache_dir(self.root)
        self.index_path = os.path.join(self.cache_dir, "index.json")
        # path -> {"mtime_ns": int, "size": int, "sha1": str, "unit": Unit}
        self._entries: dict[str, dict] = {}
        self._project: ProjectIndex | None = None
        self._loaded = False
        # stats from the most recent refresh (for observability)
        self.last_reparsed = 0
        self.last_reused = 0

    # --- disk persistence ----------------------------------------------
    def _load_disk(self) -> None:
        try:
            with open(self.index_path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (FileNotFoundError, ValueError, OSError):
            return
        if data.get("version") != CACHE_VERSION or data.get("root") != self.root:
            return  # stale format / different root -> ignore, re-parse clean
        for path, e in data.get("entries", {}).items():
            try:
                self._entries[path] = {
                    "mtime_ns": e["mtime_ns"],
                    "size": e["size"],
                    "sha1": e["sha1"],
                    "unit": _unit_from_json(e["unit"]),
                }
            except (KeyError, TypeError):
                continue  # skip a corrupt entry rather than fail the load

    def _save_disk(self) -> None:
        os.makedirs(self.cache_dir, exist_ok=True)
        data = {
            "version": CACHE_VERSION,
            "root": self.root,
            "entries": {
                path: {
                    "mtime_ns": e["mtime_ns"],
                    "size": e["size"],
                    "sha1": e["sha1"],
                    "unit": _unit_to_json(e["unit"]),
                }
                for path, e in self._entries.items()
            },
        }
        tmp = self.index_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, self.index_path)  # atomic

    # --- refresh -------------------------------------------------------
    def refresh(self) -> ProjectIndex:
        """Reconcile the cache with the files on disk and return a current index.

        Cheap when nothing changed (just a ``stat()`` sweep); otherwise re-parses
        only the changed/new files and drops deleted ones.
        """
        if not self._loaded:
            self._load_disk()
            self._loaded = True

        self.last_reparsed = self.last_reused = 0
        current = set(iter_source_files(self.root, self.extensions, self.exclude_dirs))
        changed = False

        for gone in set(self._entries) - current:
            del self._entries[gone]
            changed = True

        to_parse = []  # (path, digest, stat) for files whose content changed
        for path in current:
            try:
                st = os.stat(path)
            except OSError:
                continue
            e = self._entries.get(path)
            if e and e["mtime_ns"] == st.st_mtime_ns and e["size"] == st.st_size:
                self.last_reused += 1
                continue  # fast path: unchanged

            # mtime/size differ or new file. Hash first: a mtime-only change
            # (e.g. git checkout) with identical content should not re-parse.
            digest = _sha1_file(path)
            if e and e["sha1"] == digest:
                e["mtime_ns"] = st.st_mtime_ns
                e["size"] = st.st_size
                self.last_reused += 1
                changed = True
                continue
            to_parse.append((path, digest, st))

        if to_parse:
            units = _parse_files([p for p, _, _ in to_parse])
            for path, digest, st in to_parse:
                self._entries[path] = {
                    "mtime_ns": st.st_mtime_ns,
                    "size": st.st_size,
                    "sha1": digest,
                    "unit": units.get(path) or Unit(),
                }
            self.last_reparsed += len(to_parse)
            changed = True

        if changed or self._project is None:
            self._save_disk()
            pairs = [(p, e["unit"]) for p, e in sorted(self._entries.items())]
            self._project = build_project_index(self.root, pairs)
        return self._project

    def rebuild(self) -> ProjectIndex:
        """Discard the cache and re-parse everything from scratch."""
        self._entries = {}
        self._project = None
        self._loaded = True
        return self.refresh()
