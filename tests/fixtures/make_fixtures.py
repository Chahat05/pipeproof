#!/usr/bin/env python3
"""Deterministic synthetic sample data for the test suite and the examples.

Everything is generated from a fixed seed: no real people, no network. Planted defects are listed in
PLANTED so tests can assert exact counts.

  python3 tests/fixtures/make_fixtures.py OUT_DIR
"""
from __future__ import annotations

import csv
import datetime as dt
import random
import sys
from pathlib import Path

SEED = 42
N_CUSTOMERS = 300
N_ORDERS = 2000

PLANTED = {
    "duplicate_order_ids": 3,        # 3 order_ids appear twice
    "null_customer_id": 12,
    "negative_totals": 4,
    "bad_status_rows": 7,            # 'SHIPPED ' (upper + trailing space)
    "orphan_customer_rows": 5,       # customer_id 9001..9005 do not exist
    "invalid_emails": 9,
    "refunds_null_order_id": 1,
}

FIRST = ["Avery", "Jordan", "Riley", "Casey", "Morgan", "Quinn", "Rowan", "Sage", "Emery", "Finley",
         "Harper", "Kai", "Logan", "Parker", "Reese", "Skyler", "Tatum", "Blake", "Drew", "Elliot"]
LAST = ["Okafor", "Lindqvist", "Moreau", "Tanaka", "Haddad", "Novak", "Silva", "Kowalski", "Ibarra",
        "Fischer", "Mensah", "Petrov", "Duarte", "Nakamura", "Osei", "Varga", "Lund", "Rahman", "Costa", "Byrne"]
STREETS = ["Maple Ave", "Oak St", "Cedar Ln", "Birch Rd", "Elm Ct", "Willow Way", "Spruce Dr", "Aspen Pl"]
CITIES = [("Springfield", "IL", "62704"), ("Riverton", "WY", "82501"), ("Fairview", "TN", "37062"),
          ("Georgetown", "TX", "78626"), ("Salem", "OR", "97301"), ("Madison", "WI", "53703")]
REGIONS = ["NA", "EMEA", "APAC", "LATAM"]


def _write(path: Path, header, rows):
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def build(out: str | Path) -> dict:
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    r = random.Random(SEED)

    customers = []
    for cid in range(1, N_CUSTOMERS + 1):
        fn, ln = r.choice(FIRST), r.choice(LAST)
        customers.append([cid, f"{fn} {ln}", f"{fn.lower()}.{ln.lower()}{cid}@example.com", r.choice(REGIONS)])
    _write(out / "customers.csv", ["customer_id", "name", "email", "region"], customers)

    start = dt.datetime(2026, 1, 1)
    orders, items = [], []
    statuses = ["placed", "shipped", "delivered", "refunded"]
    for oid in range(1, N_ORDERS + 1):
        created = start + dt.timedelta(minutes=r.randint(0, 89 * 24 * 60))
        cust = r.randint(1, N_CUSTOMERS)
        n_items = r.choice([1, 1, 2, 2, 3, 4])
        total = 0.0
        for k in range(n_items):
            price = round(r.uniform(5, 120), 2)
            qty = r.randint(1, 3)
            total += price * qty
            items.append([oid * 10 + k, oid, f"SKU-{r.randint(100, 999)}", qty, price])
        email = customers[cust - 1][2]
        orders.append([oid, cust, r.choice(statuses), round(total, 2), created.isoformat(sep=" "), email])

    clean_orders = [list(o) for o in orders]
    _write(out / "orders_clean.csv", ["order_id", "customer_id", "status", "order_total", "created_at", "email"],
           clean_orders)

    # plant defects in a copy
    dirty = [list(o) for o in orders]
    idx = list(range(N_ORDERS))
    r.shuffle(idx)
    take = iter(idx)
    for _ in range(PLANTED["null_customer_id"]):
        dirty[next(take)][1] = ""
    for _ in range(PLANTED["negative_totals"]):
        i = next(take); dirty[i][3] = -abs(dirty[i][3])
    for _ in range(PLANTED["bad_status_rows"]):
        dirty[next(take)][2] = "SHIPPED "
    for k in range(PLANTED["orphan_customer_rows"]):
        dirty[next(take)][1] = 9001 + k
    for _ in range(PLANTED["invalid_emails"]):
        i = next(take); dirty[i][5] = dirty[i][5].replace("@", " at ")
    for _ in range(PLANTED["duplicate_order_ids"]):
        dirty.append(list(dirty[next(take)]))
    _write(out / "orders.csv", ["order_id", "customer_id", "status", "order_total", "created_at", "email"], dirty)
    _write(out / "order_items.csv", ["order_item_id", "order_id", "sku", "quantity", "unit_price"], items)

    refunded = [o[0] for o in orders if o[2] == "refunded"][:60]
    refunds = [[i + 1, oid, "customer request"] for i, oid in enumerate(refunded)]
    refunds.append([len(refunds) + 1, "", "chargeback, order id missing"])
    _write(out / "refunds.csv", ["refund_id", "order_id", "reason"], refunds)

    # schema drift: v2 of the orders feed (renamed, retyped, dropped, added)
    v2 = []
    for o in orders[:500]:
        v2.append([o[0], o[1], o[2].upper(), f"{o[3]:.2f}", o[4][:10], o[5], r.choice(["web", "app", ""])])
    _write(out / "orders_v2.csv", ["order_id", "cust_id", "status", "order_total", "created_at", "email", "channel"], v2)

    # synthetic patients with PHI-shaped values (fake)
    patients = []
    for pid in range(1, 41):
        fn, ln = r.choice(FIRST), r.choice(LAST)
        city, st, z = r.choice(CITIES)
        dob = dt.date(1940, 1, 1) + dt.timedelta(days=r.randint(0, 80 * 365))
        ssn = f"{r.randint(100, 665):03d}-{r.randint(10, 99):02d}-{r.randint(1000, 9999):04d}"
        phone = f"({r.randint(200, 989)}) {r.randint(200, 989)}-{r.randint(1000, 9999)}"
        age = 2026 - dob.year
        patients.append([f"MRN{100000 + pid}", fn, ln, dob.isoformat(), ssn, phone,
                         f"{r.randint(10, 9999)} {r.choice(STREETS)}", city, st, z,
                         f"{fn.lower()}.{ln.lower()}@example.org", age,
                         r.choice(["E11.9", "I10", "J45.909", "M54.5", "F41.1"]),
                         f"Pt {fn} {ln} seen {dob.isoformat()}; callback {phone}."])
    patients[0][3], patients[0][11] = "1933-04-12", 93  # age over 89 must be grouped
    patients[0][13] = f"Pt {patients[0][1]} {patients[0][2]} seen 1933-04-12; callback {patients[0][5]}."
    patients[1][9] = "03601"  # restricted 3-digit ZIP prefix 036
    _write(out / "patients.csv", ["mrn", "first_name", "last_name", "dob", "ssn", "phone", "street", "city",
                                  "state", "zip", "email", "age", "dx_code", "note"], patients)
    return {
        "dir": out, "orders": out / "orders.csv", "orders_clean": out / "orders_clean.csv",
        "customers": out / "customers.csv", "order_items": out / "order_items.csv",
        "refunds": out / "refunds.csv", "orders_v2": out / "orders_v2.csv", "patients": out / "patients.csv",
    }


QH_COLUMNS = ["QUERY_ID", "QUERY_TEXT", "QUERY_TYPE", "USER_NAME", "ROLE_NAME", "WAREHOUSE_NAME", "WAREHOUSE_SIZE",
              "EXECUTION_STATUS", "ERROR_MESSAGE", "START_TIME", "TOTAL_ELAPSED_TIME", "EXECUTION_TIME",
              "QUEUED_OVERLOAD_TIME", "BYTES_SCANNED", "PERCENTAGE_SCANNED_FROM_CACHE", "ROWS_PRODUCED",
              "PARTITIONS_SCANNED", "PARTITIONS_TOTAL", "BYTES_SPILLED_TO_LOCAL_STORAGE",
              "BYTES_SPILLED_TO_REMOTE_STORAGE", "QUERY_PARAMETERIZED_HASH"]

# planted anti-patterns in the synthetic QUERY_HISTORY: rule id -> number of queries
QH_PLANTED = {"CC001": 15, "CC002": 5, "CC004": 30, "CC005": 120, "CC006": 15, "CC007": 50, "CC008": 6}


def build_query_history(out: str | Path) -> Path:
    """Synthetic SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY export with planted anti-patterns."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    r = random.Random(SEED + 1)
    GB = 1024 ** 3
    rows, n = [], 0
    t0 = dt.datetime(2026, 3, 1, 0, 0)

    def add(text, wh, size, exec_ms, scanned, pscan, ptot, h, status="SUCCESS", err="", queued=0, local=0,
            remote=0, rows_out=100, cache=0.0, user="ANALYST", qtype="SELECT"):
        nonlocal n
        n += 1
        start = t0 + dt.timedelta(minutes=r.randint(0, 14 * 24 * 60))
        rows.append([f"01b{n:09d}", text, qtype, user, "ANALYST_ROLE", wh, size, status, err,
                     start.isoformat(sep=" "), exec_ms + queued + 150, exec_ms, queued, scanned, cache, rows_out,
                     pscan, ptot, local, remote, h])

    for i in range(QH_PLANTED["CC005"]):  # dashboard tile re-run all day
        add("SELECT region, SUM(revenue) FROM marts.daily_revenue WHERE day >= CURRENT_DATE - 30 GROUP BY 1",
            "BI_WH", "Medium", r.randint(4000, 9000), int(2.5 * GB), 40, 400, "h_dash_rev", cache=0.1)
    for i in range(QH_PLANTED["CC001"]):  # SELECT * + function on the clustering column
        add(f"SELECT * FROM raw.events WHERE DATE(event_ts) = '2026-03-{1 + i % 14:02d}'",
            "TRANSFORM_WH", "Large", r.randint(600_000, 900_000), int(r.uniform(250, 320) * GB),
            r.randint(9600, 9900), 10000, "h_events_scan", rows_out=r.randint(200_000, 400_000))
    for i in range(QH_PLANTED["CC002"]):  # exploding join spills
        add("SELECT o.*, e.* FROM marts.orders o JOIN raw.events e ON e.customer_id = o.customer_id",
            "TRANSFORM_WH", "Medium", r.randint(2_400_000, 3_600_000), int(80 * GB), 2000, 2400, "h_explode",
            local=int(120 * GB), remote=int(r.uniform(30, 50) * GB), rows_out=900_000_000, user="ETL")
    for i in range(QH_PLANTED["CC004"]):  # ETL warehouse saturated
        add(f"INSERT INTO staging.load_{i % 6} SELECT * FROM raw.landing_{i % 6}", "ETL_WH", "Small",
            r.randint(20_000, 60_000), int(r.uniform(0.2, 0.8) * GB), 50, 60, f"h_etl_{i % 6}",
            queued=r.randint(60_000, 240_000), user="ETL", qtype="INSERT")
    for i in range(QH_PLANTED["CC007"]):  # tiny lookups on a 2XL
        add(f"SELECT name FROM marts.dim_product WHERE product_id = {r.randint(1, 9999)}", "REPORTING_WH", "2X-Large",
            r.randint(300, 2500), int(r.uniform(1, 40) * 1024 ** 2), 1, 12, "h_lookup", rows_out=1)
    for i in range(QH_PLANTED["CC008"]):  # long query that fails at the end
        add("MERGE INTO marts.fct_orders t USING staging.orders s ON t.order_id = s.order_id WHEN MATCHED THEN UPDATE SET amount = s.amount",
            "TRANSFORM_WH", "Large", r.randint(1_100_000, 1_500_000), int(60 * GB), 3000, 3200, "h_merge",
            status="FAIL", err="Duplicate row detected during DML action", user="ETL", qtype="MERGE")
    for i in range(300):  # healthy background noise
        add(f"SELECT COUNT(*) FROM marts.fct_orders WHERE order_date = '2026-03-{1 + i % 14:02d}'",
            "BI_WH", "Small", r.randint(200, 900), int(r.uniform(5, 60) * 1024 ** 2), 2, 900, f"h_ok_{i % 40}")
    path = out / "query_history.csv"
    _write(path, QH_COLUMNS, rows)
    return path


def build_duckdb(out: str | Path) -> Path:
    """shop.duckdb with the same tables, typed, for SQL proof queries."""
    import duckdb
    paths = build(out)
    db = Path(out) / "shop.duckdb"
    if db.exists():
        db.unlink()
    con = duckdb.connect(str(db))
    for t in ("customers", "order_items", "refunds"):
        con.execute(f"CREATE TABLE {t} AS SELECT * FROM read_csv_auto('{paths[t]}', header=true)")
    con.execute(f"CREATE TABLE orders AS SELECT * FROM read_csv_auto('{paths['orders_clean']}', header=true)")
    con.close()
    return db


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "sample-data"
    print(build_duckdb(target))
    print(build_query_history(target))
