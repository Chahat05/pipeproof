---
name: dbt-model-reviewer
description: Review dbt models and schema YAML for data-correctness risks without running dbt - incremental models without unique_key or is_incremental filter, marts with no grain (unique + not_null) test, refs to missing models, hard-coded relations, marts reading sources directly, stale documented columns, plus fan-out/NULL/sargability checks on the Jinja-stripped SQL. Use when reviewing a dbt PR, auditing a dbt project, writing or changing a dbt model, or when a dbt model produces duplicates or wrong totals.
license: MIT
metadata:
  version: "0.1.0"
---

# dbt-model-reviewer

## Workflow

`<skill-dir>` is this skill's base directory.

1. Run the static review on the project (or only the models in the PR):
   ```bash
   python3 <skill-dir>/scripts/dbt_review.py path/to/dbt_project
   python3 <skill-dir>/scripts/dbt_review.py path/to/dbt_project --models fct_orders,dim_customers
   ```
   It reads `models/**/*.sql` and `*.yml` directly (no dbt install, no warehouse). If the sibling
   `sql-reviewer` skill is installed, it also runs those SQL rules on each model with `ref()`/`source()`
   rendered to plain names. Exit code 1 = HIGH findings.
2. If dbt is available, confirm with real artefacts: `dbt parse` (catches DBT001), `dbt compile -s <model>`
   and read `target/compiled/...` for the exact SQL, `dbt test -s <model>` for current test status.
   If the warehouse is reachable, prove grain issues with a duplicate count on the model's key.
3. Review what the script cannot judge: is the model's grain stated in its description? does the
   incremental watermark column actually increase monotonically? are tests meaningful (accepted_values
   lists current)? is `on_schema_change` set for incremental models that will gain columns?
4. Report findings by severity, each with file:line, the risk in one sentence, and the exact change
   (SQL/YAML diff). Offer the test-writer subagent to add missing grain tests.

## What each rule means

See [references/rules.md](references/rules.md) (DBT001-DBT011, plus how the SQL rules are applied).

## Example

`examples/jaffle/` is a small project with planted problems; `examples/review.output.txt` is the real
output (5 high, 5 medium, 1 low): incremental without unique_key, no grain test, an order_items fan-out
inflating `gross_revenue`, a LEFT JOIN filtered in WHERE, a ref to a missing model, a hard-coded
`analytics.prod.dim_customers`, a stale documented column, `>` watermark.
