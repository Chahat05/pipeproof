#!/usr/bin/env python3
"""triage_log.py - turn a failed pipeline's log into evidence: first error, stack frames, known signature.

Stdlib only. Reads Airflow / dbt / Spark / Python / Snowflake-style logs (any text).

Usage:
  python3 triage_log.py run.log [--code-root ./src] [--format text|json] [--context 3]
  kubectl logs pod | python3 triage_log.py -

What it reports (each with log line numbers so the claim can be checked):
  - first_error: the earliest error line (the root cause is usually the first error, not the last)
  - exception: type + message of the innermost Python/Java exception
  - frames: stack frames, with the innermost frame in *your* code (not site-packages) marked
  - signatures: matches from references/signatures.json, with likely causes, checks and a fix direction
  - timeline: first/last timestamps and retry attempts seen
  - unknowns: what the log cannot tell you
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SIGNATURES = HERE.parent / "references" / "signatures.json"

ERROR_RE = re.compile(r"\b(ERROR|FATAL|CRITICAL|Traceback \(most recent call last\)|Exception|Error:|FAILED|failed with)\b")
NOISE_RE = re.compile(r"(DeprecationWarning|FutureWarning|0 errors|no errors|error_count=0|errors: 0|\bwarn\b)", re.I)
PY_FRAME = re.compile(r'^\s*File "([^"]+)", line (\d+), in (\S+)')
JAVA_FRAME = re.compile(r"^\s*at ([\w\.$<>]+)\(([\w\.]+):(\d+)\)")
EXC_LINE = re.compile(r"^(?:[\w\.]+\.)?([A-Z]\w*(?:Error|Exception|Exit|Interrupt|Failure))(?::\s*(.*))?$")
PY_EXC = re.compile(r"^(?:[A-Za-z_][\w]*\.)*([A-Z]\w+)(?::\s*(.*))?$")  # last line of a Python traceback
TS_RE = re.compile(r"(\d{4}-\d{2}-\d{2},?[T ]\s?\d{2}:\d{2}:\d{2}|\d{2}/\d{2}/\d{2} \d{2}:\d{2}:\d{2})")
ATTEMPT_RE = re.compile(r"(?:attempt|try)[\s#=:]*(\d+)(?:\s*(?:of|/)\s*(\d+))?", re.I)
LIB_HINTS = ("site-packages", "dist-packages", "/lib/python", "/usr/lib/", "pyspark/", "py4j", "airflow/models",
             "airflow/task", "<frozen", "org.apache.", "java.", "scala.", "sun.")


def load_signatures(path=SIGNATURES):
    sigs = json.loads(Path(path).read_text())
    for s in sigs:
        s["_re"] = re.compile(s["pattern"], re.M)
    return sigs


def parse_tracebacks(lines):
    """Return a list of tracebacks: {start, frames:[{file,line,func,log_line,user}], exception, message, exc_line}."""
    tbs, i = [], 0
    while i < len(lines):
        if "Traceback (most recent call last)" in lines[i]:
            tb = {"start": i + 1, "frames": [], "exception": None, "message": None, "exc_line": None, "kind": "python"}
            j = i + 1
            while j < len(lines):
                m = PY_FRAME.search(_strip_prefix(lines[j]))
                if m:
                    f = m.group(1)
                    nxt = _strip_prefix(lines[j + 1]).strip() if j + 1 < len(lines) else ""
                    src = nxt if nxt and not PY_FRAME.search(nxt) and not EXC_LINE.match(nxt) else None
                    tb["frames"].append({"file": f, "line": int(m.group(2)), "func": m.group(3), "log_line": j + 1,
                                         "user": not any(h in f for h in LIB_HINTS), "src": src})
                    j += 1
                    continue
                stripped = _strip_prefix(lines[j]).strip()
                em = PY_EXC.match(stripped) if not lines[j].startswith((" ", "\t")) else EXC_LINE.match(stripped)
                if em and tb["frames"]:
                    tb["exception"], tb["message"], tb["exc_line"] = em.group(1), (em.group(2) or "").strip(), j + 1
                    break
                if stripped == "" or stripped.startswith("^") or stripped.startswith("~") or not tb["frames"] or \
                        lines[j].startswith((" ", "\t")) or _strip_prefix(lines[j]).startswith((" ", "\t")):
                    j += 1
                    continue
                break
            tbs.append(tb)
            i = j + 1
            continue
        stripped = _strip_prefix(lines[i]).strip()
        em = EXC_LINE.match(stripped)
        if em and i + 1 < len(lines) and JAVA_FRAME.search(lines[i + 1]):
            tb = {"start": i + 1, "frames": [], "exception": em.group(1), "message": (em.group(2) or "").strip(),
                  "exc_line": i + 1, "kind": "java"}
            j = i + 1
            while j < len(lines) and (JAVA_FRAME.search(lines[j]) or lines[j].strip().startswith("...")):
                m = JAVA_FRAME.search(lines[j])
                if m:
                    tb["frames"].append({"file": m.group(2), "line": int(m.group(3)), "func": m.group(1),
                                         "log_line": j + 1, "user": not any(m.group(1).startswith(h) for h in LIB_HINTS)})
                j += 1
            tbs.append(tb)
            i = j
            continue
        i += 1
    return tbs


def _strip_prefix(line: str) -> str:
    """Drop a leading '[2026-01-02 ...] {file.py:12} INFO - ' style log prefix."""
    m = re.match(r"^\[[^\]]+\]\s+(?:\{[^}]+\}\s+)?(?:[A-Z]+\s+-\s+)?(.*)$", line)
    return m.group(1) if m else line


def first_error(lines):
    for i, ln in enumerate(lines):
        if ERROR_RE.search(ln) and not NOISE_RE.search(ln):
            return {"log_line": i + 1, "text": ln.strip()[:300]}
    return None


def timeline(lines):
    ts = [m.group(1) for ln in lines for m in [TS_RE.search(ln[:40])] if m]
    attempts = sorted({int(m.group(1)) for ln in lines for m in [ATTEMPT_RE.search(ln)] if m and "attempt" in ln.lower()})
    return {"first_ts": ts[0] if ts else None, "last_ts": ts[-1] if ts else None, "attempts_seen": attempts}


def match_signatures(text, lines, sigs):
    hits = []
    for s in sigs:
        m = s["_re"].search(text)
        if not m:
            continue
        line_no = text.count("\n", 0, m.start()) + 1
        hits.append({"id": s["id"], "category": s["category"], "title": s["title"], "log_line": line_no,
                     "evidence": lines[line_no - 1].strip()[:300], "captured": [g for g in m.groups() if g][-1:] or [],
                     "likely_causes": s["likely_causes"], "checks": s["checks"], "fix": s["fix"]})
    hits.sort(key=lambda h: h["log_line"])
    return hits


def code_context(frame, code_root, n=3):
    if not code_root:
        return None
    root = Path(code_root)
    cand = Path(frame["file"])
    paths = [cand] if cand.is_absolute() else []
    paths += [root / cand.name] + list(root.rglob(cand.name))[:3]
    for p in paths:
        if p.is_file():
            src = p.read_text(errors="replace").splitlines()
            lo, hi = max(0, frame["line"] - 1 - n), min(len(src), frame["line"] + n)
            here = src[frame["line"] - 1].strip() if frame["line"] <= len(src) else None
            logged = frame.get("src")
            matches = None if not logged else (here == logged)
            return {"path": str(p), "matches_log": matches,
                    "lines": [f"{k + 1:>5}{'>' if k + 1 == frame['line'] else ' '} {src[k]}" for k in range(lo, hi)]}
    return None


def triage(text: str, code_root=None, sigs=None, context=3):
    sigs = sigs if sigs is not None else load_signatures()
    lines = text.splitlines()
    tbs = parse_tracebacks(lines)
    fe = first_error(lines)
    hits = match_signatures(text, lines, sigs)
    root_tb = tbs[0] if tbs else None  # first traceback = closest to root cause
    innermost_user = None
    if root_tb:
        users = [f for f in root_tb["frames"] if f["user"]]
        innermost_user = (users[-1] if root_tb["kind"] == "python" else users[0]) if users else None
    exc = None
    if root_tb and root_tb["exception"]:
        exc = {"type": root_tb["exception"], "message": root_tb["message"], "log_line": root_tb["exc_line"]}
    # chained exceptions: python prints the original first ("During handling ... another exception")
    chained = "During handling of the above exception" in text or "The above exception was the direct cause" in text
    unknowns = []
    if not tbs:
        unknowns.append("No stack trace in the log: the failing code location is not shown.")
    if not hits:
        unknowns.append("No known failure signature matched: diagnose from the first error and the stack trace.")
    if root_tb and not innermost_user:
        unknowns.append("Every stack frame is library code: the call site in your code is not in this log.")
    if len(tbs) > 1:
        unknowns.append(f"{len(tbs)} stack traces found; the first is reported as the root cause, later ones are often consequences.")
    tl = timeline(lines)
    code = code_context(innermost_user, code_root, context) if innermost_user else None
    if code and code["matches_log"] is False:
        unknowns.append(f"The source at {code['path']}:{innermost_user['line']} differs from the line printed in the log: "
                        "the code changed since this run (or a different file has that name).")
    if hits and fe and hits[0]["log_line"] < fe["log_line"]:
        unknowns.append(f"A known failure signature (line {hits[0]['log_line']}) appears BEFORE the first ERROR line "
                        f"({fe['log_line']}): treat the earlier line as the likely root cause.")
    if len(tl["attempts_seen"]) > 1:
        unknowns.append(f"Retries seen (attempts {tl['attempts_seen']}): check whether the error is the same on every attempt.")
    result = {
        "first_error": fe, "exception": exc, "chained_exception": chained,
        "innermost_user_frame": innermost_user,
        "code": code,
        "frames": root_tb["frames"] if root_tb else [], "tracebacks_found": len(tbs),
        "signatures": hits, "timeline": tl, "unknowns": unknowns,
    }
    return result


def render(r):
    out = ["PIPELINE TRIAGE", ""]
    if r["first_error"]:
        out.append(f"first error   line {r['first_error']['log_line']}: {r['first_error']['text']}")
    if r["exception"]:
        e = r["exception"]
        out.append(f"exception     line {e['log_line']}: {e['type']}: {e['message']}")
        if r["chained_exception"]:
            out.append("              (chained: the FIRST exception printed is the original cause)")
    f = r["innermost_user_frame"]
    if f:
        out.append(f"your code     {f['file']}:{f['line']} in {f['func']}  (log line {f['log_line']})")
    if r["code"]:
        tag = {True: "matches the log", False: "DIFFERS from the log", None: "not compared"}[r["code"]["matches_log"]]
        out.append(f"              {r['code']['path']}  (source line {tag})")
        out += ["              " + ln for ln in r["code"]["lines"]]
    for h in r["signatures"]:
        out += ["", f"signature     {h['id']} ({h['category']}): {h['title']}",
                f"  evidence    line {h['log_line']}: {h['evidence']}",
                "  likely      " + "; ".join(h["likely_causes"]),
                "  check next  " + "; ".join(h["checks"]),
                "  fix         " + h["fix"]]
    tl = r["timeline"]
    out += ["", f"timeline      {tl['first_ts']} -> {tl['last_ts']}  attempts: {tl['attempts_seen'] or 'n/a'}"]
    if r["unknowns"]:
        out += ["", "not determined from this log:"] + [f"  - {u}" for u in r["unknowns"]]
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("log", help="log file or - for stdin")
    ap.add_argument("--code-root", help="repo root, to print the source lines around the failing frame")
    ap.add_argument("--signatures", default=str(SIGNATURES))
    ap.add_argument("--format", choices=["text", "json"], default="text")
    ap.add_argument("--context", type=int, default=3)
    a = ap.parse_args(argv)
    text = sys.stdin.read() if a.log == "-" else Path(a.log).read_text(errors="replace")
    r = triage(text, a.code_root, load_signatures(a.signatures), a.context)
    print(json.dumps(r, indent=2) if a.format == "json" else render(r), end="" if a.format == "text" else "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
