# Local development (Linux/macOS; on Windows use scripts\windows\dev.ps1). Run `make setup` once, then `make api` and
# `make web` in two terminals.
UV ?= $(HOME)/.local/bin/uv
PY := backend/.venv/bin/python

.PHONY: setup db api api-demo web test typecheck build seed migrate e2e smoke

setup: db
	cd backend && ( [ -d .venv ] || $(UV) venv .venv --python 3.12 ) && $(UV) pip install --python .venv/bin/python -e ".[dev]"
	cd backend && [ -f .env ] || cp .env.example .env
	cd frontend && npm install --no-audit --no-fund
	$(MAKE) migrate seed

db:
	scripts/dev-db.sh start

migrate:
	cd backend && .venv/bin/alembic upgrade head

seed:
	cd backend && .venv/bin/python -m app.seed --demo-users

api: db
	cd backend && .venv/bin/uvicorn app.main:app --reload --host 127.0.0.1 --port 8000

# Demo/e2e mode: scripted agent (no LLM key needed)
api-demo: db
	cd backend && LLM_PROVIDER=scripted .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000

web:
	cd frontend && npm run dev

test: db
	cd backend && .venv/bin/python -m pytest -q

# Live end-to-end run against the test database (uses the configured LLM; LLM_PROVIDER=scripted for offline)
smoke: db
	cd backend && .venv/bin/python -m scripts.llm_smoke

typecheck:
	cd frontend && npm run typecheck

build:
	cd frontend && npm run build

e2e:
	cd e2e && npm install --no-audit --no-fund && node run.mjs && node patient.mjs && node chats.mjs && node ot.mjs
