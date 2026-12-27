---
name: data-quality-gate
description: Profile a dataset and enforce data-quality assertions (not_null, unique, accepted_values, range, regex, freshness, foreign-key relationship, custom SQL, null-rate, row count) with DuckDB, as a pass/block gate with failing rows and proof SQL. Use when the user asks to validate, profile or sanity-check a CSV/Parquet/JSON file or DuckDB table, to write data tests for a new source, before loading or publishing data, or when numbers look off and you need to know what is wrong with the data.
license: MIT
compatibility: Requires Python 3.10+ and DuckDB (pip install duckdb). Runs locally; no warehouse connection.
metadata:
  version: "0.1.0"
---

# data-quality-gate

Measure the data before you reason about it. Every claim about the data cites a check result.

## Workflow

`<skill-dir>` is this skill's base directory.

1. **Profile** to see what the data actually is (types, null %, distinct counts, min/max, blank strings):
   ```bash
   python3 <skill-dir>/scripts/dq_gate.py profile data/orders.parquet
   python3 <skill-dir>/scripts/dq_gate.py profile warehouse.duckdb --table orders
   ```
2. **Draft assertions** from the profile, then edit them with the user's business rules:
   ```bash
   python3 <skill-dir>/scripts/dq_gate.py suggest data/orders.parquet > checks.json
   ```
   `suggest` only encodes what the sample shows (e.g. "no NULLs today"). Ask the user which of those are
   real rules, and add the ones a profile cannot see (valid ranges, allowed statuses, the grain, FKs, SLA).
3. **Run the gate**:
   ```bash
   python3 <skill-dir>/scripts/dq_gate.py check data/orders.parquet --checks checks.json
   python3 <skill-dir>/scripts/dq_gate.py check ... --format json      # machine-readable
   ```
   Exit code 1 = at least one `error`-severity check failed (BLOCK). `"severity": "warn"` reports without blocking.
   Freshness uses the current UTC time unless `--now` is given (use it for reproducible runs).
4. **Report**: list FAIL checks first with the failing row count, 1-3 example rows and the `prove` SQL.
   For each, say what it means for the user's pipeline (e.g. "12 orders will drop out of the customer join").
   Do not "fix" data silently; propose a fix (quarantine, upstream ticket, coercion) and let the user choose.

## Check types

See [references/checks.md](references/checks.md) for every check's fields and the SQL it generates.
YAML check files work if PyYAML is installed; JSON always works.

## Rules

- Never sample-and-guess when you can count: the gate counts over the whole dataset.
- A check that errors (bad column name, bad regex) is reported as ERROR and blocks; it never passes silently.
- Keep checks.json next to the pipeline code and run it in CI (exit code) so the gate runs on every load.

## Example

`examples/orders.csv` + `examples/checks.json` -> `examples/check.output.txt`: 6 of 9 checks fail on
planted defects (3 duplicate order_ids, 12 NULL customer_ids, 7 `'SHIPPED '` statuses, 4 negative totals,
9 malformed emails, 5 orphan customer_ids).
