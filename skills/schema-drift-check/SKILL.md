---
name: schema-drift-check
description: Detect schema drift between two versions of a dataset (CSV, Parquet, JSON, DuckDB table) or between today's file and a saved contract - removed/renamed columns, type changes classified as breaking vs safe widening, case changes, column reordering, new categorical values, null-rate and cardinality shifts. Use when an upstream feed or API changed, a pipeline broke with KeyError / invalid identifier, before promoting a new source version, or to freeze a schema contract for CI.
license: MIT
compatibility: Requires Python 3.10+ and DuckDB (pip install duckdb).
metadata:
  version: "0.1.0"
---

# schema-drift-check

## Workflow

`<skill-dir>` is this skill's base directory.

1. **Freeze a contract** from a known-good file (commit it next to the pipeline):
   ```bash
   python3 <skill-dir>/scripts/schema_drift.py snapshot good/orders.parquet > contracts/orders.json
   python3 <skill-dir>/scripts/schema_drift.py snapshot good/orders.parquet --stats > contracts/orders.json  # + null rates, values
   ```
2. **Diff** a new delivery against the contract or the previous file:
   ```bash
   python3 <skill-dir>/scripts/schema_drift.py diff contracts/orders.json incoming/orders.parquet
   python3 <skill-dir>/scripts/schema_drift.py diff yesterday.csv today.csv --stats      # value-level drift too
   ```
   Exit code 2 = BREAKING (block the load), 1 = RISKY (review), 0 = OK.
3. For each change, find who reads the affected column before calling it harmless: grep the repo
   (`grep -rn "customer_id" models/ dags/`), dbt `ref` consumers, dashboards the user names.
4. Report: BREAKING first, each with the downstream readers you found and a concrete action
   (map the rename, cast explicitly, ask the producer, update the contract). A possible rename is a
   hypothesis until the producer or the data confirms it: compare a few values of the old and new
   column on matching keys.

## Classification

| change | severity |
|---|---|
| column removed, likely rename | BREAKING |
| type narrowed (BIGINT->INT, DECIMAL scale down), VARCHAR->number/date, TIMESTAMP->DATE | BREAKING |
| type widened (INT->BIGINT, FLOAT->DOUBLE) | SAFE |
| number/date -> VARCHAR, DATE -> TIMESTAMP, case-only rename, column order changed | RISKY |
| new values in a low-cardinality text column, null-rate jump >= 5 pts, cardinality shift (`--stats`) | RISKY |
| column added | SAFE (breaks only SELECT * / positional inserts) |

## Example

`examples/orders_2026-03-01.csv` vs `examples/orders_2026-03-02.csv` -> `examples/diff-stats.output.txt`:
`customer_id` renamed to `cust_id`, `created_at` TIMESTAMP -> DATE, statuses upper-cased, a `channel`
column added. `examples/diff-contract.output.txt` shows the same new file against the frozen contract.
