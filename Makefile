PYTHON ?= python

.PHONY: quality quality-strict test lint format security docs

quality:
	$(PYTHON) scripts/quality.py

quality-strict:
	$(PYTHON) scripts/quality.py --strict

test:
	$(PYTHON) -m pytest Test/ -q --tb=short

lint:
	ruff check src Test scripts

format:
	ruff format --check src Test scripts

security:
	bandit -q -r src -ll
	pip-audit -r requirements.txt
	gitleaks detect --no-banner

docs:
	$(PYTHON) scripts/verify_docs.py
