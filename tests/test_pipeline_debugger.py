from conftest import SKILLS, load_script, run_script

tl = load_script("pipeline-debugger", "triage_log.py")
EX = SKILLS / "pipeline-debugger" / "examples"


def test_airflow_keyerror():
    r = tl.triage((EX / "airflow_keyerror.log").read_text(), code_root=EX / "src")
    assert r["exception"]["type"] == "KeyError" and "customer_id" in r["exception"]["message"]
    assert r["innermost_user_frame"]["file"].endswith("transform.py") and r["innermost_user_frame"]["line"] == 12
    assert r["code"]["matches_log"] is True
    assert r["signatures"][0]["id"] == "py-keyerror-column"
    assert r["timeline"]["attempts_seen"] == [1, 2]
    assert r["first_error"]["log_line"] == 5


def test_source_drift_is_reported(tmp_path):
    (tmp_path / "transform.py").write_text("\n" * 11 + "    r['customer_key'] = int(r['cust_id'])\n")
    r = tl.triage((EX / "airflow_keyerror.log").read_text(), code_root=tmp_path)
    assert r["code"]["matches_log"] is False
    assert any("differs from the line printed" in u for u in r["unknowns"])


def test_spark_oom_root_cause_precedes_first_error():
    r = tl.triage((EX / "spark_oom.log").read_text())
    assert r["signatures"][0]["id"] == "spark-oom" and r["signatures"][0]["log_line"] == 2
    assert r["innermost_user_frame"] is None
    assert any("BEFORE the first ERROR" in u for u in r["unknowns"])


def test_dbt_numeric_cast():
    r = tl.triage((EX / "dbt_run.log").read_text())
    ids = [s["id"] for s in r["signatures"]]
    assert "dbt-database-error" in ids and "snowflake-numeric-not-recognized" in ids
    assert any("No stack trace" in u for u in r["unknowns"])


def test_chained_exception_reports_original_first():
    log = """Traceback (most recent call last):
  File "/app/etl/load.py", line 10, in load
    conn.execute(sql)
psycopg2.errors.UniqueViolation: duplicate key value violates unique constraint "orders_pkey"

During handling of the above exception, another exception occurred:

Traceback (most recent call last):
  File "/app/etl/main.py", line 4, in main
    load()
RuntimeError: load failed
"""
    r = tl.triage(log)
    assert r["exception"]["type"] == "UniqueViolation"
    assert r["chained_exception"] is True
    assert r["signatures"][0]["id"] == "pg-unique-violation"
    assert r["tracebacks_found"] == 2


def test_unknown_failure_says_so():
    r = tl.triage("2026-01-01 00:00:00 INFO start\n2026-01-01 00:00:05 ERROR something odd happened\n")
    assert r["first_error"]["log_line"] == 2 and r["signatures"] == []
    assert any("No known failure signature" in u for u in r["unknowns"])


def test_cli_stdin_json():
    p = run_script("pipeline-debugger", "triage_log.py", "-", "--format", "json",
                   stdin="ERROR x\nUnicodeDecodeError: 'utf-8' codec can't decode byte 0xe9 in position 12\n")
    assert p.returncode == 0 and '"unicode-decode"' in p.stdout
