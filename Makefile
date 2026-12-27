PY ?= python3

.PHONY: test examples sample-data validate clean

test:
	$(PY) -m pytest -q tests

examples:
	$(PY) scripts/build_examples.py

sample-data:
	$(PY) tests/fixtures/make_fixtures.py sample-data

# requires the Claude Code CLI
validate:
	claude plugin validate .

clean:
	rm -rf sample-data .pytest_cache tests/__pycache__ skills/*/scripts/__pycache__
