-- Export the last 14 days of query history for cost_check.py.
-- Needs a role with access to SNOWFLAKE.ACCOUNT_USAGE (e.g. granted IMPORTED PRIVILEGES on database SNOWFLAKE).
-- ACCOUNT_USAGE views lag by up to ~45 minutes. QUERY_TEXT may contain sensitive literals: review before sharing,
-- or drop QUERY_TEXT and keep QUERY_PARAMETERIZED_HASH only (the checks that read the SQL text are then skipped).
SELECT
    query_id, query_text, query_type, user_name, role_name,
    warehouse_name, warehouse_size, execution_status, error_message,
    start_time, total_elapsed_time, execution_time, queued_overload_time,
    bytes_scanned, percentage_scanned_from_cache, rows_produced,
    partitions_scanned, partitions_total,
    bytes_spilled_to_local_storage, bytes_spilled_to_remote_storage,
    query_parameterized_hash
FROM snowflake.account_usage.query_history
WHERE start_time >= DATEADD('day', -14, CURRENT_TIMESTAMP())
  AND warehouse_name IS NOT NULL
  AND execution_time > 0;
-- Then: COPY INTO @~/qh/ FROM (<query above>) FILE_FORMAT = (TYPE = CSV COMPRESSION = NONE) HEADER = TRUE SINGLE = TRUE;
-- or use "Download results" in Snowsight, or: snowsql -q "<query>" -o output_format=csv -o header=true > query_history.csv
