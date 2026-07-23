"""Project-level index: scan a directory tree of PL/SQL sources and merge them
into one queryable model with a cross-file call graph and a symbol table.

This is what the MCP server serves queries from. The symbol table (every
routine defined anywhere in the tree) is what lets us classify each call as
internal (user-defined), builtin (Oracle-supplied), or external (unresolved).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from .builtins import is_builtin
from .extract import Routine, Unit, index_file

# Common Oracle PL/SQL source extensions. .pks/.pkb = package spec/body,
# .pck = spec+body in one file, .prc = procedure, .fnc = function, .trg = trigger,
# .bdy/.sql = generic.
DEFAULT_EXTENSIONS = (
    ".sql", ".pks", ".pkb", ".pck", ".prc", ".fnc", ".trg", ".bdy", ".tps", ".tpb"
)


def _simple(name: str) -> str:
    """Last dotted segment, lowercased and unquoted (``pkg.proc`` -> ``proc``)."""
    return name.lower().rsplit(".", 1)[-1].strip().strip('"')


@dataclass
class FileIndex:
    path: str
    unit: Unit
    error_count: int = 0


@dataclass
class Definition:
    routine: Routine
    path: str


@dataclass
class ProjectIndex:
    root: str
    files: list[FileIndex] = field(default_factory=list)
    routines: list[Routine] = field(default_factory=list)
    _path_by_routine: dict[int, str] = field(default_factory=dict, repr=False)
    _simple_names: set[str] = field(default_factory=set, repr=False)
    # simple name (lower) -> body routines defining it (spans packages)
    _bodies_by_name: dict[str, list[Routine]] = field(default_factory=dict, repr=False)
    # DDL catalog: table (lower) -> set of column names (lower)
    catalog: dict[str, set] = field(default_factory=dict, repr=False)
    _read_columns: dict[int, dict] = field(default_factory=dict, repr=False)

    # --- symbol table ---------------------------------------------------
    def path_of(self, routine: Routine) -> str | None:
        return self._path_by_routine.get(id(routine))

    def defines(self, name: str) -> bool:
        """True if the project defines a routine with this simple name."""
        return _simple(name) in self._simple_names

    @staticmethod
    def _routine_key(r: Routine) -> tuple:
        # case-insensitive identity: package + name + arity (matches spec to body)
        return ((r.container or "").lower(), r.name.lower(), r.max_args)

    def package_names(self) -> list[str]:
        """Distinct package names, deduped case-insensitively. Prefers the
        spelling used on a package body over the spec."""
        body_spellings = {
            r.container for r in self.routines if r.container and not r.is_declaration
        }
        display: dict[str, str] = {}
        for f in self.files:
            for p in f.unit.packages:
                key = p.lower()
                if key not in display or (p in body_spellings and display[key] not in body_spellings):
                    display[key] = p
        return sorted(display.values(), key=str.lower)

    def logical_routines(self, include_declarations: bool = False) -> list[Routine]:
        """Each routine once. Returns every body, plus spec declarations only for
        packages that have *no body indexed at all* (genuinely spec-only packages).

        A spec declaration in a package whose body IS indexed is not surfaced: if
        the body no longer defines it, it's a phantom (the routine was removed
        from the body), so listing it would be misleading. Standalone routines
        and private (body-only) routines are always shown via their bodies.
        """
        if include_declarations:
            return self.routines
        bodies = [r for r in self.routines if not r.is_declaration]
        containers_with_body = {(r.container or "").lower() for r in bodies}
        orphans = [
            r for r in self.routines
            if r.is_declaration and (r.container or "").lower() not in containers_with_body
        ]
        return bodies + orphans

    # --- lookups --------------------------------------------------------
    def find(self, name: str) -> list[Routine]:
        """Find routines by simple or qualified name (case-insensitive)."""
        low = name.lower()
        simple = _simple(name)
        return [
            r
            for r in self.routines
            if r.name.lower() == simple or r.qualified_name.lower() == low
        ]

    def find_definition(self, name: str) -> list[Definition]:
        """Locate where a routine is *defined*, preferring bodies over
        spec/forward declarations."""
        matches = self.find(name)
        bodies = [r for r in matches if not r.is_declaration]
        chosen = bodies or matches
        return [Definition(routine=r, path=self.path_of(r) or "") for r in chosen]

    def callers_of(self, name: str) -> list[Routine]:
        """Routines that reference ``name`` (reverse call graph, simple-name)."""
        target = _simple(name)
        return [
            r
            for r in self.routines
            if not r.is_declaration and any(_simple(c) == target for c in r.calls)
        ]

    def classify_calls(self, routine: Routine) -> dict[str, list[str]]:
        """Bucket a routine's calls into internal / builtin / external."""
        internal, builtin, external = [], [], []
        for c in sorted(set(routine.calls)):
            if self.defines(c):
                internal.append(c)
            elif is_builtin(c):
                builtin.append(c)
            else:
                external.append(c)
        return {"internal": internal, "builtin": builtin, "external": external}

    # --- overloads ------------------------------------------------------
    def overloads_of(self, routine: Routine) -> list[Routine]:
        """All body routines sharing this routine's package + name (itself
        included). Length > 1 means it is overloaded."""
        same = [
            r
            for r in self._bodies_by_name.get(routine.name.lower(), [])
            if (r.container or "") == (routine.container or "")
        ]
        return same or [routine]

    def is_overloaded(self, routine: Routine) -> bool:
        return len(self.overloads_of(routine)) > 1

    # --- read-column attribution ---------------------------------------
    def read_columns_of(self, routine: Routine) -> dict[str, list[str]]:
        """Columns this routine reads, attributed to tables via the DDL catalog.
        table name -> sorted column names. Only columns we can confidently place
        (qualified refs, or unqualified columns unique to one FROM table)."""
        m = self._read_columns.get(id(routine), {})
        return {t: sorted(cols) for t, cols in m.items()}

    def resolve_call(
        self, name: str, arg_count: int | None = None, in_package: str | None = None
    ) -> dict:
        """Resolve a (possibly qualified) call to the internal routine(s) it
        targets, disambiguating overloads by argument count when possible.

        Returns ``{"candidates": [...], "resolved": Routine|None, "ambiguous": bool}``.
        ``resolved`` is set only when exactly one candidate matches; ``ambiguous``
        is True when several overloads remain compatible (e.g. differ only by
        type, or defaults make the arg count fit more than one).
        """
        simple = _simple(name)
        qualifier = name.lower().rsplit(".", 1)[0].strip('"') if "." in name else None
        candidates = list(self._bodies_by_name.get(simple, []))
        if qualifier:  # dotted call: restrict to that package
            candidates = [c for c in candidates if (c.container or "").lower() == qualifier]
        elif in_package:  # unqualified: prefer the caller's own package if it defines it
            same_pkg = [c for c in candidates if (c.container or "").lower() == in_package.lower()]
            if same_pkg:
                candidates = same_pkg

        matched = candidates
        if arg_count is not None and len(candidates) > 1:
            by_arity = [c for c in candidates if c.accepts_arg_count(arg_count)]
            if by_arity:
                matched = by_arity
        resolved = matched[0] if len(matched) == 1 else None
        return {"candidates": matched, "resolved": resolved, "ambiguous": len(matched) > 1}


def iter_source_files(
    root: str,
    extensions: tuple[str, ...] = DEFAULT_EXTENSIONS,
    exclude_dirs: tuple[str, ...] = (),
) -> list[str]:
    """All PL/SQL source paths under ``root``, sorted for determinism.

    ``exclude_dirs`` names (case-insensitive) are pruned from the walk
    entirely, so their subtrees are never even stat'd.
    """
    excl = {d.lower() for d in exclude_dirs}
    out = []
    for dirpath, dirs, filenames in os.walk(root):
        if excl:
            dirs[:] = [d for d in dirs if d.lower() not in excl]
        for fn in filenames:
            if fn.lower().endswith(extensions):
                out.append(os.path.join(dirpath, fn))
    out.sort()
    return out


def build_project_index(root: str, pairs: list[tuple[str, Unit]]) -> ProjectIndex:
    """Assemble a :class:`ProjectIndex` from already-parsed (path, unit) pairs.

    This is the cheap cross-file join (symbol table, caller graph derive from
    it) — kept separate so a cache can supply the per-file ``Unit`` objects
    without re-parsing. See :mod:`plsql_mcp.cache`.
    """
    index = ProjectIndex(root=os.path.abspath(root))
    # Pass 1: assemble the DDL catalog from every file's CREATE TABLE columns.
    for _path, unit in pairs:
        for table, cols in unit.table_columns.items():
            index.catalog.setdefault(table.lower(), set()).update(c.lower() for c in cols)
    # Pass 2: routines + symbol table.
    for path, unit in pairs:
        fi = FileIndex(path=path, unit=unit)
        index.files.append(fi)
        for r in unit.routines:
            index.routines.append(r)
            index._path_by_routine[id(r)] = path
            index._simple_names.add(r.name.lower())
            if not r.is_declaration:
                index._bodies_by_name.setdefault(r.name.lower(), []).append(r)
    # Pass 3: attribute read columns against the now-complete catalog.
    for r in index.routines:
        cols = _resolve_read_columns(r, index.catalog)
        if cols:
            index._read_columns[id(r)] = cols
    return index


def _resolve_read_columns(routine: Routine, catalog: dict[str, set]) -> dict[str, set]:
    result: dict[str, set] = {}
    for rq in routine.read_queries:
        for ref in rq.refs:
            col = ref.column.lower()
            if ref.qualifier:
                q = ref.qualifier.lower()
                table = rq.aliases.get(q) or next(
                    (t for t in rq.tables if t.lower() == q), None
                )
                if table is not None:
                    cat = catalog.get(table.lower())
                    if cat is None or col in cat:  # unknown catalog: trust the qualifier
                        result.setdefault(table, set()).add(col)
            else:
                # unqualified: only attribute if exactly one FROM table has the column
                cands = [t for t in rq.tables if col in catalog.get(t.lower(), ())]
                if len(cands) == 1:
                    result.setdefault(cands[0], set()).add(col)
    return result


def scan(root: str, extensions: tuple[str, ...] = DEFAULT_EXTENSIONS) -> ProjectIndex:
    """Recursively parse every PL/SQL file under ``root`` into one index
    (no caching — always re-parses everything)."""
    pairs: list[tuple[str, Unit]] = []
    for path in iter_source_files(root, extensions):
        try:
            pairs.append((path, index_file(path)))
        except Exception:  # a single bad file must not sink the whole scan
            continue
    return build_project_index(root, pairs)
