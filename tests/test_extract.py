import os

from plsql_mcp.analysis.extract import index_file, index_text

SAMPLES = os.path.join(os.path.dirname(__file__), "..", "samples")


def _unit():
    return index_file(os.path.join(SAMPLES, "employees_pkg.pkb"))


def test_finds_package():
    unit = _unit()
    assert [p.lower() for p in unit.packages] == ["employees_pkg"]


def test_finds_routines_with_kinds():
    unit = _unit()
    by_name = {r.name.lower(): r for r in unit.routines}
    assert set(by_name) == {"get_full_name", "give_raise"}
    assert by_name["get_full_name"].kind == "function"
    assert by_name["give_raise"].kind == "procedure"


def test_function_signature_and_params():
    r = _unit().routine("get_full_name")
    assert r.return_type.upper() == "VARCHAR2"
    assert [p.name.lower() for p in r.params] == ["p_emp_id"]
    assert r.params[0].mode == "IN"
    assert r.container.lower() == "employees_pkg"


def test_call_graph_edges():
    r = _unit().routine("give_raise")
    called = {c.lower() for c in r.calls}
    assert "get_full_name" in called
    assert "log_change" in called


def test_table_references():
    r = _unit().routine("give_raise")
    assert "employees" in {t.lower() for t in r.tables}


def test_sql_ranges_distinguish_cursor_and_immediate_loop_query():
    unit = index_text(
        """CREATE OR REPLACE PACKAGE BODY ax_demo AS
  PROCEDURE pr_run IS
    l_count NUMBER;
  BEGIN
    FOR r_cont IN (SELECT cont_ct_id FROM contracts_ct) LOOP
      SELECT COUNT(*)
      INTO l_count
      FROM storage_units_sc;
    END LOOP;
  END pr_run;
END ax_demo;
/
"""
    )

    routine = unit.routine("pr_run")

    assert routine is not None
    assert routine.sql_ranges == [(5, 5), (6, 8)]
