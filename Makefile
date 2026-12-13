# Single entry point for humans, agents, hooks and CI (ADR-004, ADR-008).
# Keep target names stable: CI and deploy call them.
# Backend targets are prefixed `be-`; frontend targets (DRO-5) use `fe-`.
# Aggregate targets (check, test, dev, ...) fan out to both halves.

UV ?= uv
PY_SRC := backend

.DEFAULT_GOAL := help
.PHONY: help install check check-fast test format dev \
        be-install be-format be-format-check be-lint be-typecheck be-imports be-test be-check be-check-fast be-dev

help: ## Show available targets
	@grep -hE '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  %-18s %s\n", $$1, $$2}'

# ---------------------------------------------------------------- aggregate
install: be-install ## Install all dependencies
check: be-check ## Full local verification (run before opening a PR)
check-fast: be-check-fast ## Fast checks for hooks (no tests)
test: be-test ## Run all tests
format: be-format ## Auto-format all code
dev: be-dev ## Run the app locally with reload

# ---------------------------------------------------------------- backend
be-install: ## Install backend dependencies from uv.lock
	$(UV) sync --locked

be-format: ## Format and auto-fix backend code
	$(UV) run ruff format $(PY_SRC)
	$(UV) run ruff check --fix $(PY_SRC)

be-format-check: ## Check backend formatting
	$(UV) run ruff format --check $(PY_SRC)

be-lint: ## Lint backend (ruff)
	$(UV) run ruff check $(PY_SRC)

be-typecheck: ## Type-check backend (mypy --strict)
	$(UV) run mypy

be-imports: ## Enforce layer boundaries (import-linter)
	$(UV) run lint-imports

be-test: ## Run backend tests with the services/ coverage gate
	$(UV) run pytest --cov --cov-report=term-missing

be-check-fast: be-format-check be-lint be-typecheck be-imports ## Backend checks without tests

be-check: be-check-fast be-test ## All backend checks

be-dev: ## Run the API on http://127.0.0.1:8000 with reload
	$(UV) run fastapi dev backend/dbx/main.py
