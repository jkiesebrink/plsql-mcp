# CLAUDE.md — plsql-mcp

Working notes for AI agents editing this repo. For the full architectural
walkthrough (why there are two parser backends, the warm-up/caching model,
how to run this for one file, how to debug a parse failure), see `AGENTS.md`
and the `AGENTS.md` in `grammar/`, `native/`, and `src/plsql_mcp/`.

## What this is
An Oracle PL/SQL parser (ANTLR4, Python target) whose output is a structural
index served to coding agents over MCP. Goal: return *answers* (signatures,
callers, table usage), not raw parse trees.

## Layout & flow
`grammar/*.g4` → `scripts/generate_parser.sh` → `src/plsql_mcp/parser/` (generated)
→ `preprocess.py` → `parse.py` → `analysis/extract.py` → `analysis/project.py`
→ `cache.py` → `server.py`.

`cache.py` holds a persistent per-file cache (keyed by mtime_ns+size, hash
fallback). The server calls `IndexCache.refresh()` on every tool call, so edits
are picked up automatically. **Bump `CACHE_VERSION` in cache.py whenever
extract/preprocess output changes** — otherwise old cached units are served.

## Parsing backend
Parsing runs in the Java tool under `native/` (`Extractor.java` is a port of
`analysis/extract.py`) — ~20× faster than the ANTLR Python runtime. `cache.py`
batches changed files through `native.py`; if the jar is missing it falls back
to the Python extractor. **The two MUST stay in lock-step**: any change to
`extract.py`'s output (fields, semantics) requires the same change in
`Extractor.java` + rebuilding (`native/build.sh`), and `tests/test_native.py`
asserts byte-identical output. Rebuild the jar after grammar or extractor edits.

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
- Call extraction is recall-biased at the parse layer; `project.classify_calls`
  buckets each call as internal / builtin / external via the symbol table
  (`builtins.py`). Overloads are disambiguated by **argument count**
  (`Routine.min_args`/`max_args`, `project.resolve_call`); type-only overloads
  (same arity, different types) stay ambiguous — reported as candidates, not
  guessed (would need argument-expression typing).
- Spec declarations and bodies are both kept as separate `Routine`s (with
  `is_declaration`); they aren't yet merged into a single node.
- `find_references` uses the call graph only (no variable/type references).
- Table access (`Routine.table_access`): reads from SELECT `from_clause`
  (`enterQuery_block`), writes from INSERT/UPDATE/DELETE/MERGE handlers.
  `columns_written` is precise (single-table DML). `Routine.tables` stays as the
  flat name list for back-compat.
- Read columns: per-file capture stores catalog-FREE `Routine.read_queries`
  (tables/aliases/refs) + `Unit.table_columns` (from CREATE/ALTER TABLE);
  attribution to tables happens in `build_project_index` (`_resolve_read_columns`)
  against the assembled `catalog`, so it recomputes each refresh and never goes
  stale w.r.t. DDL edits. Dynamic DDL (EXECUTE IMMEDIATE) isn't captured — needs
  a DB catalog.

## Dev
```bash
source .venv/bin/activate
pytest -q                       # run tests
./scripts/generate_parser.sh    # regenerate parser after grammar changes
```
When adding an extraction feature, add a fixture under `samples/` and a test in
`tests/` asserting the extracted structure.
