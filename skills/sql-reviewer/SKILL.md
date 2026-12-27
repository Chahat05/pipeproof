---
name: sql-reviewer
description: Review SQL for the bugs that silently return wrong numbers - fan-out joins that inflate SUM/COUNT, NOT IN with NULLs, "= NULL", LEFT JOINs turned into INNER JOINs by a WHERE filter, non-sargable filters that kill partition pruning, BETWEEN on timestamps, comma joins. Use when writing, reviewing or debugging a SQL query, dbt model, view or report whose totals look wrong, before merging SQL, or when the user asks "is this query right?". Works for Snowflake, BigQuery, Postgres, DuckDB, Spark SQL.
license: MIT
metadata:
  version: "0.1.0"
---

# sql-reviewer

Static review first, then **prove** each serious finding on real data. A finding you cannot prove is a
hypothesis; say so.

## Workflow

1. Save the SQL to a file (or pipe it) and run the checker. `<skill-dir>` is this skill's base directory.
   ```bash
   python3 <skill-dir>/scripts/sql_review.py path/to/query.sql            # or a directory of .sql files
   python3 <skill-dir>/scripts/sql_review.py query.sql --format json      # for further processing
   python3 <skill-dir>/scripts/sql_review.py query.sql --schema keys.json # exact fan-out detection
   ```
   `keys.json` maps tables to their unique keys: `{"orders": ["order_id"], "order_items": ["order_item_id"]}`.
   Without it, fan-out detection uses naming heuristics (a join on `<other>_id` is assumed one-to-many).
   Exit code 1 means at least one HIGH finding (`--fail-on medium|low|never` to change).

2. For every HIGH finding that has a `prove:` query, run it against the user's warehouse (read-only)
   if you have access. Report the result: e.g. "fan-out confirmed: 1,312 orders appear 2-4 times after
   the join". If you cannot run it, hand the query to the user and mark the finding *unconfirmed*.

3. Apply your own review on top. The script is pattern-based; read the query for what it cannot see:
   - the intended grain of the result (one row per what?) vs the grain after each join
   - filters on the wrong side of an outer join, double counting across UNION branches
   - time zones (`created_at` in UTC vs reporting in local time), late-arriving rows
   - division with integer types, COUNT(col) vs COUNT(*) on nullable columns

4. Write the review: findings by severity, each with line, why it is wrong, the fixed SQL, and the
   evidence (proof query + result) or "unconfirmed". Then show the corrected query in full.

## Rules

- Never "fix" a fan-out with `SELECT DISTINCT` or `SUM(DISTINCT ...)`: both hide the bug and break on
  equal values. Aggregate the many-side to the parent grain in a CTE first, then join.
- `NOT IN (subquery)` becomes `NOT EXISTS`. `= NULL` becomes `IS NULL`.
- A filter on a LEFT JOINed table moves into the `ON` clause, unless the user wants an inner join.
- Do not claim a performance problem as fact without the plan or query profile; non-sargable filters are
  reported as "prevents pruning", which is true regardless of data size.

## Rule catalogue

See [references/rules.md](references/rules.md) for every rule id (SR001-SR014), what triggers it,
false-positive notes, and fixes.

## Example

`examples/revenue_by_month.sql` (buggy, 3 HIGH findings) and `examples/revenue_by_month.fixed.sql`
(clean). On the bundled synthetic shop data the buggy query returns **no rows at all** (one refund has a
NULL `order_id`, so `NOT IN` matches nothing); with only that fixed, EMEA revenue comes out 2.7x too high
because of the order_items fan-out. See `examples/README.md` for the run.
