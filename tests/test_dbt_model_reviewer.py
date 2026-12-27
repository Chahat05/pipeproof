from conftest import SKILLS, load_script, run_script

dr = load_script("dbt-model-reviewer", "dbt_review.py")
EX = SKILLS / "dbt-model-reviewer" / "examples" / "jaffle"


def test_example_project_findings():
    fs = dr.review(EX)
    got = {(f.rule, f.model) for f in fs}
    expected = {("DBT003", "fct_orders"), ("DBT004", "fct_orders"), ("SR001", "fct_orders"), ("SR004", "fct_orders"),
                ("DBT001", "fct_refunds"), ("DBT005", "fct_orders"), ("DBT006", "dim_customers"),
                ("DBT007", "fct_orders"), ("DBT008", "dim_customers"), ("DBT009", "dim_customers"),
                ("DBT010", "fct_orders")}
    assert expected <= got, expected - got
    # staging models are clean, fct_refunds has its grain test
    assert not any(f.model.startswith("stg_") for f in fs)
    assert ("DBT004", "fct_refunds") not in got


def test_incremental_without_filter(tmp_path):
    m = tmp_path / "models" / "marts"
    m.mkdir(parents=True)
    (m / "fct_events.sql").write_text("{{ config(materialized='incremental', unique_key='event_id') }}\n"
                                      "select event_id, ts from {{ ref('stg_events') }}\n")
    (tmp_path / "models" / "stg_events.sql").write_text("select 1 as event_id, now() as ts\n")
    (m / "schema.yml").write_text("version: 2\nmodels:\n  - name: fct_events\n    columns:\n"
                                  "      - name: event_id\n        tests: [unique, not_null]\n")
    rules = {f.rule for f in dr.review(tmp_path)}
    assert "DBT002" in rules and "DBT003" not in rules and "DBT004" not in rules


def test_mini_yaml_fallback_matches_pyyaml():
    text = (EX / "models" / "marts" / "schema.yml").read_text()
    mini = dr._mini_yaml(text)
    names = [m["name"] for m in mini["models"]]
    assert names == ["fct_orders", "fct_refunds"]
    assert [c["name"] for c in mini["models"][0]["columns"]] == ["order_id", "discount_total"]


def test_strip_jinja():
    s = dr.strip_jinja("select * from {{ ref('a') }} join {{ source('raw','b') }} {% if is_incremental() %}x{% endif %}")
    assert "from a join raw.b" in s and "{%" not in s


def test_cli_exit_code():
    p = run_script("dbt-model-reviewer", "dbt_review.py", EX)
    assert p.returncode == 1 and "high" in p.stdout
    assert run_script("dbt-model-reviewer", "dbt_review.py", EX, "--models", "stg_orders").returncode == 0
