.PHONY: install backend frontend rulepack-build rulepack-scenario rulepack-test test

install:
	cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
	cd frontend && npm ci

backend:
	cd backend && ./run.sh

frontend:
	cd frontend && npm run dev

test:
	cd backend && .venv/bin/python -m pytest tests/ -q

rulepack-build:
	cd backend && .venv/bin/python scripts/rulepack_cli.py build

rulepack-scenario:
	cd backend && .venv/bin/python scripts/rulepack_cli.py scenario

rulepack-replay:
	cd backend && .venv/bin/python scripts/rulepack_cli.py replay
