"""Oracle built-in functions and supplied-package prefixes, used to classify
call references as built-in rather than user-defined. Not exhaustive — it only
needs to cover the common noise so the internal call graph stays trustworthy.
"""
from __future__ import annotations

# Common SQL/PL/SQL scalar, aggregate, and conversion functions.
BUILTIN_FUNCTIONS: frozenset[str] = frozenset(
    {
        # string
        "substr", "substrb", "instr", "instrb", "length", "lengthb", "lower",
        "upper", "initcap", "trim", "ltrim", "rtrim", "lpad", "rpad", "replace",
        "translate", "concat", "ascii", "chr", "soundex", "regexp_replace",
        "regexp_substr", "regexp_instr", "regexp_count", "regexp_like",
        # numeric
        "abs", "ceil", "floor", "round", "trunc", "mod", "remainder", "power",
        "sqrt", "exp", "ln", "log", "sign", "sin", "cos", "tan", "greatest",
        "least", "width_bucket", "bitand",
        # date/time
        "sysdate", "systimestamp", "current_date", "current_timestamp",
        "localtimestamp", "add_months", "months_between", "last_day", "next_day",
        "extract", "trunc", "round", "numtodsinterval", "numtoyminterval",
        # conversion
        "to_char", "to_number", "to_date", "to_timestamp", "to_timestamp_tz",
        "to_clob", "to_blob", "to_lob", "cast", "convert", "hextoraw", "rawtohex",
        # null / general
        "nvl", "nvl2", "coalesce", "nullif", "decode", "lnnvl", "greatest",
        "least", "case", "dump",
        # aggregate / analytic
        "count", "sum", "avg", "min", "max", "stddev", "variance", "median",
        "listagg", "rank", "dense_rank", "row_number", "lead", "lag", "first_value",
        "last_value", "ratio_to_report", "percentile_cont", "percentile_disc",
        # environment / misc
        "sys_context", "userenv", "user", "uid", "sys_guid", "rownum", "rowid",
        "sqlcode", "sqlerrm", "raise_application_error", "ora_hash",
        "empty_clob", "empty_blob",
    }
)

# Prefixes of Oracle-supplied packages (DBMS_*, UTL_*, APEX_*, ...). A qualified
# call whose package matches one of these is treated as built-in/external-supplied.
SUPPLIED_PACKAGE_PREFIXES: tuple[str, ...] = (
    "dbms_", "utl_", "apex_", "ords_", "ctx_", "owa_", "htp", "htf", "wpg_",
    "sys.", "standard.", "dbms$", "json_", "xmltype", "anydata", "anydataset",
)


def is_builtin(callee: str) -> bool:
    """Return True if a (possibly qualified) call name is an Oracle built-in."""
    parts = callee.lower().split(".")
    simple = parts[-1]
    qualifier = parts[0] if len(parts) > 1 else ""
    if simple in BUILTIN_FUNCTIONS:
        return True
    if qualifier and qualifier.startswith(SUPPLIED_PACKAGE_PREFIXES):
        return True
    if callee.lower().startswith(SUPPLIED_PACKAGE_PREFIXES):
        return True
    return False
