#!/usr/bin/env bash
# Build the native (Java) PL/SQL extractor into a single runnable jar that
# bundles the ANTLR runtime. Output: native/plsql-extractor.jar
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
ANTLR_JAR="${ANTLR_JAR:-$ROOT/tools/antlr-4.13.2-complete.jar}"
JDIR="$HERE/src/main/java/plsql"
OUT="$HERE/out"

if [[ ! -f "$ANTLR_JAR" ]]; then echo "ANTLR jar not found: $ANTLR_JAR" >&2; exit 1; fi

# (Re)generate the Java parser from the grammar and fix the base-class package.
echo ">> generating Java parser"
java -jar "$ANTLR_JAR" -Dlanguage=Java -package plsql -visitor \
    -o "$JDIR" "$ROOT/grammar/PlSqlLexer.g4" "$ROOT/grammar/PlSqlParser.g4"
# base classes carry a ///{packageLine} placeholder
for f in PlSqlLexerBase.java PlSqlParserBase.java; do
    sed -i '' 's|///{packageLine}|package plsql;|' "$JDIR/$f" 2>/dev/null || \
    sed -i 's|///{packageLine}|package plsql;|' "$JDIR/$f"
done

echo ">> compiling"
rm -rf "$OUT"; mkdir -p "$OUT"
javac -cp "$ANTLR_JAR" -d "$OUT" "$JDIR"/*.java 2>&1 | grep -v '^Note:' || true

echo ">> packaging jar (with bundled ANTLR runtime)"
CLASSES_TMP="$HERE/.jar_tmp"; rm -rf "$CLASSES_TMP"; mkdir -p "$CLASSES_TMP"
( cd "$CLASSES_TMP" && jar xf "$ANTLR_JAR" org 2>/dev/null || true )
cp -r "$OUT"/* "$CLASSES_TMP"/
( cd "$CLASSES_TMP" && jar cfe "$HERE/plsql-extractor.jar" plsql.Main . )
rm -rf "$CLASSES_TMP"
echo ">> built $HERE/plsql-extractor.jar"
