# CLAUDE.md

Dropbox-like file storage app (FastAPI + React 19), built by AI agents through an autonomous SDLC.
This file is the entry point for every agent session. It says how to work in the repo and where the
rules live. It does **not** copy the rules: they live in Linear and drift if duplicated.

## Source of truth: Linear

Linear workspace `showzy-v2`, team **DRO**, project **Dropbox-python** (ADR-001). Read it through the
Linear MCP server. An environment without Linear access has no decision context: stop and say so.

| Read this | When | Link |
| -- | -- | -- |
| **Agent conventions** | Before any action in Linear: statuses, labels, claiming, handoff format, when to stop | <https://linear.app/showzy-v2/document/agent-conventions-cc91bc0f6def> |
| **Decision log (ADR)** | Before a design choice: ADR-001…009 (process, risk tiers, stack, hosting, auth, deploy, harness) | <https://linear.app/showzy-v2/document/decision-log-adr-44fb07895336> |
| **Templates** | When writing a spec, ticket, bug or incident | <https://linear.app/showzy-v2/document/templates-8d36481e949a> |
| The issue itself | Always: description, "Agent notes", latest handoff comment | `DRO-<n>` |

Everything written in Linear, code, commits, branches and PRs is in **English** (ADR-009).

## Before you do anything

1. Kill switch: if the project has the label `agents-paused` or the issue has `needs-human`, do nothing.
2. Find your role in `.claude/agents/` and act only within it. Writer ≠ reviewer.
3. Never move an issue to Todo and never add `agent-ready`: that is gate H1, the human's.

## How to take an issue (short form; full rules in "Agent conventions" §3)

1. Pick a **Todo** issue with `agent-ready`, without `needs-human`, whose blocked-by issues are all Done.
2. At most **two** issues In Progress in the project. If two are already there, take nothing.
3. Claim **before** any work: move it to In Progress and assign yourself. Skip In Progress issues
   that already have an assignee.
4. Branch `dro-<n>-<slug>` (e.g. `dro-42-upload-complete`). Claude Code cloud sessions can push only
   to their assigned `claude/...` branch: use it and record that under "Deviations" in the handoff.
5. Run `make check` before opening a PR. PR title `<type>(<area>): <what> [DRO-<n>]`; the description
   links the issue. Up to ~400 changed lines excluding tests; bigger work is split into sub-issues.
6. Move the issue to In Review and leave **exactly one** handoff comment (format in "Agent conventions" §4).

Stop and add `needs-human` with one concrete question when "Agent conventions" §5 says so
(conflict with an ADR or the spec, ambiguous spec, still red after `fix-round-2`, limits hit,
or an action outside your rights such as secrets, production or settings).

## Risk tiers and merging (ADR-003)

`low` / `medium` / `high` auto-merge once CI, the `merge-policy` check and the tier's reviews are
green. `critical` needs a human (CODEOWNERS): agent rules (`CLAUDE.md`, `REVIEW.md`, `.claude/`),
`.github/`, `Makefile`, deploy and merge-policy scripts, infra, secrets, destructive migrations.
An agent may raise a tier, never lower it. Never merge a critical PR yourself, and never deploy by
hand: production goes only through the deploy workflow from `main` (ADR-007).

## Repo map

| Path | What |
| -- | -- |
| `backend/dbx/` | FastAPI app, package `dbx`, served under `/api/v1` |
| `backend/dbx/api/` | Routers: HTTP only, talk to services |
| `backend/dbx/services/` | Business logic (85% coverage gate) |
| `backend/dbx/repositories/` | Database and storage access |
| `backend/dbx/core/` | Settings (`DBX_*` env vars), RFC 9457 problem details |
| `backend/tests/` | pytest suite |
| `pyproject.toml`, `uv.lock` | Python project at the repo root (Vercel reads it here) |
| `web/src/app/` | SPA shell: providers, router, query client |
| `web/src/routes/` | TanStack Router file routes (`routeTree.gen.ts` is generated, committed) |
| `web/src/features/<name>/` | One feature: screens, hooks, tests. Features never import each other |
| `web/src/components/ui/` | shadcn/ui components (owned code) |
| `web/e2e/` | Playwright tests |
| `.github/` | CODEOWNERS, ruleset reference copy, workflows (critical) |
| `.claude/agents/` | One definition per agent role (critical) |
| `REVIEW.md` | What the Reviewer checks (critical) |

Import direction is enforced: backend `api → services → repositories → core` (import-linter, routers
never import repositories); frontend `app → routes → features → components → lib` (ESLint boundaries).

## Commands

`make` is the single entry point for humans, agents, hooks and CI. `make help` lists every target.

| Command | What it does |
| -- | -- |
| `make install` | Install backend (uv) and frontend (pnpm) dependencies from lockfiles |
| `make dev` | API on :8000 (docs at `/api/v1/docs`) + SPA on :5173 proxying `/api` |
| `make check` | Everything CI checks: ruff, mypy --strict, import-linter, pytest; Prettier, ESLint, tsc, Vitest |
| `make check-fast` | Same checks without tests (used by hooks) |
| `make test` | Unit tests only |
| `make format` | Auto-format backend and frontend |
| `make e2e` | Playwright against a local production build (`E2E_BASE_URL` for a deployed URL) |

Backend-only targets are `be-*`, frontend-only targets `fe-*`. Do not call tools directly when a
target exists: CI runs the same targets.

## Code rules that agents get wrong

- Bytes never pass through FastAPI: uploads and downloads use presigned R2 URLs (ADR-004).
- Every new endpoint that touches user data checks access (`require_access`); see `REVIEW.md`.
- Errors are RFC 9457 `application/problem+json`. `/healthz` never touches the database.
- Migrations are additive (expand → migrate → contract). Dropping or renaming a column with data is
  `critical`. Never edit an applied migration.
- Every interactive UI element has an accessible role or a `data-testid`. UI PRs carry a screenshot
  taken by the agent (agent-browser, ADR-008).
- Never disable, skip or weaken a test to get green. A flaky test gets its own issue labelled `flake`.
- Never commit secrets or `.env*` files; configuration goes through `DBX_*` variables.
- Review nits become separate `type: chore` issues, not extra commits on the branch.
