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
_EXTENSIONS = tuple(
    e.strip().lower() for e in os.environ.get("PLSQL_EXTENSIONS", "").split(",") if e.strip()
) or None
_EXCLUDE_DIRS = tuple(
    d.strip() for d in os.environ.get("PLSQL_EXCLUDE_DIRS", "").split(",") if d.strip()
)
_cache = IndexCache(
    _ROOT,
    **({"extensions": _EXTENSIONS} if _EXTENSIONS else {}),
    exclude_dirs=_EXCLUDE_DIRS,
)


def _get_index() -> ProjectIndex:
    """Return an index consistent with the files on disk right now.

    Each call reconciles the persistent cache with the tree (a cheap stat sweep),
    re-parsing only files that changed — so edits by the user or another agent
    are picked up automatically without a manual reindex.
    """
    return _cache.refresh()


def _routine_summary(r, idx=None) -> dict:
    d = {
        "name": r.name,
        "qualified_name": r.qualified_name,
        "kind": r.kind,
        "package": r.container,
        "signature": r.signature,
        "start_line": r.start_line,
        "end_line": r.end_line,
        "is_declaration": r.is_declaration,
        "param_count": len(r.params),
        "min_args": r.min_args,
        "max_args": r.max_args,
    }
    if idx is not None and not r.is_declaration:
        siblings = idx.overloads_of(r)
        if len(siblings) > 1:
            d["overloaded"] = True
            d["overload_count"] = len(siblings)
    return d


def _ref(idx, r) -> dict:
    return {"qualified_name": r.qualified_name, "file": idx.path_of(r), "line": r.start_line}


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
    """List all PL/SQL package names found in the project (deduped
    case-insensitively, so a spec and body that differ only in case count once).

    Reflects the live source at call time; call again for current results — do
    not reuse an earlier answer, the codebase may have changed."""
    return _get_index().package_names()


@mcp.tool()
def list_routines(package: str | None = None, include_declarations: bool = False) -> list[dict]:
    """List procedures/functions, optionally filtered to one package.

    Each routine appears once — the body, or a spec declaration when no body is
    indexed. Set include_declarations=True to also get spec/forward declarations
    as separate entries. Overloads (same name, different parameters) appear once
    per overload and are flagged with ``overloaded`` / ``overload_count``.

    Reflects the live source at call time; call again for current results — do
    not reuse an earlier answer, the codebase may have changed.
    """
    idx = _get_index()
    routines = idx.logical_routines(include_declarations=include_declarations)
    if package:
        pkg = package.lower()
        routines = [r for r in routines if (r.container or "").lower() == pkg]
    return [_routine_summary(r, idx) for r in routines]


@mcp.tool()
def get_signature(name: str) -> list[dict]:
    """Get the full signature(s) for a routine by simple or qualified name.

    Returns one entry per match; an overloaded routine yields several, each with
    its own parameter list — compare ``min_args``/``max_args`` to tell them apart.

    Reflects the live source at call time; call again for current results — do
    not reuse an earlier answer, the codebase may have changed.
    """
    idx = _get_index()
    matches = idx.find(name)
    if not matches:
        return []
    return [
        {**_routine_summary(r, idx), "parameters": [
            {"name": p.name, "mode": p.mode, "type": p.type, "has_default": p.has_default}
            for p in r.params
        ], "return_type": r.return_type}
        for r in matches
    ]


@mcp.tool()
def find_callers(name: str) -> list[dict]:
    """Find every routine that calls the named routine (reverse call graph).

    Reflects the live source at call time; call again for current results — do
    not reuse an earlier answer, the codebase may have changed."""
    idx = _get_index()
    return [_routine_summary(r, idx) for r in idx.callers_of(name)]


@mcp.tool()
def get_calls(name: str) -> dict:
    """Get the routines and tables/views referenced by the named routine.

    Calls are classified as ``internal`` (defined in this project), ``builtin``
    (Oracle-supplied), or ``external`` (unresolved). For internal calls,
    ``internal_resolved`` pins each call site to the specific overload it targets
    by argument count where that is unambiguous; otherwise it lists the candidate
    overloads.

    Reflects the live source at call time; call again for current results — do
    not reuse an earlier answer, the codebase may have changed.
    """
    idx = _get_index()
    matches = [r for r in idx.find(name) if not r.is_declaration] or idx.find(name)
    if not matches:
        return {"error": f"routine not found: {name}"}
    r = matches[0]

    resolved = []
    seen = set()
    for site in r.call_sites:
        if not idx.defines(site.name):
            continue  # internal calls only
        key = (site.name.lower(), site.arg_count)
        if key in seen:
            continue
        seen.add(key)
        res = idx.resolve_call(site.name, site.arg_count, in_package=r.container)
        entry = {"name": site.name, "arg_count": site.arg_count}
        if res["resolved"] is not None:
            entry["resolved"] = _ref(idx, res["resolved"])
        else:
            entry["ambiguous"] = res["ambiguous"]
            entry["candidates"] = [_ref(idx, c) for c in res["candidates"]]
        resolved.append(entry)

    return {
        "routine": r.qualified_name,
        "calls": idx.classify_calls(r),
        "internal_resolved": resolved,
        "tables": _table_usage(idx, r),
    }


def _table_usage(idx, r) -> list[dict]:
    """Per-table read/write access for a routine, with columns read and written."""
    read_cols = idx.read_columns_of(r)
    out = []
    for ta in sorted(r.table_access, key=lambda t: t.table.lower()):
        entry = {
            "table": ta.table,
            "access": "read/write" if ta.reads and ta.writes
            else "write" if ta.writes else "read",
            "operations": sorted(set(ta.operations)),
            "columns_written": sorted(set(ta.columns_written)),
        }
        cols_read = read_cols.get(ta.table) or next(
            (c for t, c in read_cols.items() if t.lower() == ta.table.lower()), []
        )
        entry["columns_read"] = cols_read
        out.append(entry)
    return out


@mcp.tool()
def get_table_usage(name: str) -> dict:
    """Show which tables/views a routine reads vs. writes, with the columns
    written (INSERT column lists, UPDATE SET, MERGE) and the columns read
    (attributed to tables via the DDL catalog). Unqualified columns that exist in
    more than one joined table, or columns of tables with no CREATE TABLE in the
    project, are omitted rather than guessed.

    Reflects the live source at call time; call again for current results — do
    not reuse an earlier answer, the codebase may have changed."""
    idx = _get_index()
    matches = [r for r in idx.find(name) if not r.is_declaration] or idx.find(name)
    if not matches:
        return {"error": f"routine not found: {name}"}
    r = matches[0]
    return {"routine": r.qualified_name, "tables": _table_usage(idx, r)}


@mcp.tool()
def get_source(name: str) -> list[dict]:
    """Return the SOURCE CODE of a routine (procedure/function) by name — use
    this to read or explain what a routine does, instead of opening files.

    Returns one entry per match (overloads yield several), each with the routine's
    signature, its file and line range, and the exact source text of its body.

    Reflects the live source at call time; call again for current results — do
    not reuse an earlier answer, the codebase may have changed.
    """
    idx = _get_index()
    matches = [r for r in idx.find(name) if not r.is_declaration] or idx.find(name)
    out = []
    for r in matches:
        path = idx.path_of(r)
        source = ""
        if path:
            try:
                with open(path, encoding="utf-8", errors="ignore") as fh:
                    lines = fh.readlines()
                source = "".join(lines[r.start_line - 1 : r.end_line])
            except OSError:
                source = ""
        out.append({
            "qualified_name": r.qualified_name,
            "signature": r.signature,
            "file": path,
            "start_line": r.start_line,
            "end_line": r.end_line,
            "is_declaration": r.is_declaration,
            "source": source,
        })
    return out


@mcp.tool()
def find_definition(name: str) -> list[dict]:
    """Locate where a routine is defined (file + line), preferring the body
    over spec/forward declarations. Overloads yield one entry each.

    Reflects the live source at call time; call again for current results — do
    not reuse an earlier answer, the codebase may have changed."""
    idx = _get_index()
    return [
        {**_routine_summary(d.routine, idx), "file": d.path}
        for d in idx.find_definition(name)
    ]


@mcp.tool()
def find_references(name: str) -> list[dict]:
    """Find every routine that references (calls) the named routine.

    Reflects the live source at call time; call again for current results — do
    not reuse an earlier answer, the codebase may have changed."""
    idx = _get_index()
    return [
        {**_routine_summary(r, idx), "file": idx.path_of(r)}
        for r in idx.callers_of(name)
    ]


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
