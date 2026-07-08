from plsql_mcp.preprocess import strip_sqlplus
from plsql_mcp.parse import parse_text


def test_strips_sqlplus_set_directive():
    out = strip_sqlplus("SET SERVEROUTPUT ON\nBEGIN NULL; END;\n/\n")
    assert "SERVEROUTPUT" not in out
    assert "BEGIN NULL; END;" in out


def test_keeps_update_set_clause():
    # `SET col = ...` in an UPDATE must NOT be treated as SQL*Plus SET.
    src = "UPDATE employees\n   SET salary = 1\n WHERE id = 2;"
    out = strip_sqlplus(src)
    assert "SET salary = 1" in out


def test_keeps_exit_when():
    # EXIT WHEN is a loop statement, not the SQL*Plus EXIT command.
    out = strip_sqlplus("LOOP\n  EXIT WHEN done;\nEND LOOP;")
    assert "EXIT WHEN done" in out


def test_inlines_conditional_compilation_branches():
    src = (
        "BEGIN\n"
        "  $if $$debug $then\n"
        "    dbg('a');\n"
        "  $else\n"
        "    run('b');\n"
        "  $end\n"
        "END;\n"
    )
    out = strip_sqlplus(src)
    assert "$if" not in out and "$then" not in out and "$end" not in out
    # Both branches survive so the structural index sees calls from each.
    assert "dbg('a')" in out
    assert "run('b')" in out


def test_conditional_compilation_preserves_line_numbers():
    # Directive removal must not shift the line numbers of surrounding code,
    # so error locations still map to the original file.
    src = "a\n$if x $then\nb\n$end\nc\n"
    lines = strip_sqlplus(src).splitlines()
    assert lines[0] == "a"
    assert lines[2] == "b"  # was line 3, still line 3
    assert lines[4] == "c"  # was line 5, still line 5


def test_exec_shorthand_becomes_block():
    out = strip_sqlplus("exec logger.log('hi')")
    assert "BEGIN logger.log('hi'); END;" in out


def test_execute_immediate_is_not_touched():
    src = "BEGIN\n  execute immediate 'drop table t';\nEND;"
    out = strip_sqlplus(src)
    assert "execute immediate 'drop table t'" in out


def test_end_to_end_script_parses_clean():
    src = (
        "SET DEFINE OFF\n"
        "PROMPT installing\n"
        "CREATE OR REPLACE PROCEDURE p IS\n"
        "BEGIN\n"
        "  $if $$debug $then\n"
        "    NULL;\n"
        "  $end\n"
        "  FOR i IN 1..3 LOOP EXIT WHEN i = 2; END LOOP;\n"
        "END;\n"
        "/\n"
    )
    result = parse_text(src)
    assert result.ok, "\n".join(map(str, result.problems))
