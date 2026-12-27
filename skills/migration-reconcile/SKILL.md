---
name: migration-reconcile
description: Reconcile data between a legacy source and a migrated target (warehouse migration, re-platforming, pipeline rewrite, backfill) with evidence - row counts, duplicate and missing keys, per-column value mismatches on matched keys, numeric checksums, schema differences - every number backed by a re-runnable SQL query, plus a list of what could not be verified. Use when the user asks to validate, reconcile, diff or sign off a migration or two versions of a table, or asks why migrated numbers do not match.
license: MIT
compatibility: Requires Python 3.10+ and DuckDB. For multi-table warehouse migrations use parity (github.com/Chahat05/parity).
metadata:
  version: "0.1.0"
---

# migration-reconcile

Two tools, one discipline: **no SQL, no finding**, and always say what was not checked.

- **One table, right now** -> `scripts/quick_reconcile.py` (bundled, DuckDB, zero setup).
- **A whole warehouse migration** (many tables, root-cause diagnosis such as truncation, timezone shift,
  re-mapped codes, swapped columns; a sign-off report; an MCP server; a skeptic subagent) ->
  [parity](https://github.com/Chahat05/parity):
  ```bash
  uvx --from git+https://github.com/Chahat05/parity parity demo        # see it on a synthetic hospital warehouse
  parity check --source legacy.duckdb --target migrated.duckdb --out parity-out --fail-on high
  ```

## Workflow (single table)

`<skill-dir>` is this skill's base directory.

1. Agree the **business key** with the user (never guess: a wrong key turns every row into a mismatch).
   Export both sides to Parquet/CSV or a DuckDB file if they live in different systems.
2. Run:
   ```bash
   python3 <skill-dir>/scripts/quick_reconcile.py --source legacy.parquet --target migrated.parquet \
       --key order_id [--key line_no] [--tolerance 0.005] [--format json]
   ```
   Checks: row counts, duplicate keys per side, keys missing/extra, schema (columns, types), value
   mismatches per shared column on matched keys (numeric tolerance optional), SUM fingerprints of
   numeric non-key columns. Every check prints a standalone `prove:` SQL the user can re-run.
3. Diagnose each FAIL from its examples before reporting a cause: e.g. `500.97 -> -500.97` is a sign
   flip, `'shipped' -> 'SHIPPED '` is case/whitespace, `NULL` vs value is a dropped or orphaned key.
   If you cannot tell the cause from the evidence, report the symptom, not a guess.
4. Report: verdict (RECONCILES / DOES NOT RECONCILE), FAILs with counts, examples and prove SQL,
   then **Could not verify** (columns only on one side, business transformations, tables not compared).
   Hand the findings to the `skeptic-reviewer` subagent before presenting a sign-off.

## Rules

- Read-only. Never "fix" the target while reconciling.
- Matching row counts prove almost nothing; say so if the user relies on them.
- Floating-point sums differ in the last digits across engines; use `--tolerance` and say you did.

## Example

`examples/legacy_orders.csv` vs `examples/migrated_orders.csv` -> `examples/reconcile.output.txt`:
1 order never migrated, 3 duplicated, 17 customer_id changes (NULLs + orphans), 7 status case/space
changes, 4 sign flips, 9 broken emails.
