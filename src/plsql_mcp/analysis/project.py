"""Project-level index: scan a directory tree of PL/SQL sources and merge them
into one queryable model with a cross-file call graph.

This is what the MCP server serves queries from.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from .extract import Routine, Unit, index_file

# Common Oracle PL/SQL source extensions. .pks/.pkb = package spec/body,
# .prc = procedure, .fnc = function, .trg = trigger, .bdy/.sql = generic.
DEFAULT_EXTENSIONS = (".sql", ".pks", ".pkb", ".prc", ".fnc", ".trg", ".bdy", ".tps", ".tpb")


@dataclass
class FileIndex:
    path: str
    unit: Unit
    error_count: int = 0


@dataclass
class ProjectIndex:
    root: str
    files: list[FileIndex] = field(default_factory=list)
    routines: list[Routine] = field(default_factory=list)
    # routine (lowercased simple name) -> FileIndex path where defined
    _defined_in: dict[str, str] = field(default_factory=dict, repr=False)

    # --- lookups --------------------------------------------------------
    def all_routines(self) -> list[Routine]:
        return self.routines

    def find(self, name: str) -> list[Routine]:
        """Find routines by simple name or qualified name (case-insensitive)."""
        name = name.lower()
        return [
            r
            for r in self.routines
            if r.name.lower() == name or r.qualified_name.lower() == name
        ]

    def callers_of(self, name: str) -> list[Routine]:
        """Routines whose call list references ``name`` (simple-name match)."""
        target = name.lower()
        if "." in target:
            target = target.split(".")[-1]
        return [r for r in self.routines if any(c.lower() == target for c in r.calls)]

    def defined_in(self, name: str) -> str | None:
        return self._defined_in.get(name.lower())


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
                index._defined_in.setdefault(r.name.lower(), path)
                index._defined_in.setdefault(r.qualified_name.lower(), path)
    return index
