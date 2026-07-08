# plsql-mcp

Parse **Oracle PL/SQL** with ANTLR4 and expose a structural index — packages,
routine signatures, a call graph, and table usage — to AI coding agents over
**MCP** (Model Context Protocol).

## Why

PL/SQL codebases are large, procedural, and hard for an AI agent to navigate by
text search alone: the meaning lives in cross-references (who calls this
procedure, what tables it touches, which package a function belongs to). A real
parser turns that into precise, queryable answers, so an agent spends tokens on
reasoning instead of grepping.

Instead of returning raw parse trees, the MCP tools return **answers**:
`get_signature`, `find_callers`, `get_calls`, `list_routines`.

## Architecture

```
grammar/            Oracle PL/SQL grammar (antlr/grammars-v4) + Python base classes
  PlSqlLexer.g4  PlSqlParser.g4  PlSql{Lexer,Parser}Base.py  transformGrammar.py
tools/              vendored antlr-4.13.2-complete.jar (gitignored; see Setup)
scripts/
  generate_parser.sh   regenerate the Python parser from the grammar
src/plsql_mcp/
  parser/           ANTLR-generated code (regenerated, not hand-edited)
  parse.py          ergonomic wrapper: parse_text / parse_file -> ParseResult
  analysis/
    extract.py      parse tree  -> structural Unit (packages, routines, calls, tables)
    project.py      scan a directory tree -> ProjectIndex (cross-file call graph)
  server.py         FastMCP server exposing the index as agent tools
samples/            example PL/SQL
tests/              pytest smoke + extraction tests
```

Pipeline: **grammar → generated parser → `parse.py` → `extract.py` → `project.py` → `server.py`**.

## Setup

Requires Python ≥ 3.10 and Java (only for regenerating the parser).

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# Regenerate the parser (only needed if the grammar changes; jar auto-vendored):
#   the jar is gitignored — download once into tools/ then run:
./scripts/generate_parser.sh
```

## Try it

```bash
python -c "from plsql_mcp.analysis.project import scan; \
[print(r.signature) for r in scan('samples').routines]"

pytest -q
```

## Use as an MCP server

Point the server at your PL/SQL source tree with `PLSQL_ROOT`, then register it
with your coding agent. Example Claude Code MCP config:

```json
{
  "mcpServers": {
    "plsql": {
      "command": "/absolute/path/to/plsql-mcp/.venv/bin/plsql-mcp",
      "env": { "PLSQL_ROOT": "/absolute/path/to/your/plsql/sources" }
    }
  }
}
```

Tools exposed: `list_packages`, `list_routines`, `get_signature`,
`find_callers`, `get_calls`, `reindex`.

## Roadmap

- [ ] Resolve calls precisely (distinguish user routines from built-ins; qualify `pkg.proc`).
- [ ] Package **spec** parsing (`.pks`) and spec↔body linking.
- [ ] Column-level table usage (read vs. write) and cursor/variable symbol tables.
- [ ] Triggers, types (`.tps`/`.tpb`), and dynamic SQL heuristics.
- [ ] Incremental re-index and a "find definition / find references" tool pair.
- [ ] Optional packaging as a reusable **Skill** in addition to the MCP server.

## Credits

Grammar from [antlr/grammars-v4](https://github.com/antlr/grammars-v4) (Oracle PL/SQL).
