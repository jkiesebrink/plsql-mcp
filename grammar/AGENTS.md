# grammar/ — the ANTLR4 Oracle PL/SQL grammar

Read `../AGENTS.md` first for the big picture (why this grammar is compiled
twice, into two different parsers). This doc is about the files in this
folder specifically.

## What's here

```
PlSqlLexer.g4         token definitions (keywords, literals, operators, ...)
PlSqlParser.g4        ~9500-line grammar of rules (the bulk of the work)
PlSqlLexerBase.py      hand-written Python base class for the lexer
PlSqlParserBase.py      hand-written Python base class for the parser
transformGrammar.py    this. -> self. rewriter, used only by the Python
                         generation pipeline (scripts/generate_parser.sh)
```

Origin: this grammar is a heavily patched fork of the Oracle PL/SQL grammar
from [antlr/grammars-v4](https://github.com/antlr/grammars-v4). "Heavily
patched" is not an exaggeration — a large fraction of real-world Oracle SQL
constructs found in production codebases (PIVOT/UNPIVOT interactions,
`JSON_OBJECT`/`JSON_ARRAY`/`JSON_TABLE` RETURNING/PATH variants, table
functions called without `TABLE(...)`, `CURSOR(WITH ... SELECT ...)`, cursor
parameter modes, etc.) needed grammar fixes that don't exist upstream. Expect
to keep finding and fixing more of these — see "Finding and fixing a gap"
below for the workflow that has worked well.

## Why the `.g4` files contain Java syntax

Look inside `PlSqlParser.g4` and you'll see embedded action code like:

```
table_ref_aux
    : table_ref_aux_internal flashback_query_clause* ({this.isNotStartOfJoin()}? table_alias)?
    ;
```

That `{this.isNotStartOfJoin()}?` is a semantic predicate: ANTLR only takes
that alternative if the predicate returns true. It's written in **Java**
syntax (`this.foo()`) even though this same grammar file also gets compiled to
a **Python** parser. That's deliberate — ANTLR embeds action/predicate code
verbatim into whichever target it's generating, so the "canonical" form here
happens to be Java, and `transformGrammar.py` mechanically rewrites `this.` to
`self.` in a scratch copy before ANTLR ever sees it for the Python target (see
`scripts/generate_parser.sh`). The Java target (`native/build.sh`) needs no
such rewrite — it consumes these `.g4` files completely unmodified.

**Practical consequence**: never "fix" a `this.` in the `.g4` files to `self.`
by hand — it would break the Java target, which is the one that actually runs
in production (native path). If you need Python-target-only behavior, that's
what `transformGrammar.py` is for.

## The two base classes (and their Java twin you won't see in this folder)

`PlSqlLexerBase.py`/`PlSqlParserBase.py` implement every method the grammar's
`{this.xxx()}?`/`{this.xxx();}` actions call — things like `isVersion11()`,
`isNotStartOfJoin()`, `IsNotNumericFunction()`. Grep the `.g4` files for
`{this.` to get the full current list.

**There is a second, independent implementation of these same methods**, in
Java, living at `native/src/main/java/plsql/PlSqlLexerBase.java` and
`PlSqlParserBase.java` — not in this folder, not copied from here, hand
written and hand-maintained separately. `native/build.sh` does *not* generate
or copy these; they're tracked source files that already sit alongside the
generated Java parser.

**If you add a new predicate method to the grammar, you must implement it in
both places** (`grammar/*.py` for the Python target, `native/.../*.java` for
the Java target) with matching behavior, or:
- the Python target fails to generate/import (missing `self.foo`), or
- the Java target fails to compile (missing `this.foo()`), or worse
- both compile, but behave *differently* on the same input, and only the
  slow (skipped-in-CI-by-default) Python path or the fast (silently-swallows-
  errors) Java path shows the symptom — see `../AGENTS.md`'s "silent-failure
  blind spot" section.

## Regenerating

Two independent pipelines consume this folder; neither is run automatically
by anything else, both must be run by hand after a grammar edit:

```bash
# Java (fast/native backend) - do this after every grammar edit:
bash native/build.sh

# Python (reference implementation / fallback) - do this if the change
# affects what analysis/extract.py needs to see, or you're validating the
# python-only path:
./scripts/generate_parser.sh
```

Both need `tools/antlr-4.13.2-complete.jar` (gitignored, vendored locally —
see the repo README's Setup section) and a `java` on `PATH`.

## Finding and fixing a grammar gap (the actual workflow)

Grammar gaps show up as **silent** truncation on the Java/native path (see
`../AGENTS.md`), so don't trust "it looks like a small file" — check
`wc -l` against the last routine's reported `end_line`. If there's a big gap,
there's a real parse failure hiding somewhere before it.

1. Preprocess the real file exactly like production does
   (`plsql_mcp.preprocess.strip_sqlplus`) and feed *that* to the Debug.java
   harness from `../AGENTS.md` — raw, unpreprocessed source will report
   spurious errors from the SQL\*Plus scripting layer that have nothing to do
   with the grammar.
2. Take the **first** reported `line:column` + message — later errors are
   usually cascading noise from error recovery, not independent bugs.
3. Go read the actual PL/SQL/SQL at that position and figure out which Oracle
   construct it is. Oracle's SQL Language Reference is the source of truth for
   "is this really valid syntax" — real production code that compiles in a
   live database is definitionally valid, even if it looks unusual (e.g.
   `PATH some_identifier` without quotes in a `JSON_TABLE` column - valid,
   Oracle just treats the bare identifier as an implicit top-level-key path).
4. Find the grammar rule that *should* match it (search `PlSqlParser.g4` for
   the relevant keyword token, e.g. `RETURNING`, `PATH`, `CURSOR`) and compare
   its shape against what the real SQL needs. Common shapes of gap seen in
   this grammar so far:
   - A modifier/clause missing an alternative Oracle actually allows (e.g.
     `RETURNING type` but not `RETURNING type FORMAT JSON`).
   - A literal-only slot (`CHAR_STRING`) that Oracle also accepts a bare
     identifier or general expression for.
   - A rule that's too rigidly ordered (e.g. requiring `A B` but real SQL
     allows `B` to repeat/interleave with something else afterward too).
   - A keyword missing from the non-reserved-identifier list (`regular_id`),
     so it can't be used as a plain identifier/parameter name even though
     Oracle allows it (check for an already-present sibling, e.g. `ENABLED`
     was allowed but `DISABLE`/`DISABLED` were not — same class of word).
5. Make the **narrowest** change that fixes the real construct — prefer adding
   an optional alternative over loosening an already-precise rule, to avoid
   introducing new ambiguity elsewhere in a 9500-line grammar you don't have
   full mental coverage of.
6. Rebuild (`native/build.sh`), re-run the Debug.java harness against the same
   file to confirm zero errors, then run the **full** test suite
   (`.venv/bin/python -m pytest -q`) — a grammar change can affect parsing far
   from where you made it.
7. Do a full-tree re-scan for the same truncation signature (large gap
   between a file's last reported `end_line` and its actual line count) to
   catch other files hitting the *same* gap you just fixed, and any
   *different* gap the fix happened to unblock further down a file that was
   previously failing earlier.
