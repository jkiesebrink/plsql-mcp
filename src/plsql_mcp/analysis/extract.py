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
    has_default: bool = False  # has a DEFAULT / := value (so may be omitted)


@dataclass
class Call:
    """A single call site: the (qualified) callee name and how many arguments
    were passed. The arg count is what lets us disambiguate overloads."""

    name: str
    arg_count: int


@dataclass
class Routine:
    name: str
    kind: str  # "procedure" | "function"
    container: str | None  # package name, or None for standalone
    params: list[Parameter] = field(default_factory=list)
    return_type: str | None = None
    start_line: int = 0
    end_line: int = 0
    calls: list[str] = field(default_factory=list)  # distinct callee names
    tables: list[str] = field(default_factory=list)  # tables/views referenced
    is_declaration: bool = False  # True = spec/forward decl (no body)
    call_sites: list[Call] = field(default_factory=list)  # every call, with arity

    @property
    def qualified_name(self) -> str:
        return f"{self.container}.{self.name}" if self.container else self.name

    @property
    def min_args(self) -> int:
        """Fewest arguments a caller must pass (params without a default)."""
        return sum(1 for p in self.params if not p.has_default)

    @property
    def max_args(self) -> int:
        return len(self.params)

    def accepts_arg_count(self, n: int) -> bool:
        return self.min_args <= n <= self.max_args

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


def _unquote(ident: str) -> str:
    """Strip the double-quotes from an Oracle delimited identifier so quoted and
    bare names compare equal (``"ADK_TAPI_GEN"`` -> ``ADK_TAPI_GEN``)."""
    ident = ident.strip()
    if len(ident) >= 2 and ident[0] == '"' and ident[-1] == '"':
        ident = ident[1:-1]
    return ident


def _name(ctx) -> str:
    """Text of a name context, with any delimited-identifier quotes removed."""
    return _unquote(_text(ctx))


def _norm_call(name: str) -> str:
    """Normalise a (possibly dotted/quoted) call target segment by segment."""
    return ".".join(_unquote(seg) for seg in name.split("."))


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
                has_default=p.default_value_part() is not None,
            )
        )
    return out


def _arg_count(func_arg_ctx) -> int:
    """Number of arguments in a function_argument node ('(' a, b, c ')')."""
    if func_arg_ctx is None:
        return 0
    args = func_arg_ctx.argument()
    return len(args) if args else 0


class _IndexBuilder(PlSqlParserListener):
    def __init__(self) -> None:
        self.unit = Unit()
        self._pkg: str | None = None
        self._routine_stack: list[Routine] = []

    # --- packages -------------------------------------------------------
    def enterCreate_package_body(self, ctx: PlSqlParser.Create_package_bodyContext):
        names = ctx.package_name()
        name = _name(names[0]) if isinstance(names, list) else _name(names)
        self._pkg = name
        if name not in self.unit.packages:
            self.unit.packages.append(name)

    def exitCreate_package_body(self, ctx):
        self._pkg = None

    def enterCreate_package(self, ctx: PlSqlParser.Create_packageContext):
        names = ctx.package_name()
        name = _name(names[0]) if isinstance(names, list) else _name(names)
        self._pkg = name
        if name not in self.unit.packages:
            self.unit.packages.append(name)

    def exitCreate_package(self, ctx):
        self._pkg = None

    # --- routines -------------------------------------------------------
    def _begin_routine(self, name, kind, ctx, return_type=None, is_declaration=False):
        r = Routine(
            name=_norm_call(name),
            kind=kind,
            container=self._pkg,
            params=_params_from(ctx),
            return_type=return_type,
            start_line=ctx.start.line,
            end_line=ctx.stop.line if ctx.stop else ctx.start.line,
            is_declaration=is_declaration,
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

    # spec declarations (package spec, or forward declarations in a body)
    def enterProcedure_spec(self, ctx: PlSqlParser.Procedure_specContext):
        self._begin_routine(
            _text(ctx.identifier()), "procedure", ctx, is_declaration=True
        )

    def exitProcedure_spec(self, ctx):
        self._end_routine()

    def enterFunction_spec(self, ctx: PlSqlParser.Function_specContext):
        self._begin_routine(
            _text(ctx.identifier()), "function", ctx,
            return_type=_text(ctx.type_spec()), is_declaration=True,
        )

    def exitFunction_spec(self, ctx):
        self._end_routine()

    # --- references (heuristic) ----------------------------------------
    def _record_call(self, callee: str, arg_count: int) -> None:
        if not self._routine_stack or not callee:
            return
        callee = _norm_call(callee)
        top = self._routine_stack[-1]
        if callee not in top.calls:
            top.calls.append(callee)
        top.call_sites.append(Call(name=callee, arg_count=arg_count))

    def enterGeneral_element_part(self, ctx: PlSqlParser.General_element_partContext):
        """A parenthesised id_expression is treated as a routine call.

        Recall-biased: also matches built-ins and collection indexing (these are
        separated out later by :mod:`plsql_mcp.analysis.project` using the symbol
        table). Captures the qualified name (``pkg.proc``) when the reference is
        dotted, so calls can be resolved against packages.
        """
        func_args = ctx.function_argument()
        if not self._routine_stack or not func_args:
            return
        name = _text(ctx.id_expression())
        parent = ctx.parentCtx
        if isinstance(parent, PlSqlParser.General_elementContext):
            left = parent.general_element()
            if left is not None:
                name = f"{_text(left)}.{name}"
        self._record_call(name, _arg_count(func_args[0]))

    def enterCall_statement(self, ctx: PlSqlParser.Call_statementContext):
        """A procedure call in statement position (e.g. ``log_change(...)``)."""
        routine_names = ctx.routine_name()
        if not routine_names:
            return
        fa = ctx.function_argument()
        if isinstance(fa, list):  # grammar allows several; take the first
            fa = fa[0] if fa else None
        self._record_call(_text(routine_names[0]), _arg_count(fa))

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
