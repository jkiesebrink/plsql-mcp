#!/usr/bin/env bash
# Generate the Python ANTLR4 parser for Oracle PL/SQL.
#
# Pipeline:
#   1. Copy the .g4 grammar + Python base classes into a scratch build dir.
#   2. Run transformGrammar.py to rewrite `this.` -> `self.` (Java -> Python).
#   3. Invoke the ANTLR tool (Python3 target, with visitor + listener).
#   4. Copy the generated modules + base classes into src/plsql_mcp/parser/.
#
# The generated modules use flat imports (e.g. `from PlSqlParserBase import ...`),
# so the base classes must sit alongside them; parser/__init__.py puts this
# directory on sys.path so the flat imports resolve when imported as a package.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ANTLR_JAR="${ANTLR_JAR:-$ROOT/tools/antlr-4.13.2-complete.jar}"
GRAMMAR_DIR="$ROOT/grammar"
BUILD_DIR="$ROOT/build/gen"
OUT_DIR="$ROOT/src/plsql_mcp/parser"

if [[ ! -f "$ANTLR_JAR" ]]; then
    echo "ANTLR jar not found at $ANTLR_JAR" >&2
    exit 1
fi

echo ">> Preparing build dir: $BUILD_DIR"
rm -rf "$BUILD_DIR"
mkdir -p "$BUILD_DIR"
cp "$GRAMMAR_DIR"/PlSqlLexer.g4 "$GRAMMAR_DIR"/PlSqlParser.g4 "$BUILD_DIR"/
cp "$GRAMMAR_DIR"/PlSqlLexerBase.py "$GRAMMAR_DIR"/PlSqlParserBase.py "$BUILD_DIR"/
cp "$GRAMMAR_DIR"/transformGrammar.py "$BUILD_DIR"/

echo ">> Transforming grammar (this. -> self.)"
( cd "$BUILD_DIR" && python3 transformGrammar.py )

echo ">> Running ANTLR (Python3 target)"
( cd "$BUILD_DIR" && java -jar "$ANTLR_JAR" -Dlanguage=Python3 -visitor -o . PlSqlLexer.g4 PlSqlParser.g4 )

echo ">> Installing generated parser into $OUT_DIR"
mkdir -p "$OUT_DIR"
# Keep __init__.py, remove any previously generated modules.
find "$OUT_DIR" -maxdepth 1 -type f ! -name '__init__.py' -delete
cp "$BUILD_DIR"/PlSql*.py "$OUT_DIR"/
cp "$BUILD_DIR"/*.tokens "$BUILD_DIR"/*.interp "$OUT_DIR"/ 2>/dev/null || true

echo ">> Done. Generated files:"
ls -1 "$OUT_DIR"
