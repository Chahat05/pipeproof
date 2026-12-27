import csv

from conftest import SKILLS, load_script, run_script

cc = load_script("snowflake-cost-check", "cost_check.py")


def test_planted_antipatterns_found(data):
    res = cc.analyze(cc.load(str(data["query_history"])))
    rules = {}
    for f in res["findings"]:
        rules.setdefault(f["rule"], []).append(f)
    P = data["qh_planted"]
    assert any(f["queries"] == P["CC001"] and "function" in f["why"] for f in rules["CC001"])
    assert rules["CC002"][0]["queries"] == P["CC002"]
    assert rules["CC004"][0]["queries"] == P["CC004"] and rules["CC004"][0]["warehouses"] == ["ETL_WH"]
    assert [f["queries"] for f in rules["CC005"]] == [P["CC005"]], "parameterized lookups are not 'identical'"
    assert rules["CC006"][0]["queries"] == P["CC006"]
    assert rules["CC007"][0]["warehouses"] == ["REPORTING_WH"]
    assert rules["CC008"][0]["queries"] == P["CC008"]
    assert res["top_patterns"][0]["sample_sql"].startswith("SELECT * FROM raw.events")


def test_credit_attribution():
    r = {"WAREHOUSE_SIZE": "Large", "EXECUTION_TIME": 3_600_000}
    assert cc.credits(r) == 8
    assert cc.credits({"WAREHOUSE_SIZE": "X-Small", "EXECUTION_TIME": 1_800_000}) == 0.5


def test_healthy_workload_has_no_findings(data, tmp_path):
    with open(data["query_history"]) as f:
        rows = list(csv.DictReader(f))
    healthy = [r for r in rows if r["QUERY_PARAMETERIZED_HASH"].startswith("h_ok_")]
    out = tmp_path / "healthy.csv"
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(healthy)
    assert cc.analyze(cc.load(str(out)))["findings"] == []


def test_normalize_sql_groups_literals():
    a = cc.normalize_sql("SELECT * FROM t WHERE id = 5 AND d = '2026-01-01' -- c")
    b = cc.normalize_sql("select *  from t where id = 77 and d = '2026-02-02'")
    assert a == b


def test_example_runs():
    ex = SKILLS / "snowflake-cost-check" / "examples"
    p = run_script("snowflake-cost-check", "cost_check.py", "query_history_synthetic.csv", cwd=ex)
    assert p.returncode == 0 and "CC001" in p.stdout and "attributed" in p.stdout
