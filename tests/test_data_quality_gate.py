import json

import duckdb

from conftest import SKILLS, load_script, run_script

dq = load_script("data-quality-gate", "dq_gate.py")
NOW = "2026-04-01 00:00:00"


def checks(customers):
    return {"dataset": "orders", "checks": [
        {"type": "row_count", "min": 1000},
        {"type": "not_null", "column": "order_id"},
        {"type": "unique", "columns": ["order_id"]},
        {"type": "not_null", "column": "customer_id"},
        {"type": "accepted_values", "column": "status", "values": ["placed", "shipped", "delivered", "refunded"]},
        {"type": "range", "column": "order_total", "min": 0},
        {"type": "regex", "column": "email", "pattern": r"^[^@ ]+@[^@ ]+\.[a-z]{2,}$"},
        {"type": "relationship", "column": "customer_id", "to": str(customers), "to_column": "customer_id"},
        {"type": "freshness", "column": "created_at", "max_age_hours": 48},
        {"type": "null_rate", "column": "customer_id", "max": 0.001, "severity": "warn"},
        {"type": "expression", "name": "refunded orders have a total", "where_fails": "status = 'refunded' AND order_total IS NULL"},
    ]}


def run(src, spec):
    con = dq.connect(str(src))
    return {(r["check"], r["expectation"].split(" ")[0]): r for r in dq.run_checks(con, dq.relation_sql(str(src)), spec, NOW)}


def test_planted_defects_counted_exactly(data):
    res = run(data["orders"], checks(data["customers"]))
    P = data["planted"]
    by = {r["check"]: r for r in res.values() if r["check"] != "not_null" or "customer_id" in r["expectation"]}
    assert by["unique"]["failing_groups"] == P["duplicate_order_ids"]
    assert next(r for r in res.values() if r["check"] == "not_null" and "customer_id" in r["expectation"])["failing_rows"] == P["null_customer_id"]
    assert by["accepted_values"]["failing_rows"] == P["bad_status_rows"]
    assert by["range"]["failing_rows"] == P["negative_totals"]
    assert by["regex"]["failing_rows"] == P["invalid_emails"]
    assert by["relationship"]["failing_rows"] == P["orphan_customer_rows"]
    assert by["freshness"]["status"] == "pass"
    assert by["null_rate"]["status"] == "fail" and by["null_rate"]["severity"] == "warn"
    assert by["expression"]["status"] == "pass"


def test_prove_sql_reproduces_failures(data):
    res = run(data["orders"], checks(data["customers"]))
    con = duckdb.connect()
    for r in res.values():
        if r["status"] == "fail":
            assert con.execute(r["prove"].rstrip(";")).fetchall(), r["check"]


def test_clean_file_passes_gate(data):
    spec = checks(data["customers"])
    spec["checks"] = [c for c in spec["checks"] if c["type"] != "relationship"]
    res = run(data["orders_clean"], spec)
    assert all(r["status"] == "pass" for r in res.values()), [r for r in res.values() if r["status"] != "pass"]


def test_suggested_checks_pass_on_their_source_and_catch_defects(data, tmp_path):
    p = run_script("data-quality-gate", "dq_gate.py", "suggest", data["orders_clean"])
    spec = json.loads(p.stdout)
    f = tmp_path / "s.json"
    f.write_text(json.dumps(spec))
    ok = run_script("data-quality-gate", "dq_gate.py", "check", data["orders_clean"], "--checks", f, "--now", NOW)
    assert ok.returncode == 0, ok.stdout
    bad = run_script("data-quality-gate", "dq_gate.py", "check", data["orders"], "--checks", f, "--now", NOW)
    assert bad.returncode == 1 and "GATE: BLOCK" in bad.stdout


def test_broken_check_errors_and_blocks(data, tmp_path):
    f = tmp_path / "c.json"
    f.write_text(json.dumps({"checks": [{"type": "not_null", "column": "no_such_column"}]}))
    p = run_script("data-quality-gate", "dq_gate.py", "check", data["orders"], "--checks", f, "--format", "json")
    assert p.returncode == 1
    assert json.loads(p.stdout)["results"][0]["status"] == "error"


def test_stale_data_fails_freshness(data, tmp_path):
    f = tmp_path / "c.json"
    f.write_text(json.dumps({"checks": [{"type": "freshness", "column": "created_at", "max_age_hours": 24}]}))
    p = run_script("data-quality-gate", "dq_gate.py", "check", data["orders"], "--checks", f, "--now", "2026-05-01T00:00:00")
    assert p.returncode == 1


def test_profile_and_duckdb_table(data):
    p = dq.profile(dq.connect(str(data["db"])), dq.relation_sql(str(data["db"]), "orders"))
    assert p["rows"] == 2000
    cols = {c["name"]: c for c in p["columns"]}
    assert cols["order_id"]["unique"] and cols["status"]["distinct"] == 4


def test_example_runs():
    ex = SKILLS / "data-quality-gate" / "examples"
    p = run_script("data-quality-gate", "dq_gate.py", "check", "orders.csv", "--checks", "checks.json",
                   "--now", "2026-04-01T00:00:00", cwd=ex)
    assert p.returncode == 1 and "6 failed" in p.stdout
