#!/usr/bin/env python3
"""Parse-coverage eval: run the parser over a directory tree and report, per
file, how many syntax problems ANTLR reported and how many routines we
extracted. Use it to measure grammar/extractor coverage on a real codebase.

Usage:  python scripts/eval_parse.py /path/to/plsql/sources
"""
from __future__ import annotations

import os
import sys

from plsql_mcp.analysis.extract import build_index
from plsql_mcp.parse import parse_file

EXTS = (".sql", ".pks", ".pkb", ".prc", ".fnc", ".trg", ".bdy", ".tps", ".tpb")


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    root = argv[1]

    files = []
    for dp, _dirs, fns in os.walk(root):
        if f"{os.sep}.git" in dp:
            continue
        for fn in fns:
            if fn.lower().endswith(EXTS):
                files.append(os.path.join(dp, fn))
    files.sort()

    clean = with_errors = total_routines = 0
    rows = []
    for f in files:
        try:
            result = parse_file(f)
            unit = build_index(result)
            n = len(result.problems)
            total_routines += len(unit.routines)
            clean += n == 0
            with_errors += n > 0
            rows.append((os.path.relpath(f, root), str(n), len(unit.routines)))
        except Exception as exc:  # noqa: BLE001
            rows.append((os.path.relpath(f, root), "ERR:" + type(exc).__name__, 0))

    print(
        f"FILES={len(files)}  clean={clean}  with_errors={with_errors}  "
        f"routines_extracted={total_routines}\n"
    )
    print(f"{'file':<50}{'problems':>10}{'routines':>10}")
    for name, n, rc in rows:
        print(f"{name:<50}{n:>10}{rc:>10}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
