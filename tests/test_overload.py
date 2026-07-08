import os

from plsql_mcp.analysis.extract import index_file
from plsql_mcp.analysis.project import scan

SAMPLES = os.path.join(os.path.dirname(__file__), "..", "samples")


def test_both_overloads_extracted_with_arg_counts():
    unit = index_file(os.path.join(SAMPLES, "overload_pkg.pkb"))
    add_its = [r for r in unit.routines if r.name.lower() == "add_it"]
    assert len(add_its) == 2
    assert sorted(r.max_args for r in add_its) == [1, 2]


def test_call_sites_capture_arg_count():
    unit = index_file(os.path.join(SAMPLES, "overload_pkg.pkb"))
    run = unit.routine("run")
    counts = sorted(c.arg_count for c in run.call_sites if c.name.lower() == "add_it")
    assert counts == [1, 2]


def test_index_flags_overloaded():
    idx = scan(SAMPLES)
    add_it = next(r for r in idx.routines if r.name.lower() == "add_it")
    assert idx.is_overloaded(add_it)
    assert len(idx.overloads_of(add_it)) == 2


def test_resolve_call_disambiguates_by_arg_count():
    idx = scan(SAMPLES)
    r1 = idx.resolve_call("add_it", 1, in_package="overload_pkg")
    assert r1["resolved"] is not None
    assert r1["resolved"].max_args == 1

    r2 = idx.resolve_call("add_it", 2, in_package="overload_pkg")
    assert r2["resolved"] is not None
    assert r2["resolved"].max_args == 2


def test_resolve_call_ambiguous_without_arg_count():
    idx = scan(SAMPLES)
    res = idx.resolve_call("add_it", None, in_package="overload_pkg")
    assert res["resolved"] is None
    assert res["ambiguous"] is True
    assert len(res["candidates"]) == 2


def test_default_param_widens_min_args():
    # A param with a DEFAULT lowers min_args below the total param count.
    from plsql_mcp.analysis.extract import index_text

    src = (
        "CREATE OR REPLACE PACKAGE BODY p AS\n"
        "  PROCEDURE go(a IN NUMBER, b IN NUMBER DEFAULT 0) IS BEGIN NULL; END;\n"
        "END p;\n/\n"
    )
    go = index_text(src).routine("go")
    assert go.min_args == 1 and go.max_args == 2
    assert go.accepts_arg_count(1) and go.accepts_arg_count(2)
    assert not go.accepts_arg_count(3)
