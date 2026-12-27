# pipeproof

**Your coding agent writes SQL that runs. These skills catch the SQL that runs and returns the wrong number.**

8 skills + 2 subagents for data and AI engineers. Each one comes with a script that checks the work, and every finding carries its evidence: the SQL that reproduces it, the log line, or the failing rows. Works offline. No API key. Python plus DuckDB.

<!-- GIF placeholder: docs/assets/demo.gif (45 s). Left: agent writes a revenue query and says "done".
     Right: /sql-reviewer flags the NOT IN + fan-out, runs the proof query, and revenue drops from 361,697 to 133,444.
     Recording script: docs/demo.tape (vhs). -->

```bash
claude plugin marketplace add Chahat05/pipeproof && claude plugin install pipeproof@pipeproof
```

Inside a Claude Code session you can use `/plugin marketplace add Chahat05/pipeproof` instead. [Other agents and manual install](#install)

---

## Before and after (a real run)

A coding agent wrote this monthly EMEA revenue report ([full query](skills/sql-reviewer/examples/revenue_by_month.sql)):

```sql
WITH paid AS (
    SELECT o.order_id, o.customer_id, o.order_total, o.created_at
    FROM orders o
    WHERE o.order_id NOT IN (SELECT r.order_id FROM refunds r)
      AND o.status <> 'test')
SELECT DATE_TRUNC('month', p.created_at) AS month, c.region,
       SUM(p.order_total) AS revenue, COUNT(*) AS orders
FROM paid p
JOIN order_items oi ON oi.order_id = p.order_id
LEFT JOIN customers c ON c.customer_id = p.customer_id
WHERE c.region = 'EMEA' AND YEAR(p.created_at) = 2026
GROUP BY 1, 2;
```

`sql-reviewer` output, trimmed ([full output](skills/sql-reviewer/examples/review.output.txt)):

```
HIGH   SR002 not-in-nullable-subquery   line 5
  prove: SELECT COUNT(*) AS null_values FROM refunds r WHERE r.order_id IS NULL;
HIGH   SR001 fan-out-join               line 11
  SUM(p.order_total) is computed after joining order_items on order_id, which is not a unique key
  of order_items ... p.order_total is multiplied (fan-out).
  prove: ... SELECT p.order_id, COUNT(*) AS rows_per_key ... HAVING COUNT(*) > 1
HIGH   SR004 left-join-filtered-in-where line 16
MEDIUM SR005 non-sargable-predicate      line 17   YEAR(p.created_at) blocks partition pruning
LOW    SR007 inequality-drops-nulls      line 6
```

The same queries run on the bundled synthetic shop data (2,000 orders) ([details](skills/sql-reviewer/examples/README.md)):

| | rows | EMEA revenue, Q1 2026 | orders |
|---|---:|---:|---:|
| Query as the agent wrote it | **0** | n/a | n/a |
| Only the `NOT IN` fixed | 3 | 361,697.83 | 1,085 |
| [After the review](skills/sql-reviewer/examples/revenue_by_month.fixed.sql) | 3 | **133,444.77** | 505 |

One NULL `order_id` in `refunds` empties the whole report. With that fixed, the order_items fan-out inflates revenue **2.71x**. The proof query finds 1,281 orders repeated up to 4 times. No error was raised at any point.

---

## The skills

| Skill | What it catches | Evidence it gives |
|---|---|---|
| [**sql-reviewer**](skills/sql-reviewer/SKILL.md) | Fan-out joins that inflate SUM/COUNT, `NOT IN` + NULL, `= NULL`, LEFT JOIN silently turned INNER, non-sargable filters (`DATE(col) = ...`), BETWEEN on timestamps, comma joins, UNION de-dup, division by zero. 14 rules. | Line, why, fix, and a `prove` query to run on your data |
| [**data-quality-gate**](skills/data-quality-gate/SKILL.md) | Nulls, duplicate keys, unexpected values (`'SHIPPED '`), out-of-range numbers, bad formats, orphan foreign keys, stale data, null-rate creep, plus profiling and suggested checks. DuckDB on CSV/Parquet/JSON. | Failing row counts, example rows, proof SQL, PASS/BLOCK exit code for CI |
| [**pipeline-debugger**](skills/pipeline-debugger/SKILL.md) | Root cause of failed Airflow / dbt / Spark / Python runs: the first error rather than the last, the innermost frame in your code, 18 known signatures (schema change, OOM/skew, duplicate key, bad cast, missing file, zombie task...). | Log line numbers, source lines, whether the code changed since the run, what the log cannot tell |
| [**dbt-model-reviewer**](skills/dbt-model-reviewer/SKILL.md) | Incremental models with no `unique_key` or no `is_incremental()` filter, marts with no grain test, refs to missing models, hard-coded relations, marts reading sources, stale YAML columns, `>` watermarks, plus the SQL rules. | File:line per finding, no dbt install needed |
| [**schema-drift-check**](skills/schema-drift-check/SKILL.md) | Removed or renamed columns, narrowing vs widening type changes, case changes, reordering, new categorical values, null-rate and cardinality shifts. Contracts for CI. | BREAKING / RISKY / SAFE per change, exit code 2/1/0 |
| [**phi-safe-handling**](skills/phi-safe-handling/SKILL.md) | HIPAA Safe Harbor identifiers in samples and free text (names, SSN, MRN, dates, phones, emails, addresses, ZIPs, ages over 89...), redacted with consistent tokens before any row reaches the model. Optional hook blocks raw reads. **A guardrail, not compliance.** | Masked examples only, residual-hit rescan |
| [**migration-reconcile**](skills/migration-reconcile/SKILL.md) | Source vs target table: row counts, duplicate and missing keys, per-column mismatches on matched keys, checksums, schema. For whole warehouses it hands off to [parity](https://github.com/Chahat05/parity). | A standalone SQL for every number, plus a "could not verify" list |
| [**snowflake-cost-check**](skills/snowflake-cost-check/SKILL.md) | Failed partition pruning, remote/local spill, queueing, identical queries re-run hundreds of times, oversized warehouses, long queries that fail, SELECT * scans. Reads a QUERY_HISTORY export offline. | Query ids, attributed credits (labelled as an estimate), the fix |

| Subagent | Role |
|---|---|
| [**skeptic-reviewer**](agents/skeptic-reviewer.md) | Re-checks every claim against its evidence before you present it: ACCEPT / DOWNGRADE / REJECT, read-only. |
| [**test-writer**](agents/test-writer.md) | Turns a fixed bug or a new model into dbt tests, `checks.json` or pytest, and shows each test failing on the bug before it passes. |

Use them by asking normally ("review this query", "why did the DAG fail?", "is this extract safe to share?"). Claude picks the skill from its description. You can also call one directly, e.g. `/pipeproof:sql-reviewer`.

## How they work

- **The script measures and the agent reasons.** Each skill runs a deterministic script first (static rules, DuckDB counts, log parsing), then has the agent review on top of the output and test its top hypothesis before proposing a fix.
- **No SQL, no finding.** Findings come with a query or a line number you can check yourself. Anything unproven is labelled as unproven.
- **Honest scope.** Every skill lists what it cannot see. phi-safe-handling says plainly that it is a guardrail and not HIPAA compliance. snowflake-cost-check labels its credits as attributed estimates.
- **Progressive disclosure.** `SKILL.md` stays short. Rule catalogues live in `references/` and load only when needed. Scripts run without being read into context.
- **Local and offline.** Python 3.10+ standard library, plus DuckDB for the data skills. Nothing is sent anywhere.

## Install

**Claude Code (plugin, updates itself)**

```bash
claude plugin marketplace add Chahat05/pipeproof
claude plugin install pipeproof@pipeproof
pip install duckdb        # used by data-quality-gate, schema-drift-check, migration-reconcile, snowflake-cost-check
```

**Codex, Cursor, Copilot, Gemini CLI and other [Agent Skills](https://agentskills.io) hosts**

```bash
npx skills add Chahat05/pipeproof
```

**Manual copy (any Claude Code version)**

```bash
git clone https://github.com/Chahat05/pipeproof
cp -r pipeproof/skills/* ~/.claude/skills/        # or <project>/.claude/skills/
cp pipeproof/agents/*.md ~/.claude/agents/
```

Pick one method per machine. Installing two gives you every skill twice.

## Try it without an agent

```bash
git clone https://github.com/Chahat05/pipeproof && cd pipeproof
pip install duckdb pytest pyyaml
make test          # 121 offline tests on synthetic data
make examples      # re-runs every example and rewrites skills/*/examples/*.output.txt
python3 skills/sql-reviewer/scripts/sql_review.py skills/sql-reviewer/examples/revenue_by_month.sql
```

## Repository layout

```
.claude-plugin/        plugin.json + marketplace.json (the repo is its own marketplace)
skills/<name>/         SKILL.md, scripts/, references/, examples/ (input + real output)
agents/                skeptic-reviewer.md, test-writer.md
tests/                 pytest suite + fixtures/make_fixtures.py (deterministic synthetic data)
scripts/               build_examples.py
```

All sample data is synthetic and generated from a fixed seed. No real people, companies or patients are in it.

## Contributing

New rules, signatures and skills are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md). The bar is the same for all of them: a deterministic check, an example, and a test that runs offline.

## License

[MIT](LICENSE)
