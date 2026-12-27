#!/usr/bin/env python3
"""sql_review.py - static review of SQL for the bugs that silently produce wrong numbers.

Stdlib only. Dialect-agnostic heuristics (Snowflake, BigQuery, Postgres, DuckDB, Spark SQL).
Every finding carries: rule id, severity, line, the snippet, why it is wrong, how to fix it,
and where possible a `prove` query you can run to show the problem on real data.

Usage:
  python3 sql_review.py query.sql [more.sql ...] [--schema keys.json] [--format text|json]
                        [--fail-on high|medium|low|never]
  cat query.sql | python3 sql_review.py -

Exit code: 1 when a finding at or above --fail-on exists (default: high), else 0.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

SEVERITY_ORDER = {"high": 3, "medium": 2, "low": 1}

KEYWORDS = {
    "on", "using", "where", "group", "order", "having", "limit", "qualify", "union", "join",
    "left", "right", "full", "inner", "cross", "outer", "natural", "window", "as", "select",
    "from", "lateral", "set", "values", "except", "intersect", "returning", "and", "or",
}

CLAUSE_END = r"(?=\b(?:WHERE|GROUP\s+BY|ORDER\s+BY|HAVING|LIMIT|QUALIFY|UNION|EXCEPT|INTERSECT|WINDOW)\b|$)"

NON_SARGABLE_FUNCS = (
    "DATE", "YEAR", "MONTH", "DAY", "UPPER", "LOWER", "TRIM", "LTRIM", "RTRIM", "CAST",
    "TO_CHAR", "TO_DATE", "TO_VARCHAR", "DATE_TRUNC", "DATE_FORMAT", "TRUNC", "SUBSTR",
    "SUBSTRING", "COALESCE", "IFNULL", "NVL", "ISNULL", "EXTRACT", "CONVERT", "CONCAT",
    "ROUND", "ABS", "FLOOR", "CEIL", "DATE_PART", "DATEADD", "DATEDIFF", "STRFTIME",
)


@dataclass
class Finding:
    rule: str
    name: str
    severity: str
    file: str
    line: int
    snippet: str
    why: str
    fix: str
    prove: str | None = None
    confidence: str = "heuristic"

    def key(self):
        return (self.file, self.line, self.rule, self.snippet)


@dataclass
class Join:
    kind: str
    table: str
    alias: str
    cond: str
    start: int
    end: int


@dataclass
class Scope:
    text: str            # scope text with nested sub-queries blanked out
    original: str        # same span, original characters (strings + comments intact)
    offset: int          # offset of this scope in the statement
    depth: int
    joins: list = field(default_factory=list)


# --------------------------------------------------------------------------- lexing

def mask(sql: str) -> str:
    """Blank comments and string-literal interiors, keeping length and newlines."""
    out = list(sql)
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if c == "-" and sql.startswith("--", i):
            j = sql.find("\n", i)
            j = n if j == -1 else j
            for k in range(i, j):
                out[k] = " "
            i = j
        elif c == "/" and sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            j = n if j == -1 else j + 2
            for k in range(i, j):
                if sql[k] != "\n":
                    out[k] = " "
            i = j
        elif c == "'":
            j = i + 1
            while j < n:
                if sql[j] == "'" and j + 1 < n and sql[j + 1] == "'":
                    j += 2
                    continue
                if sql[j] == "'":
                    break
                j += 1
            for k in range(i + 1, min(j, n)):
                if sql[k] != "\n":
                    out[k] = "x"
            i = j + 1
        elif c == "{" and sql.startswith("{{", i):  # jinja expression: keep as identifier-ish
            j = sql.find("}}", i)
            j = n if j == -1 else j + 2
            i = j
        else:
            i += 1
    return "".join(out)


def strip_comments(original: str) -> str:
    """Original text with comments removed (string literals kept), whitespace collapsed."""
    m = mask(original)
    kept = "".join(o for o, k in zip(original, m) if not (k == " " and o != " " and o != "\n" and o != "\t" and o != k))
    return re.sub(r"\s+", " ", kept).strip()


def split_statements(masked: str):
    """Yield (start, end) spans of statements split on ';' outside strings/comments."""
    start = 0
    for m in re.finditer(";", masked):
        if masked[start:m.start()].strip():
            yield start, m.start()
        start = m.end()
    if masked[start:].strip():
        yield start, len(masked)


def find_subqueries(text: str):
    """Return spans (open_paren_idx, close_paren_idx) of parenthesised groups starting with SELECT/WITH."""
    spans, stack = [], []
    for i, ch in enumerate(text):
        if ch == "(":
            stack.append(i)
        elif ch == ")" and stack:
            o = stack.pop()
            inner = text[o + 1:i]
            if re.match(r"\s*(SELECT|WITH)\b", inner, re.I):
                spans.append((o, i))
    return spans


def build_scopes(masked: str, original: str):
    """Split one statement into SELECT scopes; nested sub-queries are blanked in their parent."""
    spans = find_subqueries(masked)

    def blank(text, s, e, exclude):
        chars = list(text)
        for (o, c) in spans:
            if s <= o and c <= e and (o, c) != exclude and not any(
                    po < o and c < pc and (po, pc) != exclude and s <= po and pc <= e for (po, pc) in spans):
                for k in range(o + 1, c):
                    if chars[k - s] != "\n":
                        chars[k - s] = " "
        return "".join(chars)

    scopes = [Scope(blank(masked, 0, len(masked), None), original, 0, 0)]
    for (o, c) in spans:
        depth = sum(1 for (po, pc) in spans if po < o and c < pc) + 1
        seg = masked[o + 1:c]
        scopes.append(Scope(blank(seg, o + 1, c, (o, c)), original[o + 1:c], o + 1, depth))
    return scopes


def line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def snippet_at(original: str, pos: int, end: int | None = None, width: int = 90) -> str:
    ls = original.rfind("\n", 0, pos) + 1
    le = original.find("\n", pos)
    le = len(original) if le == -1 else le
    s = original[ls:le].strip()
    return s if len(s) <= width else s[: width - 3] + "..."


# --------------------------------------------------------------------------- parsing helpers

def parse_from(scope: Scope):
    m = re.search(r"\bFROM\s+([A-Za-z_][\w\.\"`]*)(?:\s+(?:AS\s+)?([A-Za-z_]\w*))?", scope.text, re.I)
    if not m:
        return None, None, None
    table = m.group(1).strip('"`')
    alias = m.group(2)
    if alias and alias.lower() in KEYWORDS:
        alias = None
    return table, (alias or table.split(".")[-1]), m


def parse_joins(scope: Scope):
    joins = []
    pat = re.compile(
        r"\b((?:NATURAL\s+)?(?:LEFT|RIGHT|FULL|INNER|CROSS)?\s*(?:OUTER\s+)?JOIN)\s+"
        r"(LATERAL\s+)?([A-Za-z_][\w\.\"`]*|\()\s*(?:AS\s+)?([A-Za-z_]\w*)?", re.I)
    for m in pat.finditer(scope.text):
        kind = re.sub(r"\s+", " ", m.group(1).upper()).strip()
        table = m.group(3).strip('"`')
        alias = m.group(4)
        if alias and alias.lower() in KEYWORDS:
            alias = None
        if table == "(":
            # derived table: alias follows the closing paren (blanked content); look ahead
            am = re.match(r"[\s]*\)?\s*(?:AS\s+)?([A-Za-z_]\w*)", scope.text[m.end():], re.I)
            alias = alias or (am.group(1) if am else None)
            table = "<subquery>"
        alias = alias or table.split(".")[-1]
        rest = scope.text[m.end():]
        cm = re.match(r"\s*ON\s+(.*?)(?=\b(?:(?:NATURAL\s+)?(?:LEFT|RIGHT|FULL|INNER|CROSS)?\s*(?:OUTER\s+)?JOIN|WHERE|GROUP\s+BY|ORDER\s+BY|HAVING|LIMIT|QUALIFY|UNION|WINDOW)\b|$)",
                      rest, re.I | re.S)
        cond = cm.group(1) if cm else ""
        end = m.end() + (cm.end() if cm else 0)
        joins.append(Join(kind, table, alias, cond.strip(), m.start(), end))
    return joins


def equalities(cond: str):
    """Pairs ((alias, col), (alias, col)) from 'a.x = b.y' terms in a join condition."""
    out = []
    for m in re.finditer(r"([A-Za-z_]\w*)\.([A-Za-z_]\w*)\s*=\s*([A-Za-z_]\w*)\.([A-Za-z_]\w*)", cond):
        out.append(((m.group(1), m.group(2).lower()), (m.group(3), m.group(4).lower())))
    return out


def singular(name: str) -> str:
    n = name.lower().split(".")[-1]
    if n.endswith("ies"):
        return n[:-3] + "y"
    if n.endswith("ses") or n.endswith("xes"):
        return n[:-2]
    if n.endswith("s") and not n.endswith("ss"):
        return n[:-1]
    return n


def load_schema(path: str | None):
    """Accepts {"orders": ["order_id"]} or {"tables": {"orders": {"primary_key": [...], "unique": [[...]]}}}."""
    if not path:
        return {}
    raw = json.loads(Path(path).read_text())
    tables = raw.get("tables", raw)
    keys = {}
    for t, spec in tables.items():
        sets = []
        if isinstance(spec, list):
            sets.append({c.lower() for c in spec})
        elif isinstance(spec, dict):
            if spec.get("primary_key"):
                sets.append({c.lower() for c in spec["primary_key"]})
            for u in spec.get("unique", []):
                sets.append({c.lower() for c in (u if isinstance(u, list) else [u])})
        keys[t.lower().split(".")[-1]] = sets
    return keys


def is_many_side(join_table: str, join_cols: set, partner_cols: set, schema: dict):
    """True if the joined table can return several rows per row of its partner."""
    t = join_table.lower().split(".")[-1]
    if t in schema:
        return not any(k and k <= join_cols for k in schema[t])
    bare = re.sub(r"^(dim|fct|fact|stg|int|raw|src|base|tbl|d|f)_", "", t)
    own_pk = {"id", f"{singular(t)}_id", f"{t}_id", f"{singular(bare)}_id", f"{bare}_id",
              f"{singular(bare)}_key", f"{singular(bare)}_sk"}
    if join_cols & own_pk:
        return False
    return any(c.endswith("_id") or c.endswith("_key") for c in join_cols)


# --------------------------------------------------------------------------- rules

def with_prefix(stmt_masked: str, stmt_orig: str) -> str:
    """The statement's WITH ... clause (so a prove query can reference its CTEs), or ''."""
    if not re.match(r"\s*WITH\b", stmt_masked, re.I):
        return ""
    outer = build_scopes(stmt_masked, stmt_orig)[0].text
    m = re.search(r"\)\s*SELECT\b", outer, re.I)
    if not m:
        return ""
    return strip_comments(stmt_orig[:m.start() + 1]) + " "


def rule_fanout(scope, stmt_orig, file, base_line, schema, findings, cte_prefix=""):
    table, base_alias, fm = parse_from(scope)
    joins = parse_joins(scope)
    scope.joins = joins
    if not joins or not fm:
        return
    alias_table = {base_alias.lower(): table}
    for j in joins:
        alias_table[j.alias.lower()] = j.table
    many = []
    for j in joins:
        if j.kind.startswith("CROSS") or j.table == "<subquery>":
            continue
        jcols, pcols, partner = set(), set(), None
        for (a1, c1), (a2, c2) in equalities(j.cond):
            if a1.lower() == j.alias.lower():
                jcols.add(c1); pcols.add(c2); partner = a2
            elif a2.lower() == j.alias.lower():
                jcols.add(c2); pcols.add(c1); partner = a1
        if jcols and is_many_side(j.table, jcols, pcols, schema):
            many.append((j, sorted(jcols), partner, sorted(pcols)))
    if not many:
        return
    aggs = list(re.finditer(r"\b(SUM|AVG|COUNT)\s*\(\s*(DISTINCT\s+)?([^()]*?)\)", scope.text, re.I))
    if not aggs:
        return
    many_aliases = {j.alias.lower() for (j, *_r) in many}
    from_end = max(j.end for j in joins)
    from_sql = strip_comments(scope.original[fm.start():from_end])
    for (j, jcols, partner, pcols) in many:
        partner = partner or base_alias
        for a in aggs:
            func, distinct, arg = a.group(1).upper(), a.group(2), a.group(3).strip()
            if distinct:
                continue
            am = re.match(r"([A-Za-z_]\w*)\.", arg)
            arg_alias = am.group(1).lower() if am else None
            double = len(many) >= 2
            if arg == "*" or arg == "1":
                if not double:
                    continue
                inflated = "row count"
            elif arg_alias and arg_alias not in many_aliases:
                inflated = arg
            elif arg_alias and double and arg_alias != j.alias.lower():
                inflated = arg  # column of one child, multiplied by the other child
            else:
                continue
            key = ", ".join(f"{partner}.{c}" for c in pcols)
            prove = (f"{cte_prefix}SELECT {key}, COUNT(*) AS rows_per_key {from_sql} "
                     f"GROUP BY {key} HAVING COUNT(*) > 1 ORDER BY rows_per_key DESC LIMIT 10;")
            pos = scope.offset + a.start()
            sev = "high"
            why = (f"{func}({arg}) is computed after joining {j.table} on {', '.join(jcols)}, which is not a unique "
                   f"key of {j.table}: each {partner} row is repeated once per matching {j.table} row, so "
                   f"{inflated} is multiplied (fan-out).")
            if double:
                others = [m[0].table for m in many if m[0] is not j]
                why += f" There are {len(many)} one-to-many joins ({j.table}, {', '.join(others)}), so rows multiply together."
            findings.append(Finding(
                "SR001", "fan-out-join", sev, file, base_line + line_of(stmt_orig, pos) - 1,
                snippet_at(stmt_orig, pos),
                why,
                f"Aggregate {j.table} to one row per {', '.join(jcols)} in a CTE before joining, or compute "
                f"{func}({arg}) at the {partner} grain. SUM(DISTINCT ...) is not a fix (it also merges equal values).",
                prove, "high" if j.table.lower().split('.')[-1] in schema else "heuristic"))
            break  # one finding per many-side join


def rule_left_join_where(scope, stmt_orig, file, base_line, findings):
    lefts = [j for j in (scope.joins or parse_joins(scope)) if j.kind.startswith("LEFT") or j.kind.startswith("FULL")]
    if not lefts:
        return
    wm = re.search(r"\bWHERE\b(.*?)" + CLAUSE_END, scope.text, re.I | re.S)
    if not wm:
        return
    where = wm.group(1)
    for j in lefts:
        a = re.escape(j.alias)
        if re.search(rf"\b{a}\.\w+\s+IS\s+NULL\b", where, re.I):
            continue
        m = re.search(rf"\b{a}\.(\w+)\s*(=|<>|!=|<=|>=|<|>|\bLIKE\b|\bIN\b|\bBETWEEN\b|\bIS\s+NOT\s+NULL\b)", where, re.I)
        if not m:
            m = re.search(rf"\b\w+\s*\(\s*{a}\.(\w+)[^)]*\)\s*(=|<>|!=|<=|>=|<|>)", where, re.I)
        if m:
            pos = scope.offset + wm.start(1) + m.start()
            findings.append(Finding(
                "SR004", "left-join-filtered-in-where", "high", file, base_line + line_of(stmt_orig, pos) - 1,
                snippet_at(stmt_orig, pos),
                f"{j.alias} is LEFT JOINed, but the WHERE clause filters on {j.alias}.{m.group(1)}. Rows with no match "
                f"have NULL there, the filter drops them, and the LEFT JOIN silently becomes an INNER JOIN.",
                f"Move the condition into the join: LEFT JOIN {j.table} {j.alias} ON ... AND {j.alias}.{m.group(1)} ..., "
                f"or make the INNER JOIN explicit if that is what you want.",
                None, "high"))


def rule_not_in_subquery(masked, stmt_orig, file, base_line, findings):
    for m in re.finditer(r"\bNOT\s+IN\s*\(\s*SELECT\b", masked, re.I):
        open_i = masked.index("(", m.start())
        depth, k = 0, open_i
        while k < len(masked):
            depth += masked[k] == "("
            depth -= masked[k] == ")"
            if depth == 0:
                break
            k += 1
        sub = strip_comments(stmt_orig[open_i + 1:k])
        sm = re.match(r"SELECT\s+(?:DISTINCT\s+)?([\w\.\"]+)\s+(FROM\s+.*)$", sub, re.I | re.S)
        if sm:
            glue = " AND " if re.search(r"\bWHERE\b", sm.group(2), re.I) else " WHERE "
            prove = f"SELECT COUNT(*) AS null_values {sm.group(2)}{glue}{sm.group(1)} IS NULL;  -- a count > 0 means NOT IN matches nothing"
        else:
            prove = "-- run the sub-query alone and count NULLs in its selected column"
        findings.append(Finding(
            "SR002", "not-in-nullable-subquery", "high", file, base_line + line_of(stmt_orig, m.start()) - 1,
            snippet_at(stmt_orig, m.start()),
            "x NOT IN (SELECT y ...) returns no rows at all if the sub-query yields a single NULL "
            "(x <> NULL is UNKNOWN, never TRUE).",
            "Use NOT EXISTS (SELECT 1 FROM ... WHERE y = x), or add WHERE y IS NOT NULL inside the sub-query.",
            prove,
            "high"))


def rule_eq_null(masked, stmt_orig, file, base_line, findings):
    is_update = re.match(r"\s*UPDATE\b", masked, re.I)
    set_span = None
    if is_update:
        sm = re.search(r"\bSET\b(.*?)(\bWHERE\b|$)", masked, re.I | re.S)
        set_span = (sm.start(1), sm.end(1)) if sm else None
    for m in re.finditer(r"(?<![<>!=])(=|<>|!=)\s*NULL\b", masked, re.I):
        if set_span and set_span[0] <= m.start() <= set_span[1] and m.group(1) == "=":
            continue
        findings.append(Finding(
            "SR003", "comparison-with-null", "high", file, base_line + line_of(stmt_orig, m.start()) - 1,
            snippet_at(stmt_orig, m.start()),
            f"'{m.group(1)} NULL' is never TRUE in SQL (it evaluates to UNKNOWN), so this predicate matches nothing.",
            "Use IS NULL / IS NOT NULL, or IS [NOT] DISTINCT FROM for null-safe comparison.", None, "high"))


def rule_non_sargable(scope, stmt_orig, file, base_line, findings):
    regions = []
    wm = re.search(r"\bWHERE\b(.*?)" + CLAUSE_END, scope.text, re.I | re.S)
    if wm:
        regions.append((wm.start(1), wm.group(1), "WHERE"))
    for j in scope.joins or []:
        ci = scope.text.find(j.cond, j.start) if j.cond else -1
        if ci >= 0:
            regions.append((ci, j.cond, "JOIN ... ON"))
    funcs = "|".join(NON_SARGABLE_FUNCS)
    seen = set()
    for start, text, where in regions:
        for m in re.finditer(rf"\b({funcs})\s*\(", text, re.I):
            # find the matching paren
            depth, k = 0, m.end() - 1
            while k < len(text):
                if text[k] == "(":
                    depth += 1
                elif text[k] == ")":
                    depth -= 1
                    if depth == 0:
                        break
                k += 1
            args = text[m.end():k]
            after = text[k + 1:k + 40]
            if not re.search(r"\b[A-Za-z_]\w*\.[A-Za-z_]\w*\b|\b(?!x+\b)[A-Za-z_]\w*\b", args):
                continue
            col = re.search(r"\b([A-Za-z_]\w*\.[A-Za-z_]\w*)\b", args) or re.search(
                r"\b(?!(?:x+|AS|INT|INTEGER|DATE|VARCHAR|TEXT|STRING|TIMESTAMP|NUMBER|DECIMAL|month|day|year|week|hour)\b)([A-Za-z_]\w*)\b", args, re.I)
            if not col or not re.match(r"\s*(=|<>|!=|<=|>=|<|>|\bBETWEEN\b|\bIN\b|\bLIKE\b)", after, re.I):
                continue
            pos = scope.offset + start + m.start()
            if pos in seen:
                continue
            seen.add(pos)
            fn = m.group(1).upper()
            hint = {
                "DATE": "col >= DATE 'd' AND col < DATE 'd' + INTERVAL 1 DAY",
                "YEAR": "col >= DATE 'yyyy-01-01' AND col < DATE 'yyyy+1-01-01'",
                "DATE_TRUNC": "col >= <period start> AND col < <next period start>",
                "UPPER": "store a normalised column, or compare to the stored case",
                "LOWER": "store a normalised column, or compare to the stored case",
                "CAST": "cast the literal, not the column",
                "COALESCE": "(col = v OR (col IS NULL AND <default> = v))",
            }.get(fn, "rewrite as a range or comparison on the bare column")
            findings.append(Finding(
                "SR005", "non-sargable-predicate", "medium", file, base_line + line_of(stmt_orig, pos) - 1,
                snippet_at(stmt_orig, pos),
                f"{fn}({col.group(1)}) in {where} wraps the column in a function, so indexes, partition pruning "
                f"and clustering (Snowflake micro-partitions, BigQuery partitions) cannot be used: every row is scanned.",
                f"Compare the bare column instead: {hint}.", None, "high"))
        for m in re.finditer(r"\b([A-Za-z_]\w*\.[A-Za-z_]\w*)\s*[\+\-\*/]\s*[\w\.]+\s*(=|<=|>=|<|>)", text):
            pos = scope.offset + start + m.start()
            if pos in seen:
                continue
            seen.add(pos)
            findings.append(Finding(
                "SR005", "non-sargable-predicate", "medium", file, base_line + line_of(stmt_orig, pos) - 1,
                snippet_at(stmt_orig, pos),
                f"Arithmetic on {m.group(1)} in {where} prevents index use and partition pruning.",
                "Move the arithmetic to the other side of the comparison (col > x - 1, not col + 1 > x).", None, "high"))
    # leading wildcard LIKE
    if wm:
        for m in re.finditer(r"\bI?LIKE\s+'", wm.group(1), re.I):
            p = scope.offset + wm.start(1) + m.end()
            if scope.original[p - scope.offset:p - scope.offset + 1] == "%":
                pos = scope.offset + wm.start(1) + m.start()
                findings.append(Finding(
                    "SR006", "leading-wildcard-like", "low", file, base_line + line_of(stmt_orig, pos) - 1,
                    snippet_at(stmt_orig, pos),
                    "LIKE '%...' with a leading wildcard cannot use an index or pruning; it scans every value.",
                    "Use a search index / full-text feature, a reversed column, or anchor the pattern.", None, "high"))


def rule_null_dropping_inequality(scope, stmt_orig, file, base_line, findings):
    wm = re.search(r"\bWHERE\b(.*?)" + CLAUSE_END, scope.text, re.I | re.S)
    if not wm:
        return
    where = wm.group(1)
    for m in re.finditer(r"\b((?:[A-Za-z_]\w*\.)?[A-Za-z_]\w*)\s*(<>|!=)\s*('x*'|-?\d[\d\.]*)", where):
        col = m.group(1)
        if re.search(rf"\b{re.escape(col)}\s+IS\s+(NOT\s+)?NULL\b", where, re.I) or re.search(
                rf"COALESCE\s*\(\s*{re.escape(col)}", where, re.I):
            continue
        pos = scope.offset + wm.start(1) + m.start()
        findings.append(Finding(
            "SR007", "inequality-drops-nulls", "low", file, base_line + line_of(stmt_orig, pos) - 1,
            snippet_at(stmt_orig, pos),
            f"{col} {m.group(2)} ... also excludes rows where {col} IS NULL (NULL <> 'a' is UNKNOWN). "
            f"Often unintended, e.g. status <> 'cancelled' drops orders with no status.",
            f"If NULLs should stay: {col} IS DISTINCT FROM <value>, or ({col} <> <value> OR {col} IS NULL).",
            f"SELECT COUNT(*) FROM <table> WHERE {col} IS NULL;  -- rows this filter silently drops", "heuristic"))


def rule_between_timestamp(scope, stmt_orig, file, base_line, findings):
    for m in re.finditer(r"\b((?:[A-Za-z_]\w*\.)?\w*(?:_at|_ts|timestamp|_time|datetime)\w*)\s+BETWEEN\s+'x{10}'\s+AND\s+'x{10}'",
                         scope.text, re.I):
        orig = scope.original[m.start():m.end()]
        if not re.search(r"'\d{4}-\d{2}-\d{2}'\s+AND\s+'\d{4}-\d{2}-\d{2}'", orig, re.I):
            continue
        pos = scope.offset + m.start()
        findings.append(Finding(
            "SR008", "between-dates-on-timestamp", "medium", file, base_line + line_of(stmt_orig, pos) - 1,
            snippet_at(stmt_orig, pos),
            f"{m.group(1)} looks like a timestamp; BETWEEN '...' AND 'YYYY-MM-DD' stops at midnight of the end date, "
            f"dropping almost the whole last day.",
            f"Use a half-open range: {m.group(1)} >= 'start' AND {m.group(1)} < 'end + 1 day'.", None, "heuristic"))


def rule_misc(scope, stmt_orig, file, base_line, is_outer, findings):
    t = scope.text
    if is_outer:
        m = re.search(r"\bSELECT\s+(?:DISTINCT\s+)?(?:[A-Za-z_]\w*\.)?\*", t, re.I)
        if m and not re.search(r"\bCOUNT\s*\(\s*\*", t[m.start():m.end() + 5], re.I):
            pos = scope.offset + m.start()
            findings.append(Finding(
                "SR009", "select-star", "low", file, base_line + line_of(stmt_orig, pos) - 1, snippet_at(stmt_orig, pos),
                "SELECT * in a final/output query: upstream column adds, drops or reorders flow straight into "
                "downstream tables and break contracts; on columnar warehouses it also scans every column.",
                "List the columns explicitly.", None, "high"))
    m = re.search(r"\bSELECT\s+DISTINCT\b", t, re.I)
    if m and (scope.joins or parse_joins(scope)):
        pos = scope.offset + m.start()
        findings.append(Finding(
            "SR010", "distinct-masks-fanout", "low", file, base_line + line_of(stmt_orig, pos) - 1, snippet_at(stmt_orig, pos),
            "SELECT DISTINCT on a joined query often hides an unintended fan-out instead of fixing it.",
            "Find which join multiplies rows (check the join keys' uniqueness) and fix the grain there.", None, "heuristic"))
    for m in re.finditer(r"\bUNION\b(?!\s+ALL)(?!\s+BY\s+NAME\s+ALL)", t, re.I):
        pos = scope.offset + m.start()
        findings.append(Finding(
            "SR011", "union-dedupes", "low", file, base_line + line_of(stmt_orig, pos) - 1, snippet_at(stmt_orig, pos),
            "UNION (without ALL) removes duplicate rows: legitimate identical rows disappear and it costs a sort/hash.",
            "Use UNION ALL unless de-duplication is intended.", None, "high"))
    for m in re.finditer(r"\bFROM\s+[A-Za-z_][\w\.]*(?:\s+(?:AS\s+)?[A-Za-z_]\w*)?\s*,\s*[A-Za-z_]", t, re.I):
        if re.search(r"\b(UNNEST|LATERAL|FLATTEN|TABLE)\b", t[m.end() - 1:m.end() + 20], re.I):
            continue
        pos = scope.offset + m.start()
        findings.append(Finding(
            "SR012", "comma-join", "medium", file, base_line + line_of(stmt_orig, pos) - 1, snippet_at(stmt_orig, pos),
            "Comma join: if the join predicate in WHERE is missing or wrong, this is a silent cross join.",
            "Use explicit JOIN ... ON so a missing predicate is a syntax error, not a cartesian product.", None, "heuristic"))
    if not is_outer:
        m = re.search(r"\bORDER\s+BY\b", t, re.I)
        if m and not re.search(r"\b(LIMIT|TOP|FETCH|QUALIFY|OVER)\b", t, re.I):
            pos = scope.offset + m.start()
            findings.append(Finding(
                "SR013", "order-by-in-subquery", "low", file, base_line + line_of(stmt_orig, pos) - 1, snippet_at(stmt_orig, pos),
                "ORDER BY inside a CTE/sub-query without LIMIT is not guaranteed to survive; it only costs a sort.",
                "Sort in the outermost query.", None, "high"))
    for m in re.finditer(r"/\s*(?:SUM|COUNT|AVG)\s*\(", t, re.I):
        pos = scope.offset + m.start()
        if re.search(r"NULLIF\s*\($", t[max(0, m.start() - 12):m.start() + 1], re.I):
            continue
        findings.append(Finding(
            "SR014", "division-by-aggregate", "low", file, base_line + line_of(stmt_orig, pos) - 1, snippet_at(stmt_orig, pos),
            "Division by an aggregate that can be 0 errors (or returns NULL/inf, by dialect); with integer operands "
            "some dialects also truncate the result.",
            "Divide by NULLIF(<aggregate>, 0) and cast one side to a decimal.", None, "heuristic"))


# --------------------------------------------------------------------------- driver

def review_sql(sql: str, file: str = "<stdin>", schema: dict | None = None):
    schema = schema or {}
    findings: list[Finding] = []
    masked_all = mask(sql)
    for (s, e) in split_statements(masked_all):
        stmt_masked, stmt_orig = masked_all[s:e], sql[s:e]
        base_line = line_of(sql, s)
        rule_not_in_subquery(stmt_masked, stmt_orig, file, base_line, findings)
        rule_eq_null(stmt_masked, stmt_orig, file, base_line, findings)
        prefix = with_prefix(stmt_masked, stmt_orig)
        for i, scope in enumerate(build_scopes(stmt_masked, stmt_orig)):
            rule_fanout(scope, stmt_orig, file, base_line, schema, findings, prefix)
            rule_left_join_where(scope, stmt_orig, file, base_line, findings)
            rule_non_sargable(scope, stmt_orig, file, base_line, findings)
            rule_null_dropping_inequality(scope, stmt_orig, file, base_line, findings)
            rule_between_timestamp(scope, stmt_orig, file, base_line, findings)
            rule_misc(scope, stmt_orig, file, base_line, i == 0, findings)
    uniq = {}
    for f in findings:
        uniq.setdefault(f.key(), f)
    return sorted(uniq.values(), key=lambda f: (-SEVERITY_ORDER[f.severity], f.file, f.line, f.rule))


def render_text(findings):
    if not findings:
        return "No findings. (Static review only: run the query's grain checks on real data before shipping.)\n"
    lines = []
    for f in findings:
        lines.append(f"{f.severity.upper():6} {f.rule} {f.name}  {f.file}:{f.line}")
        lines.append(f"  > {f.snippet}")
        lines.append(f"  why: {f.why}")
        lines.append(f"  fix: {f.fix}")
        if f.prove:
            lines.append(f"  prove: {f.prove}")
        lines.append("")
    counts = {s: sum(1 for f in findings if f.severity == s) for s in ("high", "medium", "low")}
    lines.append(f"{len(findings)} findings: {counts['high']} high, {counts['medium']} medium, {counts['low']} low")
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="+", help="SQL files, directories (*.sql) or - for stdin")
    ap.add_argument("--schema", help="JSON with primary/unique keys per table (makes fan-out detection exact)")
    ap.add_argument("--format", choices=["text", "json"], default="text")
    ap.add_argument("--fail-on", choices=["high", "medium", "low", "never"], default="high")
    a = ap.parse_args(argv)
    schema = load_schema(a.schema)
    findings = []
    for p in a.paths:
        if p == "-":
            findings += review_sql(sys.stdin.read(), "<stdin>", schema)
            continue
        path = Path(p)
        files = sorted(path.rglob("*.sql")) if path.is_dir() else [path]
        for f in files:
            findings += review_sql(f.read_text(encoding="utf-8", errors="replace"), str(f), schema)
    if a.format == "json":
        print(json.dumps([asdict(f) for f in findings], indent=2))
    else:
        sys.stdout.write(render_text(findings))
    if a.fail_on != "never" and any(SEVERITY_ORDER[f.severity] >= SEVERITY_ORDER[a.fail_on] for f in findings):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
