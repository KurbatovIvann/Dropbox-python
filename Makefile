# Single entry point for humans, agents, hooks and CI (ADR-004, ADR-008).
# Frontend targets are prefixed `web-`; backend targets (DRO-4) plug into the aggregate targets below.

WEB_DIR := web
PNPM := pnpm --dir $(WEB_DIR)

.DEFAULT_GOAL := help

.PHONY: help check check-fast test e2e dev \
	web-install web-format web-format-check web-lint web-typecheck web-test web-check web-build web-dev \
	web-e2e web-e2e-install

help: ## List targets
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-18s %s\n", $$1, $$2}'

# --- Aggregate targets ---------------------------------------------------------

check: web-check ## All static checks and unit tests
check-fast: web-lint web-typecheck ## Quick checks for agent hooks
test: web-test ## Unit tests
e2e: web-e2e ## End-to-end tests
dev: web-dev ## Run the app locally

# --- Frontend (web/) -----------------------------------------------------------

web-install: ## Install frontend dependencies from the lockfile
	$(PNPM) install --frozen-lockfile

web-format: web-install ## Format frontend code with Prettier
	$(PNPM) format

web-format-check: web-install
	$(PNPM) format:check

web-lint: web-install
	$(PNPM) lint

web-typecheck: web-install
	$(PNPM) typecheck

web-test: web-install
	$(PNPM) test

web-check: web-install ## Prettier, ESLint, tsc and Vitest
	$(PNPM) check

web-build: web-install ## Production build into web/dist
	$(PNPM) build

web-dev: web-install ## Vite dev server on http://localhost:5173
	$(PNPM) dev

web-e2e-install: web-install ## Download the Playwright Chromium build (once per machine)
	$(PNPM) exec playwright install --with-deps chromium

web-e2e: web-install ## Playwright smoke tests against a local production build
	$(PNPM) e2e
