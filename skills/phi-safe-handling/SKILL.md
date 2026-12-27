---
name: phi-safe-handling
description: Guardrail for healthcare data - scan CSV/JSON/Parquet samples and free text for HIPAA Safe Harbor identifiers (names, SSN, MRN, dates, phone, email, address, ZIP, IP, URL, account/plan/license/device IDs, ages over 89) and redact them with consistent tokens before any rows are shown to or sent to the model. Use whenever you are about to read, print, sample or paste patient/member/claims data, EHR extracts or clinical notes, or the user mentions PHI, PII, HIPAA or de-identification. A guardrail, not a compliance tool.
license: MIT
metadata:
  version: "0.1.0"
---

# phi-safe-handling

> **This is a guardrail, not HIPAA compliance.** It lowers the chance that obvious identifiers reach a
> model. It does not de-identify data under HIPAA (Safe Harbor needs all 18 identifier types removed and
> no actual knowledge of re-identification risk, or an Expert Determination), and it misses what it has
> no rule for: names in free text without a name column, rare ID formats, images, small cells.
> Say this plainly to the user whenever you use the skill.

## Workflow

`<skill-dir>` is this skill's base directory.

1. **Before reading any rows** of a file that may hold patient data, scan it. The scan prints only
   masked examples, never raw values:
   ```bash
   python3 <skill-dir>/scripts/phi_scan.py scan extract.csv          # exit 3 = identifiers found
   ```
2. If anything is found, **redact to a new file** and work only on the redacted copy:
   ```bash
   PHI_SALT='<long random secret kept outside the repo>' \
     python3 <skill-dir>/scripts/phi_scan.py redact extract.csv -o extract.redacted.csv
   ```
   - IDs, names, phones, emails -> `[CATEGORY_<hmac>]` tokens, consistent within a salt, so joins and
     counts by patient still work. Without `PHI_SALT` the salt is random per run (no linkage across runs).
   - Dates -> year; birth years implying age > 89 -> `<=YYYY`; ages > 89 -> `90+`.
   - ZIP -> first 3 digits, or `000` for the sparsely populated 3-digit areas; street/city -> placeholder.
   - Free-text columns: values of the file's own name columns, "Pt/Mr/Dr <Name>" patterns, and all
     value patterns are replaced in place.
   The command re-scans its output and lists residual hits; resolve them before going on.
3. For a one-off string (a log line, a pasted note): `python3 <skill-dir>/scripts/phi_scan.py text "..."`.
4. Tell the user what was redacted, what the scan cannot catch, and that a privacy officer decides
   whether the result may leave their environment.

## Optional: block raw reads with a hook

`examples/hooks.json` is a Claude Code `PreToolUse` hook that runs `phi_scan.py hook`: it blocks the
Read tool (and `cat/head/...` in Bash) on .csv/.tsv/.json/.jsonl/.parquet files whose first 200 rows
contain identifiers, and tells Claude to redact first. Copy it into your project's `.claude/settings.json`
(adjust the script path). It is opt-in on purpose; `PHI_GUARD=off` disables it for synthetic data.

## Rules

- Never print, quote or summarize raw identifier values, even "just one row to check".
- Never send unredacted rows to another tool, subagent, web service or MCP server.
- Aggregates are not automatically safe: counts under ~11 per cell can identify people; flag small cells.
- Keep the salt and any token map out of the repo and out of the conversation.

## Reference

What each Safe Harbor identifier maps to, and known gaps: [references/safe-harbor.md](references/safe-harbor.md).

## Example

`examples/patients_synthetic.csv` (40 fake patients) -> `scan.output.txt` (12 of 14 columns flagged,
incl. names leaking into a free-text note) -> `patients_synthetic.redacted.csv` -> `rescan.output.txt`.
