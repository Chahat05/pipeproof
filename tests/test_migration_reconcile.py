import duckdb

from conftest import SKILLS, load_script, run_script

qr = load_script("migration-reconcile", "quick_reconcile.py")


def by_check(r):
    return {c["check"]: c for c in r["checks"]}


def test_planted_differences(data):
    P = data["planted"]
    r = by_check(qr.reconcile(str(data["orders_clean"]), str(data["orders"]), ["order_id"]))
    assert r["row_count"]["status"] == "fail"
    assert r["duplicate_keys_target"]["detail"].startswith(f"{P['duplicate_order_ids']} keys")
    assert r["missing_in_target"]["status"] == "pass"
    assert r["values:customer_id"]["detail"].startswith(f"{P['null_customer_id'] + P['orphan_customer_rows']} ")
    assert r["values:status"]["detail"].startswith(f"{P['bad_status_rows']} ")
    assert r["values:order_total"]["detail"].startswith(f"{P['negative_totals']} ")
    assert r["values:email"]["detail"].startswith(f"{P['invalid_emails']} ")
    assert r["values:created_at"]["status"] == "pass"
    assert "sum:customer_id" not in r, "id columns are not summed"


def test_every_prove_query_is_standalone_and_reproduces(data):
    r = qr.reconcile(str(data["orders_clean"]), str(data["orders"]), ["order_id"])
    for c in r["checks"]:
        if c["check"] in ("schema",) or c["check"].startswith("sum:") or c["check"] == "row_count":
            continue
        rows = duckdb.connect().execute(c["sql"].rstrip(";")).fetchall()
        assert (len(rows) > 0) == (c["status"] == "fail"), c["check"]


def test_identical_tables_reconcile(data):
    r = qr.reconcile(str(data["orders_clean"]), str(data["orders_clean"]), ["order_id"])
    assert all(c["status"] == "pass" for c in r["checks"])


def test_duckdb_tables_and_tolerance(data, tmp_path):
    db = tmp_path / "t.duckdb"
    con = duckdb.connect(str(db))
    con.execute(f"CREATE TABLE a AS SELECT * FROM read_csv_auto('{data['orders_clean']}')")
    con.execute("CREATE TABLE b AS SELECT * REPLACE (order_total + 0.001 AS order_total) FROM a")
    con.close()
    strict = by_check(qr.reconcile(str(db), str(db), ["order_id"], "a", "b"))
    assert strict["values:order_total"]["status"] == "fail"
    sql = strict["values:order_total"]["sql"]
    assert sql.startswith("ATTACH") and len(duckdb.connect().execute(sql.rstrip(";")).fetchall()) == 2000
    loose = by_check(qr.reconcile(str(db), str(db), ["order_id"], "a", "b", tolerance=0.005))
    assert loose["values:order_total"]["status"] == "pass"


def test_example_runs():
    ex = SKILLS / "migration-reconcile" / "examples"
    p = run_script("migration-reconcile", "quick_reconcile.py", "--source", "legacy_orders.csv",
                   "--target", "migrated_orders.csv", "--key", "order_id", cwd=ex)
    assert p.returncode == 1 and "DOES NOT RECONCILE" in p.stdout and "github.com/Chahat05/parity" in p.stdout
