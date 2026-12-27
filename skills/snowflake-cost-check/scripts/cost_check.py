#!/usr/bin/env python3
"""cost_check.py - find the expensive anti-patterns in a Snowflake QUERY_HISTORY export.

Offline: reads a CSV / Parquet / JSON export of SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY (see
references/extract_query_history.sql). Nothing connects to Snowflake.

Usage:
  python3 cost_check.py query_history.csv [--price-per-credit 3.0] [--top 10] [--format text|json]

Credits are an ATTRIBUTED ESTIMATE: execution time x the warehouse size's credits/hour. Real billing is
per warehouse-second while running (60 s minimum per resume), so idle time, auto-suspend settings and
concurrency sharing make the real bill differ. Use it to rank problems, not to forecast the invoice.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import statistics
import sys
from collections import defaultdict

try:
    import duckdb
except ImportError:  # pragma: no cover
    sys.exit("cost_check needs DuckDB: pip install duckdb")

# standard warehouse credits per hour
CREDITS_PER_HOUR = {"X-SMALL": 1, "XSMALL": 1, "SMALL": 2, "MEDIUM": 4, "LARGE": 8, "X-LARGE": 16, "XLARGE": 16,
                    "2X-LARGE": 32, "XXLARGE": 32, "3X-LARGE": 64, "XXXLARGE": 64, "4X-LARGE": 128,
                    "5X-LARGE": 256, "6X-LARGE": 512}
SIZE_RANK = {k: i for i, k in enumerate(["X-SMALL", "SMALL", "MEDIUM", "LARGE", "X-LARGE", "2X-LARGE",
                                         "3X-LARGE", "4X-LARGE", "5X-LARGE", "6X-LARGE"])}
GB = 1024 ** 3


def lit(s):
    return "'" + str(s).replace("'", "''") + "'"


def load(path):
    low = path.lower()
    reader = (f"read_csv_auto({lit(path)}, header=true)" if low.endswith((".csv", ".csv.gz")) else
              f"read_parquet({lit(path)})" if ".parquet" in low else f"read_json_auto({lit(path)})")
    cur = duckdb.connect().execute(f"SELECT * FROM {reader}")
    cols = [d[0].upper() for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def num(v, default=0.0):
    try:
        return float(v) if v is not None and v != "" else default
    except (TypeError, ValueError):
        return default


def norm_size(s):
    s = (s or "").upper().replace(" ", "")
    s = {"XSMALL": "X-SMALL", "XLARGE": "X-LARGE", "XXLARGE": "2X-LARGE", "XXXLARGE": "3X-LARGE"}.get(s, s)
    return s


def normalize_sql(text: str) -> str:
    t = re.sub(r"--[^\n]*|/\*.*?\*/", " ", text or "", flags=re.S)
    t = re.sub(r"'(?:[^']|'')*'", "?", t)
    t = re.sub(r"\b\d+(?:\.\d+)?\b", "?", t)
    return re.sub(r"\s+", " ", t).strip().lower()


def pattern_key(r):
    h = r.get("QUERY_PARAMETERIZED_HASH")
    if h:
        return str(h)
    return hashlib.sha1(normalize_sql(r.get("QUERY_TEXT", "")).encode()).hexdigest()[:16]


def credits(r):
    size = norm_size(r.get("WAREHOUSE_SIZE"))
    return num(r.get("EXECUTION_TIME")) / 3_600_000 * CREDITS_PER_HOUR.get(size, 0)


def analyze(rows, price=3.0, top=10):
    for r in rows:
        r["_credits"] = credits(r)
        r["_key"] = pattern_key(r)
        r["_size"] = norm_size(r.get("WAREHOUSE_SIZE"))
    total = sum(r["_credits"] for r in rows)
    groups = defaultdict(list)
    for r in rows:
        groups[r["_key"]].append(r)

    def sample_text(rs):
        t = re.sub(r"\s+", " ", rs[0].get("QUERY_TEXT") or "").strip()
        return t[:140] + ("..." if len(t) > 140 else "")

    findings = []

    def add(rule, severity, title, rs, why, fix, evidence):
        cr = sum(r["_credits"] for r in rs)
        findings.append({"rule": rule, "severity": severity, "title": title, "queries": len(rs),
                         "est_credits": round(cr, 2), "est_cost": round(cr * price, 2),
                         "warehouses": sorted({r.get("WAREHOUSE_NAME") or "?" for r in rs}),
                         "example_query_id": rs[0].get("QUERY_ID"), "sample_sql": sample_text(rs),
                         "why": why, "fix": fix, "evidence": evidence})

    for key, rs in groups.items():
        # CC001 poor pruning on big tables
        bad = [r for r in rs if num(r.get("PARTITIONS_TOTAL")) >= 100
               and num(r.get("PARTITIONS_SCANNED")) / max(1.0, num(r.get("PARTITIONS_TOTAL"))) >= 0.8
               and num(r.get("BYTES_SCANNED")) >= GB]
        if bad:
            p = statistics.median(num(r["PARTITIONS_SCANNED"]) / num(r["PARTITIONS_TOTAL"]) for r in bad)
            nowhere = " where " not in f" {normalize_sql(rs[0].get('QUERY_TEXT'))} "
            nonsarg = re.search(r"where[^;]*\b(date|to_date|year|month|date_trunc|to_char|upper|lower|cast|trunc)\s*\(", normalize_sql(rs[0].get("QUERY_TEXT")))
            add("CC001", "high", "Full scans: partition pruning not working", bad,
                f"Median {p:.0%} of micro-partitions scanned ({statistics.median(num(r['BYTES_SCANNED']) for r in bad) / GB:.1f} GB per run)."
                + (" The WHERE clause wraps a column in a function, which defeats pruning." if nonsarg else "")
                + (" The query has no WHERE filter at all." if nowhere else ""),
                "Filter on the bare column the table is naturally ordered/clustered by (e.g. event_ts >= x AND event_ts < y, "
                "not DATE(event_ts) = x); if no such filter exists, consider a clustering key or a pre-aggregated table.",
                f"PARTITIONS_SCANNED/PARTITIONS_TOTAL median {p:.2f} over {len(bad)} runs")
        # CC002 remote spill
        rem = [r for r in rs if num(r.get("BYTES_SPILLED_TO_REMOTE_STORAGE")) > 0]
        if rem:
            add("CC002", "high", "Spilling to remote storage", rem,
                f"{sum(num(r['BYTES_SPILLED_TO_REMOTE_STORAGE']) for r in rem) / GB:.1f} GB spilled to remote storage: "
                "the operation's working set did not fit in warehouse memory or local disk; these queries run many times slower.",
                "First look for an exploding join or a huge GROUP BY/ORDER BY/window (check join keys and filter earlier); "
                "if the query is right, run it on a larger warehouse, which often costs less in total because it finishes faster.",
                "BYTES_SPILLED_TO_REMOTE_STORAGE > 0")
        loc = [r for r in rs if num(r.get("BYTES_SPILLED_TO_LOCAL_STORAGE")) >= 5 * GB and r not in rem]
        if loc:
            add("CC003", "medium", "Heavy local spill", loc,
                f"{sum(num(r['BYTES_SPILLED_TO_LOCAL_STORAGE']) for r in loc) / GB:.1f} GB spilled to local disk.",
                "Reduce the data before the join/sort (filter, pre-aggregate, select fewer columns), or size up.",
                "BYTES_SPILLED_TO_LOCAL_STORAGE >= 5 GB")
        # CC005 repeated identical queries
        exact = defaultdict(list)
        for r in rs:
            exact[re.sub(r"\s+", " ", (r.get("QUERY_TEXT") or "").strip())].append(r)
        same = max(exact.values(), key=len) if exact else []
        if len(same) >= 20:
            rs_same = same
            cache = statistics.median(num(r.get("PERCENTAGE_SCANNED_FROM_CACHE")) for r in rs_same)
            if statistics.median(num(r.get("EXECUTION_TIME")) for r in rs_same) >= 1000:
                rs = rs_same
                add("CC005", "medium", "Same query re-run many times", rs,
                    f"{len(rs)} runs of the same query pattern; median warehouse cache hit {cache:.0%}. "
                    "Results are recomputed each time (result cache is skipped when the data changed, the SQL text differs, "
                    "or it uses functions like CURRENT_TIMESTAMP()).",
                    "Materialize it (table/dynamic table/materialized view refreshed on the data's schedule), remove "
                    "non-deterministic functions so the result cache applies, or lower the dashboard refresh rate.",
                    f"{len(rs)} executions of byte-identical SQL text")
        # CC006 select * on large scans
        star = [r for r in rs if re.match(r"\s*select\s+\*", normalize_sql(r.get("QUERY_TEXT")))
                and num(r.get("BYTES_SCANNED")) >= GB]
        if star:
            add("CC006", "low", "SELECT * on large tables", star,
                "Snowflake is columnar: SELECT * reads every column's micro-partition data.",
                "Select only the needed columns.", "query text starts with SELECT * and BYTES_SCANNED >= 1 GB")
        # CC008 failed long queries
        failed = [r for r in rs if str(r.get("EXECUTION_STATUS", "")).upper().startswith("FAIL")
                  and num(r.get("EXECUTION_TIME")) >= 60_000]
        if failed:
            add("CC008", "medium", "Long-running queries that failed", failed,
                f"{len(failed)} runs failed after a median {statistics.median(num(r['EXECUTION_TIME']) for r in failed) / 60000:.1f} min; "
                "the compute is billed and the work is lost (often retried).",
                "Fix the error (see ERROR_MESSAGE) and fail fast: validate inputs before the heavy step; set "
                "STATEMENT_TIMEOUT_IN_SECONDS on the warehouse.", "EXECUTION_STATUS = FAIL and EXECUTION_TIME >= 60 s")
        # CC010 big sorts with no limit
        sorts = [r for r in rs if re.search(r"order by", normalize_sql(r.get("QUERY_TEXT")))
                 and not re.search(r"\blimit\b|\btop\b", normalize_sql(r.get("QUERY_TEXT")))
                 and num(r.get("ROWS_PRODUCED")) >= 1_000_000]
        if sorts:
            add("CC010", "low", "Sorting millions of output rows", sorts,
                "ORDER BY on a multi-million-row result with no LIMIT: the sort is paid for and rarely needed by the consumer.",
                "Drop the ORDER BY (sort in the BI tool) or add a LIMIT.", "ORDER BY without LIMIT, ROWS_PRODUCED >= 1M")

    # warehouse-level: queueing and oversizing
    by_wh = defaultdict(list)
    for r in rows:
        by_wh[r.get("WAREHOUSE_NAME") or "?"].append(r)
    for wh, rs in by_wh.items():
        queued = [r for r in rs if num(r.get("QUEUED_OVERLOAD_TIME")) >= 30_000
                  or num(r.get("QUEUED_OVERLOAD_TIME")) > 0.2 * max(1.0, num(r.get("TOTAL_ELAPSED_TIME")))]
        if len(queued) >= 5:
            add("CC004", "medium", f"Queries queueing on {wh}", queued,
                f"{len(queued)} queries waited a median {statistics.median(num(r['QUEUED_OVERLOAD_TIME']) for r in queued) / 1000:.0f} s "
                "for a free slot (QUEUED_OVERLOAD_TIME): the warehouse is saturated by concurrency.",
                "Use a multi-cluster warehouse (scaling policy STANDARD) for concurrency, or move ETL and BI to separate "
                "warehouses; sizing up helps only if individual queries are slow.", "QUEUED_OVERLOAD_TIME >= 30 s")
        sizes = {r["_size"] for r in rs}
        big = [r for r in rs if SIZE_RANK.get(r["_size"], -1) >= SIZE_RANK["LARGE"]]
        if len(big) >= 10:
            med_b = statistics.median(num(r.get("BYTES_SCANNED")) for r in big)
            med_t = statistics.median(num(r.get("EXECUTION_TIME")) for r in big)
            if med_b < GB and med_t < 10_000 and not any(num(r.get("BYTES_SPILLED_TO_LOCAL_STORAGE")) > 0 for r in big):
                add("CC007", "medium", f"{wh} is oversized for its workload", big,
                    f"{len(big)} queries on {'/'.join(sorted(sizes))}: median {med_b / 1024 ** 2:.0f} MB scanned and "
                    f"{med_t / 1000:.1f} s execution, no spill. Each size step doubles credits/hour.",
                    "Try one or two sizes smaller and compare run times for a week; also check AUTO_SUSPEND (60 s is "
                    "usually enough for BI warehouses).", "median BYTES_SCANNED < 1 GB and EXECUTION_TIME < 10 s on LARGE+")

    sev = {"high": 0, "medium": 1, "low": 2}
    findings.sort(key=lambda f: (sev[f["severity"]], -f["est_credits"]))
    top_patterns = sorted(groups.values(), key=lambda rs: -sum(r["_credits"] for r in rs))[:top]
    return {
        "queries": len(rows), "window": [str(min((r.get("START_TIME") for r in rows if r.get("START_TIME")), default="")),
                                         str(max((r.get("START_TIME") for r in rows if r.get("START_TIME")), default=""))],
        "est_total_credits": round(total, 2), "price_per_credit": price,
        "findings": findings,
        "top_patterns": [{"runs": len(rs), "est_credits": round(sum(r["_credits"] for r in rs), 2),
                          "share": round(sum(r["_credits"] for r in rs) / total, 3) if total else 0,
                          "warehouse": rs[0].get("WAREHOUSE_NAME"), "sample_sql": sample_text(rs)} for rs in top_patterns],
    }


def render(a):
    out = [f"Snowflake cost check: {a['queries']:,} queries, {a['window'][0]} -> {a['window'][1]}",
           f"attributed compute: ~{a['est_total_credits']:,} credits (~${a['est_total_credits'] * a['price_per_credit']:,.0f} "
           f"at ${a['price_per_credit']}/credit; estimate, see --help)", ""]
    for f in a["findings"]:
        out += [f"{f['severity'].upper():6} {f['rule']} {f['title']}  [{f['queries']} queries, ~{f['est_credits']} credits, {', '.join(f['warehouses'])}]",
                f"  why: {f['why']}", f"  fix: {f['fix']}", f"  evidence: {f['evidence']}; e.g. query_id {f['example_query_id']}",
                f"  sql: {f['sample_sql']}", ""]
    if not a["findings"]:
        out.append("No anti-patterns matched.")
    out.append("Top query patterns by attributed credits:")
    for p in a["top_patterns"]:
        out.append(f"  {p['share']:6.1%}  {p['est_credits']:>8} cr  {p['runs']:>5} runs  {p['warehouse']}: {p['sample_sql'][:90]}")
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("export")
    ap.add_argument("--price-per-credit", type=float, default=3.0)
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--format", choices=["text", "json"], default="text")
    a = ap.parse_args(argv)
    res = analyze(load(a.export), a.price_per_credit, a.top)
    print(json.dumps(res, indent=2, default=str) if a.format == "json" else render(res), end="" if a.format == "text" else "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
