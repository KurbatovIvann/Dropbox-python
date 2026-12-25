# Development

How to run, check and change the app. For what it is and how it was built, start with the [README](../README.md); why these tools, see [Tools and decisions](decisions.md).

## Repository layout

| Path | What |
| -- | -- |
| `backend/dbx/` | FastAPI app (package `dbx`), served under `/api/v1` |
| `backend/dbx/api/` | Routers, wiring (`deps.py`), RFC 9457 errors (`problems.py`): HTTP lives only here |
| `backend/dbx/services/` | Business logic |
| `backend/dbx/repositories/` | Data and external-system access |
| `backend/dbx/core/` | Settings, application errors, database, token check |
| `backend/tests/` | pytest suite |
| `pyproject.toml`, `uv.lock` | Python project at the repo root (Vercel reads it from here) |
| `web/` | React 19 SPA: Vite, strict TypeScript, TanStack Router + Query, Tailwind CSS v4 + shadcn/ui |
| `Makefile` | The single entry point: `make help` lists the targets (`be-*` backend, `fe-*` frontend) |

Layers go one way: router → service → repository → core. `import-linter` enforces this, and routers may not import repositories directly.

## Getting started

Requirements: [uv](https://docs.astral.sh/uv/) (it installs Python 3.13 for you), Node.js 22+ with pnpm 10 (`corepack enable` picks the version pinned in `package.json`; the root and `web/` pins must match, a unit test checks it), and GNU make. Run commands from the repo root: the root `package.json` exists only to pin pnpm there.

```bash
make install   # install dependencies from uv.lock
make dev       # API on http://127.0.0.1:8000 (docs: /api/v1/docs) + SPA on http://localhost:5173
make check     # most of what CI checks: backend format, lint, mypy --strict, import-linter, pytest;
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

The `main-protection` ruleset requires these five checks and `merge-policy` ([scripts/merge_policy](../scripts/merge_policy/README.md)). CodeQL (`codeql.yml`) and Dependabot (`.github/dependabot.yml`) run alongside them.

**The controller looks after open pull requests.** After every CI run it takes the next step as `dropbox-python-agent[bot]`: it updates a branch that is behind `main`, marks a green draft ready, and turns on auto-merge. When a pull request is stuck it adds the label `needs-human` with a comment that says why, and leaves it alone until the label is removed. It also takes Todo issues labelled `agent-cloud`, one at a time, and starts Claude cloud sessions that write, review and repair them. The rules are in [scripts/merge_policy](../scripts/merge_policy/README.md).

* If your push is rejected, the bot has probably updated the branch: `git pull --no-rebase`, then push again.
* To keep it away from one pull request, add `needs-human`. To stop it everywhere, set the repository variable `AGENTS_PAUSED` to `true`.

Health endpoints:

* `GET /healthz` and `GET /api/v1/healthz`: liveness, never touches the database.
* `GET /api/v1/readyz`: readiness; returns `application/problem+json` 503 when Postgres or storage is unreachable or not configured.

Configuration comes from `DBX_*` environment variables (or a local `.env`); see `.env.example`.

## Local services (Postgres and MinIO)

`compose.yaml` runs the local stand-ins for production (ADR-005): Postgres 18 for Neon and
MinIO for Cloudflare R2. The images match CI, and the ports bind to `127.0.0.1` only.

```bash
cp .env.example .env        # local, throwaway values that match compose.yaml
make services-up            # start, wait for health checks, create bucket dbx-local
make be-migrate             # create the tables
make dev                    # open http://localhost:5173; any email and password sign in
make be-test-integration    # backend/tests/integration with DBX_INTEGRATION=1 (not part of make test)
make services-down          # stop; data volumes are kept (docker compose down -v wipes them)
```

Locally nothing depends on Neon Auth: the web dev server signs the tokens with a key it makes at
start (`web/dev/local-auth.ts`), and the API checks them the way it checks real ones. Set
`VITE_NEON_AUTH_URL` to use a real Neon Auth instead.

| Service | Address | Credentials |
| -- | -- | -- |
| Postgres 18 | `localhost:5432`, database `dbx` | `dbx` / `dbx` |
| MinIO S3 API | `http://localhost:9000`, bucket `dbx-local` | `dbx` / `dbx-local-only` |
| MinIO console | `http://localhost:9001` | same |

**MinIO image.** MinIO Inc. stopped publishing community images in October 2025, and
`minio/minio` can no longer be pulled. We use the Pigsty community build
(`pgsty/minio`), pinned by digest, the same image as CI. If it goes stale, any S3-compatible
server works: the app only sees an endpoint URL.

**CI.** The `test-backend` job starts the same Postgres and MinIO images and sets
`DBX_INTEGRATION=1`. Keep the image tags in `compose.yaml` and `.github/workflows/ci.yml` in step.

**Claude Code cloud container.** The Docker CLI is installed but the daemon is not running.
The container runs as root, so the setup script (or the agent) can start it, and then
`make services-up` works as on a laptop:

```bash
dockerd > /tmp/dockerd.log 2>&1 &
until docker info > /dev/null 2>&1; do sleep 1; done
```

Images come from Docker Hub, which the cloud network allows; anonymous pulls are
rate-limited (HTTP 429), so retry after a minute if a pull fails. If the daemon cannot
start, the image's preinstalled Postgres 16 can stand in for the database, but there is no
MinIO fallback, so integration tests should be skipped there.

## Frontend (`web/`)

```sh
make fe-dev           # SPA only on http://localhost:5173 (proxies /api to :8000)
make fe-check         # Prettier check, ESLint, tsc --noEmit, Vitest
make fe-e2e-install   # once per machine: download Playwright Chromium
make e2e              # Playwright smoke test against a local production build
```

Set `E2E_BASE_URL` to run the e2e tests against a deployed URL instead of a local build.

Visual self-check for agents (ADR-008): with `make dev` running, drive the app with
[agent-browser](https://github.com/vercel-labs/agent-browser) through the wrapper, which reuses the
Playwright Chromium (no `agent-browser install` needed). Screenshots land in `web/.screenshots/`.

```sh
pnpm --dir web ab open http://localhost:5173/
pnpm --dir web ab snapshot -i        # accessibility tree with @refs
pnpm --dir web ab click @e3
pnpm --dir web ab screenshot
pnpm --dir web ab close
```

Code is organised by feature. ESLint (`eslint-plugin-boundaries`) enforces the import direction
`app → routes → features → components → lib`; a feature never imports another feature.

| Folder | Holds |
| -- | -- |
| `src/app/` | App shell: providers, router and query client |
| `src/routes/` | TanStack Router file routes (`src/routeTree.gen.ts` is generated and committed) |
| `src/features/<name>/` | Screens, hooks and tests of one feature |
| `src/components/ui/` | shadcn/ui components (owned code, added with `pnpm dlx shadcn@latest add <name>`) |
| `src/lib/` | Framework-free helpers |

### API types

The web app does not describe API payloads by hand. The backend's OpenAPI schema is committed as
`web/openapi.json`, and `web/src/lib/api-schema.gen.ts` is generated from it. After a change to a
route or a Pydantic model, run this and commit both files:

```sh
pnpm --dir web api:update
```

Two checks catch a forgotten update: `backend/tests/test_openapi_contract.py` compares the schema
with the API, and `make fe-typecheck` compares the types with the schema. Only the types are
generated. The HTTP client stays by hand (`web/src/lib/api.ts`), because the part that matters is
its own: the token refresh after a 401.

### Tests

Tests of a page open the whole app against a fake API. The shared parts are in `web/src/test/`:

- `api.ts`: `fakeServer(...)`, sample data such as `fakeFile(...)`, and `apiAnswer("FileList", …)`,
  which TypeScript checks against the schema. Do not write an answer of the API without it.
- `app.tsx`: `startSignedIn()` and `openApp("/folders/work")`.
- `setup.ts`: what jsdom lacks. After each test it also empties the browser storage and goes to `/`.

Every interactive element gets an accessible role or a `data-testid`.
