# Single entry point for humans, agents, hooks and CI (ADR-004, ADR-008).
# Keep target names stable: CI and deploy call them.
# Backend targets are prefixed `be-`; frontend targets are prefixed `fe-`.
# Aggregate targets (check, test, dev, ...) fan out to both halves.

UV ?= uv
PY_SRC := backend scripts .claude/hooks
FE_DIR := web
PNPM ?= pnpm
GITLEAKS ?= gitleaks
PIP_AUDIT ?= pip-audit@2.10.1
FE := $(PNPM) --dir $(FE_DIR)

.DEFAULT_GOAL := help
.PHONY: help install check check-fast test format dev e2e \
        be-install be-format be-format-check be-lint be-typecheck be-imports be-test be-check be-check-fast be-dev \
        be-migrate \
        fe-install fe-format fe-format-check fe-lint fe-typecheck fe-test fe-check fe-check-fast \
        fe-build fe-dev fe-e2e fe-e2e-install fe-smoke fe-smoke-user \
        lint typecheck test-backend test-frontend security sec-secrets be-audit fe-audit \
        hooks-install be-fix-files fe-fix-files sec-secrets-staged conveyor conveyor-dry-run conveyor-trust conveyor-smoke conveyor-session-user \
        conveyor-clean conveyor-setup conveyor-install conveyor-uninstall

help: ## Show available targets
	@grep -hE '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  %-18s %s\n", $$1, $$2}'

# ---------------------------------------------------------------- aggregate
install: be-install fe-install ## Install all dependencies
check: be-check fe-check ## Full local verification (run before opening a PR)
check-fast: be-check-fast fe-check-fast ## Fast checks for hooks (no tests)
test: be-test fe-test ## Run all unit tests
format: be-format fe-format ## Auto-format all code
dev: ## Run API (:8000) and SPA (:5173, proxies /api) together with reload
	$(MAKE) -j2 be-dev fe-dev
e2e: fe-e2e ## End-to-end tests (Playwright)
hooks-install: ## Install the git pre-commit hook (.pre-commit-config.yaml), once per clone
	$(UV) run pre-commit install

# ---------------------------------------------------------------- file-scoped (hooks)
# Called by the Claude Code PostToolUse hook and by pre-commit with FILES=<repo-relative paths>
# (DRO-9, ADR-008 layers 1 and 2). They fix what they can and fail on what they cannot.
FE_FILES = $(patsubst $(FE_DIR)/%,%,$(filter $(FE_DIR)/%,$(FILES)))
FE_LINT_FILES = $(filter %.ts %.tsx %.js %.jsx %.mjs %.cjs,$(FE_FILES))

be-fix-files: ## Format and lint the Python FILES (ruff: fix, format, then report what is left)
	$(UV) run --quiet ruff check --fix --exit-zero --silent $(FILES)
	$(UV) run --quiet ruff format --quiet $(FILES)
	$(UV) run --quiet ruff check --quiet $(FILES)

fe-fix-files: ## Format (Prettier) and lint (ESLint) the frontend FILES under web/
	$(if $(FE_FILES),$(FE) exec prettier --write --log-level warn --ignore-unknown $(FE_FILES))
	$(if $(FE_LINT_FILES),$(FE) exec eslint --fix --max-warnings 0 --no-warn-ignored $(FE_LINT_FILES))

sec-secrets-staged: ## Scan staged changes for secrets (gitleaks, pre-commit)
	$(GITLEAKS) git --pre-commit --staged --redact --no-banner --exit-code 1 .

# ---------------------------------------------------------------- local services
# Postgres and MinIO from compose.yaml (DRO-7); the images match CI.
COMPOSE ?= docker compose
.PHONY: services-up services-down be-test-integration

services-up: ## Start Postgres 18 and MinIO, wait until healthy, create bucket dbx-local
	$(COMPOSE) up -d --wait postgres minio
	$(COMPOSE) run --rm minio-init

services-down: ## Stop local services (data volumes are kept; docker compose down -v wipes them)
	$(COMPOSE) down

be-test-integration: ## Integration tests against local services (needs services-up and .env)
	DBX_INTEGRATION=1 $(UV) run pytest backend/tests/integration --no-cov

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
	$(UV) run mypy .claude/hooks

be-imports: ## Enforce layer boundaries (import-linter)
	$(UV) run lint-imports

be-test: ## Run backend tests with the services/ coverage gate
	$(UV) run pytest --cov --cov-report=term-missing

be-check-fast: be-format-check be-lint be-typecheck be-imports ## Backend checks without tests

be-check: be-check-fast be-test ## All backend checks

be-dev: ## Run the API on http://127.0.0.1:8000 with reload
	$(UV) run fastapi dev backend/dbx/main.py

# Every migration path calls this target: local, CI, preview builds (scripts/deploy/
# preview-migrate.sh) and the production deploy (DRO-20). backend/migrations/env.py reads
# DBX_MIGRATIONS_DATABASE_URL (direct URL); only local and CI fall back to the app URL.
be-migrate: ## Apply database migrations (alembic upgrade head)
	$(UV) run alembic upgrade head

# ---------------------------------------------------------------- frontend
fe-install: ## Install frontend dependencies from pnpm-lock.yaml
	$(FE) install --frozen-lockfile

fe-format: fe-install ## Format frontend code (Prettier)
	$(FE) format

fe-format-check: fe-install ## Check frontend formatting
	$(FE) format:check

fe-lint: fe-install ## Lint frontend (ESLint, zero warnings)
	$(FE) lint

fe-typecheck: fe-install ## Type-check frontend (tsc --noEmit)
	$(FE) typecheck

fe-test: fe-install ## Run frontend unit tests (Vitest)
	$(FE) test

fe-check-fast: fe-format-check fe-lint fe-typecheck ## Frontend checks without tests

fe-check: fe-check-fast fe-test ## All frontend checks

fe-build: fe-install ## Production build into web/dist
	$(FE) build

fe-dev: fe-install ## Run the SPA on http://localhost:5173 (proxies /api to :8000)
	$(FE) dev

fe-e2e-install: fe-install ## Download Playwright Chromium (once per machine)
	$(FE) exec playwright install --with-deps chromium

fe-e2e: fe-install ## Playwright smoke tests against a local production build
	$(FE) e2e

# The production smoke (DRO-29), called by .github/scripts/deploy.sh release with E2E_BASE_URL.
# fe-smoke: the anonymous test of e2e/smoke.spec.ts (staged URL, before promote).
# fe-smoke-user: the same plus the signed-in `@smoke-user` test (production domain, after
# promote); the `smoke-user` project exists only with SMOKE_USER_EMAIL, so it fails loudly
# without it. Tracing is off: the repository is public and a trace would hold the smoke user's
# email and tokens. Failures go to the log and, through the `github` reporter, to annotations.
SMOKE_RUN := $(FE) exec playwright test e2e/smoke.spec.ts --trace=off --reporter=list,github \
	--output=test-results/smoke
fe-smoke: fe-install ## Production smoke, anonymous part (needs E2E_BASE_URL)
	$(SMOKE_RUN) --project=chromium
fe-smoke-user: fe-install ## Production smoke incl. the smoke user (needs E2E_BASE_URL and SMOKE_USER_*)
	$(SMOKE_RUN) --project=chromium --project=smoke-user

# ---------------------------------------------------------------- conveyor (DRO-74)
# One local pass of the agent pipeline: claim one ready Linear issue and run the Implementer.
# No secret: needs Ivan's signed-in `gh`, and the session user from `make conveyor-session-user`
# with its own `claude` login (and Linear MCP); docs/runbooks/conveyor.md.
# Stdlib only: run outside the project venv, whose site-packages a session could reach
# through shared package caches (security review of #44); -s drops the user site too.
CONVEYOR := PYTHONPATH=scripts $(UV) run --no-project --isolated --python 3.13 python -s -P -m conveyor
conveyor: ## Run one conveyor pass (claims at most one issue)
	$(CONVEYOR)
conveyor-dry-run: ## Print what the conveyor would claim; change nothing
	$(CONVEYOR) --dry-run
conveyor-trust: ## After reviewing a change to git config, hooks or scripts/conveyor, trust it
	$(CONVEYOR) --trust
conveyor-smoke: ## One real sandboxed session as the session user (make check-fast + commit); pushes nothing
	$(CONVEYOR) --smoke
conveyor-session-user: ## One-time (asks for sudo): create the dbx-agent user that sessions run as
	sudo bash scripts/conveyor/setup-session-user.sh
conveyor-clean: ## Remove worktrees whose branch was pushed; prune the session package caches
	$(CONVEYOR) --clean
# DRO-76: the timers. Each install re-runs the checks and `conveyor-smoke` before enabling.
conveyor-setup: conveyor-session-user ## All of the one-time WSL setup: session user, its login, timers
	bash scripts/conveyor/systemd/install.sh --login
conveyor-install: ## Check, run conveyor-smoke, then enable the 15-minute timer (systemd --user)
	bash scripts/conveyor/systemd/install.sh
conveyor-uninstall: ## Stop and remove the conveyor timers
	bash scripts/conveyor/systemd/install.sh --uninstall

# ---------------------------------------------------------------- CI gates
# One target per required CI check (.github/workflows/ci.yml, DRO-8). The CI job names equal
# these target names and the `main-protection` ruleset requires them: keep both stable.
lint: be-format-check be-lint be-imports fe-format-check fe-lint ## CI `lint`: formatting, linters, import boundaries
typecheck: be-typecheck fe-typecheck ## CI `typecheck`: mypy --strict and tsc --noEmit
test-backend: be-test ## CI `test-backend`: pytest (+ integration tests with DBX_INTEGRATION=1)
test-frontend: fe-test ## CI `test-frontend`: Vitest
security: sec-secrets be-audit fe-audit ## CI `security`: gitleaks, pip-audit, pnpm audit

sec-secrets: ## Scan the git history for committed secrets (needs gitleaks on PATH)
	$(GITLEAKS) git --redact --no-banner --exit-code 1 .

be-audit: SHELL := /bin/bash
be-audit: .SHELLFLAGS := -o pipefail -c
be-audit: ## Audit locked Python dependencies for known vulnerabilities (pip-audit)
	$(UV) export --locked --all-groups --no-emit-project --format requirements-txt --no-header --no-annotate --color never --quiet \
	  | $(UV) tool run $(PIP_AUDIT) --strict --disable-pip --require-hashes --progress-spinner off -r /dev/stdin

fe-audit: fe-install ## Audit locked frontend dependencies (fails on high and critical advisories)
	$(FE) audit --audit-level high
