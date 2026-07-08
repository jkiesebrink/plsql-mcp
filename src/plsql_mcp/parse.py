"""Thin, ergonomic wrapper around the generated ANTLR4 PL/SQL parser.

This is the single import surface for parsing; nothing else should reach into
the generated ``plsql_mcp.parser`` modules directly.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from antlr4 import CommonTokenStream, InputStream
from antlr4.error.ErrorListener import ErrorListener

# Importing the parser package first puts its directory on sys.path so the
# generated modules' flat imports resolve. Order matters.
from . import parser as _parser_pkg  # noqa: F401
from .preprocess import strip_sqlplus
from PlSqlLexer import PlSqlLexer
from PlSqlParser import PlSqlParser


@dataclass
class SyntaxProblem:
    line: int
    column: int
    message: str

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"{self.line}:{self.column} {self.message}"


class _CollectingErrorListener(ErrorListener):
    """Collects syntax errors instead of printing them to stderr."""

    def __init__(self) -> None:
        super().__init__()
        self.problems: list[SyntaxProblem] = []

    def syntaxError(self, recognizer, offendingSymbol, line, column, msg, e):
        self.problems.append(SyntaxProblem(line=line, column=column, message=msg))


@dataclass
class ParseResult:
    """The outcome of parsing one PL/SQL source unit."""

    tree: object  # PlSqlParser.Sql_scriptContext
    parser: PlSqlParser
    token_stream: CommonTokenStream
    problems: list[SyntaxProblem] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def parse_text(source: str, preprocess: bool = True) -> ParseResult:
    """Parse a PL/SQL source string, returning the parse tree and any errors.

    The Oracle grammar's top-level rule is ``sql_script``. Parsing never raises
    on syntax errors; inspect ``result.problems`` / ``result.ok`` instead.

    When ``preprocess`` is true (default), the SQL*Plus command layer is
    stripped first (see :mod:`plsql_mcp.preprocess`); line numbers are preserved.
    """
    if preprocess:
        source = strip_sqlplus(source)

    listener = _CollectingErrorListener()

    input_stream = InputStream(source)
    lexer = PlSqlLexer(input_stream)
    lexer.removeErrorListeners()
    lexer.addErrorListener(listener)  # lexer errors collected once (tokens cached)

    token_stream = CommonTokenStream(lexer)
    parser = PlSqlParser(token_stream)
    # NB: SLL prediction mode is *slower* on this grammar (it explores huge
    # config sets before bailing), so we use the default adaptive LL. The ATN's
    # DFA cache is shared across parser instances in a process and warms up, so
    # repeated parses get much faster — see cache.py for how we exploit that.
    parser.removeErrorListeners()
    parser.addErrorListener(listener)
    tree = parser.sql_script()

    return ParseResult(
        tree=tree,
        parser=parser,
        token_stream=token_stream,
        problems=listener.problems,
    )


def parse_file(path: str, preprocess: bool = True) -> ParseResult:
    """Parse a PL/SQL file from disk (read as UTF-8, ignoring bad bytes)."""
    with open(path, "r", encoding="utf-8", errors="ignore") as fh:
        return parse_text(fh.read(), preprocess=preprocess)
