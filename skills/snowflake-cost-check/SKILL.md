---
name: snowflake-cost-check
description: Find what is burning Snowflake credits from a QUERY_HISTORY export - full scans with failed partition pruning, remote/local spill, queueing on saturated warehouses, the same query re-run hundreds of times, oversized warehouses for tiny queries, long queries that fail, SELECT * on large tables, big sorts without LIMIT - ranked by attributed credits with a fix for each. Use when the user asks why Snowflake is expensive, to review warehouse sizing, to cut credits, or shares query history / a query profile.
license: MIT
compatibility: Requires Python 3.10+ and DuckDB. Reads an exported file; never connects to Snowflake.
metadata:
  version: "0.1.0"
---

# snowflake-cost-check

## Workflow

`<skill-dir>` is this skill's base directory.

1. Get an export of `SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY` (CSV/Parquet/JSON). The query to run is in
   [references/extract_query_history.sql](references/extract_query_history.sql). If you have a Snowflake
   connection/MCP, run it read-only yourself; otherwise give it to the user. QUERY_TEXT can contain
   sensitive literals: ask before reading it, or work from QUERY_PARAMETERIZED_HASH only.
2. Analyze:
   ```bash
   python3 <skill-dir>/scripts/cost_check.py query_history.csv [--price-per-credit 3.0] [--format json]
   ```
3. For the top findings, confirm with the source of truth before recommending changes:
   - pruning/spill: the Query Profile of the example `query_id` (TableScan partitions, spill bytes)
   - sizing: `WAREHOUSE_METERING_HISTORY` for real credits per warehouse
   - repeated queries: who runs them (USER_NAME/ROLE_NAME, BI tool) and how often the data changes
4. Report a ranked list: problem, attributed credits, example query_id, the fix (SQL rewrite,
   clustering, warehouse change), and the expected direction of the saving. Changing warehouse size,
   auto-suspend or multi-cluster settings is the user's decision; give the exact `ALTER WAREHOUSE`
   statement, do not run it.

## Honesty about the numbers

Credits are *attributed*: execution time x the size's credits/hour (X-Small 1 ... 6X-Large 512). Real
billing is per second while a warehouse runs (60 s minimum per resume), includes idle time before
auto-suspend, and is shared by concurrent queries. Use the ranking, not the dollar figure, unless it is
checked against WAREHOUSE_METERING_HISTORY.

## Checks

| id | what | key columns |
|---|---|---|
| CC001 | >= 80% of partitions scanned on 100+ partition tables, >= 1 GB | PARTITIONS_SCANNED, PARTITIONS_TOTAL, BYTES_SCANNED |
| CC002 | remote spill | BYTES_SPILLED_TO_REMOTE_STORAGE |
| CC003 | >= 5 GB local spill | BYTES_SPILLED_TO_LOCAL_STORAGE |
| CC004 | queueing (>= 30 s or > 20% of elapsed) on 5+ queries per warehouse | QUEUED_OVERLOAD_TIME |
| CC005 | byte-identical SQL run 20+ times, median >= 1 s | QUERY_TEXT, EXECUTION_TIME |
| CC006 | SELECT * scanning >= 1 GB | QUERY_TEXT, BYTES_SCANNED |
| CC007 | LARGE+ warehouse whose queries scan < 1 GB and run < 10 s (median, 10+ queries) | WAREHOUSE_SIZE |
| CC008 | failed queries that ran >= 60 s | EXECUTION_STATUS, EXECUTION_TIME |
| CC010 | ORDER BY without LIMIT producing >= 1M rows | QUERY_TEXT, ROWS_PRODUCED |

## Example

`examples/query_history_synthetic.csv` (526 synthetic queries over 14 days) ->
`examples/cost_check.output.txt`: a `DATE(event_ts) = ...` full scan is 41% of attributed credits,
an exploding join spills 215 GB to remote storage, a failing MERGE wastes 18 credits, a 2X-Large serves
1.5-second lookups, ETL queues 168 s per query.
