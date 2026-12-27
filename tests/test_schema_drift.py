import json

import pytest

from conftest import SKILLS, load_script, run_script

sd = load_script("schema-drift-check", "schema_drift.py")


@pytest.mark.parametrize("old,new,sev", [
    ("INTEGER", "BIGINT", "SAFE"), ("FLOAT", "DOUBLE", "SAFE"), ("BIGINT", "INTEGER", "BREAKING"),
    ("DECIMAL(10,2)", "DECIMAL(12,2)", "SAFE"), ("DECIMAL(10,2)", "DECIMAL(10,0)", "BREAKING"),
    ("BIGINT", "VARCHAR", "RISKY"), ("VARCHAR", "BIGINT", "BREAKING"),
    ("TIMESTAMP", "DATE", "BREAKING"), ("DATE", "TIMESTAMP", "RISKY"),
])
def test_type_classification(old, new, sev):
    assert sd.classify_type_change(old, new)[0] == sev


def test_same_type_is_no_change():
    assert sd.classify_type_change("VARCHAR", "VARCHAR") is None


def test_feed_v2_drift(data):
    old = sd.read_schema(str(data["orders_clean"]), stats=True)
    new = sd.read_schema(str(data["orders_v2"]), stats=True)
    ch = {(c["kind"], c["column"]): c for c in sd.diff(old, new, stats=True)}
    assert ch[("possible_rename", "customer_id")]["new_column"] == "cust_id"
    assert ch[("type_changed", "created_at")]["severity"] == "BREAKING"
    assert ch[("column_added", "channel")]["severity"] == "SAFE"
    assert "different case" in ch[("new_values", "status")]["detail"]


def test_removed_and_reordered_columns():
    old = {"source": "a", "columns": [{"name": "id", "type": "BIGINT"}, {"name": "amount", "type": "DOUBLE"},
                                      {"name": "note", "type": "VARCHAR"}]}
    new = {"source": "b", "columns": [{"name": "amount", "type": "DOUBLE"}, {"name": "id", "type": "BIGINT"}]}
    kinds = {c["kind"]: c for c in sd.diff(old, new)}
    assert kinds["column_removed"]["column"] == "note" and kinds["column_removed"]["severity"] == "BREAKING"
    assert kinds["order_changed"]["severity"] == "RISKY"


def test_case_change():
    old = {"source": "a", "columns": [{"name": "OrderId", "type": "BIGINT"}]}
    new = {"source": "b", "columns": [{"name": "orderid", "type": "BIGINT"}]}
    assert sd.diff(old, new)[0]["kind"] == "case_changed"


def test_contract_roundtrip_and_exit_codes(data, tmp_path):
    snap = run_script("schema-drift-check", "schema_drift.py", "snapshot", data["orders_clean"])
    c = tmp_path / "contract.json"
    c.write_text(snap.stdout)
    assert json.loads(snap.stdout)["columns"][0]["name"] == "order_id"
    assert run_script("schema-drift-check", "schema_drift.py", "diff", c, data["orders_clean"]).returncode == 0
    assert run_script("schema-drift-check", "schema_drift.py", "diff", c, data["orders_v2"]).returncode == 2


def test_example_runs():
    ex = SKILLS / "schema-drift-check" / "examples"
    p = run_script("schema-drift-check", "schema_drift.py", "diff", "orders.contract.json", "orders_2026-03-02.csv", cwd=ex)
    assert p.returncode == 2 and "cust_id" in p.stdout
