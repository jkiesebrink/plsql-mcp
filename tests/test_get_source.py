import os

os.environ.setdefault("PLSQL_ROOT", os.path.join(os.path.dirname(__file__), "..", "samples"))

from plsql_mcp import server  # noqa: E402

SAMPLES = os.path.join(os.path.dirname(__file__), "..", "samples")


def test_get_source_returns_body_text():
    server._cache = server.IndexCache(SAMPLES)
    out = server.get_source("get_full_name")
    assert len(out) == 1
    entry = out[0]
    assert entry["qualified_name"].lower() == "employees_pkg.get_full_name"
    # the returned source is the actual body of the function
    assert "FUNCTION get_full_name" in entry["source"]
    assert "SELECT first_name, last_name" in entry["source"]
    assert entry["file"].endswith("employees_pkg.pkb")


def test_get_source_returns_each_overload():
    server._cache = server.IndexCache(SAMPLES)
    out = server.get_source("add_it")
    assert len(out) == 2  # both overloads
    assert all("FUNCTION add_it" in e["source"] for e in out)


def test_get_source_unknown_routine_is_empty():
    server._cache = server.IndexCache(SAMPLES)
    assert server.get_source("does_not_exist") == []
