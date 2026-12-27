#!/usr/bin/env python3
"""schema_drift.py - detect schema drift between two versions of a dataset, or a dataset and its contract.

Uses DuckDB to read CSV / Parquet / JSON (or a table in a .duckdb file) and classifies every change as
BREAKING, RISKY or SAFE, with possible renames paired up and (optionally) value-level drift.

Usage:
  python3 schema_drift.py snapshot <source> [--table T] > contract.json      # freeze the expected schema
  python3 schema_drift.py diff <old> <new> [--old-table T] [--new-table T] [--stats] [--format text|json]
  python3 schema_drift.py diff contract.json <new> [--stats]                  # contract vs today's file

Exit code for diff: 2 if any BREAKING change, 1 if RISKY only, 0 otherwise.
"""
from __future__ import annotations

import argparse
import difflib
import json
import sys
from pathlib import Path

try:
    import duckdb
except ImportError:  # pragma: no cover
    sys.exit("schema_drift needs DuckDB: pip install duckdb")

# widening casts that never lose information
NUM_RANK = {"TINYINT": 1, "UTINYINT": 1, "SMALLINT": 2, "USMALLINT": 2, "INTEGER": 3, "UINTEGER": 3,
            "BIGINT": 4, "UBIGINT": 4, "HUGEINT": 5, "FLOAT": 6, "DOUBLE": 7}


def q(s):
    return '"' + s.replace('"', '""') + '"'


def lit(s):
    return "'" + str(s).replace("'", "''") + "'"


def rel(source, table=None):
    low = source.lower()
    if low.endswith((".duckdb", ".db")):
        return f"db.{q(table)}"
    if low.endswith((".csv", ".tsv", ".csv.gz")):
        return f"read_csv_auto({lit(source)}, header=true)"
    if ".parquet" in low:
        return f"read_parquet({lit(source)})"
    if low.endswith((".json", ".ndjson", ".jsonl")):
        return f"read_json_auto({lit(source)})"
    return lit(source)


def is_contract(path: str) -> bool:
    if not path.lower().endswith(".json"):
        return False
    try:
        d = json.loads(Path(path).read_text())
        return isinstance(d, dict) and "columns" in d and isinstance(d["columns"], list)
    except Exception:
        return False


def read_schema(source, table=None, stats=False):
    if is_contract(source):
        d = json.loads(Path(source).read_text())
        return {"source": source, "columns": d["columns"], "rows": d.get("rows")}
    con = duckdb.connect()
    if source.lower().endswith((".duckdb", ".db")):
        con.execute(f"ATTACH {lit(source)} AS db (READ_ONLY)")
    r = rel(source, table)
    cols = []
    for i, (name, ctype, null, *_rest) in enumerate(con.execute(f"DESCRIBE SELECT * FROM {r}").fetchall()):
        c = {"name": name, "type": ctype, "position": i + 1}
        if stats:
            n, nulls, distinct = con.execute(
                f"SELECT COUNT(*), COUNT(*) - COUNT({q(name)}), COUNT(DISTINCT {q(name)}) FROM {r}").fetchone()
            c.update({"null_rate": round(nulls / n, 4) if n else 0.0, "distinct": distinct,
                      "distinct_ratio": round(distinct / n, 4) if n else 0.0})
            if distinct <= 50 and "VARCHAR" in ctype.upper():
                c["values"] = [v for (v,) in con.execute(
                    f"SELECT DISTINCT {q(name)} FROM {r} WHERE {q(name)} IS NOT NULL ORDER BY 1").fetchall()]
        cols.append(c)
    rows = con.execute(f"SELECT COUNT(*) FROM {r}").fetchone()[0]
    return {"source": source, "columns": cols, "rows": rows}


def base_type(t: str) -> str:
    return t.upper().split("(")[0].strip()


def classify_type_change(old: str, new: str):
    o, n = base_type(old), base_type(new)
    if old.upper() == new.upper():
        return None
    if o in NUM_RANK and n in NUM_RANK:
        if NUM_RANK[n] > NUM_RANK[o]:
            return "SAFE", f"widened {old} -> {new}"
        return "BREAKING", f"narrowed {old} -> {new}: values may overflow or lose precision"
    if o == "DECIMAL" and n == "DECIMAL":
        try:
            op, os_ = [int(x) for x in old[old.index("(") + 1:-1].split(",")]
            np_, ns = [int(x) for x in new[new.index("(") + 1:-1].split(",")]
            if np_ - ns >= op - os_ and ns >= os_:
                return "SAFE", f"widened {old} -> {new}"
            return "BREAKING", f"{old} -> {new}: fewer integer digits or less scale (rounding/overflow)"
        except ValueError:
            pass
    if n == "VARCHAR":
        return "RISKY", f"{old} -> VARCHAR: values still load, but numeric/date logic downstream now compares text"
    if o == "VARCHAR":
        return "BREAKING", f"VARCHAR -> {new}: values that do not parse will fail the load or become NULL"
    if {o, n} <= {"DATE", "TIMESTAMP", "TIMESTAMP WITH TIME ZONE", "TIMESTAMP_NS", "TIMESTAMP_MS", "TIMESTAMP_S"}:
        if o == "DATE":
            return "RISKY", f"{old} -> {new}: date became a timestamp; equality joins on date now miss rows"
        return "BREAKING", f"{old} -> {new}: time of day / time zone information is lost or reinterpreted"
    if o in NUM_RANK and n == "DECIMAL" or o == "DECIMAL" and n in NUM_RANK:
        return "RISKY", f"{old} -> {new}: check precision and rounding"
    return "BREAKING", f"{old} -> {new}"


def diff(old, new, rename_threshold=0.6, stats=False):
    o = {c["name"]: c for c in old["columns"]}
    n = {c["name"]: c for c in new["columns"]}
    o_ci = {k.lower(): k for k in o}
    changes = []
    removed = [k for k in o if k not in n]
    added = [k for k in n if k not in o]
    # case-only renames
    for k in list(removed):
        for a in list(added):
            if k.lower() == a.lower():
                changes.append({"kind": "case_changed", "severity": "RISKY", "column": k, "new_column": a,
                                "detail": f"'{k}' is now '{a}': case-sensitive engines (and quoted identifiers) break"})
                removed.remove(k); added.remove(a)
    # likely renames: same type, similar name, or same position
    for k in list(removed):
        best, score = None, 0.0
        for a in added:
            s = difflib.SequenceMatcher(None, k.lower(), a.lower()).ratio()
            if base_type(o[k]["type"]) == base_type(n[a]["type"]):
                s += 0.15
            if o[k].get("position") and o[k].get("position") == n[a].get("position"):
                s += 0.15
            if s > score:
                best, score = a, s
        if best and score >= rename_threshold:
            changes.append({"kind": "possible_rename", "severity": "BREAKING", "column": k, "new_column": best,
                            "detail": f"'{k}' removed and '{best}' added (match score {min(score, 1.0):.2f}); every reader of "
                                      f"'{k}' fails or reads NULL. Confirm the rename with the producer."})
            removed.remove(k); added.remove(best)
    for k in removed:
        changes.append({"kind": "column_removed", "severity": "BREAKING", "column": k,
                        "detail": f"'{k}' ({o[k]['type']}) no longer exists"})
    for a in added:
        changes.append({"kind": "column_added", "severity": "SAFE", "column": a,
                        "detail": f"new column '{a}' ({n[a]['type']}); breaks only SELECT * consumers and positional inserts"})
    for k in o:
        if k in n:
            t = classify_type_change(o[k]["type"], n[k]["type"])
            if t:
                changes.append({"kind": "type_changed", "severity": t[0], "column": k, "detail": t[1]})
            if stats and "null_rate" in o[k] and "null_rate" in n[k]:
                dn = n[k]["null_rate"] - o[k]["null_rate"]
                if dn >= 0.05:
                    changes.append({"kind": "null_rate_jump", "severity": "RISKY", "column": k,
                                    "detail": f"null rate {o[k]['null_rate']:.1%} -> {n[k]['null_rate']:.1%}"})
                if "values" in o[k] and "values" in n[k]:
                    new_vals = sorted(set(n[k]["values"]) - set(o[k]["values"]))
                    gone = sorted(set(o[k]["values"]) - set(n[k]["values"]))
                    if new_vals:
                        hint = ""
                        if {v.lower().strip() for v in new_vals} <= {v.lower().strip() for v in o[k]["values"]}:
                            hint = " (same values with different case/whitespace)"
                        changes.append({"kind": "new_values", "severity": "RISKY", "column": k,
                                        "detail": f"unseen values {new_vals[:8]}{hint}; filters/CASE on the old "
                                                  f"values {gone[:8]} now miss rows"})
                od, nd = o[k].get("distinct"), n[k].get("distinct")
                if od and nd is not None and od >= 3:
                    low_card = od <= 50 and (nd / od < 0.5 or nd / od > 2)
                    ratio_shift = abs(n[k].get("distinct_ratio", 0) - o[k].get("distinct_ratio", 0)) >= 0.3
                    if low_card or ratio_shift:
                        changes.append({"kind": "cardinality_shift", "severity": "RISKY", "column": k,
                                        "detail": f"distinct values {od} -> {nd} (distinct/rows "
                                                  f"{o[k].get('distinct_ratio', 0):.2f} -> {n[k].get('distinct_ratio', 0):.2f})"})
    shared_old = [c["name"] for c in old["columns"] if c["name"] in n]
    shared_new = [c["name"] for c in new["columns"] if c["name"] in o]
    if shared_old != shared_new:
        changes.append({"kind": "order_changed", "severity": "RISKY", "column": None,
                        "detail": "column order changed: positional INSERT ... SELECT * / COPY without a column list "
                                  "will write values into the wrong columns"})
    order = {"BREAKING": 0, "RISKY": 1, "SAFE": 2}
    changes.sort(key=lambda c: (order[c["severity"]], c["kind"], c["column"] or ""))
    return changes


def render(old, new, changes):
    lines = [f"schema drift: {old['source']}  ->  {new['source']}"]
    if old.get("rows") is not None and new.get("rows") is not None:
        lines.append(f"rows: {old['rows']:,} -> {new['rows']:,}")
    lines.append("")
    if not changes:
        lines.append("No schema changes.")
    for c in changes:
        col = c["column"] or "-"
        if c.get("new_column"):
            col = f"{c['column']} -> {c['new_column']}"
        lines.append(f"{c['severity']:9} {c['kind']:17} {col:28} {c['detail']}")
    b = sum(c["severity"] == "BREAKING" for c in changes)
    r = sum(c["severity"] == "RISKY" for c in changes)
    s = sum(c["severity"] == "SAFE" for c in changes)
    lines += ["", f"{b} breaking, {r} risky, {s} safe  ->  " + ("BLOCK" if b else "REVIEW" if r else "OK")]
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s1 = sub.add_parser("snapshot")
    s1.add_argument("source"); s1.add_argument("--table"); s1.add_argument("--stats", action="store_true")
    s2 = sub.add_parser("diff")
    s2.add_argument("old"); s2.add_argument("new")
    s2.add_argument("--old-table"); s2.add_argument("--new-table")
    s2.add_argument("--stats", action="store_true", help="also compare null rates and cardinality")
    s2.add_argument("--format", choices=["text", "json"], default="text")
    a = ap.parse_args(argv)
    if a.cmd == "snapshot":
        print(json.dumps(read_schema(a.source, a.table, a.stats), indent=2))
        return 0
    old = read_schema(a.old, a.old_table, a.stats)
    new = read_schema(a.new, a.new_table, a.stats)
    changes = diff(old, new, stats=a.stats)
    if a.format == "json":
        print(json.dumps({"old": old["source"], "new": new["source"], "changes": changes}, indent=2))
    else:
        sys.stdout.write(render(old, new, changes))
    if any(c["severity"] == "BREAKING" for c in changes):
        return 2
    return 1 if any(c["severity"] == "RISKY" for c in changes) else 0


if __name__ == "__main__":
    sys.exit(main())
