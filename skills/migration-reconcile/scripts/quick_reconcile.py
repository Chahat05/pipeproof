#!/usr/bin/env python3
"""quick_reconcile.py - reconcile one table between a source and a target, with SQL evidence for every number.

A single-table, zero-setup check with DuckDB. For whole-warehouse migrations (many tables, root-cause
diagnosis such as truncation / timezone shift / re-mapped codes, sign-off report, MCP server) use parity:
https://github.com/Chahat05/parity

Usage:
  python3 quick_reconcile.py --source legacy.csv --target migrated.parquet --key order_id [--key line_no]
                             [--source-table T --target-table T] [--columns a,b,c] [--tolerance 0.005]
                             [--format text|json] [--sample 5]

Sources/targets: CSV, Parquet, JSON, or a table in a .duckdb file (with --source-table/--target-table).
Exit code: 1 if any difference was found, 0 if the table reconciles.
"""
from __future__ import annotations

import argparse
import json
import sys

try:
    import duckdb
except ImportError:  # pragma: no cover
    sys.exit("quick_reconcile needs DuckDB: pip install duckdb")


def q(s):
    return '"' + s.replace('"', '""') + '"'


def lit(s):
    return "'" + str(s).replace("'", "''") + "'"


def rel(con, path, table, alias, attached=None):
    low = path.lower()
    if low.endswith((".duckdb", ".db")):
        attached = attached if attached is not None else {}
        if path not in attached:  # the same file may hold both tables: attach it once
            con.execute(f"ATTACH {lit(path)} AS {alias}_db (READ_ONLY)")
            attached[path] = f"{alias}_db"
        return f"{attached[path]}.{q(table)}"
    if low.endswith((".csv", ".tsv", ".csv.gz")):
        return f"read_csv_auto({lit(path)}, header=true, all_varchar=false)"
    if ".parquet" in low:
        return f"read_parquet({lit(path)})"
    if low.endswith((".json", ".jsonl", ".ndjson")):
        return f"read_json_auto({lit(path)})"
    return lit(path)


def reconcile(source, target, keys, source_table=None, target_table=None, columns=None, tolerance=0.0, sample=5):
    con = duckdb.connect()
    attached = {}
    s = rel(con, source, source_table, "src", attached)
    t = rel(con, target, target_table, "tgt", attached)
    con.execute(f"CREATE TEMP VIEW s AS SELECT * FROM {s}")
    con.execute(f"CREATE TEMP VIEW t AS SELECT * FROM {t}")
    attach = ""
    if source.lower().endswith((".duckdb", ".db")):
        attach += f"ATTACH {lit(source)} AS src_db (READ_ONLY); "
    if target.lower().endswith((".duckdb", ".db")) and target != source:
        attach += f"ATTACH {lit(target)} AS tgt_db (READ_ONLY); "
    prefix = f"{attach}WITH s AS (SELECT * FROM {s}), t AS (SELECT * FROM {t}) "
    s_cols = {r[0]: r[1] for r in con.execute("DESCRIBE s").fetchall()}
    t_cols = {r[0]: r[1] for r in con.execute("DESCRIBE t").fetchall()}
    for k in keys:
        if k not in s_cols or k not in t_cols:
            raise SystemExit(f"key column {k!r} missing (source has it: {k in s_cols}, target has it: {k in t_cols})")
    shared = [c for c in s_cols if c in t_cols and c not in keys]
    if columns:
        shared = [c for c in shared if c in columns]
    on = " AND ".join(f"s.{q(k)} IS NOT DISTINCT FROM t.{q(k)}" for k in keys)
    kl = ", ".join(q(k) for k in keys)
    checks = []

    def add(name, sql, detail_fn, severity="FAIL"):
        rows = con.execute(sql).fetchall()
        cols = [d[0] for d in con.description]
        checks.append({"check": name, "severity": severity, "sql": prefix + sql.strip() + ";", **detail_fn(rows, cols)})

    # 1. row counts
    sql = "SELECT (SELECT COUNT(*) FROM s) AS source_rows, (SELECT COUNT(*) FROM t) AS target_rows"
    add("row_count", sql, lambda r, c: {"status": "pass" if r[0][0] == r[0][1] else "fail",
                                         "detail": f"source {r[0][0]:,} vs target {r[0][1]:,}"})
    # 2. duplicate keys on each side
    for side in ("s", "t"):
        sql = f"SELECT {kl}, COUNT(*) AS n FROM {side} GROUP BY {kl} HAVING COUNT(*) > 1 ORDER BY n DESC"
        cnt = con.execute(f"SELECT COUNT(*), COALESCE(SUM(n - 1), 0) FROM ({sql})").fetchone()
        ex = con.execute(sql + f" LIMIT {sample}").fetchall()
        checks.append({"check": f"duplicate_keys_{'source' if side == 's' else 'target'}", "severity": "FAIL",
                       "status": "pass" if cnt[0] == 0 else "fail",
                       "detail": f"{cnt[0]:,} keys duplicated ({cnt[1]:,} extra rows)", "examples": [list(map(str, e)) for e in ex],
                       "sql": prefix + sql + ";"})
    # 3. keys missing on either side
    for a, b, name in (("s", "t", "missing_in_target"), ("t", "s", "extra_in_target")):
        on_ab = " AND ".join(f"{a}.{q(k)} IS NOT DISTINCT FROM {b}.{q(k)}" for k in keys)
        sql = f"SELECT {', '.join(f'{a}.{q(k)}' for k in keys)} FROM {a} WHERE NOT EXISTS (SELECT 1 FROM {b} WHERE {on_ab})"
        n = con.execute(f"SELECT COUNT(*) FROM ({sql})").fetchone()[0]
        ex = con.execute(sql + f" LIMIT {sample}").fetchall()
        checks.append({"check": name, "severity": "FAIL", "status": "pass" if n == 0 else "fail",
                       "detail": f"{n:,} keys", "examples": [list(map(str, e)) for e in ex], "sql": prefix + sql + ";"})
    # 4. schema
    only_s = [c for c in s_cols if c not in t_cols]
    only_t = [c for c in t_cols if c not in s_cols]
    type_diff = [f"{c}: {s_cols[c]} -> {t_cols[c]}" for c in s_cols if c in t_cols and s_cols[c] != t_cols[c]]
    checks.append({"check": "schema", "severity": "WARN", "status": "pass" if not (only_s or only_t or type_diff) else "fail",
                   "detail": "; ".join(filter(None, [f"only in source: {only_s}" if only_s else "",
                                                      f"only in target: {only_t}" if only_t else "",
                                                      f"type changes: {type_diff}" if type_diff else ""])) or "identical",
                   "sql": "DESCRIBE s; DESCRIBE t;"})
    # 5. per-column value mismatches on matched keys
    for c in shared:
        numeric = any(x in s_cols[c].upper() for x in ("INT", "DOUBLE", "DECIMAL", "FLOAT", "REAL", "NUMERIC")) and \
                  any(x in t_cols[c].upper() for x in ("INT", "DOUBLE", "DECIMAL", "FLOAT", "REAL", "NUMERIC"))
        if numeric and tolerance:
            diff = f"(s.{q(c)} IS NULL) <> (t.{q(c)} IS NULL) OR ABS(s.{q(c)} - t.{q(c)}) > {tolerance}"
        elif numeric:
            diff = f"s.{q(c)} IS DISTINCT FROM t.{q(c)}"
        else:
            diff = f"s.{q(c)}::VARCHAR IS DISTINCT FROM t.{q(c)}::VARCHAR"
        sql = (f"SELECT {', '.join(f's.{q(k)}' for k in keys)}, s.{q(c)} AS source_value, t.{q(c)} AS target_value "
               f"FROM s JOIN t ON {on} WHERE {diff}")
        n = con.execute(f"SELECT COUNT(*) FROM ({sql})").fetchone()[0]
        ex = con.execute(sql + f" LIMIT {sample}").fetchall()
        checks.append({"check": f"values:{c}", "severity": "FAIL", "status": "pass" if n == 0 else "fail",
                       "detail": f"{n:,} matched rows differ", "examples": [list(map(str, e)) for e in ex], "sql": prefix + sql + ";"})
    # 6. aggregate fingerprints (catches issues even without a key match)
    for c in shared:
        if any(x in s_cols[c].upper() for x in ("INT", "DOUBLE", "DECIMAL", "FLOAT")) and \
                not c.lower().endswith(("id", "_key", "_sk", "_no", "_number")):
            sql = (f"SELECT (SELECT SUM({q(c)}) FROM s) AS source_sum, (SELECT SUM({q(c)}) FROM t) AS target_sum")
            r = con.execute(sql).fetchone()
            ok = (r[0] == r[1]) or (r[0] is not None and r[1] is not None and abs(float(r[0]) - float(r[1])) <= tolerance * max(1, con.execute("SELECT COUNT(*) FROM s").fetchone()[0]))
            checks.append({"check": f"sum:{c}", "severity": "FAIL", "status": "pass" if ok else "fail",
                           "detail": f"source {r[0]} vs target {r[1]}", "sql": prefix + sql + ";"})
    could_not = []
    if only_s:
        could_not.append(f"columns only in source, not compared: {only_s}")
    if only_t:
        could_not.append(f"columns only in target, not compared: {only_t}")
    could_not.append("business rules and transformations (only like-for-like values are compared)")
    return {"source": source, "target": target, "keys": keys, "checks": checks, "could_not_verify": could_not}


def render(r):
    lines = [f"reconcile {r['source']} -> {r['target']}  key: {', '.join(r['keys'])}", ""]
    for c in r["checks"]:
        mark = "PASS" if c["status"] == "pass" else c["severity"]
        lines.append(f"{mark:5} {c['check']:28} {c['detail']}")
        if c["status"] != "pass":
            for e in c.get("examples", [])[:3]:
                lines.append(f"        e.g. {e}")
            lines.append(f"        prove: {c['sql']}")
    fails = [c for c in r["checks"] if c["status"] != "pass" and c["severity"] == "FAIL"]
    lines += ["", "could not verify:"] + [f"  - {x}" for x in r["could_not_verify"]]
    lines += ["", f"{len(fails)} failing checks -> " + ("DOES NOT RECONCILE" if fails else "RECONCILES"),
              "For multi-table migrations and root-cause diagnosis: https://github.com/Chahat05/parity"]
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", required=True)
    ap.add_argument("--target", required=True)
    ap.add_argument("--key", action="append", required=True)
    ap.add_argument("--source-table")
    ap.add_argument("--target-table")
    ap.add_argument("--columns")
    ap.add_argument("--tolerance", type=float, default=0.0)
    ap.add_argument("--sample", type=int, default=5)
    ap.add_argument("--format", choices=["text", "json"], default="text")
    a = ap.parse_args(argv)
    r = reconcile(a.source, a.target, a.key, a.source_table, a.target_table,
                  set(a.columns.split(",")) if a.columns else None, a.tolerance, a.sample)
    print(json.dumps(r, indent=2, default=str) if a.format == "json" else render(r), end="" if a.format == "text" else "\n")
    return 1 if any(c["status"] != "pass" and c["severity"] == "FAIL" for c in r["checks"]) else 0


if __name__ == "__main__":
    sys.exit(main())
