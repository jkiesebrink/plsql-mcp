# CLAUDE.md — plsql-mcp

Working notes for AI agents editing this repo.

## What this is
An Oracle PL/SQL parser (ANTLR4, Python target) whose output is a structural
index served to coding agents over MCP. Goal: return *answers* (signatures,
callers, table usage), not raw parse trees.

## Layout & flow
`grammar/*.g4` → `scripts/generate_parser.sh` → `src/plsql_mcp/parser/` (generated)
→ `parse.py` → `analysis/extract.py` → `analysis/project.py` → `server.py`.

## Ground rules
- **Never hand-edit `src/plsql_mcp/parser/`** — it is regenerated. Change the
  `.g4` files or the base classes in `grammar/`, then run
  `./scripts/generate_parser.sh`.
- The generated modules use **flat imports** (`from PlSqlParser import ...`).
  `parser/__init__.py` prepends its own dir to `sys.path` so they resolve. Always
  import through `plsql_mcp.parse` / `plsql_mcp.analysis`, never the generated
  modules directly.
- Grammar top rule is `sql_script`. Parsing never raises on syntax errors —
  check `ParseResult.ok` / `.problems`.
- Java is only needed to regenerate the parser; runtime needs only
  `antlr4-python3-runtime==4.13.2` (pin must match the jar version).

## Known limitations (see README Roadmap)
- Call extraction is **recall-biased heuristic**: built-ins (`SUBSTR`) and
  collection indexing can appear as "calls". Table refs come from `tableview_name`.
- Only package **bodies** and standalone procs/funcs are indexed today; specs
  (`.pks`) are not yet parsed for signatures.

## Dev
```bash
source .venv/bin/activate
pytest -q                       # run tests
./scripts/generate_parser.sh    # regenerate parser after grammar changes
```
When adding an extraction feature, add a fixture under `samples/` and a test in
`tests/` asserting the extracted structure.
