import csv
import json

from conftest import SKILLS, load_script, run_script

phi = load_script("phi-safe-handling", "phi_scan.py")


def read(path):
    with open(path) as f:
        return list(csv.DictReader(f))


def test_scan_finds_all_identifier_columns(data):
    cols, rows = phi.read_rows(str(data["patients"]))
    rep = phi.scan_rows(cols, rows)
    flagged = {c for c, e in rep.items() if e["phi"]}
    assert flagged == {"mrn", "first_name", "last_name", "dob", "ssn", "phone", "street", "city", "zip", "email", "age", "note"}
    assert rep["note"]["value_hits"]["NAME"] == 40, "names leaking into free text are caught via the name columns"
    assert rep["age"]["value_hits"]["AGE_OVER_89"] == 1
    assert rep["zip"]["value_hits"]["RESTRICTED_ZIP3"] == 1
    assert not rep["dx_code"]["phi"] and not rep["state"]["phi"]


def test_scan_output_never_contains_raw_values(data):
    p = run_script("phi-safe-handling", "phi_scan.py", "scan", data["patients"])
    assert p.returncode == 3
    for r in read(data["patients"]):
        for col in ("ssn", "phone", "email", "last_name", "mrn"):
            assert r[col] not in p.stdout, f"raw {col} leaked into scan output"


def test_redaction_removes_identifiers_and_keeps_linkage(data, tmp_path):
    out = tmp_path / "p.redacted.csv"
    p = run_script("phi-safe-handling", "phi_scan.py", "redact", data["patients"], "-o", out, "--ref-year", "2026",
                   env={"PHI_SALT": "test-salt"})
    assert json.loads(p.stdout)["residual_value_hits"] == {}
    raw, red = read(data["patients"]), read(out)
    for a, b in zip(raw, red):
        for col in ("mrn", "first_name", "last_name", "ssn", "phone", "email", "street", "city"):
            assert a[col] not in b[col]
            assert a[col] not in b["note"]
        assert b["state"] == a["state"] and b["dx_code"] == a["dx_code"]
        assert len(b["zip"]) == 3
    assert red[0]["age"] == "90+" and red[0]["dob"] == "<=1936"
    assert red[1]["zip"] == "000"
    assert red[2]["dob"] == raw[2]["dob"][:4]
    # same value -> same token (joins still work); phone in note == phone column token
    assert red[0]["phone"] in red[0]["note"]
    rescan = run_script("phi-safe-handling", "phi_scan.py", "scan", out)
    assert rescan.returncode == 0


def test_tokens_stable_per_salt():
    t1, t2 = phi.Tokenizer(b"a"), phi.Tokenizer(b"b")
    assert t1.token("SSN", "123-45-6789") == t1.token("SSN", "123-45-6789")
    assert t1.token("SSN", "123-45-6789") != t2.token("SSN", "123-45-6789")


def test_free_text_mode():
    p = run_script("phi-safe-handling", "phi_scan.py", "text",
                   "Pt Jordan Silva (MRN 4402219, DOB 03/14/1961) at 804-555-0199, jsilva@example.com, 10.1.2.3")
    out = json.loads(p.stdout)
    cats = {h["category"] for h in out["hits"]}
    assert {"NAME", "MRN", "DATE", "PHONE", "EMAIL", "IP"} <= cats
    for raw in ("Jordan Silva", "4402219", "804-555-0199", "jsilva@example.com", "10.1.2.3", "03/14"):
        assert raw not in out["redacted"]
    assert "1961" in out["redacted"]


def test_no_false_alarm_on_operational_data(data):
    cols, rows = phi.read_rows(str(data["order_items"]))
    assert not any(e["phi"] for e in phi.scan_rows(cols, rows).values())


def test_luhn_card_detection():
    hits = phi.scan_value("paid with 4111 1111 1111 1111 yesterday")
    assert hits and hits[0][0] == "ACCOUNT"
    assert not phi.scan_value("order 4111 1111 1111 1112")


def test_hook_blocks_raw_and_allows_redacted(data, tmp_path):
    payload = json.dumps({"tool_name": "Read", "tool_input": {"file_path": str(data["patients"])}})
    blocked = run_script("phi-safe-handling", "phi_scan.py", "hook", stdin=payload)
    assert blocked.returncode == 2 and "redact" in blocked.stderr
    ok = run_script("phi-safe-handling", "phi_scan.py", "hook",
                    stdin=json.dumps({"tool_name": "Read", "tool_input": {"file_path": str(data["order_items"])}}))
    assert ok.returncode == 0
    bash = run_script("phi-safe-handling", "phi_scan.py", "hook",
                      stdin=json.dumps({"tool_name": "Bash", "tool_input": {"command": f"head -5 {data['patients']}"}}))
    assert bash.returncode == 2
    off = run_script("phi-safe-handling", "phi_scan.py", "hook", stdin=payload, env={"PHI_GUARD": "off"})
    assert off.returncode == 0


def test_example_files_consistent():
    ex = SKILLS / "phi-safe-handling" / "examples"
    assert "REDACT BEFORE SHARING" in (ex / "scan.output.txt").read_text()
    assert "0 of 14 columns" in (ex / "rescan.output.txt").read_text()
