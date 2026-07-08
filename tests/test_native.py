"""Native (Java) extractor tests — skipped if the jar isn't built.

These assert that the native backend produces byte-identical unit JSON to the
pure-Python extractor, so the two are interchangeable.
"""
import json
import os

import pytest

from plsql_mcp import native
from plsql_mcp.analysis.extract import index_file
from plsql_mcp.cache import _unit_to_json
from plsql_mcp.preprocess import strip_sqlplus

SAMPLES = os.path.join(os.path.dirname(__file__), "..", "samples")
pytestmark = pytest.mark.skipif(not native.available(), reason="native extractor jar not built")

FILES = ["employees_pkg.pkb", "employees_pkg.pks", "overload_pkg.pkb", "employees_table.sql"]


def _norm(unit_json: dict) -> dict:
    # round-trip through json to normalise tuples/ordering-insensitive compares
    return json.loads(json.dumps(unit_json))


def test_native_matches_python_extractor():
    paths = [os.path.join(SAMPLES, f) for f in FILES]
    sources = {p: strip_sqlplus(open(p, encoding="utf-8", errors="ignore").read()) for p in paths}
    native_units = native.extract_sources(sources)
    for p in paths:
        py = _norm(_unit_to_json(index_file(p)))
        jv = native_units[p]
        assert py == jv, f"native/python mismatch for {os.path.basename(p)}"


def test_native_reports_every_input_key():
    sources = {"a": "CREATE OR REPLACE PACKAGE BODY p AS PROCEDURE x IS BEGIN NULL; END; END;\n/\n",
               "b": "-- just a comment\n"}
    out = native.extract_sources(sources)
    assert set(out) == {"a", "b"}
    assert any(r["name"] == "x" for r in out["a"]["routines"])
