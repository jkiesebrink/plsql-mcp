"""Regression tests for grammar tweaks we maintain on top of grammars-v4."""
from plsql_mcp.analysis.extract import index_text


def _pkg(body_stmts):
    return (
        "CREATE OR REPLACE PACKAGE BODY t IS\n"
        f"{body_stmts}\n"
        "  PROCEDURE go IS BEGIN NULL; END;\n"
        "END;\n/\n"
    )


def test_file_ext_words_usable_as_identifiers():
    # FILE_EXT ('FNC'|'PKB'|'PKS'|'PRC'|'TRG'|'VW') used to be lexed greedily and
    # broke any identifier named prc/vw/trg/... Now allowed via regular_id.
    for alias in ("prc", "vw", "trg", "fnc", "pkb", "pks"):
        u = index_text(_pkg(
            f"  CURSOR c (p NUMBER) IS SELECT {alias}.a FROM tab {alias} WHERE {alias}.k = p;"
        ))
        assert u.routine("go") is not None, f"parse broke with alias {alias!r}"


def test_package_body_with_prc_alias_extracts_routines():
    src = (
        "CREATE OR REPLACE PACKAGE BODY t IS\n"
        "  CURSOR c_pk (p NUMBER) IS\n"
        "    SELECT prc.attr AS nm FROM some_procs prc WHERE prc.id = p;\n"
        "  FUNCTION f RETURN NUMBER IS BEGIN RETURN 1; END;\n"
        "  PROCEDURE g IS BEGIN NULL; END;\n"
        "END;\n/\n"
    )
    names = {r.name.lower() for r in index_text(src).routines}
    assert {"f", "g"} <= names
