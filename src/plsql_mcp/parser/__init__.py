"""ANTLR4-generated Oracle PL/SQL parser.

The modules in this package are produced by `scripts/generate_parser.sh` and use
flat imports (e.g. ``from PlSqlParserBase import PlSqlParserBase``) as emitted by
the ANTLR Python3 target. To make those resolve when the package is imported
normally, we prepend this directory to ``sys.path``.

Import the public entry points from :mod:`plsql_mcp.parse` rather than reaching
into the generated modules directly.
"""
import os
import sys

_HERE = os.path.dirname(__file__)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
