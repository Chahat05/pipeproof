import json

import duckdb
import pytest

from conftest import SKILLS, load_script, run_script

sr = load_script("sql-reviewer", "sql_review.py")
EX = SKILLS / "sql-reviewer" / "examples"


def rules(sql, schema=None):
    return [f.rule for f in sr.review_sql(sql, "q.sql", schema)]


def test_example_buggy_query_findings():
    fs = sr.review_sql((EX / "revenue_by_month.sql").read_text(), "revenue_by_month.sql")
    got = {(f.rule, f.severity) for f in fs}
    assert {("SR001", "high"), ("SR002", "high"), ("SR004", "high"), ("SR005", "medium"), ("SR007", "low")} <= got
    sr001 = next(f for f in fs if f.rule == "SR001")
    assert sr001.line == 11 and "order_items" in sr001.why


def test_fixed_query_is_clean():
    assert rules((EX / "revenue_by_month.fixed.sql").read_text()) == []


def test_fanout_proof_query_runs_and_shows_duplication(data):
    fs = sr.review_sql((EX / "revenue_by_month.sql").read_text())
    prove = next(f.prove for f in fs if f.rule == "SR001")
    # the example's NOT IN bug empties the CTE; neutralise it so the proof shows the fan-out itself
    prove = prove.replace("FROM refunds r)", "FROM refunds r WHERE r.order_id IS NOT NULL)")
    rows = duckdb.connect(str(data["db"]), read_only=True).execute(prove.rstrip(";")).fetchall()
    assert rows and all(n > 1 for _, n in rows)


def test_buggy_query_really_returns_wrong_answer(data):
    con = duckdb.connect(str(data["db"]), read_only=True)
    assert con.execute((EX / "revenue_by_month.sql").read_text().strip().rstrip(";")).fetchall() == []
    good = con.execute((EX / "revenue_by_month.fixed.sql").read_text().strip().rstrip(";")).fetchall()
    assert len(good) == 3


def test_fanout_heuristics():
    sql = "select c.name, sum(c.credit_limit) from customers c join orders o on o.customer_id = c.customer_id group by 1"
    assert "SR001" in rules(sql)
    one_to_one = "select sum(o.amount) from orders o join customers c on c.customer_id = o.customer_id"
    assert "SR001" not in rules(one_to_one)
    child_sum = "select o.order_id, sum(oi.qty) from orders o join order_items oi on oi.order_id = o.order_id group by 1"
    assert "SR001" not in rules(child_sum), "summing the many side at the parent grain is correct"
    distinct = "select sum(distinct o.amount) from orders o join order_items oi on oi.order_id = o.order_id"
    assert "SR001" not in rules(distinct)


def test_double_fanout_count_star():
    sql = ("select o.order_id, count(*) from orders o join payments p on p.order_id = o.order_id "
           "join shipments s on s.order_id = o.order_id group by 1")
    assert "SR001" in rules(sql)


def test_schema_makes_fanout_exact():
    sql = "select sum(a.amount) from accounts a join ledger l on l.acct = a.acct"
    assert "SR001" not in rules(sql)  # 'acct' does not look like a FK by name
    assert "SR001" in rules(sql, {"ledger": [{"entry_id"}], "accounts": [{"acct"}]})
    assert "SR001" not in rules(sql, {"ledger": [{"acct"}]})


@pytest.mark.parametrize("sql,rule", [
    ("select * from a where x not in (select y from b)", "SR002"),
    ("select a from t where b = null", "SR003"),
    ("select a from t where b <> null", "SR003"),
    ("select a.x from a left join b on b.id = a.b_id where b.flag = 1", "SR004"),
    ("select x from t where date(created_at) = '2026-01-01'", "SR005"),
    ("select x from t where upper(t.email) = 'A@B.COM'", "SR005"),
    ("select x from t where t.amount * 100 > 5", "SR005"),
    ("select x from t where name like '%son'", "SR006"),
    ("select x from t where status <> 'cancelled'", "SR007"),
    ("select x from t where created_at between '2026-01-01' and '2026-01-31'", "SR008"),
    ("select * from t", "SR009"),
    ("select distinct a.x from a join b on b.a_id = a.id", "SR010"),
    ("select x from a union select x from b", "SR011"),
    ("select a.x from a, b where a.id = b.id", "SR012"),
    ("with c as (select x from t order by x) select x from c", "SR013"),
    ("select sum(a) / count(b) from t", "SR014"),
])
def test_rule_positive(sql, rule):
    assert rule in rules(sql)


@pytest.mark.parametrize("sql,rule", [
    ("select * from a where not exists (select 1 from b where b.y = a.x)", "SR002"),
    ("select a from t where b is null", "SR003"),
    ("update t set b = null where id = 1", "SR003"),
    ("select a.x from a left join b on b.id = a.b_id and b.flag = 1", "SR004"),
    ("select a.x from a left join b on b.id = a.b_id where b.id is null", "SR004"),
    ("select x from t where created_at >= date '2026-01-01'", "SR005"),
    ("select x from t where status is distinct from 'cancelled'", "SR007"),
    ("select x from t where created_at >= '2026-01-01' and created_at < '2026-02-01'", "SR008"),
    ("select x from a union all select x from b", "SR011"),
    ("select sum(a) / nullif(count(b), 0) from t", "SR014"),
    ("-- where b = null\nselect a from t where note = 'x = null'", "SR003"),
])
def test_rule_negative(sql, rule):
    assert rule not in rules(sql)


def test_line_numbers_across_statements():
    sql = "select 1;\n\nselect a\nfrom t\nwhere b = null;"
    f = next(f for f in sr.review_sql(sql) if f.rule == "SR003")
    assert f.line == 5


def test_cli_json_and_exit_codes(tmp_path):
    q = tmp_path / "q.sql"
    q.write_text("select a from t where b = null")
    p = run_script("sql-reviewer", "sql_review.py", q, "--format", "json")
    assert p.returncode == 1 and json.loads(p.stdout)[0]["rule"] == "SR003"
    assert run_script("sql-reviewer", "sql_review.py", q, "--fail-on", "never").returncode == 0
    q.write_text("select x from t where x = 1")
    assert run_script("sql-reviewer", "sql_review.py", q).returncode == 0


def test_not_in_proof_query_finds_the_null(data):
    fs = sr.review_sql((EX / "revenue_by_month.sql").read_text())
    prove = next(f.prove for f in fs if f.rule == "SR002")
    n = duckdb.connect(str(data["db"]), read_only=True).execute(prove.split(";")[0]).fetchone()[0]
    assert n == data["planted"]["refunds_null_order_id"]
