package plsql;

import java.util.*;
import org.antlr.v4.runtime.*;
import org.antlr.v4.runtime.tree.*;
import plsql.PlSqlParser.*;

/**
 * Faithful Java port of the Python _IndexBuilder (analysis/extract.py).
 * Walks a PL/SQL parse tree and emits the structural Unit as JSON matching the
 * schema that cache._unit_from_json expects.
 */
public class Extractor extends PlSqlParserBaseListener {

    // ---- model ----
    static final class Param {
        String name = "", mode = "", type = ""; boolean hasDefault;
        String toJson() {
            return "{\"name\":" + Json.str(name) + ",\"mode\":" + Json.str(mode)
                + ",\"type\":" + Json.str(type) + ",\"has_default\":" + Json.bool(hasDefault) + "}";
        }
    }
    static final class Call {
        String name; int argCount;
        Call(String n, int a) { name = n; argCount = a; }
        String toJson() { return "{\"name\":" + Json.str(name) + ",\"arg_count\":" + argCount + "}"; }
    }
    static final class TableAccess {
        String table; boolean reads, writes;
        LinkedHashSet<String> operations = new LinkedHashSet<>();
        LinkedHashSet<String> columnsWritten = new LinkedHashSet<>();
        // one entry per distinct (operation, line) touch site — additive, so consumers
        // relying on `operations` (a flat string list) are unaffected.
        List<String> sites = new ArrayList<>();
        TableAccess(String t) { table = t; }
        String toJson() {
            return "{\"table\":" + Json.str(table) + ",\"reads\":" + Json.bool(reads)
                + ",\"writes\":" + Json.bool(writes)
                + ",\"operations\":" + Json.arrStr(new ArrayList<>(operations))
                + ",\"columns_written\":" + Json.arrStr(new ArrayList<>(columnsWritten))
                + ",\"sites\":" + Json.arrRaw(sites) + "}";
        }
    }
    static final class ColRef {
        String qualifier; String column;
        ColRef(String q, String c) { qualifier = q; column = c; }
        String toJson() {
            return "{\"qualifier\":" + (qualifier == null ? "null" : Json.str(qualifier))
                + ",\"column\":" + Json.str(column) + "}";
        }
    }
    static final class ReadQuery {
        List<String> tables = new ArrayList<>();
        LinkedHashMap<String, String> aliases = new LinkedHashMap<>();
        List<ColRef> refs = new ArrayList<>();
        String toJson() {
            StringBuilder a = new StringBuilder("{");
            boolean first = true;
            for (Map.Entry<String, String> e : aliases.entrySet()) {
                if (!first) a.append(','); first = false;
                a.append(Json.str(e.getKey())).append(':').append(Json.str(e.getValue()));
            }
            a.append('}');
            List<String> r = new ArrayList<>();
            for (ColRef c : refs) r.add(c.toJson());
            return "{\"tables\":" + Json.arrStr(tables) + ",\"aliases\":" + a
                + ",\"refs\":" + Json.arrRaw(r) + "}";
        }
    }
    static final class TreeNode {
        String type, label;
        int startLine, endLine;
        List<TreeNode> children = new ArrayList<>();
        TreeNode(String t, String l, ParserRuleContext ctx) {
            type = t; label = l;
            startLine = ctx != null && ctx.start != null ? ctx.start.getLine() : 0;
            endLine = ctx != null && ctx.stop != null ? ctx.stop.getLine() : startLine;
        }
        String toJson() {
            List<String> cs = new ArrayList<>();
            for (TreeNode c : children) cs.add(c.toJson());
            return "{\"type\":" + Json.str(type)
                + ",\"label\":" + Json.str(label)
                + ",\"start_line\":" + startLine
                + ",\"end_line\":" + endLine
                + ",\"children\":" + Json.arrRaw(cs) + "}";
        }
    }
    static final class Routine {
        String name, kind, container, returnType;
        List<Param> params = new ArrayList<>();
        int startLine, endLine; boolean isDeclaration;
        List<String> calls = new ArrayList<>();
        List<String> tables = new ArrayList<>();
        List<Call> callSites = new ArrayList<>();
        List<TableAccess> tableAccess = new ArrayList<>();
        List<ReadQuery> readQueries = new ArrayList<>();
        List<int[]> sqlRanges = new ArrayList<>();
        LinkedHashMap<String, Object> metrics = new LinkedHashMap<>();
        TreeNode parseTree;
        String toJson() {
            List<String> ps = new ArrayList<>(); for (Param p : params) ps.add(p.toJson());
            List<String> cs = new ArrayList<>(); for (Call c : callSites) cs.add(c.toJson());
            List<String> ta = new ArrayList<>(); for (TableAccess t : tableAccess) ta.add(t.toJson());
            List<String> rq = new ArrayList<>(); for (ReadQuery q : readQueries) rq.add(q.toJson());
            List<String> sr = new ArrayList<>();
            for (int[] range : sqlRanges) sr.add("[" + range[0] + "," + range[1] + "]");
            StringBuilder m = new StringBuilder("{");
            boolean mf = true;
            for (Map.Entry<String, Object> e : metrics.entrySet()) {
                if (!mf) m.append(','); mf = false;
                m.append(Json.str(e.getKey())).append(':');
                Object v = e.getValue();
                if (v instanceof Number) m.append(v.toString()); else m.append(Json.str(String.valueOf(v)));
            }
            m.append('}');
            return "{\"name\":" + Json.str(name) + ",\"kind\":" + Json.str(kind)
                + ",\"container\":" + (container == null ? "null" : Json.str(container))
                + ",\"params\":" + Json.arrRaw(ps)
                + ",\"return_type\":" + (returnType == null ? "null" : Json.str(returnType))
                + ",\"start_line\":" + startLine + ",\"end_line\":" + endLine
                + ",\"calls\":" + Json.arrStr(calls) + ",\"tables\":" + Json.arrStr(tables)
                + ",\"is_declaration\":" + Json.bool(isDeclaration)
                + ",\"call_sites\":" + Json.arrRaw(cs)
                + ",\"table_access\":" + Json.arrRaw(ta)
                + ",\"read_queries\":" + Json.arrRaw(rq)
                + ",\"sql_ranges\":" + Json.arrRaw(sr)
                + ",\"metrics\":" + m
                + ",\"parse_tree\":" + (parseTree == null ? "null" : parseTree.toJson()) + "}";
        }
    }

    final List<String> packages = new ArrayList<>();
    final List<Routine> routines = new ArrayList<>();
    final LinkedHashMap<String, List<String>> tableColumns = new LinkedHashMap<>();
    private String pkg = null;
    private final Deque<Routine> stack = new ArrayDeque<>();
    private final Deque<int[]> metricDepths = new ArrayDeque<>(); // if, loop, case
    private final Deque<Deque<TreeNode>> treeStacks = new ArrayDeque<>();

    private Routine metricRoutine() { return stack.isEmpty() ? null : stack.peek(); }
    private int metricInt(Routine r, String key, int fallback) {
        Object v = r.metrics.get(key);
        return v instanceof Number ? ((Number) v).intValue() : fallback;
    }
    private void incMetric(String key) { incMetric(key, 1); }
    private void incMetric(String key, int amount) {
        Routine r = metricRoutine();
        if (r == null) return;
        r.metrics.put(key, metricInt(r, key, 0) + amount);
    }
    private void enterComplexityNode(int kind, int branches) {
        Routine r = metricRoutine();
        if (r == null || metricDepths.isEmpty()) return;
        int[] d = metricDepths.peek();
        int nesting = d[0] + d[1] + d[2];
        r.metrics.put("cyclomatic_complexity", metricInt(r, "cyclomatic_complexity", 1) + branches);
        r.metrics.put("cognitive_complexity", metricInt(r, "cognitive_complexity", 0) + branches + nesting);
        d[kind]++;
        String maxKey = kind == 0 ? "max_if_nesting" : kind == 1 ? "max_loop_nesting" : "max_case_nesting";
        r.metrics.put(maxKey, Math.max(metricInt(r, maxKey, 0), d[kind]));
    }
    private void exitComplexityNode(int kind) {
        if (metricDepths.isEmpty()) return;
        int[] d = metricDepths.peek();
        d[kind] = Math.max(0, d[kind] - 1);
    }
    private void pushTreeNode(String type, String label, ParserRuleContext ctx) {
        if (treeStacks.isEmpty()) return;
        Deque<TreeNode> nodes = treeStacks.peek();
        TreeNode n = new TreeNode(type, label, ctx);
        nodes.peek().children.add(n);
        nodes.push(n);
    }
    private void popTreeNode() {
        if (!treeStacks.isEmpty() && treeStacks.peek().size() > 2) treeStacks.peek().pop();
    }
    private void addTreeLeaf(String type, String label, ParserRuleContext ctx) {
        if (treeStacks.isEmpty()) return;
        TreeNode node = new TreeNode(type, label, ctx);
        treeStacks.peek().peek().children.add(node);
        if ("sql".equals(type) && !stack.isEmpty() && node.startLine > 0) {
            stack.peek().sqlRanges.add(
                new int[]{node.startLine, Math.max(node.endLine, node.startLine)});
        }
    }
    private void finishTreeNode(ParserRuleContext ctx) {
        if (treeStacks.isEmpty() || ctx == null || ctx.stop == null) return;
        treeStacks.peek().peek().endLine = ctx.stop.getLine();
    }
    private static String qualified(Routine r) {
        return r.container == null || r.container.isEmpty() ? r.name : r.container + "." + r.name;
    }

    // ---- name helpers ----
    static String text(ParseTree c) { return c == null ? "" : c.getText(); }
    static String unquote(String s) {
        s = s.trim();
        if (s.length() >= 2 && s.charAt(0) == '"' && s.charAt(s.length() - 1) == '"')
            s = s.substring(1, s.length() - 1);
        return s;
    }
    static String name(ParseTree c) { return unquote(text(c)); }
    static String normCall(String n) {
        String[] segs = n.split("\\.", -1);
        StringBuilder b = new StringBuilder();
        for (int i = 0; i < segs.length; i++) { if (i > 0) b.append('.'); b.append(unquote(segs[i])); }
        return b.toString();
    }
    static String col(Column_nameContext cn) {
        String t = text(cn);
        int dot = t.lastIndexOf('.');
        return unquote(dot >= 0 ? t.substring(dot + 1) : t);
    }

    // ---- generic scoped collector ----
    @SafeVarargs
    static <T extends ParseTree> List<T> collect(ParseTree ctx, Class<T> want, Class<? extends ParseTree>... stop) {
        List<T> out = new ArrayList<>();
        Deque<ParseTree> dq = new ArrayDeque<>();
        dq.push(ctx);
        while (!dq.isEmpty()) {
            ParseTree node = dq.pop();
            for (int i = 0; i < node.getChildCount(); i++) {
                ParseTree ch = node.getChild(i);
                boolean stopped = false;
                for (Class<? extends ParseTree> s : stop) if (s.isInstance(ch)) { stopped = true; break; }
                if (stopped) continue;
                if (want.isInstance(ch)) out.add(want.cast(ch));
                if (ch.getChildCount() > 0) dq.push(ch);
            }
        }
        return out;
    }

    // ---- packages ----
    @Override public void enterCreate_package_body(Create_package_bodyContext ctx) {
        String n = name(ctx.package_name(0)); pkg = n;
        if (!packages.contains(n)) packages.add(n);
    }
    @Override public void exitCreate_package_body(Create_package_bodyContext ctx) { pkg = null; }
    @Override public void enterCreate_package(Create_packageContext ctx) {
        String n = name(ctx.package_name(0)); pkg = n;
        if (!packages.contains(n)) packages.add(n);
    }
    @Override public void exitCreate_package(Create_packageContext ctx) { pkg = null; }

    // ---- routines ----
    private void begin(String nm, String kind, ParserRuleContext ctx, String returnType, boolean decl) {
        Routine r = new Routine();
        r.name = normCall(nm); r.kind = kind; r.container = pkg; r.returnType = returnType;
        r.isDeclaration = decl;
        r.startLine = ctx.start.getLine();
        r.endLine = ctx.stop != null ? ctx.stop.getLine() : ctx.start.getLine();
        r.metrics.put("metrics_source", "antlr_parse_tree_v1");
        r.metrics.put("cyclomatic_complexity", 1);
        r.metrics.put("cognitive_complexity", 0);
        for (String k : Arrays.asList("if_count","elsif_count","loop_count","cursor_for_loop_count","case_count","case_when_count","max_if_nesting","max_loop_nesting","exception_handler_count","when_others_count","cursor_count","explicit_cursor_count","ref_cursor_count","execute_immediate_count","dynamic_sql_count","commit_count","rollback_count","savepoint_count","pragma_count")) r.metrics.put(k, 0);
        TreeNode packageNode = new TreeNode("package", pkg == null ? "(standalone)" : pkg, ctx);
        TreeNode routineNode = new TreeNode("routine", qualified(r), ctx);
        packageNode.children.add(routineNode);
        r.parseTree = packageNode;
        routines.add(r); stack.push(r); metricDepths.push(new int[]{0,0,0});
        Deque<TreeNode> nodes = new ArrayDeque<>();
        nodes.push(packageNode); nodes.push(routineNode);
        treeStacks.push(nodes);
    }
    private void end() { if (!stack.isEmpty()) stack.pop(); if (!metricDepths.isEmpty()) metricDepths.pop(); if (!treeStacks.isEmpty()) treeStacks.pop(); }

    private void addParams(Routine r, List<ParameterContext> ps) {
        for (ParameterContext p : ps) {
            Param pm = new Param();
            pm.name = text(p.parameter_name());
            StringBuilder modes = new StringBuilder();
            if (!p.IN().isEmpty()) modes.append("IN ");
            if (!p.OUT().isEmpty()) modes.append("OUT ");
            if (!p.INOUT().isEmpty()) modes.append("INOUT ");
            if (!p.NOCOPY().isEmpty()) modes.append("NOCOPY ");
            pm.mode = modes.toString().trim();
            pm.type = p.type_spec() != null ? text(p.type_spec()) : "";
            pm.hasDefault = p.default_value_part() != null;
            r.params.add(pm);
        }
    }

    @Override public void enterProcedure_body(Procedure_bodyContext ctx) {
        begin(text(ctx.identifier()), "procedure", ctx, null, false);
        addParams(stack.peek(), ctx.parameter());
    }
    @Override public void exitProcedure_body(Procedure_bodyContext ctx) { end(); }
    @Override public void enterFunction_body(Function_bodyContext ctx) {
        begin(text(ctx.identifier()), "function", ctx, text(ctx.type_spec()), false);
        addParams(stack.peek(), ctx.parameter());
    }
    @Override public void exitFunction_body(Function_bodyContext ctx) { end(); }
    @Override public void enterCreate_procedure_body(Create_procedure_bodyContext ctx) {
        begin(text(ctx.procedure_name()), "procedure", ctx, null, false);
        addParams(stack.peek(), ctx.parameter());
    }
    @Override public void exitCreate_procedure_body(Create_procedure_bodyContext ctx) { end(); }
    @Override public void enterCreate_function_body(Create_function_bodyContext ctx) {
        begin(text(ctx.function_name()), "function", ctx, text(ctx.type_spec()), false);
        addParams(stack.peek(), ctx.parameter());
    }
    @Override public void exitCreate_function_body(Create_function_bodyContext ctx) { end(); }
    @Override public void enterProcedure_spec(Procedure_specContext ctx) {
        begin(text(ctx.identifier()), "procedure", ctx, null, true);
        addParams(stack.peek(), ctx.parameter());
    }
    @Override public void exitProcedure_spec(Procedure_specContext ctx) { end(); }
    @Override public void enterFunction_spec(Function_specContext ctx) {
        begin(text(ctx.identifier()), "function", ctx, text(ctx.type_spec()), true);
        addParams(stack.peek(), ctx.parameter());
    }
    @Override public void exitFunction_spec(Function_specContext ctx) { end(); }


    // ---- parser-derived routine metrics ----
    @Override public void enterIf_statement(If_statementContext ctx) {
        int elsif = ctx.elsif_part() == null ? 0 : ctx.elsif_part().size();
        pushTreeNode("if", elsif == 0 ? "IF" : "IF (+" + elsif + " ELSIF)", ctx);
        incMetric("if_count"); incMetric("elsif_count", elsif);
        enterComplexityNode(0, 1 + elsif);
    }
    @Override public void exitIf_statement(If_statementContext ctx) { finishTreeNode(ctx); exitComplexityNode(0); popTreeNode(); }
    @Override public void enterLoop_statement(Loop_statementContext ctx) {
        pushTreeNode("loop", ctx.cursor_loop_param() != null ? "CURSOR LOOP" : "LOOP", ctx);
        incMetric("loop_count");
        if (ctx.cursor_loop_param() != null) incMetric("cursor_for_loop_count");
        enterComplexityNode(1, 1);
    }
    @Override public void exitLoop_statement(Loop_statementContext ctx) { finishTreeNode(ctx); exitComplexityNode(1); popTreeNode(); }
    @Override public void enterForall_statement(Forall_statementContext ctx) { pushTreeNode("loop", "FORALL", ctx); incMetric("loop_count"); enterComplexityNode(1, 1); }
    @Override public void exitForall_statement(Forall_statementContext ctx) { finishTreeNode(ctx); exitComplexityNode(1); popTreeNode(); }
    @Override public void enterCase_statement(Case_statementContext ctx) {
        int whens = collect(ctx, Case_when_part_statementContext.class).size();
        pushTreeNode("case", "CASE (" + whens + " WHEN)", ctx);
        incMetric("case_count"); incMetric("case_when_count", whens);
        enterComplexityNode(2, Math.max(1, whens));
    }
    @Override public void exitCase_statement(Case_statementContext ctx) { finishTreeNode(ctx); exitComplexityNode(2); popTreeNode(); }
    @Override public void enterException_handler(Exception_handlerContext ctx) {
        incMetric("exception_handler_count");
        List<String> names = new ArrayList<>();
        for (Exception_nameContext ex : ctx.exception_name()) names.add(text(ex).toLowerCase());
        addTreeLeaf("exception", "EXCEPTION " + (names.isEmpty() ? "handler" : String.join(", ", names)), ctx);
        for (Exception_nameContext ex : ctx.exception_name()) if (text(ex).equalsIgnoreCase("others")) { incMetric("when_others_count"); break; }
        enterComplexityNode(0, 1); exitComplexityNode(0);
    }
    @Override public void enterCursor_declaration(Cursor_declarationContext ctx) { incMetric("cursor_count"); incMetric("explicit_cursor_count"); }
    @Override public void enterRef_cursor_type_def(Ref_cursor_type_defContext ctx) { incMetric("cursor_count"); incMetric("ref_cursor_count"); }
    @Override public void enterExecute_immediate(Execute_immediateContext ctx) { incMetric("execute_immediate_count"); incMetric("dynamic_sql_count"); }
    @Override public void enterCommit_statement(Commit_statementContext ctx) { incMetric("commit_count"); }
    @Override public void enterRollback_statement(Rollback_statementContext ctx) { incMetric("rollback_count"); }
    @Override public void enterSavepoint_statement(Savepoint_statementContext ctx) { incMetric("savepoint_count"); }
    @Override public void enterPragma_declaration(Pragma_declarationContext ctx) { incMetric("pragma_count"); }

    // ---- calls ----
    private void recordCall(String callee, int argCount) {
        if (stack.isEmpty() || callee == null || callee.isEmpty()) return;
        callee = normCall(callee);
        Routine top = stack.peek();
        if (!top.calls.contains(callee)) top.calls.add(callee);
        top.callSites.add(new Call(callee, argCount));
    }
    private static int argCount(Function_argumentContext fa) {
        if (fa == null) return 0;
        List<ArgumentContext> a = fa.argument();
        return a == null ? 0 : a.size();
    }
    @Override public void enterGeneral_element_part(General_element_partContext ctx) {
        List<Function_argumentContext> fas = ctx.function_argument();
        if (stack.isEmpty() || fas == null || fas.isEmpty()) return;
        String nm = text(ctx.id_expression());
        ParserRuleContext parent = (ParserRuleContext) ctx.getParent();
        if (parent instanceof General_elementContext) {
            General_elementContext left = ((General_elementContext) parent).general_element();
            if (left != null) nm = text(left) + "." + nm;
        }
        recordCall(nm, argCount(fas.get(0)));
    }
    @Override public void enterCall_statement(Call_statementContext ctx) {
        List<Routine_nameContext> rns = ctx.routine_name();
        if (rns == null || rns.isEmpty()) return;
        List<Function_argumentContext> fas = ctx.function_argument();
        Function_argumentContext fa = (fas != null && !fas.isEmpty()) ? fas.get(0) : null;
        recordCall(text(rns.get(0)), argCount(fa));
    }

    // ---- table read/write ----
    private void touch(String table, String op, boolean write, List<String> cols) {
        touch(table, op, write, cols, -1);
    }
    private void touch(String table, String op, boolean write, List<String> cols, int line) {
        if (stack.isEmpty() || table == null || table.isEmpty()) return;
        Routine top = stack.peek();
        TableAccess ta = null;
        for (TableAccess t : top.tableAccess)
            if (t.table.equalsIgnoreCase(table)) { ta = t; break; }
        if (ta == null) {
            ta = new TableAccess(table); top.tableAccess.add(ta);
            if (!top.tables.contains(table)) top.tables.add(table);
        }
        ta.operations.add(op);
        if (line >= 0) ta.sites.add("{\"op\":" + Json.str(op) + ",\"line\":" + line + "}");
        if (write) ta.writes = true; else ta.reads = true;
        if (cols != null) for (String c : cols) if (c != null && !c.isEmpty()) ta.columnsWritten.add(c);
    }
    static String tvName(Tableview_nameContext tv) { return tv == null ? "" : unquote(text(tv.identifier())); }
    private String gtrTable(General_table_refContext gtr) {
        if (gtr == null) return "";
        Dml_table_expression_clauseContext d = gtr.dml_table_expression_clause();
        if (d != null && d.tableview_name() != null) return tvName(d.tableview_name());
        List<Tableview_nameContext> tvs = collect(gtr, Tableview_nameContext.class);
        return tvs.isEmpty() ? "" : tvName(tvs.get(0));
    }

    @Override public void enterQuery_block(Query_blockContext ctx) {
        if (stack.isEmpty()) return;
        addTreeLeaf("sql", "SELECT", ctx);
        From_clauseContext fc = ctx.from_clause();
        if (fc == null) return;
        ReadQuery rq = new ReadQuery();
        for (Table_ref_auxContext aux : collect(fc, Table_ref_auxContext.class, Query_blockContext.class)) {
            List<Tableview_nameContext> tvs = collect(aux, Tableview_nameContext.class, Query_blockContext.class);
            if (tvs.isEmpty()) continue;
            String table = tvName(tvs.get(0));
            rq.tables.add(table);
            touch(table, "select", false, null, aux.getStart().getLine());
            Table_aliasContext alias = aux.table_alias();
            if (alias != null) rq.aliases.put(unquote(text(alias)).toLowerCase(), table);
            rq.aliases.putIfAbsent(table.toLowerCase(), table);
        }
        for (General_element_partContext part :
                collect(ctx, General_element_partContext.class, Query_blockContext.class, From_clauseContext.class)) {
            List<Function_argumentContext> fas = part.function_argument();
            if (fas != null && !fas.isEmpty()) continue;
            String column = unquote(text(part.id_expression()));
            String qualifier = null;
            ParseTree parent = part.getParent();
            if (parent instanceof General_elementContext) {
                General_elementContext left = ((General_elementContext) parent).general_element();
                if (left != null) {
                    String lt = text(left);
                    int dot = lt.lastIndexOf('.');
                    qualifier = unquote(dot >= 0 ? lt.substring(dot + 1) : lt);
                }
            }
            rq.refs.add(new ColRef(qualifier, column));
        }
        if (!rq.tables.isEmpty()) stack.peek().readQueries.add(rq);
    }

    @Override public void enterUpdate_statement(Update_statementContext ctx) {
        addTreeLeaf("sql", "UPDATE", ctx);
        List<String> cols = new ArrayList<>();
        Update_set_clauseContext usc = ctx.update_set_clause();
        if (usc != null) for (Column_based_update_set_clauseContext cbu : usc.column_based_update_set_clause()) {
            if (cbu.column_name() != null) cols.add(col(cbu.column_name()));
            if (cbu.paren_column_list() != null)
                for (Column_nameContext c : cbu.paren_column_list().column_list().column_name()) cols.add(col(c));
        }
        touch(gtrTable(ctx.general_table_ref()), "update", true, cols, ctx.getStart().getLine());
    }
    @Override public void enterDelete_statement(Delete_statementContext ctx) {
        addTreeLeaf("sql", "DELETE", ctx);
        touch(gtrTable(ctx.general_table_ref()), "delete", true, null, ctx.getStart().getLine());
    }
    @Override public void enterInsert_statement(Insert_statementContext ctx) {
        addTreeLeaf("sql", "INSERT", ctx);
        Single_table_insertContext sti = ctx.single_table_insert();
        if (sti == null) return;
        Insert_into_clauseContext iic = sti.insert_into_clause();
        if (iic == null) return;
        List<String> cols = new ArrayList<>();
        if (iic.paren_column_list() != null)
            for (Column_nameContext c : iic.paren_column_list().column_list().column_name()) cols.add(col(c));
        touch(gtrTable(iic.general_table_ref()), "insert", true, cols, ctx.getStart().getLine());
    }
    @Override public void enterMerge_statement(Merge_statementContext ctx) {
        addTreeLeaf("sql", "MERGE", ctx);
        List<Selected_tableviewContext> stvs = ctx.selected_tableview();
        if (stvs == null || stvs.isEmpty()) return;
        List<String> cols = new ArrayList<>();
        Merge_update_clauseContext muc = ctx.merge_update_clause();
        if (muc != null) for (Merge_elementContext me : muc.merge_element())
            if (me.column_name() != null) cols.add(col(me.column_name()));
        String target = stvs.get(0).tableview_name() != null ? tvName(stvs.get(0).tableview_name()) : "";
        touch(target, "merge", true, cols, ctx.getStart().getLine());
        if (stvs.size() > 1 && stvs.get(1).tableview_name() != null)
            touch(tvName(stvs.get(1).tableview_name()), "select", false, null, ctx.getStart().getLine());
    }

    // ---- DDL catalog ----
    private void addTableCols(String table, List<String> cols) {
        if (table == null || table.isEmpty() || cols.isEmpty()) return;
        List<String> existing = tableColumns.computeIfAbsent(table.toLowerCase(), k -> new ArrayList<>());
        for (String c : cols) if (c != null && !c.isEmpty() && !existing.contains(c)) existing.add(c);
    }
    @Override public void enterCreate_table(Create_tableContext ctx) {
        Relational_tableContext rt = ctx.relational_table();
        if (rt == null) return;
        List<String> cols = new ArrayList<>();
        for (Relational_propertyContext rp : rt.relational_property())
            if (rp.column_definition() != null && rp.column_definition().column_name() != null)
                cols.add(col(rp.column_definition().column_name()));
        addTableCols(unquote(text(ctx.table_name().identifier())), cols);
    }
    @Override public void enterAlter_table(Alter_tableContext ctx) {
        List<String> cols = new ArrayList<>();
        for (Add_column_clauseContext acc : collect(ctx, Add_column_clauseContext.class))
            for (Column_definitionContext cd : collect(acc, Column_definitionContext.class))
                if (cd.column_name() != null) cols.add(col(cd.column_name()));
        addTableCols(tvName(ctx.tableview_name()), cols);
    }

    // ---- serialize ----
    String unitJson() {
        List<String> rs = new ArrayList<>(); for (Routine r : routines) rs.add(r.toJson());
        StringBuilder tc = new StringBuilder("{");
        boolean first = true;
        for (Map.Entry<String, List<String>> e : tableColumns.entrySet()) {
            if (!first) tc.append(','); first = false;
            tc.append(Json.str(e.getKey())).append(':').append(Json.arrStr(e.getValue()));
        }
        tc.append('}');
        return "{\"packages\":" + Json.arrStr(packages)
            + ",\"routines\":" + Json.arrRaw(rs)
            + ",\"table_columns\":" + tc + "}";
    }
}
