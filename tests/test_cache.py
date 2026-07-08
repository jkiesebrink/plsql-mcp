import os

from plsql_mcp.cache import IndexCache

PKG_A = """CREATE OR REPLACE PACKAGE BODY pkg_a AS
    PROCEDURE do_a IS BEGIN NULL; END do_a;
END pkg_a;
/
"""

PKG_A_EDITED = """CREATE OR REPLACE PACKAGE BODY pkg_a AS
    PROCEDURE do_a IS BEGIN NULL; END do_a;
    PROCEDURE do_a2 IS BEGIN NULL; END do_a2;
END pkg_a;
/
"""

PKG_B = """CREATE OR REPLACE PACKAGE BODY pkg_b AS
    FUNCTION get_b RETURN NUMBER IS BEGIN RETURN 1; END get_b;
END pkg_b;
/
"""


def _write(path, text):
    with open(path, "w") as fh:
        fh.write(text)


def _names(idx):
    return {r.name.lower() for r in idx.routines}


def test_builds_and_persists(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    _write(src / "a.pkb", PKG_A)
    cache_dir = tmp_path / "cache"

    cache = IndexCache(str(src), cache_dir=str(cache_dir))
    idx = cache.refresh()
    assert _names(idx) == {"do_a"}
    assert cache.last_reparsed == 1
    # the on-disk index was written
    assert (cache_dir / "index.json").exists()


def test_second_refresh_reuses_without_reparsing(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    _write(src / "a.pkb", PKG_A)
    cache = IndexCache(str(src), cache_dir=str(tmp_path / "cache"))
    cache.refresh()
    cache.refresh()
    assert cache.last_reparsed == 0
    assert cache.last_reused == 1


def test_edit_is_picked_up(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    f = src / "a.pkb"
    _write(f, PKG_A)
    cache = IndexCache(str(src), cache_dir=str(tmp_path / "cache"))
    assert _names(cache.refresh()) == {"do_a"}

    _write(f, PKG_A_EDITED)
    os.utime(f, ns=(1, 1))  # force a distinct mtime so the change is detectable
    idx = cache.refresh()
    assert _names(idx) == {"do_a", "do_a2"}
    assert cache.last_reparsed == 1


def test_new_file_is_added(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    _write(src / "a.pkb", PKG_A)
    cache = IndexCache(str(src), cache_dir=str(tmp_path / "cache"))
    cache.refresh()

    _write(src / "b.pkb", PKG_B)
    idx = cache.refresh()
    assert _names(idx) == {"do_a", "get_b"}


def test_deleted_file_is_dropped(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    _write(src / "a.pkb", PKG_A)
    _write(src / "b.pkb", PKG_B)
    cache = IndexCache(str(src), cache_dir=str(tmp_path / "cache"))
    assert _names(cache.refresh()) == {"do_a", "get_b"}

    os.remove(src / "b.pkb")
    idx = cache.refresh()
    assert _names(idx) == {"do_a"}


def test_mtime_change_same_content_does_not_reparse(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    f = src / "a.pkb"
    _write(f, PKG_A)
    cache = IndexCache(str(src), cache_dir=str(tmp_path / "cache"))
    cache.refresh()

    os.utime(f, ns=(123, 123))  # touch: new mtime, identical bytes
    cache.refresh()
    assert cache.last_reparsed == 0  # hash matched -> reused
    assert cache.last_reused == 1


def test_disk_cache_survives_new_instance(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    _write(src / "a.pkb", PKG_A)
    cache_dir = tmp_path / "cache"
    IndexCache(str(src), cache_dir=str(cache_dir)).refresh()

    # A fresh instance loads the persisted units and re-parses nothing.
    cache2 = IndexCache(str(src), cache_dir=str(cache_dir))
    idx = cache2.refresh()
    assert _names(idx) == {"do_a"}
    assert cache2.last_reparsed == 0
