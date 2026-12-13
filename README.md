# Dropbox-python

A Dropbox-like file storage app (FastAPI + React), built by AI agents through an autonomous SDLC.

Planning and work tracking live in Linear (team DRO).

## Repository layout

| Path | What |
| -- | -- |
| `backend/dbx/` | FastAPI app (package `dbx`), served under `/api/v1` |
| `backend/dbx/api/` | Routers (HTTP only) |
| `backend/dbx/services/` | Business logic |
| `backend/dbx/repositories/` | Data and external-system access |
| `backend/dbx/core/` | Settings, RFC 9457 problem details |
| `backend/tests/` | pytest suite |
| `pyproject.toml`, `uv.lock` | Python project at the repo root (Vercel reads it from here) |
| `web/` | React 19 SPA: Vite, strict TypeScript, TanStack Router + Query, Tailwind CSS v4 + shadcn/ui |
| `Makefile` | The single entry point: `make help` lists the targets (`be-*` backend, `fe-*` frontend) |

Layers go one way: router → service → repository → core. `import-linter` enforces this, and routers may not import repositories directly.

## Getting started

Requirements: [uv](https://docs.astral.sh/uv/) (it installs Python 3.13 for you), Node.js 22+ with pnpm 10 (`corepack enable` picks the version pinned in `web/package.json`), and GNU make.

```bash
make install   # install dependencies from uv.lock
make dev       # API on http://127.0.0.1:8000 (docs: /api/v1/docs) + SPA on http://localhost:5173
make check     # everything CI checks: backend format, lint, mypy --strict, import-linter, pytest;
               # frontend Prettier, ESLint, tsc --noEmit, Vitest
make test      # unit tests only (85% coverage gate on backend/dbx/services)
make e2e       # Playwright smoke test against a local production build of the SPA
make help      # list all targets
```

`make check-fast` runs the same checks without tests (used by hooks). Backend-only targets are prefixed `be-`, frontend-only targets `fe-`.

### CI

Every PR into `main` runs `.github/workflows/ci.yml`. Each job calls one `make` target with the same name, so you can reproduce any red check locally:

| CI job | Local command | What it runs |
| -- | -- | -- |
| `lint` | `make lint` | ruff format check, ruff, import-linter, Prettier check, ESLint |
| `typecheck` | `make typecheck` | mypy --strict, tsc --noEmit |
| `test-backend` | `make test-backend` | pytest; CI also runs `backend/tests/integration` against Postgres 18 and MinIO (`DBX_INTEGRATION=1`) |
| `test-frontend` | `make test-frontend` | Vitest |
| `security` | `make security` | gitleaks (needs the binary on PATH), pip-audit, pnpm audit (high and critical) |

The `main-protection` ruleset requires these five checks. CodeQL (`codeql.yml`) and Dependabot (`.github/dependabot.yml`) run alongside them.

Health endpoints:

* `GET /healthz` and `GET /api/v1/healthz`: liveness, never touches the database.
* `GET /api/v1/readyz`: readiness; returns `application/problem+json` 503 when Postgres or storage is unreachable or not configured.

Configuration comes from `DBX_*` environment variables (or a local `.env`); see `.env.example`.

## Frontend (`web/`)

```sh
make fe-dev           # SPA only on http://localhost:5173 (proxies /api to :8000)
make fe-check         # Prettier check, ESLint, tsc --noEmit, Vitest
make fe-e2e-install   # once per machine: download Playwright Chromium
make e2e              # Playwright smoke test against a local production build
```

Set `E2E_BASE_URL` to run the e2e tests against a deployed URL instead of a local build.

Code is organised by feature. ESLint (`eslint-plugin-boundaries`) enforces the import direction
`app → routes → features → components → lib`; a feature never imports another feature.

| Folder | Holds |
| -- | -- |
| `src/app/` | App shell: providers, router and query client |
| `src/routes/` | TanStack Router file routes (`src/routeTree.gen.ts` is generated and committed) |
| `src/features/<name>/` | Screens, hooks and tests of one feature |
| `src/components/ui/` | shadcn/ui components (owned code, added with `pnpm dlx shadcn@latest add <name>`) |
| `src/lib/` | Framework-free helpers |

Every interactive element gets an accessible role or a `data-testid`.
