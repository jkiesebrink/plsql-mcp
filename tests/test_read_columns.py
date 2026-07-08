import os

from plsql_mcp.analysis.extract import index_text
from plsql_mcp.analysis.project import build_project_index, scan

SAMPLES = os.path.join(os.path.dirname(__file__), "..", "samples")


def test_catalog_extracted_from_create_table():
    u = index_text("CREATE TABLE t (a NUMBER, b VARCHAR2(10), c DATE);\n")
    assert set(u.table_columns["t"]) == {"a", "b", "c"}


def test_single_table_unqualified_read_columns():
    # employees_table.sql provides the catalog; get_full_name selects
    # first_name, last_name, employee_id from the single table `employees`.
    idx = scan(SAMPLES)
    gf = next(r for r in idx.find("get_full_name") if not r.is_declaration)
    cols = {c.lower() for c in idx.read_columns_of(gf).get("employees", [])}
    assert {"first_name", "last_name", "employee_id"} <= cols
    # p_emp_id is a parameter, not a column -> must not be attributed
    assert "p_emp_id" not in cols


def _proj(*sources):
    pairs = [(f"f{i}.sql", index_text(s)) for i, s in enumerate(sources)]
    return build_project_index("x", pairs)


DDL = (
    "CREATE TABLE emp (emp_id NUMBER, dept_id NUMBER, ename VARCHAR2(30));\n",
    "CREATE TABLE dept (dept_id NUMBER, dname VARCHAR2(30));\n",
)


def test_qualified_alias_resolution():
    proc = (
        "CREATE OR REPLACE PROCEDURE p IS x NUMBER; BEGIN\n"
        "  SELECT e.ename INTO x FROM emp e WHERE e.emp_id = 1;\n"
        "END;\n/\n"
    )
    idx = _proj(*DDL, proc)
    p = next(r for r in idx.find("p") if not r.is_declaration)
    cols = {c.lower() for c in idx.read_columns_of(p).get("emp", [])}
    assert {"ename", "emp_id"} <= cols


def test_unqualified_ambiguous_column_is_skipped_but_unique_kept():
    # dept_id exists in BOTH emp and dept -> ambiguous when unqualified -> skipped.
    # ename is unique to emp -> attributed.
    proc = (
        "CREATE OR REPLACE PROCEDURE p IS x NUMBER; BEGIN\n"
        "  SELECT ename INTO x FROM emp, dept WHERE dept_id = 1;\n"
        "END;\n/\n"
    )
    idx = _proj(*DDL, proc)
    p = next(r for r in idx.find("p") if not r.is_declaration)
    read = idx.read_columns_of(p)
    all_cols = {c.lower() for cols in read.values() for c in cols}
    assert "ename" in all_cols
    assert "dept_id" not in all_cols  # ambiguous across emp/dept -> not guessed
