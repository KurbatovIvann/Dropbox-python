# Single entry point for humans, agents, hooks and CI (ADR-004, ADR-008).
# Keep target names stable: CI and deploy call them.
# Frontend targets are prefixed `fe-`; backend targets (DRO-4) use `be-`.
# Aggregate targets (check, test, dev, ...) fan out to both halves.

FE_DIR := web
PNPM ?= pnpm
FE := $(PNPM) --dir $(FE_DIR)

.DEFAULT_GOAL := help
.PHONY: help install check check-fast test format dev e2e \
        fe-install fe-format fe-format-check fe-lint fe-typecheck fe-test fe-check fe-check-fast \
        fe-build fe-dev fe-e2e fe-e2e-install

help: ## Show available targets
	@grep -hE '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  %-18s %s\n", $$1, $$2}'

# ---------------------------------------------------------------- aggregate
install: fe-install ## Install all dependencies
check: fe-check ## Full local verification (run before opening a PR)
check-fast: fe-check-fast ## Fast checks for hooks (no tests)
test: fe-test ## Run all tests
format: fe-format ## Auto-format all code
dev: fe-dev ## Run the app locally with reload
e2e: fe-e2e ## End-to-end tests (Playwright)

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
