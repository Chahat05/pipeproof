#!/usr/bin/env python3
"""dq_gate.py - profile a dataset and enforce data-quality assertions with DuckDB.

Works on CSV, Parquet, JSON/NDJSON files, globs (data/*.parquet), or a table in a DuckDB database.
Every failed assertion prints how many rows fail, a few example rows, and the SQL that proves it.

Usage:
  python3 dq_gate.py profile  <source> [--table T] [--format text|json]
  python3 dq_gate.py suggest  <source> [--table T] > checks.json     # draft assertions from a profile
  python3 dq_gate.py check    <source> --checks checks.json [--table T] [--now 2026-01-31T00:00:00]
                              [--format text|json]

<source> is a file/glob, or a .duckdb file together with --table.
Exit code for `check`: 1 if any assertion with severity "error" fails, else 0 (use it as a CI gate).

Checks file (JSON, or YAML if PyYAML is installed):
{
  "dataset": "orders",
  "checks": [
    {"type": "row_count", "min": 1000},
    {"type": "not_null", "column": "order_id"},
    {"type": "unique", "columns": ["order_id"]},
    {"type": "accepted_values", "column": "status", "values": ["placed", "shipped", "refunded"]},
    {"type": "range", "column": "order_total", "min": 0, "max": 100000},
    {"type": "regex", "column": "email", "pattern": "^[^@]+@[^@]+\\\\.[a-z]+$"},
    {"type": "freshness", "column": "created_at", "max_age_hours": 26},
    {"type": "relationship", "column": "customer_id", "to": "customers.csv", "to_column": "customer_id"},
    {"type": "expression", "name": "total matches items", "where_fails": "order_total < 0 AND status <> 'refunded'"},
    {"type": "null_rate", "column": "coupon_code", "max": 0.95, "severity": "warn"}
  ]
}
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

try:
    import duckdb
except ImportError:  # pragma: no cover
    sys.exit("dq_gate needs DuckDB: pip install duckdb")


def q(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def lit(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


def relation_sql(source: str, table: str | None = None) -> str:
    """A FROM-able SQL expression for a file, glob or DuckDB table."""
    low = source.lower()
    if low.endswith(".duckdb") or low.endswith(".db"):
        if not table:
            raise SystemExit("--table is required with a DuckDB database")
        return f"db.{q(table)}" if "." not in table else "db." + ".".join(q(p) for p in table.split("."))
    if low.endswith(".csv") or low.endswith(".csv.gz") or low.endswith(".tsv"):
        return f"read_csv_auto({lit(source)}, header=true)"
    if low.endswith(".parquet") or ".parquet" in low:
        return f"read_parquet({lit(source)})"
    if low.endswith(".json") or low.endswith(".ndjson") or low.endswith(".jsonl"):
        return f"read_json_auto({lit(source)})"
    return lit(source)  # let DuckDB sniff


def connect(source: str):
    con = duckdb.connect()
    low = source.lower()
    if low.endswith(".duckdb") or low.endswith(".db"):
        con.execute(f"ATTACH {lit(source)} AS db (READ_ONLY)")
    return con


# --------------------------------------------------------------------------- profile

def profile(con, rel: str, top_k: int = 5):
    cols = con.execute(f"DESCRIBE SELECT * FROM {rel}").fetchall()
    n = con.execute(f"SELECT COUNT(*) FROM {rel}").fetchone()[0]
    out = {"rows": n, "columns": []}
    for name, ctype, *_ in cols:
        c = q(name)
        numeric = any(t in ctype.upper() for t in ("INT", "DECIMAL", "DOUBLE", "FLOAT", "REAL", "NUMERIC", "HUGEINT"))
        temporal = any(t in ctype.upper() for t in ("DATE", "TIME"))
        stats = con.execute(
            f"SELECT COUNT(*) - COUNT({c}), COUNT(DISTINCT {c}), MIN({c})::VARCHAR, MAX({c})::VARCHAR"
            + (f", AVG({c})::DOUBLE, STDDEV_SAMP({c})::DOUBLE" if numeric else ", NULL, NULL")
            + (f", SUM(CASE WHEN TRIM({c}::VARCHAR) = '' THEN 1 ELSE 0 END)" if not numeric and not temporal else ", 0")
            + f" FROM {rel}").fetchone()
        nulls, distinct, mn, mx, mean, std, blanks = stats
        top = con.execute(
            f"SELECT {c}::VARCHAR AS v, COUNT(*) AS n FROM {rel} WHERE {c} IS NOT NULL "
            f"GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT {top_k}").fetchall()
        out["columns"].append({
            "name": name, "type": ctype, "nulls": nulls,
            "null_rate": round(nulls / n, 4) if n else 0.0,
            "distinct": distinct, "unique": bool(n) and distinct == n and nulls == 0,
            "min": mn, "max": mx,
            "mean": round(mean, 4) if mean is not None else None,
            "stddev": round(std, 4) if std is not None else None,
            "blank_strings": blanks or 0,
            "top_values": [[v, k] for v, k in top],
        })
    return out


def render_profile(p):
    lines = [f"rows: {p['rows']:,}", "",
             f"{'column':24} {'type':12} {'null%':>7} {'distinct':>9}  {'min':>14}  {'max':>14}  flags"]
    for c in p["columns"]:
        flags = []
        if c["unique"]:
            flags.append("unique")
        if c["null_rate"] == 1:
            flags.append("ALL NULL")
        if c["blank_strings"]:
            flags.append(f"{c['blank_strings']} blank strings")
        if c["distinct"] == 1 and p["rows"] > 1:
            flags.append("constant")
        mn = (c["min"] or "")[:14]
        mx = (c["max"] or "")[:14]
        lines.append(f"{c['name'][:24]:24} {c['type'][:12]:12} {c['null_rate'] * 100:6.1f}% {c['distinct']:>9,}  "
                     f"{mn:>14}  {mx:>14}  {', '.join(flags)}")
    return "\n".join(lines) + "\n"


def suggest(p, dataset: str):
    checks = [{"type": "row_count", "min": max(1, int(p["rows"] * 0.5)), "severity": "error",
               "note": "50% of the profiled row count; tune to your volume"}]
    for c in p["columns"]:
        name, t = c["name"], c["type"].upper()
        if c["nulls"] == 0 and p["rows"]:
            checks.append({"type": "not_null", "column": name})
        if c["unique"] and (name.lower().endswith("id") or name.lower().endswith("_key")):
            checks.append({"type": "unique", "columns": [name]})
        if 0 < c["distinct"] <= 12 and not any(x in t for x in ("DATE", "TIME", "DOUBLE", "DECIMAL", "BOOL")) \
                and c["distinct"] < p["rows"] / 5:
            vals = [v for v, _ in c["top_values"]]
            if len(vals) == c["distinct"]:
                checks.append({"type": "accepted_values", "column": name, "values": vals})
        if any(x in t for x in ("INT", "DECIMAL", "DOUBLE", "FLOAT")) and c["min"] is not None \
                and not name.lower().endswith("id"):
            mn = float(c["min"])
            if mn >= 0:
                checks.append({"type": "range", "column": name, "min": 0, "severity": "error",
                               "note": "observed min >= 0; negative values would be new"})
        if "TIMESTAMP" in t or t == "DATE":
            checks.append({"type": "freshness", "column": name, "max_age_hours": 48, "severity": "warn",
                           "note": "guess: set to your load SLA"})
    return {"dataset": dataset, "generated_from_profile": True, "checks": checks}


# --------------------------------------------------------------------------- checks

def _fail_query(chk: dict, rel: str, now: str):
    t = chk["type"]
    sev = chk.get("severity", "error")
    if t == "not_null":
        c = q(chk["column"])
        return f"SELECT * FROM {rel} WHERE {c} IS NULL", f"{chk['column']} is never NULL", sev
    if t == "unique":
        cols = ", ".join(q(c) for c in chk["columns"])
        return (f"SELECT {cols}, COUNT(*) AS n FROM {rel} GROUP BY {cols} HAVING COUNT(*) > 1",
                f"({', '.join(chk['columns'])}) is unique", sev)
    if t == "accepted_values":
        c = q(chk["column"])
        vals = ", ".join(lit(v) for v in chk["values"])
        return (f"SELECT {c}, COUNT(*) AS n FROM {rel} WHERE {c} IS NOT NULL AND {c}::VARCHAR NOT IN ({vals}) GROUP BY 1",
                f"{chk['column']} in {chk['values']}", sev)
    if t == "range":
        c = q(chk["column"])
        conds = []
        if "min" in chk:
            conds.append(f"{c} < {lit(chk['min'])}")
        if "max" in chk:
            conds.append(f"{c} > {lit(chk['max'])}")
        return (f"SELECT * FROM {rel} WHERE {' OR '.join(conds)}",
                f"{chk['column']} between {chk.get('min', '-inf')} and {chk.get('max', 'inf')}", sev)
    if t == "regex":
        c = q(chk["column"])
        return (f"SELECT * FROM {rel} WHERE {c} IS NOT NULL AND NOT regexp_matches({c}::VARCHAR, {lit(chk['pattern'])})",
                f"{chk['column']} matches /{chk['pattern']}/", sev)
    if t == "freshness":
        c = q(chk["column"])
        h = chk["max_age_hours"]
        return (f"SELECT MAX({c}) AS latest, TIMESTAMP {lit(now)} AS checked_at FROM {rel} "
                f"HAVING MAX({c}) IS NULL OR MAX({c})::TIMESTAMP < TIMESTAMP {lit(now)} - INTERVAL {int(h)} HOUR",
                f"newest {chk['column']} within {h}h of {now}", sev)
    if t == "relationship":
        c = q(chk["column"])
        to = relation_sql(chk["to"], chk.get("to_table"))
        tc = q(chk.get("to_column", chk["column"]))
        return (f"SELECT s.{c}, COUNT(*) AS n FROM {rel} s WHERE s.{c} IS NOT NULL AND NOT EXISTS "
                f"(SELECT 1 FROM {to} t WHERE t.{tc} = s.{c}) GROUP BY 1",
                f"every {chk['column']} exists in {chk['to']}.{chk.get('to_column', chk['column'])}", sev)
    if t == "expression":
        return (f"SELECT * FROM {rel} WHERE {chk['where_fails']}", chk.get("name", chk["where_fails"]), sev)
    if t == "null_rate":
        c = q(chk["column"])
        return (f"SELECT COUNT(*) - COUNT({c}) AS nulls, COUNT(*) AS n, (COUNT(*) - COUNT({c}))::DOUBLE / NULLIF(COUNT(*), 0) AS rate "
                f"FROM {rel} HAVING (COUNT(*) - COUNT({c}))::DOUBLE / NULLIF(COUNT(*), 0) > {float(chk['max'])}",
                f"{chk['column']} null rate <= {chk['max']}", sev)
    if t == "row_count":
        conds = []
        if "min" in chk:
            conds.append(f"COUNT(*) < {int(chk['min'])}")
        if "max" in chk:
            conds.append(f"COUNT(*) > {int(chk['max'])}")
        return (f"SELECT COUNT(*) AS n FROM {rel} HAVING {' OR '.join(conds)}",
                f"row count between {chk.get('min', 0)} and {chk.get('max', 'inf')}", sev)
    raise ValueError(f"unknown check type: {t}")


def run_checks(con, rel: str, spec: dict, now: str, sample: int = 5):
    results = []
    for chk in spec["checks"]:
        try:
            sql, desc, sev = _fail_query(chk, rel, now)
            failing = con.execute(f"SELECT COUNT(*) FROM ({sql})").fetchone()[0]
            cur = con.execute(f"{sql} LIMIT {sample}")
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, [str(v) if v is not None else None for v in r])) for r in cur.fetchall()]
            if chk["type"] in ("unique", "accepted_values", "relationship"):
                failing_rows = con.execute(f"SELECT COALESCE(SUM(n), 0) FROM ({sql})").fetchone()[0]
            elif chk["type"] in ("row_count", "freshness", "null_rate"):
                failing_rows = None
            else:
                failing_rows = failing
            results.append({"check": chk["type"], "expectation": desc, "severity": sev,
                            "status": "pass" if failing == 0 else "fail",
                            "failing_groups": failing, "failing_rows": failing_rows,
                            "examples": rows, "prove": sql + ";"})
        except Exception as e:  # a broken check must not pass silently
            results.append({"check": chk.get("type"), "expectation": json.dumps(chk), "severity": "error",
                            "status": "error", "error": str(e).splitlines()[0], "prove": None})
    return results


def render_results(results, dataset):
    lines = [f"data-quality gate: {dataset}", ""]
    for r in results:
        mark = {"pass": "PASS", "fail": "FAIL" if r["severity"] == "error" else "WARN", "error": "ERROR"}[r["status"]]
        extra = ""
        if r["status"] == "fail":
            if r.get("failing_rows") is not None:
                extra = f"  ({r['failing_rows']:,} rows)"
            elif r["examples"]:
                extra = "  (" + ", ".join(f"{k}={v}" for k, v in r["examples"][0].items()) + ")"
        lines.append(f"{mark:5} {r['check']:16} {r['expectation']}{extra}")
        if r["status"] == "fail":
            for ex in r["examples"][:3]:
                lines.append("        e.g. " + json.dumps(ex)[:160])
            lines.append(f"        prove: {r['prove']}")
        if r["status"] == "error":
            lines.append(f"        check could not run: {r['error']}")
    n_fail = sum(1 for r in results if r["status"] != "pass" and r["severity"] == "error")
    n_warn = sum(1 for r in results if r["status"] == "fail" and r["severity"] != "error")
    lines += ["", f"{len(results)} checks: {len(results) - n_fail - n_warn} passed, {n_fail} failed (error), {n_warn} warnings",
              "GATE: " + ("BLOCK" if n_fail else "PASS")]
    return "\n".join(lines) + "\n"


def load_spec(path: str):
    text = Path(path).read_text()
    if path.endswith((".yml", ".yaml")):
        try:
            import yaml
        except ImportError:
            raise SystemExit("YAML checks need PyYAML (pip install pyyaml), or use JSON")
        return yaml.safe_load(text)
    return json.loads(text)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["profile", "suggest", "check"])
    ap.add_argument("source")
    ap.add_argument("--table")
    ap.add_argument("--checks")
    ap.add_argument("--now", help="reference time for freshness (default: current UTC time)")
    ap.add_argument("--format", choices=["text", "json"], default="text")
    a = ap.parse_args(argv)
    con = connect(a.source)
    rel = relation_sql(a.source, a.table)
    dataset = a.table or Path(a.source).name
    if a.command == "profile":
        p = profile(con, rel)
        print(json.dumps(p, indent=2) if a.format == "json" else render_profile(p), end="" if a.format == "text" else "\n")
        return 0
    if a.command == "suggest":
        print(json.dumps(suggest(profile(con, rel), dataset), indent=2))
        return 0
    if not a.checks:
        ap.error("check needs --checks")
    spec = load_spec(a.checks)
    now = a.now or dt.datetime.now(dt.timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
    results = run_checks(con, rel, spec, now.replace("T", " "))
    if a.format == "json":
        print(json.dumps({"dataset": spec.get("dataset", dataset), "results": results}, indent=2))
    else:
        sys.stdout.write(render_results(results, spec.get("dataset", dataset)))
    return 1 if any(r["status"] != "pass" and r["severity"] == "error" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
