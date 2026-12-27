#!/usr/bin/env python3
"""dbt_review.py - review a dbt project for the problems that ship wrong data, without running dbt.

Stdlib only (PyYAML used if installed, with a built-in fallback for schema files).
Reads models/**/*.sql and models/**/*.yml. If target/manifest.json exists it is not required.

Usage:
  python3 dbt_review.py path/to/dbt_project [--models fct_orders,dim_customers] [--format text|json]
                        [--fail-on high|medium|low|never] [--no-sql-review]

Checks (id, severity):
  DBT001 high    ref() to a model that does not exist in the project
  DBT002 high    incremental model without is_incremental() filter (full re-insert every run)
  DBT003 high    incremental model without unique_key (re-runs and late data create duplicates)
  DBT004 high    model in marts/ (or any fct_/dim_) with no unique + not_null test on any column (no grain test)
  DBT005 medium  hard-coded relation (db.schema.table) instead of ref()/source()
  DBT006 medium  mart/intermediate model selecting directly from source() (skips staging)
  DBT007 medium  column documented in YAML that the model SQL never mentions (stale docs/tests)
  DBT008 low     model has no YAML entry at all (undocumented, untested)
  DBT009 low     SELECT * in a mart model
  DBT010 medium  is_incremental() filter uses '>' on a timestamp (drops rows sharing the max timestamp / late data)
  DBT011 low     source() to a source not declared in any sources YAML
  + the sql-reviewer rules (fan-out joins, NULL logic, non-sargable filters) on the Jinja-stripped SQL,
    when the sibling sql-reviewer skill is installed.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

SEV = {"high": 3, "medium": 2, "low": 1}
HERE = Path(__file__).resolve().parent


@dataclass
class Finding:
    rule: str
    severity: str
    model: str
    file: str
    line: int
    message: str
    fix: str


# --------------------------------------------------------------------------- yaml

def load_yaml(text: str):
    try:
        import yaml  # type: ignore
        return yaml.safe_load(text) or {}
    except ImportError:
        return _mini_yaml(text)


def _mini_yaml(text: str):
    """Tiny fallback that extracts models/sources -> names, columns, tests from dbt schema files."""
    data = {"models": [], "sources": []}
    section, cur, col, src = None, None, None, None
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        ind = len(raw) - len(raw.lstrip())
        line = raw.strip()
        if ind == 0 and line.rstrip(":") in ("models", "sources"):
            section = line.rstrip(":")
            continue
        m = re.match(r"-\s+name:\s*['\"]?([\w\-]+)", line)
        if section == "models" and m and ind <= 2:
            cur = {"name": m.group(1), "columns": [], "tests": [], "data_tests": [], "config": {}}
            data["models"].append(cur)
            col = None
            continue
        if section == "sources" and m and ind <= 2:
            src = {"name": m.group(1), "tables": []}
            data["sources"].append(src)
            continue
        if section == "sources" and m and src is not None:
            src["tables"].append({"name": m.group(1)})
            continue
        if section == "models" and cur is not None and m:
            col = {"name": m.group(1), "tests": []}
            cur["columns"].append(col)
            continue
        tm = re.match(r"-\s+['\"]?(unique|not_null|accepted_values|relationships|dbt_utils\.\w+)", line)
        if tm and col is not None:
            col["tests"].append(tm.group(1))
        elif tm and cur is not None:
            cur["tests"].append(tm.group(1))
    return data


def test_names(tests):
    names = []
    for t in tests or []:
        if isinstance(t, str):
            names.append(t)
        elif isinstance(t, dict):
            names += list(t.keys())
    return names


# --------------------------------------------------------------------------- project

def scan(project: Path):
    models, yml_models, sources = {}, {}, set()
    roots = [project / "models"] if (project / "models").is_dir() else [project]
    for root in roots:
        for p in root.rglob("*.sql"):
            models[p.stem] = p
        for p in list(root.rglob("*.yml")) + list(root.rglob("*.yaml")):
            d = load_yaml(p.read_text())
            if not isinstance(d, dict):
                continue
            for m in d.get("models", []) or []:
                if isinstance(m, dict) and m.get("name"):
                    yml_models[m["name"]] = (m, p)
            for s in d.get("sources", []) or []:
                for t in (s.get("tables") or []):
                    sources.add((s.get("name"), t.get("name")))
    return models, yml_models, sources


def strip_jinja(sql: str) -> str:
    """Render ref()/source()/config() to plain identifiers so SQL rules can read the model."""
    s = re.sub(r"\{\{\s*ref\(\s*['\"]([\w\.\-]+)['\"]\s*(?:,\s*['\"][\w\.\-]+['\"])?\s*\)\s*\}\}", r"\1", sql)
    s = re.sub(r"\{\{\s*source\(\s*['\"]([\w\-]+)['\"]\s*,\s*['\"]([\w\-]+)['\"]\s*\)\s*\}\}", r"\1.\2", s)
    s = re.sub(r"\{\{\s*this\s*\}\}", "this_model", s)
    s = re.sub(r"\{\{.*?\}\}", "jinja_expr", s, flags=re.S)
    s = re.sub(r"\{%-?\s*(if|endif|else|elif|for|endfor|set|macro|endmacro)[^%]*-?%\}", " ", s, flags=re.S)
    s = re.sub(r"\{#.*?#\}", " ", s, flags=re.S)
    return s


def line_no(text, pos):
    return text.count("\n", 0, pos) + 1


def config_of(sql: str):
    m = re.search(r"\{\{\s*config\((.*?)\)\s*\}\}", sql, re.S)
    cfg = {}
    if m:
        for k, v in re.findall(r"(\w+)\s*=\s*(\[[^\]]*\]|'[^']*'|\"[^\"]*\"|[\w\.]+)", m.group(1)):
            cfg[k] = v.strip("'\"")
    return cfg


def sql_reviewer():
    p = HERE.parent.parent / "sql-reviewer" / "scripts" / "sql_review.py"
    if not p.exists():
        return None
    spec = importlib.util.spec_from_file_location("sql_review", p)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["sql_review"] = mod
    spec.loader.exec_module(mod)
    return mod


def review(project: str | Path, only=None, run_sql_review=True):
    project = Path(project)
    models, yml_models, sources = scan(project)
    yml_cfg = {}
    pj = project / "dbt_project.yml"
    if pj.exists():
        yml_cfg = load_yaml(pj.read_text()) or {}
    sr = sql_reviewer() if run_sql_review else None
    out: list[Finding] = []
    for name, path in sorted(models.items()):
        if only and name not in only:
            continue
        sql = path.read_text()
        rel = str(path.relative_to(project)) if path.is_relative_to(project) else str(path)
        cfg = config_of(sql)
        mat = cfg.get("materialized", "")
        is_mart = "/marts/" in "/" + rel.replace("\\", "/") or name.startswith(("fct_", "dim_", "fact_"))
        is_int = "/intermediate/" in "/" + rel or name.startswith("int_")
        # DBT001 missing refs
        for m in re.finditer(r"ref\(\s*['\"]([\w\-]+)['\"]", sql):
            if m.group(1) not in models:
                out.append(Finding("DBT001", "high", name, rel, line_no(sql, m.start()),
                                   f"ref('{m.group(1)}') points to a model that does not exist in this project.",
                                   "Fix the model name (or add the package that provides it); `dbt parse` in CI catches this."))
        # DBT011 undeclared sources
        for m in re.finditer(r"source\(\s*['\"]([\w\-]+)['\"]\s*,\s*['\"]([\w\-]+)['\"]", sql):
            if sources and (m.group(1), m.group(2)) not in sources:
                out.append(Finding("DBT011", "low", name, rel, line_no(sql, m.start()),
                                   f"source('{m.group(1)}', '{m.group(2)}') is not declared in any sources YAML.",
                                   "Declare it with loaded_at_field + freshness so stale sources fail loudly."))
        # incremental
        if mat == "incremental":
            if "is_incremental()" not in sql:
                out.append(Finding("DBT002", "high", name, rel, 1,
                                   "Incremental model has no {% if is_incremental() %} filter: every run re-reads and "
                                   "re-inserts the full source.",
                                   "Add a filter on a reliable watermark inside {% if is_incremental() %} ... {% endif %}."))
            if "unique_key" not in cfg:
                out.append(Finding("DBT003", "high", name, rel, 1,
                                   "Incremental model without unique_key appends rows: a re-run, a retry or a late "
                                   "update inserts duplicates.",
                                   "Set unique_key to the model's grain (and incremental_strategy='merge' or "
                                   "'delete+insert'), plus a unique test on that key."))
            fm = re.search(r"is_incremental\(\)\s*%\}(.*?)\{%-?\s*endif", sql, re.S)
            if fm and re.search(r"\w*(?:_at|_ts|timestamp|updated|loaded)\w*\s*>\s*\(", fm.group(1), re.I) and \
                    not re.search(r">=", fm.group(1)):
                out.append(Finding("DBT010", "medium", name, rel, line_no(sql, fm.start()),
                                   "The incremental filter uses '>' max(timestamp): rows that share the max timestamp "
                                   "or arrive late are skipped forever.",
                                   "Use '>=' with a lookback window (e.g. max(ts) - interval '3 days') and rely on "
                                   "unique_key to de-duplicate."))
        # hard-coded relations
        clean = strip_jinja(re.sub(r"--[^\n]*", "", sql))
        for m in re.finditer(r"\b(?:FROM|JOIN)\s+([A-Za-z_]\w*\.[A-Za-z_]\w*\.[A-Za-z_]\w*|[A-Za-z_]\w*\.[A-Za-z_]\w*)\b", clean, re.I):
            ident = m.group(1)
            raw_has = re.search(re.escape(ident), re.sub(r"\{\{.*?\}\}", "", sql, flags=re.S))
            if raw_has and not ident.lower().startswith(("this_model", "jinja_expr")):
                out.append(Finding("DBT005", "medium", name, rel, line_no(clean, m.start()),
                                   f"Hard-coded relation {ident}: dbt cannot see this dependency (no lineage, wrong "
                                   f"build order) and it will not follow dev/prod targets.",
                                   "Replace with {{ ref('...') }} or {{ source('...', '...') }}."))
        if (is_mart or is_int) and "source(" in sql:
            m = re.search(r"source\(", sql)
            out.append(Finding("DBT006", "medium", name, rel, line_no(sql, m.start()),
                               "Mart/intermediate model reads a source() directly, skipping the staging layer "
                               "(renames, casts and de-dup get re-implemented here).",
                               "Select from the staging model of that source instead."))
        if is_mart and re.search(r"select\s+\*\s+from", clean, re.I) and not re.search(r"\bwith\b", clean, re.I):
            out.append(Finding("DBT009", "low", name, rel, 1, "SELECT * in a mart: upstream columns leak into the public "
                               "model and a new upstream column changes the contract.", "List the columns explicitly."))
        if is_mart and re.search(r"select\s+\*\s+from\s+\w+\s*(?:\)|$)\s*$", clean.strip(), re.I | re.S):
            out.append(Finding("DBT009", "low", name, rel, 1, "Final SELECT * in a mart model.", "List the columns explicitly."))
        # YAML coverage
        ym = yml_models.get(name)
        if not ym:
            out.append(Finding("DBT008", "low" if not is_mart else "medium", name, rel, 1,
                               "Model has no YAML entry: no description, no tests.",
                               "Add it to a schema .yml with a description and grain tests."))
        else:
            spec, ypath = ym
            cols = spec.get("columns") or []
            has_unique = has_nn_on_unique = False
            for c in cols:
                tn = test_names(c.get("tests")) + test_names(c.get("data_tests"))
                if "unique" in tn:
                    has_unique = True
                    if "not_null" in tn:
                        has_nn_on_unique = True
            model_tests = test_names(spec.get("tests")) + test_names(spec.get("data_tests"))
            combo = any("unique_combination" in t for t in model_tests)
            if is_mart and not (has_nn_on_unique or combo):
                out.append(Finding("DBT004", "high", name, rel, 1,
                                   "No grain test: no column has both unique and not_null (and no "
                                   "unique_combination_of_columns). A fan-out upstream would pass every test.",
                                   "Add unique + not_null on the primary key (or dbt_utils.unique_combination_of_columns)."))
            body = clean.lower()
            for c in cols:
                cname = str(c.get("name", ""))
                if cname and not re.search(rf"\b{re.escape(cname.lower())}\b", body):
                    out.append(Finding("DBT007", "medium", name, str(ypath.relative_to(project)) if ypath.is_relative_to(project) else str(ypath), 1,
                                       f"Column '{cname}' is documented/tested in YAML but never appears in the model SQL "
                                       f"(renamed or removed?). Its tests may be passing against nothing or erroring.",
                                       "Rename/remove it in the YAML, or restore the column."))
        # sql-reviewer pass
        if sr:
            for f in sr.review_sql(clean, rel):
                if f.rule in ("SR009",):
                    continue
                out.append(Finding(f.rule, f.severity, name, rel, f.line, f"[sql] {f.why}", f.fix))
    uniq = {}
    for f in out:
        uniq.setdefault((f.rule, f.model, f.line, f.message), f)
    return sorted(uniq.values(), key=lambda f: (-SEV[f.severity], f.model, f.line))


def render(findings):
    if not findings:
        return "No findings.\n"
    lines = []
    for f in findings:
        lines += [f"{f.severity.upper():6} {f.rule}  {f.model}  ({f.file}:{f.line})", f"  {f.message}", f"  fix: {f.fix}", ""]
    c = {s: sum(1 for f in findings if f.severity == s) for s in SEV}
    lines.append(f"{len(findings)} findings: {c['high']} high, {c['medium']} medium, {c['low']} low")
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project")
    ap.add_argument("--models", help="comma-separated model names to review (default: all)")
    ap.add_argument("--format", choices=["text", "json"], default="text")
    ap.add_argument("--fail-on", choices=["high", "medium", "low", "never"], default="high")
    ap.add_argument("--no-sql-review", action="store_true")
    a = ap.parse_args(argv)
    only = set(a.models.split(",")) if a.models else None
    fs = review(a.project, only, not a.no_sql_review)
    print(json.dumps([asdict(f) for f in fs], indent=2) if a.format == "json" else render(fs), end="" if a.format == "text" else "\n")
    return 1 if a.fail_on != "never" and any(SEV[f.severity] >= SEV[a.fail_on] for f in fs) else 0


if __name__ == "__main__":
    sys.exit(main())
