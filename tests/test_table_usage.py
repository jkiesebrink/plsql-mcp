import os

from plsql_mcp.analysis.extract import index_file, index_text

SAMPLES = os.path.join(os.path.dirname(__file__), "..", "samples")


def _acc(routine, table):
    return next((t for t in routine.table_access if t.table.lower() == table.lower()), None)


def test_update_is_write_with_columns():
    unit = index_file(os.path.join(SAMPLES, "employees_pkg.pkb"))
    gr = unit.routine("give_raise")
    ta = _acc(gr, "employees")
    assert ta is not None and ta.writes and not ta.reads
    assert "update" in ta.operations
    assert "salary" in [c.lower() for c in ta.columns_written]


def test_select_is_read():
    unit = index_file(os.path.join(SAMPLES, "employees_pkg.pkb"))
    gf = unit.routine("get_full_name")
    ta = _acc(gf, "employees")
    assert ta is not None and ta.reads and not ta.writes
    assert "select" in ta.operations


def _wrap(body):
    return f"CREATE OR REPLACE PROCEDURE p IS BEGIN\n{body}\nEND;\n/\n"


def test_insert_columns_written():
    u = index_text(_wrap("INSERT INTO orders (id, amount) VALUES (1, 99);"))
    ta = _acc(u.routine("p"), "orders")
    assert ta.writes and "insert" in ta.operations
    assert sorted(c.lower() for c in ta.columns_written) == ["amount", "id"]


def test_delete_is_write():
    u = index_text(_wrap("DELETE FROM orders WHERE id = 1;"))
    ta = _acc(u.routine("p"), "orders")
    assert ta.writes and "delete" in ta.operations
    assert ta.columns_written == []


def test_insert_select_splits_read_and_write():
    u = index_text(_wrap("INSERT INTO target (a) SELECT a FROM source;"))
    p = u.routine("p")
    tgt, src = _acc(p, "target"), _acc(p, "source")
    assert tgt.writes and "insert" in tgt.operations
    assert src.reads and "select" in src.operations
    assert not src.writes


def test_read_and_write_same_table():
    u = index_text(_wrap(
        "UPDATE orders SET amount = 5 WHERE id = 1;\n"
        "  DECLARE x NUMBER; BEGIN SELECT amount INTO x FROM orders WHERE id = 2; END;"
    ))
    ta = _acc(u.routine("p"), "orders")
    assert ta.reads and ta.writes
    assert {"update", "select"} <= set(ta.operations)
