---
name: pipeline-debugger
description: Diagnose a failed data pipeline run (Airflow, dbt, Spark, Python ETL, Snowflake/Postgres loads) from its logs and stack traces - finds the first error, the innermost frame in your code, matches known failure signatures (schema change, OOM/skew, duplicate key, bad cast, missing file, permissions, zombie task) and proposes a fix backed by log line evidence. Use when a job, DAG, task or dbt run failed, the user pastes a traceback or log, or asks "why did my pipeline fail?".
license: MIT
metadata:
  version: "0.1.0"
---

# pipeline-debugger

Root cause first, fix second, and every claim points at a log line or a source line.

## Workflow

`<skill-dir>` is this skill's base directory.

1. Get the full log of the failed attempt (not just the last 20 lines; the first error is usually the cause).
   Save it to a file, then triage:
   ```bash
   python3 <skill-dir>/scripts/triage_log.py run.log --code-root .     # --code-root prints the failing source lines
   python3 <skill-dir>/scripts/triage_log.py run.log --format json
   ```
   It reports: first error line, the exception, the innermost frame in user code (library frames skipped),
   whether the source on disk still matches the logged line, known signatures with likely causes and
   checks, retries seen, and what the log cannot tell you.
2. **Form at most three hypotheses**, ranked, each tied to evidence (log line N, source line M).
3. **Test the top hypothesis cheaply before proposing a fix**: e.g. for a schema change, compare today's
   input header with the last good one (schema-drift-check skill); for a bad cast, query the distinct
   non-parsable values; for a duplicate key, count duplicates in the batch (data-quality-gate skill).
4. Propose the fix as a diff, plus the guard that would have caught it earlier (a schema contract, a
   not_null/unique check, a sensor). Say whether a re-run is safe (is the step idempotent?) and what
   to backfill.
5. Write the result as: **Cause** (one sentence, with evidence) / **Fix** / **Prevent** / **Re-run safety** /
   **Not determined**.

## Rules

- Do not stop at the last exception: chained Python exceptions print the original cause first, and
  orchestrators print a generic "task failed" after the real error.
- Do not suggest "increase memory" or "add retries" before ruling out skew, a bad record or a code bug.
- If the source on disk differs from the logged line, say so: you may be reading a newer version.
- Never re-run, clear or mark tasks successful yourself; recommend it and let the user decide.

## Extending

Add signatures to [references/signatures.json](references/signatures.json): `id`, `category`, `pattern`
(Python regex), `title`, `likely_causes`, `checks`, `fix`. The test suite validates every pattern compiles.

## Examples

`examples/airflow_keyerror.log` (renamed upstream column, retried twice), `examples/spark_oom.log`
(skewed task: 9.8 GiB vs 61 MiB median), `examples/dbt_run.log` (`'N/A'` in a numeric column), each with
its `*.output.txt`.
