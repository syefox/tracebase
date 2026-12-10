# Tracebase developer commands. On Windows use `make` from Git Bash / WSL, or run the
# equivalent `docker compose ...` lines directly in PowerShell.

.PHONY: up down logs migrate test lint typecheck evals frontend-test check reset

up:
	docker compose up --build -d

down:
	docker compose down

logs:
	docker compose logs -f --tail=100

migrate:
	docker compose exec backend alembic upgrade head
	docker compose exec backend python -m app.cli.setup_checkpointer

lint:
	docker compose exec backend ruff check .
	docker compose exec backend ruff format --check .

typecheck:
	docker compose exec backend mypy app
	docker compose exec frontend npx tsc --noEmit

test:
	docker compose exec backend pytest -q

evals:
	docker compose exec backend python evals/run_evals.py

frontend-test:
	docker compose exec frontend npx vitest run

check: lint typecheck test evals frontend-test

reset:
	docker compose down -v
