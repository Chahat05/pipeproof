#!/usr/bin/env python3
"""phi_scan.py - find and redact HIPAA Safe Harbor identifiers in data samples BEFORE they reach a model.

A GUARDRAIL, NOT A COMPLIANCE TOOL. It reduces the chance that obvious identifiers leave your machine.
It does not de-identify data under HIPAA (that needs Safe Harbor review of all 18 identifier types by
your privacy officer, or Expert Determination), it misses identifiers it has no rule for (names in free
text without a name column, rare formats, images), and it can be wrong. Keep a human in the loop.

Stdlib only (Parquet input needs duckdb). Never prints raw identifier values: examples are masked.

Usage:
  python3 phi_scan.py scan   data.csv [--rows 5000] [--format text|json]     # exit 3 if PHI found
  python3 phi_scan.py redact data.csv -o data.redacted.csv [--salt-env PHI_SALT] [--ref-year 2026]
  python3 phi_scan.py text   "free text to check"                             # scan a string
  python3 phi_scan.py hook                                                    # Claude Code PreToolUse hook (stdin JSON)

Input: .csv/.tsv, .json (list of objects), .jsonl/.ndjson, .parquet (with duckdb), or plain text.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import sys
from pathlib import Path

# 3-digit ZIP prefixes with population <= 20,000 (HHS de-identification guidance, 2000 Census).
# Verify against current HHS guidance before relying on it.
RESTRICTED_ZIP3 = {"036", "059", "063", "102", "203", "556", "692", "790", "821", "823", "830", "831",
                   "878", "879", "884", "890", "893"}

# Column-name rules: (category, regex on the normalised column name)
COLUMN_RULES = [
    ("SSN", r"(^|_)(ssn|social_security|social_sec|sin)(_|$|num|number)"),
    ("MRN", r"(^|_)(mrn|medical_record|med_rec|patient_id|pat_id|chart_(no|num|number)|emr_id|ehr_id)(_|$)"),
    ("HEALTH_PLAN_ID", r"(member_id|subscriber_id|beneficiary|policy_(no|num|number|id)|insurance_id|medicaid|medicare|health_plan)"),
    ("ACCOUNT", r"(account_(no|num|number|id)|acct|iban|card_(no|num|number)|credit_card|routing)"),
    ("LICENSE", r"(license|licence|dea_(no|num)|certificate|passport|driver)"),
    ("VEHICLE", r"(^|_)(vin|license_plate|plate_(no|num|number))(_|$)"),
    ("DEVICE_ID", r"(device_id|serial_(no|num|number)|imei|udi|mac_address)"),
    ("NAME", r"(^|_)(first_?name|last_?name|middle_?name|full_?name|given_?name|family_?name|surname|maiden|patient_?name|fname|lname|name)(_|$)"),
    ("DATE", r"(^|_)(dob|birth|birthdate|date_of_birth|dod|death|admit|admission|discharge|service_date|visit_date|encounter_date|dos)(_|$|_date|_dt|_ts)"),
    ("AGE", r"(^|_)age(_|$|_years|_yrs)"),
    ("PHONE", r"(phone|mobile|cell|telephone|tel_|fax)"),
    ("EMAIL", r"(e_?mail)"),
    ("ADDRESS", r"(^|_)(address|addr|street|address_line|line_1|line1|line_2|line2)(_|$|\d)"),
    ("CITY", r"(^|_)(city|town|county|municipality)(_|$)"),
    ("ZIP", r"(^|_)(zip|zipcode|zip_code|postal|postcode|postal_code)(_|$)"),
    ("IP", r"(^|_)(ip|ip_address|ipv4|ipv6|client_ip)(_|$)"),
    ("URL", r"(^|_)(url|website|homepage|profile_link)(_|$)"),
    ("BIOMETRIC", r"(fingerprint|retina|voiceprint|face_?(image|photo)|photo|biometric)"),
]
COLUMN_RULES = [(c, re.compile(p)) for c, p in COLUMN_RULES]

# Value rules: (category, compiled regex). Order matters (SSN before PHONE etc.).
VALUE_RULES = [
    ("SSN", re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")),
    ("EMAIL", re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")),
    ("URL", re.compile(r"\bhttps?://[^\s,;\"']+", re.I)),
    ("IP", re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b")),
    ("MRN", re.compile(r"\b(?:MRN|MR#|Med(?:ical)?\s*Rec(?:ord)?\s*(?:No|#|Number)?)[:#\s\-]*[A-Z]?\d{5,10}\b", re.I)),
    ("PHONE", re.compile(r"(?<!\d)(?:\+?1[\s.\-]?)?\(?[2-9]\d{2}\)?[\s.\-]?[2-9]\d{2}[\s.\-]?\d{4}(?!\d)")),
    ("DATE", re.compile(r"\b(?:19|20)\d{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])\b|"
                        r"\b(?:0?[1-9]|1[0-2])/(?:0?[1-9]|[12]\d|3[01])/(?:19|20)?\d{2}\b|"
                        r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+(?:19|20)\d{2}\b")),
    ("VEHICLE", re.compile(r"\b(?=[A-HJ-NPR-Z0-9]*\d)(?=[A-HJ-NPR-Z0-9]*[A-HJ-NPR-Z])[A-HJ-NPR-Z0-9]{17}\b")),
]
CARD_RE = re.compile(r"\b(?:\d[ \-]?){13,19}\b")
TITLE_NAME_RE = re.compile(r"\b(?:Mr|Mrs|Ms|Miss|Dr|Pt|Patient)\.?\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})")
STREET_RE = re.compile(r"\b\d{1,6}\s+(?:[A-Z][a-z]+\s){1,3}(?:St|Street|Ave|Avenue|Rd|Road|Ln|Lane|Dr|Drive|Ct|Court|Blvd|Way|Pl|Place|Ter|Terrace)\b\.?")


TOKEN_RE = re.compile(r"\[[A-Z_]+_[0-9a-f]{8}\]|\[[A-Z_]+\]")
REDACTED_VALUE = {
    "DATE": re.compile(r"^(?:\d{4}|<=\d{4}|\[DATE\])$"),
    "ZIP": re.compile(r"^\d{3}$"),
    "AGE": re.compile(r"^(?:\d{1,2}|90\+)$"),
}


def is_redacted(cat, v: str) -> bool:
    v = v.strip()
    if TOKEN_RE.fullmatch(v):
        return True
    rx = REDACTED_VALUE.get(cat)
    return bool(rx and rx.match(v))


def norm_col(c: str) -> str:
    c = re.sub(r"([a-z])([A-Z])", r"\1_\2", c.strip())
    return re.sub(r"[^a-z0-9]+", "_", c.lower()).strip("_")


def luhn_ok(digits: str) -> bool:
    d = [int(x) for x in digits][::-1]
    total = sum(d[0::2]) + sum(sum(divmod(2 * x, 10)) for x in d[1::2])
    return total % 10 == 0


def mask_value(v: str) -> str:
    v = str(v)
    if len(v) <= 4:
        return "*" * len(v)
    return re.sub(r"[A-Za-z0-9]", "*", v[:-4]) + v[-4:] if re.search(r"\d", v[-4:]) else v[0] + re.sub(r"[A-Za-z0-9]", "*", v[1:])


# --------------------------------------------------------------------------- reading

def read_rows(path: str, limit: int | None = None):
    p = Path(path)
    low = p.name.lower()
    if low.endswith(".parquet"):
        import duckdb  # optional
        cur = duckdb.connect().execute(f"SELECT * FROM read_parquet('{path}')" + (f" LIMIT {limit}" if limit else ""))
        cols = [d[0] for d in cur.description]
        return cols, [{c: ("" if v is None else str(v)) for c, v in zip(cols, r)} for r in cur.fetchall()]
    text = p.read_text(errors="replace")
    if low.endswith((".jsonl", ".ndjson")):
        rows = [json.loads(ln) for ln in text.splitlines() if ln.strip()][:limit]
        cols = list(dict.fromkeys(k for r in rows for k in r))
        return cols, [{k: "" if r.get(k) is None else str(r.get(k)) for k in cols} for r in rows]
    if low.endswith(".json"):
        data = json.loads(text)
        rows = (data if isinstance(data, list) else [data])[:limit]
        cols = list(dict.fromkeys(k for r in rows for k in r))
        return cols, [{k: "" if r.get(k) is None else str(r.get(k)) for k in cols} for r in rows]
    if low.endswith((".csv", ".tsv", ".txt")) and low.endswith((".csv", ".tsv")):
        delim = "\t" if low.endswith(".tsv") else ","
        rd = csv.DictReader(io.StringIO(text), delimiter=delim)
        rows = []
        for i, r in enumerate(rd):
            if limit and i >= limit:
                break
            rows.append({k: (v or "") for k, v in r.items() if k is not None})
        return list(rd.fieldnames or []), rows
    return ["text"], [{"text": ln} for ln in text.splitlines()[:limit]]


# --------------------------------------------------------------------------- detection

def column_category(col: str):
    n = norm_col(col)
    for cat, rx in COLUMN_RULES:
        if rx.search(n):
            return cat
    return None


def scan_value(v: str, known_names=()):
    """Return list of (category, start, end) spans found in one value."""
    hits = []
    taken = [(m.start(), m.end()) for m in TOKEN_RE.finditer(v)]  # never re-flag our own tokens

    def free(s, e):
        return all(e <= a or s >= b for a, b in taken)

    for cat, rx in VALUE_RULES:
        for m in rx.finditer(v):
            if free(m.start(), m.end()):
                hits.append((cat, m.start(), m.end())); taken.append((m.start(), m.end()))
    for m in CARD_RE.finditer(v):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and luhn_ok(digits) and free(m.start(), m.end()):
            hits.append(("ACCOUNT", m.start(), m.end())); taken.append((m.start(), m.end()))
    for m in STREET_RE.finditer(v):
        if free(m.start(), m.end()):
            hits.append(("ADDRESS", m.start(), m.end())); taken.append((m.start(), m.end()))
    for m in TITLE_NAME_RE.finditer(v):
        if free(m.start(1), m.end(1)):
            hits.append(("NAME", m.start(1), m.end(1))); taken.append((m.start(1), m.end(1)))
    for name in known_names:
        for m in re.finditer(rf"\b{re.escape(name)}\b", v):
            if free(m.start(), m.end()):
                hits.append(("NAME", m.start(), m.end())); taken.append((m.start(), m.end()))
    return sorted(hits, key=lambda h: h[1])


def scan_rows(cols, rows):
    col_cat = {c: column_category(c) for c in cols}
    name_cols = [c for c in cols if col_cat[c] == "NAME"]
    known = sorted({r[c].strip() for r in rows for c in name_cols if len(r.get(c, "").strip()) >= 3}, key=len, reverse=True)
    report = {}
    for c in cols:
        entry = {"column": c, "by_name": col_cat[c], "value_hits": {}, "examples": [], "non_empty": 0}
        for r in rows:
            v = r.get(c, "")
            if not v:
                continue
            entry["non_empty"] += 1
            for cat, s, e in scan_value(v, known if c not in name_cols else ()):
                entry["value_hits"][cat] = entry["value_hits"].get(cat, 0) + 1
                if len(entry["examples"]) < 3:
                    entry["examples"].append(f"{cat}: {mask_value(v[s:e])}")
        if col_cat[c] == "AGE":
            over = sum(1 for r in rows if re.fullmatch(r"\d{1,3}", r.get(c, "") or "") and int(r[c]) > 89)
            if over:
                entry["value_hits"]["AGE_OVER_89"] = over
        if col_cat[c] == "ZIP":
            restricted = sum(1 for r in rows if (r.get(c) or "")[:3] in RESTRICTED_ZIP3)
            if restricted:
                entry["value_hits"]["RESTRICTED_ZIP3"] = restricted
        vals = [r.get(c, "") for r in rows if r.get(c, "")]
        entry["already_redacted"] = bool(vals) and all(is_redacted(col_cat[c], v) for v in vals)
        by_name = entry["by_name"] if not entry["already_redacted"] else None
        cats = set(entry["value_hits"]) | ({by_name} if by_name else set())
        entry["phi"] = bool(cats - {"AGE"}) or "AGE_OVER_89" in cats
        report[c] = entry
    return report


# --------------------------------------------------------------------------- redaction

class Tokenizer:
    def __init__(self, salt: bytes):
        self.salt = salt

    def token(self, cat: str, value: str) -> str:
        h = hmac.new(self.salt, f"{cat}:{value.strip().lower()}".encode(), hashlib.sha256).hexdigest()[:8]
        return f"[{cat}_{h}]"


def year_of(v: str):
    m = re.search(r"(19|20)\d{2}", v)
    if m:
        return int(m.group(0))
    m = re.search(r"\b\d{1,2}/\d{1,2}/(\d{2})\b", v)
    if m:
        yy = int(m.group(1))
        return 2000 + yy if yy <= dt.date.today().year % 100 else 1900 + yy
    return None


def redact_date(v: str, ref_year: int, is_birth: bool) -> str:
    y = year_of(v)
    if y is None:
        return "[DATE]"
    if is_birth and ref_year - y > 89:
        return f"<={ref_year - 90}"
    return str(y)


def redact_text(v: str, tok: Tokenizer, ref_year: int, known=()):
    out, last = [], 0
    for cat, s, e in scan_value(v, known):
        out.append(v[last:s])
        frag = v[s:e]
        out.append(redact_date(frag, ref_year, True) if cat == "DATE" else tok.token(cat, frag))  # any year >89y ago is aggregated
        last = e
    out.append(v[last:])
    return "".join(out)


def redact_rows(cols, rows, tok: Tokenizer, ref_year: int, report=None):
    report = report or scan_rows(cols, rows)
    col_cat = {c: column_category(c) for c in cols}
    name_cols = [c for c in cols if col_cat[c] == "NAME"]
    known = sorted({r[c].strip() for r in rows for c in name_cols if len(r.get(c, "").strip()) >= 3}, key=len, reverse=True)
    out = []
    for r in rows:
        nr = {}
        for c in cols:
            v = r.get(c, "")
            cat = col_cat[c]
            if not v:
                nr[c] = v
            elif cat == "DATE":
                nr[c] = redact_date(v, ref_year, bool(re.search(r"dob|birth", norm_col(c))))
            elif cat == "AGE":
                nr[c] = "90+" if re.fullmatch(r"\d{1,3}", v) and int(v) > 89 else v
            elif cat == "ZIP":
                z = re.sub(r"\D", "", v)[:3]
                nr[c] = "000" if z in RESTRICTED_ZIP3 or len(z) < 3 else z
            elif cat in ("ADDRESS", "CITY", "BIOMETRIC"):
                nr[c] = f"[{cat}]"
            elif cat:
                nr[c] = tok.token(cat, v)
            elif report[c]["value_hits"]:
                nr[c] = redact_text(v, tok, ref_year, known)
            else:
                nr[c] = v
        out.append(nr)
    return out


def write_rows(path, cols, rows):
    low = path.lower()
    if low.endswith((".jsonl", ".ndjson")):
        Path(path).write_text("".join(json.dumps(r) + "\n" for r in rows))
    elif low.endswith(".json"):
        Path(path).write_text(json.dumps(rows, indent=2))
    else:
        with open(path, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols, delimiter="\t" if low.endswith(".tsv") else ",")
            w.writeheader()
            w.writerows(rows)


# --------------------------------------------------------------------------- reporting

def render_report(path, report, n_rows):
    phi_cols = [e for e in report.values() if e["phi"]]
    lines = [f"PHI scan: {path}  ({n_rows} rows sampled)",
             "Guardrail only - not a HIPAA de-identification or compliance determination.", ""]
    if not phi_cols:
        lines.append("No identifiers matched the rules. That is not proof the data is free of PHI.")
    for e in phi_cols:
        why = []
        if e["by_name"]:
            why.append(f"column name -> {e['by_name']}")
        if e["value_hits"]:
            why.append("values: " + ", ".join(f"{k} x{v}" for k, v in sorted(e["value_hits"].items())))
        lines.append(f"PHI   {e['column']:20} {'; '.join(why)}")
        if e["examples"]:
            lines.append(f"      masked examples: {', '.join(e['examples'])}")
    red = [e["column"] for e in report.values() if e.get("already_redacted")]
    if red:
        lines += ["", "already redacted: " + ", ".join(red)]
    clean = [e["column"] for e in report.values() if not e["phi"] and not e.get("already_redacted")]
    if clean:
        lines += ["", "no rule matched: " + ", ".join(clean)]
    lines += ["", f"{len(phi_cols)} of {len(report)} columns contain likely identifiers -> "
                  + ("REDACT BEFORE SHARING" if phi_cols else "no matches")]
    return "\n".join(lines) + "\n"


def get_salt(env_name: str | None):
    if env_name and os.environ.get(env_name):
        return os.environ[env_name].encode()
    return secrets.token_bytes(32)  # tokens consistent within this run only


DATA_EXT = (".csv", ".tsv", ".json", ".jsonl", ".ndjson", ".parquet")


def hook_main():
    """Claude Code PreToolUse hook: block Read of data files that contain PHI. Exit 2 = block (stderr to Claude)."""
    if os.environ.get("PHI_GUARD", "").lower() in ("off", "0", "false"):
        return 0
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0
    ti = payload.get("tool_input", {}) or {}
    candidates = []
    if payload.get("tool_name") == "Read" and ti.get("file_path"):
        candidates.append(ti["file_path"])
    elif payload.get("tool_name") == "Bash":
        cmd = ti.get("command", "")
        if re.search(r"\b(cat|head|tail|less|more|bat|column|csvlook|duckdb|sqlite3|jq)\b", cmd):
            candidates += re.findall(r"[\w./~\-]+(?:%s)" % "|".join(re.escape(e) for e in DATA_EXT), cmd)
    for f in candidates:
        p = Path(os.path.expanduser(f))
        if not p.name.lower().endswith(DATA_EXT) or ".redacted." in p.name or not p.is_file():
            continue
        try:
            cols, rows = read_rows(str(p), 200)
        except Exception:
            continue
        rep = scan_rows(cols, rows)
        hits = [e["column"] for e in rep.values() if e["phi"]]
        if hits:
            here = Path(__file__).resolve()
            sys.stderr.write(
                f"phi-guard blocked reading {p.name}: likely identifiers in columns {hits[:8]}. "
                f"Create a redacted copy first: python3 {here} redact {p} -o {p.with_suffix('')}.redacted{p.suffix} "
                f"and read that instead. (Set PHI_GUARD=off to bypass if the data is synthetic.)\n")
            return 2
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["scan", "redact", "text", "hook"])
    ap.add_argument("target", nargs="?")
    ap.add_argument("-o", "--output")
    ap.add_argument("--rows", type=int, default=5000, help="rows to sample for scan (default 5000)")
    ap.add_argument("--salt-env", default="PHI_SALT", help="env var holding the token salt (else random per run)")
    ap.add_argument("--ref-year", type=int, default=dt.date.today().year)
    ap.add_argument("--format", choices=["text", "json"], default="text")
    a = ap.parse_args(argv)
    if a.command == "hook":
        return hook_main()
    if not a.target:
        ap.error("target required")
    if a.command == "text":
        hits = scan_value(a.target)
        tok = Tokenizer(get_salt(a.salt_env))
        print(json.dumps({"hits": [{"category": c, "masked": mask_value(a.target[s:e])} for c, s, e in hits],
                          "redacted": redact_text(a.target, tok, a.ref_year)}, indent=2))
        return 3 if hits else 0
    if a.command == "scan":
        cols, rows = read_rows(a.target, a.rows)
        rep = scan_rows(cols, rows)
        if a.format == "json":
            print(json.dumps({"file": a.target, "rows_sampled": len(rows), "columns": list(rep.values())}, indent=2))
        else:
            sys.stdout.write(render_report(a.target, rep, len(rows)))
        return 3 if any(e["phi"] for e in rep.values()) else 0
    cols, rows = read_rows(a.target, None)
    out = redact_rows(cols, rows, Tokenizer(get_salt(a.salt_env)), a.ref_year)
    dest = a.output or str(Path(a.target).with_suffix("")) + ".redacted" + Path(a.target).suffix
    write_rows(dest, cols, out)
    remaining = scan_rows(cols, out)
    residual = {c: e["value_hits"] for c, e in remaining.items()
                if {k for k in e["value_hits"] if k not in ("AGE_OVER_89",)}}
    print(json.dumps({"written": dest, "rows": len(out), "residual_value_hits": residual,
                      "note": "Review residual hits and free-text columns by hand before sharing."}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
