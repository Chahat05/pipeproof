# sql-reviewer rules

| id | severity | name | triggers on | false positives / notes | fix |
|---|---|---|---|---|---|
| SR001 | high | fan-out-join | `SUM/AVG/COUNT(x)` where `x` belongs to a table that was joined to a one-to-many table (join column is not that table's key), or COUNT(*) with two one-to-many joins | Heuristic without `--schema`: `JOIN t ON t.<parent>_id = p.id` is treated as one-to-many; `JOIN customers c ON c.customer_id = ...` as one-to-one. Pass `--schema` to make it exact. Intended per-child sums are not flagged (aggregated column belongs to the many side). | Aggregate the child to the parent grain in a CTE, then join. Prove with the emitted `rows_per_key` query. |
| SR002 | high | not-in-nullable-subquery | `x NOT IN (SELECT y ...)` | Safe only if `y` is NOT NULL by constraint. | `NOT EXISTS (SELECT 1 ... WHERE y = x)` |
| SR003 | high | comparison-with-null | `= NULL`, `<> NULL`, `!= NULL` outside `UPDATE ... SET` | none | `IS NULL` / `IS NOT NULL` / `IS DISTINCT FROM` |
| SR004 | high | left-join-filtered-in-where | WHERE references a column of a LEFT/FULL JOINed alias with a comparison (and no `IS NULL` escape) | Intentional when the author wants inner semantics; then write INNER JOIN. | Move the predicate into `ON` |
| SR005 | medium | non-sargable-predicate | function around a column (`DATE(col)`, `YEAR(col)`, `UPPER(col)`, `CAST(col ...)`, `COALESCE(col, ..)`, ...) or arithmetic on a column, compared in WHERE / ON | Harmless on tiny tables; still blocks pruning on large ones. | Compare the bare column to a computed range |
| SR006 | low | leading-wildcard-like | `LIKE '%...'` | Often unavoidable. | Search index / reversed column |
| SR007 | low | inequality-drops-nulls | `col <> 'v'` / `col != 5` in WHERE with no NULL handling | Fine when the column is NOT NULL. | `col IS DISTINCT FROM 'v'` |
| SR008 | medium | between-dates-on-timestamp | `<ts-like col> BETWEEN 'YYYY-MM-DD' AND 'YYYY-MM-DD'` | Column name heuristic (`_at`, `_ts`, `time`, `timestamp`). | Half-open range `>= start AND < end + 1 day` |
| SR009 | low | select-star | `SELECT *` in the outermost query | Fine for ad-hoc exploration. | List columns |
| SR010 | low | distinct-masks-fanout | `SELECT DISTINCT` in a scope with joins | DISTINCT can be correct; check why duplicates exist. | Fix the join grain |
| SR011 | low | union-dedupes | `UNION` without `ALL` | Correct when de-dup is intended. | `UNION ALL` |
| SR012 | medium | comma-join | `FROM a, b` | `UNNEST/LATERAL/FLATTEN` are skipped. | Explicit `JOIN ... ON` |
| SR013 | low | order-by-in-subquery | ORDER BY in a CTE/sub-query with no LIMIT/QUALIFY/window | none | Sort in the outer query |
| SR014 | low | division-by-aggregate | `/ SUM(...)`, `/ COUNT(...)`, `/ AVG(...)` without NULLIF | none | `/ NULLIF(agg, 0)` and cast to decimal |

## How the checker reads SQL

- Comments and string contents are masked before matching, so keywords inside strings never trigger rules.
- Each statement is split into scopes (the main query, each CTE body, each sub-query); join and WHERE
  rules only look inside one scope.
- Jinja `{{ ... }}` is skipped; for dbt models use the dbt-model-reviewer skill, which renders `ref()`
  and `source()` first and then runs these rules.

## Known limits

- No full parser: unusual syntax (deeply nested derived tables with joins, `USING (...)` joins, PIVOT)
  can be missed. Missing a finding is more likely than a false one.
- Fan-out detection without `--schema` relies on naming. Tables keyed by composite keys need `--schema`.
