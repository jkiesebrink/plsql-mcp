"""Strip the SQL*Plus / SQLcl command layer that wraps PL/SQL in script files.

Oracle source files are frequently deployment scripts: PL/SQL and SQL embedded
among SQL*Plus directives (`SET`, `PROMPT`, `WHENEVER`, `@@`, `&&substitution`,
`spool`). The ANTLR PL/SQL grammar models the *language*, not this command
shell, so those lines produce spurious syntax errors. This module removes them
so the parser sees clean PL/SQL/SQL.

It is deliberately conservative and line-oriented. The hard part is that some
SQL*Plus command words collide with real PL/SQL/SQL:

* ``EXIT`` / ``EXIT WHEN`` is a loop statement.
* ``SET`` is both a SQL*Plus directive (``SET SERVEROUTPUT ON``) *and* the
  ``SET`` clause of an ``UPDATE``.

So we only strip words that are unambiguous, and treat ``SET`` specially: a line
is a SQL*Plus ``SET`` only when its argument is a known SQL*Plus option and it
has no ``=`` (which an ``UPDATE ... SET col = ...`` always has).
"""
from __future__ import annotations

import re

# SQL*Plus commands with no plausible collision with PL/SQL statement starts.
# Deliberately excludes collision-prone words (exit, run, get, list, col, var,
# print, show, clear, start, etc.) and handles SET and CONNECT separately below.
_SQLPLUS_COMMANDS = (
    "prompt", "define", "undefine", "whenever", "spool",
    "disconnect", "disc", "remark", "rem", "ttitle", "btitle", "startup",
    "shutdown", "pause", "accept",
)

# Known argument keywords for a SQL*Plus `SET` directive. A `SET` line is only
# treated as SQL*Plus if its first argument is one of these.
_SET_OPTIONS = (
    "define", "serveroutput", "echo", "feedback", "verify", "heading", "pagesize",
    "linesize", "termout", "timing", "sqlblanklines", "trimspool", "trimout",
    "scan", "concat", "autoprint", "autocommit", "wrap", "colsep", "newpage",
    "pause", "sqlprompt", "escape", "space", "long", "longchunksize", "numwidth",
    "numformat", "recsep", "recsepchar", "underline", "flush", "markup", "errorlogging",
)

_CMD_RE = re.compile(
    r"^\s*(?:@{1,2}|(?:" + "|".join(_SQLPLUS_COMMANDS) + r")(?=\s|$))",
    re.IGNORECASE,
)
_SET_RE = re.compile(
    r"^\s*set\s+(" + "|".join(_SET_OPTIONS) + r")\b", re.IGNORECASE
)

# SQL*Plus `CONNECT`/`CONN` collides with the PL/SQL hierarchical-query
# `CONNECT BY` clause, so it's excluded from _SQLPLUS_COMMANDS above and
# matched separately here, with `CONNECT BY` carved out explicitly.
_CONNECT_RE = re.compile(r"^\s*conn(?:ect)?\b(?!\s+by\b)", re.IGNORECASE)

# Substitution variables: &&name or &name, optional trailing dot. Replaced with
# a placeholder identifier so the surrounding SQL/PLSQL still tokenises.
_SUBVAR_RE = re.compile(r"&&?[A-Za-z_][A-Za-z0-9_$#]*\.?")
_SUBVAR_PLACEHOLDER = "SQLPLUS_SUBVAR"

# SQL*Plus EXEC[UTE] shorthand: `EXEC proc(args)` == `BEGIN proc(args); END;`.
# Must NOT match PL/SQL `EXECUTE IMMEDIATE`, hence the negative lookahead.
_EXEC_RE = re.compile(
    r"^(\s*)exec(?:ute)?\s+(?!immediate\b)(.*?)\s*;?\s*$", re.IGNORECASE
)

# --- PL/SQL conditional compilation ($IF/$THEN/$ELSE/$END/$ERROR) -----------
# The grammar's lexer doesn't model these directives. For a *structural* index
# we want symbols from every branch, so we strip only the directive scaffolding
# and keep all branch bodies inline. `$IF cond $THEN` / `$ELSIF cond $THEN` and
# `$ERROR msg $END` are removed whole (the condition/message aren't PL/SQL in a
# position the grammar accepts); `$ELSE` / `$END` are dropped as bare keywords;
# `$$inquiry` compile flags become a placeholder identifier.
_CC_ERROR_RE = re.compile(r"\$error\b.*?\$end", re.IGNORECASE | re.DOTALL)
_CC_IF_RE = re.compile(r"\$(?:els)?if\b.*?\$then", re.IGNORECASE | re.DOTALL)
_CC_KW_RE = re.compile(r"\$(?:else|end)\b", re.IGNORECASE)
_CC_INQUIRY_RE = re.compile(r"\$\$[A-Za-z_]\w*")
_CC_INQUIRY_PLACEHOLDER = "PLSQL_CCFLAG"


def _blank_keep_newlines(match: re.Match) -> str:
    """Replace a matched span with as many newlines as it contained, so that
    line numbers in the rest of the file are unchanged."""
    return "\n" * match.group(0).count("\n")


def strip_conditional_compilation(source: str) -> str:
    source = _CC_ERROR_RE.sub(_blank_keep_newlines, source)
    source = _CC_IF_RE.sub(_blank_keep_newlines, source)
    source = _CC_KW_RE.sub("", source)
    source = _CC_INQUIRY_RE.sub(_CC_INQUIRY_PLACEHOLDER, source)
    return source


def _is_sqlplus_line(line: str) -> bool:
    if _CMD_RE.match(line):
        return True
    if _CONNECT_RE.match(line):
        return True
    # SQL*Plus SET: known option and no '=' (which UPDATE ... SET always has).
    if _SET_RE.match(line) and "=" not in line:
        return True
    return False


def strip_sqlplus(source: str) -> str:
    """Return ``source`` with SQL*Plus command lines removed and substitution
    variables neutralised. Line count is preserved (dropped lines become blank)
    so reported error line numbers still map to the original file."""
    source = strip_conditional_compilation(source)
    out_lines = []
    for line in source.splitlines():
        if _is_sqlplus_line(line):
            out_lines.append("")  # keep line numbering stable
        else:
            line = _EXEC_RE.sub(r"\1BEGIN \2; END;", line)
            out_lines.append(_SUBVAR_RE.sub(_SUBVAR_PLACEHOLDER, line))
    return "\n".join(out_lines)
