# dbt-model-reviewer rules

| id | severity | what | why it matters | fix |
|---|---|---|---|---|
| DBT001 | high | `ref('x')` where no model `x` exists | build fails, or a stale relation is read in some setups | fix the name; run `dbt parse` in CI |
| DBT002 | high | `materialized='incremental'` with no `is_incremental()` block | every run re-inserts the full source | add a watermark filter inside `{% if is_incremental() %}` |
| DBT003 | high | incremental with no `unique_key` | retries, re-runs and late updates append duplicates | set `unique_key` = grain, strategy merge/delete+insert, plus a unique test |
| DBT004 | high | mart (`marts/`, `fct_`, `dim_`) with no column tested unique AND not_null (and no `unique_combination_of_columns`) | a fan-out upstream passes every test | add grain tests on the primary key |
| DBT005 | medium | `FROM db.schema.table` / `schema.table` hard-coded | invisible to lineage and build order; ignores dev/prod targets | `{{ ref() }}` / `{{ source() }}` |
| DBT006 | medium | mart/intermediate reads `source()` directly | re-implements staging (renames, casts, de-dup) | select from the staging model |
| DBT007 | medium | YAML documents a column the SQL never mentions | stale docs; tests on it error or test nothing | update YAML or restore the column |
| DBT008 | low (medium for marts) | model missing from all YAML | no description, no tests | add a YAML entry |
| DBT009 | low | `SELECT *` in a mart | upstream columns leak into a public contract | list columns |
| DBT010 | medium | incremental filter `ts > (select max(ts) ...)` | rows sharing the max timestamp or arriving late are skipped forever | `>=` with a lookback window, de-dup via unique_key |
| DBT011 | low | `source()` not declared in a sources YAML | no freshness checks for that source | declare it with `loaded_at_field` + `freshness` |
| SR0xx | varies | SQL rules from the sql-reviewer skill, run on the Jinja-stripped model | fan-out, NULL logic, non-sargable filters | see sql-reviewer |

Limits: Jinja is stripped with regexes (macros are not expanded), so models built mostly from macros
get little SQL coverage. Prefer reviewing `target/compiled/**.sql` with sql-reviewer for those.
