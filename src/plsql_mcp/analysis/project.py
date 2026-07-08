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
# .prc = procedure, .fnc = function, .trg = trigger, .bdy/.sql = generic.
DEFAULT_EXTENSIONS = (".sql", ".pks", ".pkb", ".prc", ".fnc", ".trg", ".bdy", ".tps", ".tpb")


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

    # --- symbol table ---------------------------------------------------
    def path_of(self, routine: Routine) -> str | None:
        return self._path_by_routine.get(id(routine))

    def defines(self, name: str) -> bool:
        """True if the project defines a routine with this simple name."""
        return _simple(name) in self._simple_names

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


def scan(root: str, extensions: tuple[str, ...] = DEFAULT_EXTENSIONS) -> ProjectIndex:
    """Recursively parse every PL/SQL file under ``root`` into one index."""
    index = ProjectIndex(root=os.path.abspath(root))
    for dirpath, _dirs, filenames in os.walk(root):
        for fn in sorted(filenames):
            if not fn.lower().endswith(extensions):
                continue
            path = os.path.join(dirpath, fn)
            try:
                unit = index_file(path)
            except Exception:  # a single bad file must not sink the whole scan
                continue
            fi = FileIndex(path=path, unit=unit)
            index.files.append(fi)
            for r in unit.routines:
                index.routines.append(r)
                index._path_by_routine[id(r)] = path
                index._simple_names.add(r.name.lower())
    return index
