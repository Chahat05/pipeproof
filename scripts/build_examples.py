#!/usr/bin/env python3
"""Regenerate every skill's example inputs (small, synthetic) and record the real output of each script.

  python3 scripts/build_examples.py

Writes skills/<skill>/examples/* . Outputs are produced by actually running the scripts, so the
examples in the README and SKILL.md files always match the code.
"""
from __future__ import annotations

import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests" / "fixtures"))
import make_fixtures as mf  # noqa: E402

PY = sys.executable


def run(args, cwd, out_file=None, env=None):
    p = subprocess.run([PY] + args, cwd=cwd, capture_output=True, text=True, env={**os.environ, **(env or {})})
    text = p.stdout + (f"\n[exit code {p.returncode}]\n")
    if out_file:
        Path(out_file).write_text(text)
    return p


def head_csv(src, dst, keep_rows=None, n=150):
    with open(src) as f:
        rows = list(csv.reader(f))
    header, body = rows[0], rows[1:]
    chosen = body[:n]
    if keep_rows:
        chosen += [r for r in body[n:] if keep_rows(r)]
    with open(dst, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(chosen)


def main():
    tmp = Path(tempfile.mkdtemp())
    p = mf.build(tmp)
    db = mf.build_duckdb(tmp)
    qh = mf.build_query_history(tmp)
    S = ROOT / "skills"

    # data-quality-gate
    ex = S / "data-quality-gate" / "examples"
    with open(p["orders_clean"]) as f:
        clean = {r[0]: r for r in csv.reader(f)}
    with open(p["orders"]) as f:
        ids = [r[0] for r in csv.reader(f)]
    dup_ids = {i for i in ids if ids.count(i) > 1}
    head_csv(p["orders"], ex / "orders.csv",
             keep_rows=lambda r: clean.get(r[0]) != r or r[0] in dup_ids)
    shutil.copy(p["customers"], ex / "customers.csv")
    run(["../scripts/dq_gate.py", "profile", "orders.csv"], ex, ex / "profile.output.txt")
    run(["../scripts/dq_gate.py", "check", "orders.csv", "--checks", "checks.json", "--now", "2026-04-01T00:00:00"],
        ex, ex / "check.output.txt")

    # schema-drift-check
    ex = S / "schema-drift-check" / "examples"
    head_csv(p["orders_clean"], ex / "orders_2026-03-01.csv", n=120)
    head_csv(p["orders_v2"], ex / "orders_2026-03-02.csv", n=120)
    run(["../scripts/schema_drift.py", "snapshot", "orders_2026-03-01.csv"], ex, None)
    snap = subprocess.run([PY, "../scripts/schema_drift.py", "snapshot", "orders_2026-03-01.csv"], cwd=ex,
                          capture_output=True, text=True).stdout
    (ex / "orders.contract.json").write_text(snap)
    run(["../scripts/schema_drift.py", "diff", "orders.contract.json", "orders_2026-03-02.csv"], ex,
        ex / "diff-contract.output.txt")
    run(["../scripts/schema_drift.py", "diff", "orders_2026-03-01.csv", "orders_2026-03-02.csv", "--stats"], ex,
        ex / "diff-stats.output.txt")

    # phi-safe-handling
    ex = S / "phi-safe-handling" / "examples"
    shutil.copy(p["patients"], ex / "patients_synthetic.csv")
    run(["../scripts/phi_scan.py", "scan", "patients_synthetic.csv"], ex, ex / "scan.output.txt")
    run(["../scripts/phi_scan.py", "redact", "patients_synthetic.csv", "-o", "patients_synthetic.redacted.csv",
         "--ref-year", "2026"], ex, ex / "redact.output.txt", env={"PHI_SALT": "example-salt-do-not-reuse"})
    run(["../scripts/phi_scan.py", "scan", "patients_synthetic.redacted.csv"], ex, ex / "rescan.output.txt")

    # migration-reconcile
    ex = S / "migration-reconcile" / "examples"
    with open(p["orders"]) as f:
        rows = list(csv.reader(f))
    keep = {str(i) for i in range(1, 301)} | {r[0] for r in rows[1:] if clean.get(r[0]) != r} | dup_ids
    with open(ex / "legacy_orders.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(rows[0])
        w.writerows(v for k, v in clean.items() if k in keep)
    with open(ex / "migrated_orders.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(rows[0])
        w.writerows(r for r in rows[1:] if r[0] in keep and r[0] != "1")  # order 1 never migrated
    run(["../scripts/quick_reconcile.py", "--source", "legacy_orders.csv", "--target", "migrated_orders.csv",
         "--key", "order_id", "--tolerance", "0.005"], ex, ex / "reconcile.output.txt")

    # snowflake-cost-check
    ex = S / "snowflake-cost-check" / "examples"
    shutil.copy(qh, ex / "query_history_synthetic.csv")
    run(["../scripts/cost_check.py", "query_history_synthetic.csv"], ex, ex / "cost_check.output.txt")

    # sql-reviewer
    ex = S / "sql-reviewer" / "examples"
    run(["../scripts/sql_review.py", "revenue_by_month.sql"], ex, ex / "review.output.txt")
    run(["../scripts/sql_review.py", "revenue_by_month.fixed.sql"], ex, ex / "review-fixed.output.txt")
    import duckdb
    con = duckdb.connect(str(db), read_only=True)
    bad = (ex / "revenue_by_month.sql").read_text().strip().rstrip(";")
    good = (ex / "revenue_by_month.fixed.sql").read_text().strip().rstrip(";")
    only_notin = bad.replace("WHERE o.order_id NOT IN (SELECT r.order_id FROM refunds r)",
                             "WHERE NOT EXISTS (SELECT 1 FROM refunds r WHERE r.order_id = o.order_id)")
    rb = con.execute(bad).fetchall()
    rn = con.execute(only_notin + " ORDER BY 1").fetchall()
    rg = con.execute(good + " ORDER BY 1").fetchall()
    fan = json.loads(subprocess.run([PY, "../scripts/sql_review.py", "revenue_by_month.sql", "--format", "json"],
                                    cwd=ex, capture_output=True, text=True).stdout)
    prove = next(f["prove"] for f in fan if f["rule"] == "SR001").replace("WITH paid AS ( SELECT", "WITH paid AS ( SELECT").replace(
        "NOT IN (SELECT r.order_id FROM refunds r)", "NOT IN (SELECT r.order_id FROM refunds r WHERE r.order_id IS NOT NULL)")
    dup = con.execute(f"SELECT COUNT(*), MAX(rows_per_key) FROM ({prove.rstrip(';').replace(' LIMIT 10', '')})").fetchone()
    tb = sum(r[2] for r in rn)
    tg = sum(r[2] for r in rg)
    n_o, n_c, n_i, n_r = (con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                          for t in ("orders", "customers", "order_items", "refunds"))
    lines = ["# sql-reviewer example: a real run on the bundled synthetic shop data", "",
             f"Data: `tests/fixtures/make_fixtures.py` ({n_o:,} orders, {n_c:,} customers, {n_i:,} order items, {n_r} refunds",
             "of which one has a NULL order_id). Numbers below are produced by `scripts/build_examples.py`.", "",
             "| query | rows returned | EMEA revenue Jan-Mar 2026 | EMEA orders |", "|---|---:|---:|---:|",
             f"| `revenue_by_month.sql` (as written) | {len(rb)} | - | - |",
             f"| same, with only the NOT IN fixed | {len(rn)} | {tb:,.2f} | {sum(r[3] for r in rn):,} |",
             f"| `revenue_by_month.fixed.sql` | {len(rg)} | {tg:,.2f} | {sum(r[3] for r in rg):,} |", "",
             f"- The NOT IN bug (SR002) empties the whole report: one NULL in `refunds.order_id` makes every `NOT IN` UNKNOWN.",
             f"- The fan-out (SR001) then inflates revenue {tb / tg:.2f}x: the proof query finds {dup[0]:,} orders repeated "
             f"up to {dup[1]} times after joining order_items.",
             "- The LEFT JOIN + WHERE (SR004) and YEAR() filter (SR005) do not change these totals on this data; they change",
             "  semantics (silent inner join) and cost (no partition pruning) respectively.", "",
             "Review output: [review.output.txt](review.output.txt)"]
    (ex / "README.md").write_text("\n".join(lines) + "\n")

    # pipeline-debugger
    ex = S / "pipeline-debugger" / "examples"
    run(["../scripts/triage_log.py", "airflow_keyerror.log", "--code-root", "src"], ex, ex / "airflow_keyerror.output.txt")
    run(["../scripts/triage_log.py", "spark_oom.log"], ex, ex / "spark_oom.output.txt")
    run(["../scripts/triage_log.py", "dbt_run.log"], ex, ex / "dbt_run.output.txt")

    # dbt-model-reviewer
    ex = S / "dbt-model-reviewer" / "examples"
    run(["../scripts/dbt_review.py", "jaffle"], ex, ex / "review.output.txt")

    shutil.rmtree(tmp, ignore_errors=True)
    print("examples rebuilt")


if __name__ == "__main__":
    main()
