import os

from plsql_mcp.parse import parse_file, parse_text

SAMPLES = os.path.join(os.path.dirname(__file__), "..", "samples")


def test_parses_sample_package_body_without_errors():
    result = parse_file(os.path.join(SAMPLES, "employees_pkg.pkb"))
    assert result.ok, "unexpected syntax errors:\n" + "\n".join(map(str, result.problems))
    assert result.tree is not None


def test_parses_simple_anonymous_block():
    result = parse_text("BEGIN NULL; END;\n/\n")
    assert result.ok, "\n".join(map(str, result.problems))


def test_reports_syntax_error_on_garbage():
    result = parse_text("CREATE OR REPLACE PROCEDURE p IS BEGIN ??? bad")
    assert not result.ok
    assert result.problems
