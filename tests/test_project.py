import os

from plsql_mcp.analysis.extract import index_file
from plsql_mcp.analysis.project import scan

SAMPLES = os.path.join(os.path.dirname(__file__), "..", "samples")


def test_spec_declarations_extracted():
    unit = index_file(os.path.join(SAMPLES, "employees_pkg.pks"))
    decls = {r.name.lower(): r for r in unit.routines}
    assert set(decls) == {"get_full_name", "give_raise"}
    assert all(r.is_declaration for r in unit.routines)
    assert decls["get_full_name"].return_type.upper() == "VARCHAR2"


def test_scan_merges_spec_and_body():
    idx = scan(SAMPLES)
    # find() returns both the spec declaration and the body definition.
    names = idx.find("give_raise")
    assert any(r.is_declaration for r in names)
    assert any(not r.is_declaration for r in names)


def test_find_definition_prefers_body():
    idx = scan(SAMPLES)
    defs = idx.find_definition("get_full_name")
    assert defs, "expected a definition"
    # The chosen definition is the body (has statements), not the spec.
    assert all(not d.routine.is_declaration for d in defs)
    assert defs[0].path.endswith(".pkb")


def test_find_references():
    idx = scan(SAMPLES)
    callers = {r.name.lower() for r in idx.callers_of("get_full_name")}
    assert "give_raise" in callers


def test_call_classification():
    idx = scan(SAMPLES)
    give_raise = [r for r in idx.find("give_raise") if not r.is_declaration][0]
    buckets = idx.classify_calls(give_raise)
    # get_full_name is defined in the project -> internal.
    assert "get_full_name" in buckets["internal"]
    # log_change is not defined here and not a known builtin -> external.
    assert "log_change" in buckets["external"]
