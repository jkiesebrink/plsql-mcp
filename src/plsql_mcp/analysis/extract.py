"""Extract a structural index from a PL/SQL parse tree.

This is the heart of the tool: it turns the raw parse tree into a compact,
queryable model — packages, routines (procedures/functions) with signatures,
and, per routine, the routines it calls and the tables/views it references.

Call- and table-references are collected with lightweight heuristics (see the
docstrings on the collector methods). They favour recall over precision: a
built-in like ``SUBSTR`` or a collection index may show up as a "call". This is
good enough to give an AI agent a navigational map; exact resolution is future
work (see README "Roadmap").
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..parse import ParseResult, parse_file, parse_text
from PlSqlParser import PlSqlParser
from PlSqlParserListener import PlSqlParserListener


@dataclass
class Parameter:
    name: str
    mode: str  # IN | OUT | INOUT | IN OUT | ""
    type: str


@dataclass
class Routine:
    name: str
    kind: str  # "procedure" | "function"
    container: str | None  # package name, or None for standalone
    params: list[Parameter] = field(default_factory=list)
    return_type: str | None = None
    start_line: int = 0
    end_line: int = 0
    calls: list[str] = field(default_factory=list)  # routine names referenced
    tables: list[str] = field(default_factory=list)  # tables/views referenced

    @property
    def qualified_name(self) -> str:
        return f"{self.container}.{self.name}" if self.container else self.name

    @property
    def signature(self) -> str:
        params = ", ".join(
            f"{p.name} {p.mode} {p.type}".replace("  ", " ").strip() for p in self.params
        )
        sig = f"{self.kind} {self.qualified_name}({params})"
        if self.return_type:
            sig += f" return {self.return_type}"
        return sig


@dataclass
class Unit:
    """Everything extracted from a single parsed source file/string."""

    packages: list[str] = field(default_factory=list)
    routines: list[Routine] = field(default_factory=list)

    def routine(self, name: str) -> Routine | None:
        name = name.lower()
        for r in self.routines:
            if r.name.lower() == name or r.qualified_name.lower() == name:
                return r
        return None


def _text(ctx) -> str:
    return ctx.getText() if ctx is not None else ""


def _params_from(ctx) -> list[Parameter]:
    out: list[Parameter] = []
    for p in ctx.parameter():
        name = _text(p.parameter_name())
        modes = []
        for kw, present in (
            ("IN", p.IN()),
            ("OUT", p.OUT()),
            ("INOUT", p.INOUT()),
            ("NOCOPY", p.NOCOPY()),
        ):
            if present:
                modes.append(kw)
        type_spec = p.type_spec()
        out.append(
            Parameter(
                name=name,
                mode=" ".join(modes),
                type=_text(type_spec) if type_spec else "",
            )
        )
    return out


class _IndexBuilder(PlSqlParserListener):
    def __init__(self) -> None:
        self.unit = Unit()
        self._pkg: str | None = None
        self._routine_stack: list[Routine] = []

    # --- packages -------------------------------------------------------
    def enterCreate_package_body(self, ctx: PlSqlParser.Create_package_bodyContext):
        names = ctx.package_name()
        name = _text(names[0]) if isinstance(names, list) else _text(names)
        self._pkg = name
        self.unit.packages.append(name)

    def exitCreate_package_body(self, ctx):
        self._pkg = None

    # --- routines -------------------------------------------------------
    def _begin_routine(self, name, kind, ctx, return_type=None):
        r = Routine(
            name=name,
            kind=kind,
            container=self._pkg,
            params=_params_from(ctx),
            return_type=return_type,
            start_line=ctx.start.line,
            end_line=ctx.stop.line if ctx.stop else ctx.start.line,
        )
        self.unit.routines.append(r)
        self._routine_stack.append(r)

    def _end_routine(self):
        if self._routine_stack:
            self._routine_stack.pop()

    def enterProcedure_body(self, ctx: PlSqlParser.Procedure_bodyContext):
        self._begin_routine(_text(ctx.identifier()), "procedure", ctx)

    def exitProcedure_body(self, ctx):
        self._end_routine()

    def enterFunction_body(self, ctx: PlSqlParser.Function_bodyContext):
        self._begin_routine(
            _text(ctx.identifier()), "function", ctx, _text(ctx.type_spec())
        )

    def exitFunction_body(self, ctx):
        self._end_routine()

    def enterCreate_procedure_body(self, ctx: PlSqlParser.Create_procedure_bodyContext):
        self._begin_routine(_text(ctx.procedure_name()), "procedure", ctx)

    def exitCreate_procedure_body(self, ctx):
        self._end_routine()

    def enterCreate_function_body(self, ctx: PlSqlParser.Create_function_bodyContext):
        self._begin_routine(
            _text(ctx.function_name()), "function", ctx, _text(ctx.type_spec())
        )

    def exitCreate_function_body(self, ctx):
        self._end_routine()

    # --- references (heuristic) ----------------------------------------
    def enterGeneral_element_part(self, ctx: PlSqlParser.General_element_partContext):
        """A parenthesised id_expression is treated as a routine call.

        Recall-biased: also matches built-ins and collection indexing.
        """
        if not self._routine_stack:
            return
        if ctx.function_argument():  # has an argument list -> looks like a call
            callee = _text(ctx.id_expression())
            top = self._routine_stack[-1]
            if callee and callee not in top.calls:
                top.calls.append(callee)

    def enterCall_statement(self, ctx: PlSqlParser.Call_statementContext):
        """A procedure call in statement position (e.g. ``log_change(...)``)."""
        if not self._routine_stack:
            return
        routine_names = ctx.routine_name()
        if not routine_names:
            return
        callee = _text(routine_names[0].identifier())
        top = self._routine_stack[-1]
        if callee and callee not in top.calls:
            top.calls.append(callee)

    def enterTableview_name(self, ctx: PlSqlParser.Tableview_nameContext):
        if not self._routine_stack:
            return
        name = _text(ctx.identifier())
        top = self._routine_stack[-1]
        if name and name not in top.tables:
            top.tables.append(name)


def build_index(result: ParseResult) -> Unit:
    """Walk a parse result and return the structural :class:`Unit`."""
    from antlr4 import ParseTreeWalker

    builder = _IndexBuilder()
    ParseTreeWalker().walk(builder, result.tree)
    return builder.unit


def index_text(source: str) -> Unit:
    return build_index(parse_text(source))


def index_file(path: str) -> Unit:
    return build_index(parse_file(path))
