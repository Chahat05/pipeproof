# Check reference

All checks accept `"severity": "error"` (default, blocks) or `"warn"`.

| type | fields | fails when | prove SQL shape |
|---|---|---|---|
| `row_count` | `min`, `max` | count outside bounds | `SELECT COUNT(*) ... HAVING COUNT(*) < min OR > max` |
| `not_null` | `column` | any NULL | `SELECT * ... WHERE col IS NULL` |
| `unique` | `columns` (list) | any key appears twice | `GROUP BY cols HAVING COUNT(*) > 1` |
| `accepted_values` | `column`, `values` | a non-NULL value outside the list (compared as text) | `WHERE col NOT IN (...) GROUP BY 1` |
| `range` | `column`, `min`, `max` | value < min or > max | `WHERE col < min OR col > max` |
| `regex` | `column`, `pattern` | non-NULL value not matching (DuckDB `regexp_matches`, RE2 syntax) | `WHERE NOT regexp_matches(col, p)` |
| `freshness` | `column`, `max_age_hours` | newest value older than now - max_age (or column all NULL) | `SELECT MAX(col) ... HAVING ...` |
| `relationship` | `column`, `to` (file or .duckdb), `to_column`, `to_table` | a non-NULL value missing in the parent | `WHERE NOT EXISTS (SELECT 1 FROM parent ...)` |
| `expression` | `where_fails`, `name` | any row matches the SQL predicate | `SELECT * ... WHERE <where_fails>` |
| `null_rate` | `column`, `max` (0-1) | share of NULLs above max | `HAVING nulls / rows > max` |

Notes
- `accepted_values` compares `col::VARCHAR`, so `'SHIPPED '` (trailing space) fails against `'shipped'`. That is intended.
- `freshness` compares naive timestamps; pass `--now` in the same time zone as the data.
- Relationship parents can be another file (`"to": "customers.parquet"`) or a table (`"to": "wh.duckdb", "to_table": "customers"`).
