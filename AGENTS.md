# AGENTS.md — how plsql-mcp actually works

This is the deep-dive companion to `CLAUDE.md` (terse working rules) and
`README.md` (user-facing pitch). Read this once before touching the grammar or
the extraction pipeline — the repo has more moving parts than it looks like at
first glance, and most of them exist for a specific, non-obvious reason.

If you take away one thing: **there are two independent implementations of
almost everything** (a Python one and a Java one), and they must be changed
**together**. That duality is the source of most of the confusion on a first
read, so it's the organizing idea for this whole document.

## The one-paragraph mental model

A single ANTLR4 grammar (`grammar/*.g4`) describes Oracle PL/SQL. It gets
compiled **twice**, into two completely separate parsers: a Python one
(`src/plsql_mcp/parser/`) and a Java one (`native/src/main/java/plsql/`). Each
parser has its own hand-written "listener" that walks the resulting parse tree
and turns it into the same structural JSON shape (packages, routines, calls,
table access): `analysis/extract.py` in Python, `Extractor.java` in Java. The
Java path exists purely for speed (see "Why two backends" below); the Python
path is the reference implementation and the fallback if Java isn't
available. `cache.py` picks whichever is available, keeps a persistent
per-file disk cache so only changed files get re-parsed, and `server.py`
exposes the result over MCP.

```
                      grammar/PlSqlLexer.g4
                      grammar/PlSqlParser.g4  (ANTLR4, Java-flavored actions: `this.foo()`)
                             |
              +--------------+--------------+
              |                             |
   scripts/generate_parser.sh          native/build.sh
   (runs transformGrammar.py:          (feeds the .g4 files to the
    this. -> self. first, then          ANTLR **Java** target directly -
    ANTLR **Python3** target)            no transform needed)
              |                             |
   src/plsql_mcp/parser/*.py     native/src/main/java/plsql/*.java (generated,
   (generated, gitignored)        gitignored) + hand-written Extractor.java,
              |                    Main.java, Json.java, PlSqlParserBase.java,
              |                    PlSqlLexerBase.java (tracked in git)
              |                             |
   analysis/extract.py            javac + jar  ->  native/plsql-extractor.jar
   (_IndexBuilder listener,                          (self-contained, bundles
    hand-written, tracked)                            the ANTLR runtime too)
              |                             |
              +--------------+--------------+
                             |
                   same JSON "Unit" shape
              (packages, routines, calls, table_access)
                             |
                        cache.py (IndexCache)
                     picks native if available,
                   else falls back to the Python path
                             |
                   analysis/project.py (ProjectIndex:
                 cross-file call graph, overload resolution,
                      DDL-catalog read-column attribution)
                             |
                         server.py (FastMCP tools)
```

`preprocess.py` sits in front of *both* parsers — every source file is run
through `strip_sqlplus()` before either the Python or the Java side ever sees
it (see "Preprocessing" below).

## Why two parser backends exist

ANTLR's Python runtime interprets the grammar's ATN (a big state machine) at
parse time, which is slow for a ~10k-line grammar like this one — the
`parse.py` module has this comment on it, worth reading verbatim:

> NB: SLL prediction mode is *slower* on this grammar (it explores huge config
> sets before bailing), so we use the default adaptive LL. The ATN's DFA cache
> is shared across parser instances in a process and warms up, so repeated
> parses get much faster — see cache.py for how we exploit that.

That's the "warm up" idea: the **first** file parsed by a fresh Python process
pays the full, expensive ATN-exploration cost for every ambiguous
construct it meets; the DFA cache built while parsing it is retained for the
rest of that process's lifetime, so later files (or repeat parses) hit that
cache and are much faster. It's a *within-process* warm-up — a brand new
process (a brand new `python3 -c "..."` invocation, for instance) starts cold
again.

The Java runtime doesn't have this problem to nearly the same degree (JIT +
a much faster interpreter loop), so `native/plsql-extractor.jar` does the same
parse+extract job in a fraction of the time. But spawning a JVM has real
fixed startup cost (order of ~100-300ms), so `native.py` never parses one file
per JVM invocation — it always **batches the whole changed set into one JVM
process** (see `native.py`'s docstring: "One JVM invocation handles the whole
batch"). That's why `cache.py`'s `_parse_files()` collects *all* the files
that need (re)parsing before calling `native.extract_sources()` once, instead
of looping. Measured on a real codebase: cold scan 280s (pure Python) -> 12s
(native, one JVM for the whole tree); a single changed file 20s -> 1.4s
(dominated by JVM boot, not the actual parse).

If `java` isn't on `PATH` or `native/plsql-extractor.jar` doesn't exist,
`native.available()` returns `False` and `cache.py` transparently falls back
to the pure-Python path, file by file, in-process (so *that* loop does benefit
from the DFA warm-up described above).

## Why two hand-written extractors exist, and why they must match

Turning a parse tree into the structural JSON (`Unit` -> packages, routines,
calls, table access) isn't part of ANTLR's generated code — it's
hand-written, once in Python (`analysis/extract.py`'s `_IndexBuilder`, a
`PlSqlParserListener` subclass) and once in Java
(`native/src/main/java/plsql/Extractor.java`, a `PlSqlParserBaseListener`
subclass). `Extractor.java`'s own docstring says it plainly: "Faithful Java
port of the Python `_IndexBuilder`". They must produce **byte-identical**
JSON for the same input — `tests/test_native.py` asserts exactly that, over
the fixtures in `samples/`, and is skipped (not failed) if the jar hasn't been
built yet.

**Consequence for anyone changing extraction logic**: if you add a field, change
what counts as a "call", change how private-routine naming is detected,
anything — you change it in *both* `extract.py` and `Extractor.java`, rebuild
the jar (`native/build.sh`), and make sure `test_native.py` still passes. Doing
only one side is the easiest way to introduce a hard-to-notice divergence
between "what the fast path sees" and "what actually happened".

## Why two generated-parser pipelines exist from the same grammar

The grammar's embedded semantic-predicate actions are written in **Java**
syntax directly in the `.g4` files (e.g. `{this.isNotStartOfJoin()}?`,
`{this.isVersion11()}?`). That's fine as-is for the Java target
(`native/build.sh` feeds `grammar/*.g4` to ANTLR unchanged). For the Python
target, ANTLR would emit `self.foo()` calls that reference `this.foo()` — a
syntax error in the generated Python — so `scripts/generate_parser.sh` runs
`grammar/transformGrammar.py` **first**, which does a straightforward
`this.` -> `self.` text rewrite over a scratch copy of the grammar files,
*then* invokes ANTLR with `-Dlanguage=Python3`.

Both targets also need a hand-written **base class** that implements those
predicate methods (`isNotStartOfJoin`, `isVersion11`, `IsNotNumericFunction`,
etc. — see `grammar/*.g4`'s `{this.xxx()}?` actions for the full list). There
are, again, two of these, maintained independently:

- `grammar/PlSqlLexerBase.py` / `grammar/PlSqlParserBase.py` — Python, used by
  the Python-target generation pipeline.
- `native/src/main/java/plsql/PlSqlLexerBase.java` /
  `PlSqlParserBase.java` — Java, hand-written directly in `native/`, **not**
  copied from anywhere in `grammar/`.

**If you add a new semantic predicate to the grammar, you must implement it in
both base classes**, or one target compiles and the other doesn't (or worse,
compiles but behaves differently). See `grammar/AGENTS.md` for the checklist.

## Preprocessing: what happens before either parser sees a byte

Real Oracle source trees are deployment scripts, not pure PL/SQL: SQL\*Plus
directives (`PROMPT`, `WHENEVER`, `SPOOL`, `CONNECT`, `SET ...`), `&&`
substitution variables, `EXEC` shorthand, and PL/SQL conditional compilation
(`$IF/$THEN/$ELSE/$END`) all show up in real `.pkb`/`.pks` files and none of
them are part of the PL/SQL grammar the parser models. `preprocess.strip_sqlplus()`
runs over every file, for both backends, before parsing, and removes/neutralizes
all of that — **while preserving line numbers** (a stripped line becomes a
blank line, never a deleted one), so `start_line`/`end_line` and any reported
syntax-error positions still point at the right place in the original file.

This module is small, regex-based, and deceptively easy to get subtly wrong —
see the cautionary tale below. Read `preprocess.py`'s own module docstring and
comments before touching it; it's careful about exactly this kind of
collision (`UPDATE ... SET` vs. the SQL\*Plus `SET` directive, `EXIT WHEN` vs.
bare `EXIT`, `EXECUTE IMMEDIATE` vs. the `EXEC` shorthand).

**A real example of how badly this can go wrong**: `_SQLPLUS_COMMANDS` used to
include `"connect"`/`"conn"` (to strip `CONNECT user/pass@db` login lines).
But PL/SQL's hierarchical-query `CONNECT BY` clause starts with the exact same
word. Every `Connect By ...` line in a 1600-file production codebase was being
silently blanked out — not an error, not a warning, just gone — which corrupted
the enclosing query just enough that the parser lost its footing for the *rest
of the file*, silently dropping every routine after it from the index. It
affected 75+ files and went unnoticed because nothing surfaces when this
happens (see "The silent-failure blind spot" below). Fixed by matching
`CONNECT`/`CONN` separately and explicitly excluding `CONNECT BY`, the same
pattern already used for `SET`.

## The silent-failure blind spot (read this before debugging a "missing routine")

The Python path collects syntax errors properly: `parse.py`'s
`ParseResult.problems` / `.ok` come from a real `ErrorListener` attached to
the parser. **The Java path does not.** `Main.java`'s `extract()` calls
`parser.removeErrorListeners()` with no replacement, so any syntax error
inside a file is silently swallowed — ANTLR's default error-recovery does
*something* (skips/inserts tokens to resync) and the parser tree walker keeps
going, but there is no signal anywhere in the output that a syntax error
happened. A file can report far fewer routines than it actually has, or wildly
wrong `end_line` values, with **zero indication** that anything went wrong —
it just looks like a small, simple file.

This is exactly how a whole family of real grammar gaps (unsupported
`RETURNING ... FORMAT JSON` variants, bare table-function calls, `JSON_TABLE`
`DEFAULT ... ON ERROR`, the `CONNECT BY` preprocessing bug, and others) went
undetected for a long time in a real codebase: packages showed a suspiciously
high "percent private" or suspiciously low routine counts in downstream
tooling, with no parser-level error to point at the cause.

**Symptom to watch for**: a `.pkb` file's routines all have `end_line` values
that stop far short of the file's actual last line (`wc -l` the file and
compare). That gap is the tell — see "Debugging a suspected parse failure"
below for how to actually find and fix the root cause.

## Caching, and the gotcha that will burn you once

`cache.py`'s `IndexCache` keeps a persistent, per-file disk cache under
`~/.cache/plsql-mcp/<sha1(root)[:16]>/index.json` (or `$XDG_CACHE_HOME`).
`refresh()` does a cheap `stat()` sweep: unchanged `mtime_ns`+`size` -> reuse
instantly; changed -> hash the content first (protects against a bare `mtime`
bump with unchanged content, e.g. `git checkout`) -> only genuinely new/changed
files get batched through `_parse_files()`. `rebuild()` (what the `reindex`
MCP tool's `force=True` does) just empties `_entries` first, so everything is
treated as new.

**`CACHE_VERSION`** (top of `cache.py`) is compared against what's stored on
disk; a mismatch discards the whole cache and forces a full re-parse. **Bump
it whenever you change what `extract.py`/`Extractor.java`/`preprocess.py`
produce for the same input** — otherwise a stale on-disk cache built with the
old, buggy logic keeps being served forever, even after you fix the bug.

**The gotcha**: `server.py` runs as one long-lived process per MCP session. It
imports `preprocess.py`, `cache.py`, `native.py`, `analysis/*.py` **once**, at
process start. If you edit any of those `.py` files on disk and then call the
`reindex` tool (even with `force=True`) through that *same, already-running*
server, you get a full re-parse — using the **old, already-imported** Python
code, because `force=True` only clears the on-disk cache, not the interpreter's
module cache. The fix only takes effect once the server *process* restarts
(quit/relaunch your MCP client, or otherwise kill and respawn the
`plsql-mcp` process).

This asymmetry matters because of *how* `native.py` calls into Java:
`extract_sources()` spawns a **fresh `java` subprocess on every call**, so a
`native/build.sh` rebuild (a grammar or `Extractor.java`/`Main.java` fix)
*does* take effect immediately on the next `reindex`, live server or not —
there's no stale in-process code to worry about on that side. Only changes to
the **Python** modules (`preprocess.py`, `cache.py`, `server.py`,
`analysis/*.py`) are stuck until a real process restart.

If you can't restart the live server but need corrected results *now*
(e.g. to regenerate a downstream report), run the extraction yourself in a
fresh, one-off Python process instead of going through the stale server — see
the next section.

## How to run it for one file (or the whole tree, standalone)

There's no single-file CLI shipped, but these are the two supported paths,
distilled to their essentials — genuinely useful for debugging, and for
sidestepping the stale-server gotcha above:

**Native (fast, matches production behavior, but silent on syntax errors):**

```python
import sys
sys.path.insert(0, "src")           # run from the plsql-mcp repo root
from plsql_mcp import preprocess, native

path = "/path/to/some_package.pkb"
src = preprocess.strip_sqlplus(open(path, encoding="utf-8").read())
result = native.extract_sources({path: src})   # one JVM call
unit = result[path]
print(len(unit["routines"]), "routines")
```

Set `PLSQL_JAVA_OPTS=-Xmx4g` (or similar) in the environment for anything
beyond a handful of files — the default JVM heap (often ~2GB) is not enough
for a whole-codebase batch and causes severe GC thrashing that looks exactly
like a hang (high CPU, no progress, no crash) rather than an out-of-memory
error. This bit us for real during a full-tree reparse in this repo's history.

**Pure Python (slower, but gives you real syntax-error positions):**

```python
import sys
sys.path.insert(0, "src")
from plsql_mcp.analysis.extract import index_file

unit = index_file("/path/to/some_package.pkb")   # preprocess + parse + extract
print(len(unit.routines), "routines")
```

`index_file`/`index_text` go through `parse.py`'s `parse_text`/`parse_file`,
which *do* collect syntax errors — but `build_index()` itself doesn't surface
`result.problems` to you. If you suspect a real parse failure, use the next
recipe instead, which gives you exact `line:column` positions.

**Raw ANTLR + a real error listener (the actual debugging tool)**: this is
the technique that found every grammar gap described in this document's git
history. It isn't part of the shipped repo, but it's small enough to keep
around as a scratch file whenever you're chasing a truncated/wrong parse:

```java
// Debug.java — compile against native/out + tools/antlr-4.13.2-complete.jar
import org.antlr.v4.runtime.*;
import plsql.*;
import java.nio.file.*;
import java.nio.charset.StandardCharsets;
import java.util.*;

public class Debug {
    public static void main(String[] args) throws Exception {
        String source = new String(Files.readAllBytes(Paths.get(args[0])), StandardCharsets.UTF_8);
        PlSqlLexer lexer = new PlSqlLexer(CharStreams.fromString(source));
        CommonTokenStream tokens = new CommonTokenStream(lexer);
        PlSqlParser parser = new PlSqlParser(tokens);
        parser.addErrorListener(new BaseErrorListener() {
            @Override
            public void syntaxError(Recognizer<?, ?> recognizer, Object offendingSymbol,
                                     int line, int charPositionInLine, String msg, RecognitionException e) {
                System.out.println("SYNTAX ERROR at line " + line + ":" + charPositionInLine + " - " + msg);
            }
        });
        parser.sql_script();
    }
}
```

```bash
# Feed it *preprocessed* source (strip_sqlplus first) to match what the real
# pipeline actually parses - raw source with SQL*Plus directives in it will
# report spurious errors that have nothing to do with the grammar.
javac -cp "native/out:tools/antlr-4.13.2-complete.jar" -d /tmp/dbg Debug.java
java  -cp "/tmp/dbg:native/out:tools/antlr-4.13.2-complete.jar" Debug preprocessed_file.pkb
```

The first reported error is usually the real root cause; later ones are
frequently cascading noise from ANTLR's error recovery misreading everything
downstream. Once you have a `line:column` and message, go read the grammar
rule that should have matched there — that's almost always where the fix goes.
See `grammar/AGENTS.md` for a worked example of this whole loop.

## Making a grammar change: the safe checklist

1. Edit `grammar/PlSqlLexer.g4` / `grammar/PlSqlParser.g4` (and the matching
   base class(es) in **both** `grammar/*.py` and
   `native/src/main/java/plsql/*.java` if you added a semantic predicate).
2. Rebuild the Java backend: `bash native/build.sh`. This regenerates
   `native/src/main/java/plsql/*.java` (the generated files, not
   `Extractor.java`/`Main.java`/`Json.java`/the base classes), compiles
   everything, and repackages `native/plsql-extractor.jar`.
3. Reproduce the original failure with the Debug.java recipe above to confirm
   the fix, then confirm on the real file via the native or Python one-file
   recipe.
4. Run the test suite: `.venv/bin/python -m pytest -q` (or `make test`). Pay
   attention to `tests/test_native.py` — a jar rebuild is required for it to
   even run (it's `skipif`'d away otherwise), and it's the guardrail against
   the Python/Java extractors drifting apart.
5. If the grammar change affects extraction *semantics* (not just what
   parses), also regenerate the Python parser
   (`./scripts/generate_parser.sh`) and update `analysis/extract.py` to match
   `Extractor.java` (or vice versa).
6. Bump `CACHE_VERSION` in `cache.py` so every existing on-disk cache (yours
   and everyone else's) gets discarded and re-parsed with the fix, instead of
   quietly continuing to serve pre-fix, possibly-corrupted data.
7. If you're validating against a live MCP server in an *already-running*
   session, remember: a jar rebuild takes effect on the next `reindex`
   immediately; a `preprocess.py`/`cache.py`/`analysis/*.py` change needs the
   server process itself restarted.

## Map of the smaller docs

- `grammar/AGENTS.md` — the grammar files, the two hand-written base classes,
  `transformGrammar.py`, and the debugging workflow in more depth.
- `native/AGENTS.md` — the Java build pipeline (`build.sh`), the batch
  stdin/stdout protocol, `Extractor.java`/`Main.java`, and JVM-heap gotchas.
- `src/plsql_mcp/AGENTS.md` — the Python package module-by-module: `server.py`,
  `cache.py`, `native.py`, `preprocess.py`, `parse.py`, `analysis/*.py`.
