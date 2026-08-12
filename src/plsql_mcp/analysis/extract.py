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
class ColumnRef:
    """A column reference seen in a SELECT: an optional qualifier (alias or table)
    and the column name. Resolved to a table later, against the DDL catalog."""

    qualifier: str | None
    column: str


@dataclass
class ReadQuery:
    """One SELECT scope: the tables in its FROM, their aliases, and the column
    references within it. Kept catalog-free so it can be cached per file; the
    columns are attributed to tables at project-build time (see project.py)."""

    tables: list[str] = field(default_factory=list)
    aliases: dict[str, str] = field(default_factory=dict)  # alias(lower) -> table
    refs: list[ColumnRef] = field(default_factory=list)


@dataclass
class TableAccess:
    """How a routine touches one table/view.

    ``operations`` records the DML kinds seen (select/insert/update/delete/merge).
    ``columns_written`` is precise — it comes from INSERT column lists, UPDATE
    ``SET`` targets, and MERGE update targets, which are single-table and
    unambiguous. Read *columns* are intentionally not attributed: tying an
    unqualified column in a join/expression to a table needs schema + full name
    resolution, so reads are tracked at table granularity only.
    """

    table: str
    reads: bool = False
    writes: bool = False
    operations: list[str] = field(default_factory=list)
    columns_written: list[str] = field(default_factory=list)
    # one entry per distinct (operation, line) touch site — additive, so callers
    # relying on ``operations`` (a flat string list) are unaffected.
    sites: list[dict] = field(default_factory=list)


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
    tables: list[str] = field(default_factory=list)  # tables/views referenced (any access)
    is_declaration: bool = False  # True = spec/forward decl (no body)
    call_sites: list[Call] = field(default_factory=list)  # every call, with arity
    table_access: list[TableAccess] = field(default_factory=list)  # read/write per table
    read_queries: list[ReadQuery] = field(default_factory=list)  # SELECT scopes (for read cols)
    sql_ranges: list[tuple[int, int]] = field(default_factory=list)  # parser-backed SQL ranges
    metrics: dict[str, int | str] = field(default_factory=dict)  # parser-derived routine metrics
    parse_tree: dict | None = None  # compact routine-level tree from ANTLR callbacks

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
    # table name (lower) -> its column names, from CREATE TABLE in this file
    table_columns: dict[str, list[str]] = field(default_factory=dict)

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
        self._metric_depths: list[dict[str, int]] = []
        self._tree_node_stacks: list[list[dict]] = []

    def _metric_top(self) -> dict[str, int | str] | None:
        if not self._routine_stack:
            return None
        return self._routine_stack[-1].metrics

    def _inc_metric(self, key: str, amount: int = 1) -> None:
        metrics = self._metric_top()
        if metrics is not None:
            metrics[key] = int(metrics.get(key, 0)) + amount

    def _enter_complexity_node(self, kind: str, branches: int = 1) -> None:
        metrics = self._metric_top()
        if metrics is None or not self._metric_depths:
            return
        depth = self._metric_depths[-1]
        nesting = depth["if"] + depth["loop"] + depth["case"]
        metrics["cyclomatic_complexity"] = int(metrics.get("cyclomatic_complexity", 1)) + branches
        metrics["cognitive_complexity"] = int(metrics.get("cognitive_complexity", 0)) + branches + nesting
        if kind in depth:
            depth[kind] += 1
            max_key = f"max_{kind}_nesting"
            metrics[max_key] = max(int(metrics.get(max_key, 0)), depth[kind])

    def _exit_complexity_node(self, kind: str) -> None:
        if not self._metric_depths:
            return
        depth = self._metric_depths[-1]
        if kind in depth:
            depth[kind] = max(0, depth[kind] - 1)

    def _node(self, kind: str, label: str, ctx) -> dict:
        start = getattr(ctx, "start", None)
        stop = getattr(ctx, "stop", None)
        return {
            "type": kind,
            "label": label,
            "start_line": start.line if start else 0,
            "end_line": stop.line if stop else (start.line if start else 0),
            "children": [],
        }

    def _push_tree_node(self, kind: str, label: str, ctx) -> None:
        if not self._tree_node_stacks:
            return
        stack = self._tree_node_stacks[-1]
        node = self._node(kind, label, ctx)
        stack[-1]["children"].append(node)
        stack.append(node)

    def _pop_tree_node(self) -> None:
        if self._tree_node_stacks and len(self._tree_node_stacks[-1]) > 2:
            self._tree_node_stacks[-1].pop()

    def _add_tree_leaf(self, kind: str, label: str, ctx) -> None:
        if not self._tree_node_stacks:
            return
        node = self._node(kind, label, ctx)
        self._tree_node_stacks[-1][-1]["children"].append(node)
        if kind == "sql" and node["start_line"]:
            end_line = max(node["end_line"], node["start_line"])
            self._routine_stack[-1].sql_ranges.append((node["start_line"], end_line))

    def _finish_tree_node(self, ctx) -> None:
        if not self._tree_node_stacks:
            return
        stop = getattr(ctx, "stop", None)
        if stop is not None:
            self._tree_node_stacks[-1][-1]["end_line"] = stop.line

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
            metrics={
                "metrics_source": "antlr_parse_tree_v1",
                "cyclomatic_complexity": 1,
                "cognitive_complexity": 0,
                "if_count": 0,
                "elsif_count": 0,
                "loop_count": 0,
                "cursor_for_loop_count": 0,
                "case_count": 0,
                "case_when_count": 0,
                "max_if_nesting": 0,
                "max_loop_nesting": 0,
                "exception_handler_count": 0,
                "when_others_count": 0,
                "cursor_count": 0,
                "explicit_cursor_count": 0,
                "ref_cursor_count": 0,
                "execute_immediate_count": 0,
                "dynamic_sql_count": 0,
                "commit_count": 0,
                "rollback_count": 0,
                "savepoint_count": 0,
                "pragma_count": 0,
            },
        )
        package_node = self._node("package", self._pkg or "(standalone)", ctx)
        routine_node = self._node("routine", r.qualified_name, ctx)
        package_node["children"].append(routine_node)
        r.parse_tree = package_node
        self.unit.routines.append(r)
        self._routine_stack.append(r)
        self._metric_depths.append({"if": 0, "loop": 0, "case": 0})
        self._tree_node_stacks.append([package_node, routine_node])

    def _end_routine(self):
        if self._routine_stack:
            self._routine_stack.pop()
        if self._metric_depths:
            self._metric_depths.pop()
        if self._tree_node_stacks:
            self._tree_node_stacks.pop()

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


    # --- parser-derived routine metrics ---------------------------------
    def enterIf_statement(self, ctx: PlSqlParser.If_statementContext):
        elsif_count = len(ctx.elsif_part() or [])
        label = "IF" if not elsif_count else f"IF (+{elsif_count} ELSIF)"
        self._push_tree_node("if", label, ctx)
        self._inc_metric("if_count")
        self._inc_metric("elsif_count", elsif_count)
        self._enter_complexity_node("if", branches=1 + elsif_count)

    def exitIf_statement(self, ctx):
        self._finish_tree_node(ctx)
        self._exit_complexity_node("if")
        self._pop_tree_node()

    def enterLoop_statement(self, ctx: PlSqlParser.Loop_statementContext):
        self._push_tree_node("loop", "CURSOR LOOP" if ctx.cursor_loop_param() is not None else "LOOP", ctx)
        self._inc_metric("loop_count")
        if ctx.cursor_loop_param() is not None:
            self._inc_metric("cursor_for_loop_count")
        self._enter_complexity_node("loop")

    def exitLoop_statement(self, ctx):
        self._finish_tree_node(ctx)
        self._exit_complexity_node("loop")
        self._pop_tree_node()

    def enterForall_statement(self, ctx: PlSqlParser.Forall_statementContext):
        self._push_tree_node("loop", "FORALL", ctx)
        self._inc_metric("loop_count")
        self._enter_complexity_node("loop")

    def exitForall_statement(self, ctx):
        self._finish_tree_node(ctx)
        self._exit_complexity_node("loop")
        self._pop_tree_node()

    def enterCase_statement(self, ctx: PlSqlParser.Case_statementContext):
        when_count = len(self._collect(ctx, PlSqlParser.Case_when_part_statementContext))
        self._push_tree_node("case", f"CASE ({when_count} WHEN)", ctx)
        self._inc_metric("case_count")
        self._inc_metric("case_when_count", when_count)
        self._enter_complexity_node("case", branches=max(1, when_count))

    def exitCase_statement(self, ctx):
        self._finish_tree_node(ctx)
        self._exit_complexity_node("case")
        self._pop_tree_node()

    def enterException_handler(self, ctx: PlSqlParser.Exception_handlerContext):
        self._inc_metric("exception_handler_count")
        names = [_text(e).lower() for e in (ctx.exception_name() or [])]
        self._add_tree_leaf("exception", "EXCEPTION " + (", ".join(names) if names else "handler"), ctx)
        if any(name == "others" for name in names):
            self._inc_metric("when_others_count")
        self._enter_complexity_node("if")
        self._exit_complexity_node("if")

    def enterCursor_declaration(self, ctx: PlSqlParser.Cursor_declarationContext):
        self._inc_metric("cursor_count")
        self._inc_metric("explicit_cursor_count")

    def enterRef_cursor_type_def(self, ctx: PlSqlParser.Ref_cursor_type_defContext):
        self._inc_metric("cursor_count")
        self._inc_metric("ref_cursor_count")

    def enterExecute_immediate(self, ctx: PlSqlParser.Execute_immediateContext):
        self._inc_metric("execute_immediate_count")
        self._inc_metric("dynamic_sql_count")

    def enterCommit_statement(self, ctx: PlSqlParser.Commit_statementContext):
        self._inc_metric("commit_count")

    def enterRollback_statement(self, ctx: PlSqlParser.Rollback_statementContext):
        self._inc_metric("rollback_count")

    def enterSavepoint_statement(self, ctx: PlSqlParser.Savepoint_statementContext):
        self._inc_metric("savepoint_count")

    def enterPragma_declaration(self, ctx):
        self._inc_metric("pragma_count")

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

    # --- table read/write access ---------------------------------------
    def _touch_table(self, table, op, write, cols=None, line=None):
        if not self._routine_stack or not table:
            return
        top = self._routine_stack[-1]
        ta = next((t for t in top.table_access if t.table.lower() == table.lower()), None)
        if ta is None:
            ta = TableAccess(table=table)
            top.table_access.append(ta)
            if table not in top.tables:
                top.tables.append(table)
        if op not in ta.operations:
            ta.operations.append(op)
        if line is not None:
            ta.sites.append({"op": op, "line": line})
        if write:
            ta.writes = True
        else:
            ta.reads = True
        for c in cols or []:
            if c and c not in ta.columns_written:
                ta.columns_written.append(c)

    @staticmethod
    def _tv_name(tv) -> str:
        return _name(tv.identifier()) if tv is not None else ""

    @staticmethod
    def _col(cn) -> str:
        """Last segment of a column_name, unquoted (SET/INSERT targets are simple)."""
        return _unquote(_text(cn).split(".")[-1])

    @staticmethod
    def _find_tableview_names(ctx) -> list:
        found, stack = [], [ctx]
        while stack:
            node = stack.pop()
            for i in range(node.getChildCount()):
                child = node.getChild(i)
                if isinstance(child, PlSqlParser.Tableview_nameContext):
                    found.append(child)
                if child.getChildCount() > 0:
                    stack.append(child)
        return found

    @staticmethod
    def _collect(ctx, want, stop=()):
        """Collect ``want``-typed nodes under ctx, not descending into ``stop`` types."""
        found, stack = [], [ctx]
        while stack:
            node = stack.pop()
            for i in range(node.getChildCount()):
                child = node.getChild(i)
                if stop and isinstance(child, stop):
                    continue  # scope boundary (e.g. a nested subquery)
                if isinstance(child, want):
                    found.append(child)
                if child.getChildCount() > 0:
                    stack.append(child)
        return found

    # --- DDL catalog (CREATE TABLE / ALTER TABLE ADD) ------------------
    def _add_table_columns(self, table: str, cols: list) -> None:
        if not table or not cols:
            return
        existing = self.unit.table_columns.setdefault(table.lower(), [])
        for c in cols:
            if c and c not in existing:
                existing.append(c)

    def enterCreate_table(self, ctx: PlSqlParser.Create_tableContext):
        rt = ctx.relational_table()
        if rt is None:
            return
        cols = [
            self._col(rp.column_definition().column_name())
            for rp in rt.relational_property()
            if rp.column_definition() is not None
            and rp.column_definition().column_name() is not None
        ]
        self._add_table_columns(self._tv_name(ctx.table_name()), cols)

    def enterAlter_table(self, ctx: PlSqlParser.Alter_tableContext):
        # Capture statically-added columns (ALTER TABLE t ADD (...)). Dynamic DDL
        # via EXECUTE IMMEDIATE is invisible here — that needs a live DB catalog.
        cols = []
        for acc in self._collect(ctx, PlSqlParser.Add_column_clauseContext):
            for cd in self._collect(acc, PlSqlParser.Column_definitionContext):
                if cd.column_name() is not None:
                    cols.append(self._col(cd.column_name()))
        self._add_table_columns(self._tv_name(ctx.tableview_name()), cols)

    def _gtr_table(self, gtr) -> str:
        """Resolve the target table of a general_table_ref (DML target)."""
        if gtr is None:
            return ""
        dtec = gtr.dml_table_expression_clause()
        if dtec is not None and dtec.tableview_name() is not None:
            return self._tv_name(dtec.tableview_name())
        tvs = self._find_tableview_names(gtr)
        return self._tv_name(tvs[0]) if tvs else ""

    def enterQuery_block(self, ctx: PlSqlParser.Query_blockContext):
        """A SELECT: mark its FROM tables as reads and record a ReadQuery so the
        columns it references can be attributed to those tables later."""
        if not self._routine_stack:
            return
        self._add_tree_leaf("sql", "SELECT", ctx)
        fc = ctx.from_clause()
        if fc is None:
            return

        # Tables + aliases directly in this FROM (not nested subqueries).
        rq = ReadQuery()
        for aux in self._collect(fc, PlSqlParser.Table_ref_auxContext,
                                 stop=(PlSqlParser.Query_blockContext,)):
            tvs = self._collect(aux, PlSqlParser.Tableview_nameContext,
                                stop=(PlSqlParser.Query_blockContext,))
            if not tvs:
                continue  # derived table (subquery) — no catalog to attribute to
            table = self._tv_name(tvs[0])
            rq.tables.append(table)
            self._touch_table(table, "select", write=False, line=aux.start.line)
            alias = aux.table_alias()
            if alias is not None:
                rq.aliases[_unquote(_text(alias)).lower()] = table
            rq.aliases.setdefault(table.lower(), table)

        # Column references in this scope (select list, where, ...), excluding the
        # FROM subtree and nested subqueries. Call names (with args) are skipped.
        for part in self._collect(
            ctx,
            PlSqlParser.General_element_partContext,
            stop=(PlSqlParser.Query_blockContext, PlSqlParser.From_clauseContext),
        ):
            if part.function_argument():
                continue
            column = _unquote(_text(part.id_expression()))
            qualifier = None
            parent = part.parentCtx
            if isinstance(parent, PlSqlParser.General_elementContext):
                left = parent.general_element()
                if left is not None:
                    qualifier = _unquote(_text(left).split(".")[-1])
            rq.refs.append(ColumnRef(qualifier=qualifier, column=column))

        if rq.tables:
            self._routine_stack[-1].read_queries.append(rq)

    def enterUpdate_statement(self, ctx: PlSqlParser.Update_statementContext):
        self._add_tree_leaf("sql", "UPDATE", ctx)
        cols = []
        usc = ctx.update_set_clause()
        if usc is not None:
            for cbu in usc.column_based_update_set_clause():
                if cbu.column_name() is not None:
                    cols.append(self._col(cbu.column_name()))
                pcl = cbu.paren_column_list()
                if pcl is not None:
                    cols.extend(self._col(c) for c in pcl.column_list().column_name())
        self._touch_table(self._gtr_table(ctx.general_table_ref()), "update", True, cols, line=ctx.start.line)

    def enterDelete_statement(self, ctx: PlSqlParser.Delete_statementContext):
        self._add_tree_leaf("sql", "DELETE", ctx)
        self._touch_table(self._gtr_table(ctx.general_table_ref()), "delete", True, line=ctx.start.line)

    def enterInsert_statement(self, ctx: PlSqlParser.Insert_statementContext):
        self._add_tree_leaf("sql", "INSERT", ctx)
        sti = ctx.single_table_insert()
        if sti is None:
            return  # multi-table insert: handled via its SELECT (reads) only
        iic = sti.insert_into_clause()
        if iic is None:
            return
        cols = []
        pcl = iic.paren_column_list()
        if pcl is not None:
            cols = [self._col(c) for c in pcl.column_list().column_name()]
        self._touch_table(self._gtr_table(iic.general_table_ref()), "insert", True, cols, line=ctx.start.line)

    def enterMerge_statement(self, ctx: PlSqlParser.Merge_statementContext):
        self._add_tree_leaf("sql", "MERGE", ctx)
        stvs = ctx.selected_tableview()
        if not stvs:
            return
        cols = []
        muc = ctx.merge_update_clause()
        if muc is not None:
            cols = [self._col(me.column_name()) for me in muc.merge_element()
                    if me.column_name() is not None]
        target = self._tv_name(stvs[0].tableview_name()) if stvs[0].tableview_name() else ""
        self._touch_table(target, "merge", True, cols, line=ctx.start.line)
        if len(stvs) > 1 and stvs[1].tableview_name() is not None:
            self._touch_table(self._tv_name(stvs[1].tableview_name()), "select", False, line=ctx.start.line)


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
