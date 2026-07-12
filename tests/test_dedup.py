import os

from plsql_mcp.analysis.extract import index_text
from plsql_mcp.analysis.project import build_project_index, scan

SAMPLES = os.path.join(os.path.dirname(__file__), "..", "samples")


def test_logical_routines_collapses_spec_and_body():
    idx = scan(SAMPLES)
    logical = idx.logical_routines()
    # every logical routine is a body (or an orphan spec); none duplicated
    keys = [idx._routine_key(r) for r in logical]
    assert len(keys) == len(set(keys)), "duplicate routines in logical_routines"
    # employees_pkg get_full_name/give_raise appear once each, as bodies
    gf = [r for r in logical if r.name.lower() == "get_full_name"]
    assert len(gf) == 1 and not gf[0].is_declaration


def test_include_declarations_returns_everything():
    idx = scan(SAMPLES)
    assert len(idx.logical_routines(include_declarations=True)) == len(idx.routines)
    assert len(idx.logical_routines()) < len(idx.routines)  # spec decls collapsed


def _proj(*sources):
    return build_project_index("x", [(f"f{i}.sql", index_text(s)) for i, s in enumerate(sources)])


def test_package_names_case_insensitive_dedup():
    # spec spells it upper-case, body lower-case: one package, not two.
    spec = "CREATE OR REPLACE PACKAGE CHR_X AS PROCEDURE go; END;\n/\n"
    body = ("CREATE OR REPLACE PACKAGE BODY chr_x AS\n"
            "  PROCEDURE go IS BEGIN NULL; END;\nEND;\n/\n")
    idx = _proj(spec, body)
    pkgs = idx.package_names()
    assert len(pkgs) == 1
    assert pkgs[0] == "chr_x"  # prefers the body's spelling


def test_spec_only_routine_is_kept_as_orphan():
    # a package spec with no body indexed -> its declaration still shows.
    spec = "CREATE OR REPLACE PACKAGE only_spec AS PROCEDURE p; END;\n/\n"
    idx = _proj(spec)
    logical = idx.logical_routines()
    names = {r.name.lower() for r in logical}
    assert "p" in names
    assert all(r.is_declaration for r in logical)  # only the declaration exists


def test_phantom_spec_decl_hidden_when_body_exists():
    # Spec declares f1 and f2; body defines only f1 (f2 was removed from the body).
    # f2 must NOT be listed: the package has a body, so a leftover spec decl is a
    # phantom, not a real routine.
    spec = ("CREATE OR REPLACE PACKAGE adk AS\n"
            "  FUNCTION f1 RETURN NUMBER;\n  FUNCTION f2 RETURN NUMBER;\nEND;\n/\n")
    body = ("CREATE OR REPLACE PACKAGE BODY adk AS\n"
            "  FUNCTION f1 RETURN NUMBER IS BEGIN RETURN 1; END;\nEND;\n/\n")
    idx = _proj(spec, body)
    names = {r.name.lower() for r in idx.logical_routines()}
    assert names == {"f1"}


def test_private_body_only_routine_is_listed():
    # A routine in the body but not the spec is a private routine — must be listed.
    spec = "CREATE OR REPLACE PACKAGE adk AS FUNCTION pub RETURN NUMBER; END;\n/\n"
    body = ("CREATE OR REPLACE PACKAGE BODY adk AS\n"
            "  FUNCTION priv RETURN NUMBER IS BEGIN RETURN 0; END;\n"
            "  FUNCTION pub RETURN NUMBER IS BEGIN RETURN 1; END;\nEND;\n/\n")
    idx = _proj(spec, body)
    names = {r.name.lower() for r in idx.logical_routines()}
    assert names == {"priv", "pub"}


def test_pck_extension_scanned():
    from plsql_mcp.analysis.project import DEFAULT_EXTENSIONS
    assert ".pck" in DEFAULT_EXTENSIONS


def test_combined_spec_and_body_in_one_file():
    # A .pck file holds both the spec and body — both must extract, and the
    # listing collapses to the bodies (declarations merged into their bodies).
    src = (
        "CREATE OR REPLACE PACKAGE combo AS\n"
        "  FUNCTION f1 RETURN NUMBER;\n  PROCEDURE p1(a IN NUMBER);\nEND combo;\n/\n"
        "CREATE OR REPLACE PACKAGE BODY combo AS\n"
        "  FUNCTION f1 RETURN NUMBER IS BEGIN RETURN 1; END;\n"
        "  PROCEDURE p1(a IN NUMBER) IS BEGIN NULL; END;\nEND combo;\n/\n"
    )
    unit = index_text(src)
    assert unit.packages == ["combo"]
    assert sum(r.is_declaration for r in unit.routines) == 2  # spec
    assert sum(not r.is_declaration for r in unit.routines) == 2  # body
    idx = build_project_index("x", [("combo.pck", unit)])
    assert {(r.name.lower(), r.is_declaration) for r in idx.logical_routines()} == {
        ("f1", False), ("p1", False)
    }


def test_spec_and_body_collapse_across_case_and_files():
    spec = ("CREATE OR REPLACE PACKAGE CHR_X AS\n"
            "  PROCEDURE go(a IN NUMBER); END;\n/\n")
    body = ("CREATE OR REPLACE PACKAGE BODY chr_x AS\n"
            "  PROCEDURE go(a IN NUMBER) IS BEGIN NULL; END;\nEND;\n/\n")
    idx = _proj(spec, body)
    gos = [r for r in idx.logical_routines() if r.name.lower() == "go"]
    assert len(gos) == 1 and not gos[0].is_declaration
