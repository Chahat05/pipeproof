# Contributing

Thanks for helping. The project has one rule that matters more than any other: **every check must be
deterministic, come with an example, and have a test that runs offline.** A skill that only asks the
model to "be careful" does not belong here.

## Setup

```bash
pip install -r requirements-dev.txt     # duckdb, pytest, pyyaml
make test                               # whole suite, offline, ~40 s
make examples                           # regenerate skills/*/examples/*.output.txt from real runs
```

## Adding a rule to an existing skill

1. Add the rule to the script (keep the id scheme: `SR0xx`, `DBT0xx`, `CC0xx`; signatures use a slug `id`).
2. Document it in the skill's `references/*.md` table: trigger, false positives, fix.
3. Add a positive **and** a negative test case.
4. If it changes an example's output, run `make examples` and commit the new output.

Pipeline-debugger signatures live in `skills/pipeline-debugger/references/signatures.json`; the suite
checks every pattern compiles and has causes, checks and a fix. Please add a realistic log snippet to a test.

## Adding a skill

```
skills/<kebab-name>/
  SKILL.md        frontmatter: name (= folder name), description (what + "Use when ..."), license, metadata.version
  scripts/        standalone Python 3.10+, stdlib + duckdb only, --help works, JSON output option
  references/     detail loaded on demand (keep SKILL.md < 500 lines; one level of links)
  examples/       small synthetic input + the real output of the script
```

Then add tests in `tests/test_<name>.py`, register example generation in `scripts/build_examples.py`,
and add a row to the README table. `tests/test_skill_format.py` enforces the Agent Skills spec
(https://agentskills.io/specification) and the plugin manifest rules.

## Data

Use synthetic data only (`tests/fixtures/make_fixtures.py`, fixed seed). Never commit real customer,
patient or employer data, credentials, or query text from a real account.

## Style

- Findings must say *why* and *how to fix*, and carry evidence (SQL, line numbers, counts).
- Say what a check cannot see. Prefer missing a finding over inventing one.
- No network calls in scripts or tests.

## Pull requests

Small and focused. Include the test output (`make test`) in the description. By contributing you agree
your work is released under the MIT license.
