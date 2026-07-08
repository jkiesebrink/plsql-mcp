"""MCP server exposing the PL/SQL structural index to AI coding agents.

Tools are designed to return *answers*, not raw parse trees: signatures,
callers, callees, table usage. Point it at a directory of PL/SQL sources via
the ``PLSQL_ROOT`` environment variable (default: current directory).

Run:  plsql-mcp           # stdio transport, for a coding agent to spawn
"""
from __future__ import annotations

import os

from mcp.server.fastmcp import FastMCP

from .analysis.project import ProjectIndex
from .cache import IndexCache

mcp = FastMCP("plsql-mcp")

_ROOT = os.environ.get("PLSQL_ROOT", os.getcwd())
_cache = IndexCache(_ROOT)


def _get_index() -> ProjectIndex:
    """Return an index consistent with the files on disk right now.

    Each call reconciles the persistent cache with the tree (a cheap stat sweep),
    re-parsing only files that changed — so edits by the user or another agent
    are picked up automatically without a manual reindex.
    """
    return _cache.refresh()


def _routine_summary(r) -> dict:
    return {
        "name": r.name,
        "qualified_name": r.qualified_name,
        "kind": r.kind,
        "package": r.container,
        "signature": r.signature,
        "start_line": r.start_line,
        "end_line": r.end_line,
        "is_declaration": r.is_declaration,
    }


@mcp.tool()
def reindex(force: bool = False) -> str:
    """Refresh the index. Normally unnecessary — the index auto-updates on each
    query — but call with force=True to discard the cache and re-parse from
    scratch (e.g. after upgrading the tool)."""
    idx = _cache.rebuild() if force else _cache.refresh()
    return (
        f"Indexed {len(idx.files)} files, {len(idx.routines)} routines under "
        f"{_ROOT} (reparsed={_cache.last_reparsed}, reused={_cache.last_reused})"
    )


@mcp.tool()
def list_packages() -> list[str]:
    """List all PL/SQL package names found in the project."""
    idx = _get_index()
    return sorted({p for f in idx.files for p in f.unit.packages})


@mcp.tool()
def list_routines(package: str | None = None) -> list[dict]:
    """List procedures/functions, optionally filtered to one package."""
    idx = _get_index()
    routines = idx.routines
    if package:
        pkg = package.lower()
        routines = [r for r in routines if (r.container or "").lower() == pkg]
    return [_routine_summary(r) for r in routines]


@mcp.tool()
def get_signature(name: str) -> list[dict]:
    """Get the full signature(s) for a routine by simple or qualified name."""
    matches = _get_index().find(name)
    if not matches:
        return []
    return [
        {**_routine_summary(r), "parameters": [
            {"name": p.name, "mode": p.mode, "type": p.type} for p in r.params
        ], "return_type": r.return_type}
        for r in matches
    ]


@mcp.tool()
def find_callers(name: str) -> list[dict]:
    """Find every routine that calls the named routine (reverse call graph)."""
    idx = _get_index()
    return [_routine_summary(r) for r in idx.callers_of(name)]


@mcp.tool()
def get_calls(name: str) -> dict:
    """Get the routines and tables/views referenced by the named routine.

    Calls are classified as ``internal`` (defined in this project), ``builtin``
    (Oracle-supplied), or ``external`` (unresolved).
    """
    idx = _get_index()
    matches = [r for r in idx.find(name) if not r.is_declaration] or idx.find(name)
    if not matches:
        return {"error": f"routine not found: {name}"}
    r = matches[0]
    return {
        "routine": r.qualified_name,
        "calls": idx.classify_calls(r),
        "tables": sorted(set(r.tables)),
    }


@mcp.tool()
def find_definition(name: str) -> list[dict]:
    """Locate where a routine is defined (file + line), preferring the body
    over spec/forward declarations."""
    idx = _get_index()
    return [
        {**_routine_summary(d.routine), "file": d.path}
        for d in idx.find_definition(name)
    ]


@mcp.tool()
def find_references(name: str) -> list[dict]:
    """Find every routine that references (calls) the named routine."""
    idx = _get_index()
    return [
        {**_routine_summary(r), "file": idx.path_of(r)}
        for r in idx.callers_of(name)
    ]


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
