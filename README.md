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

Layers go one way: router → service → repository → core. `import-linter` enforces this, and routers may not import repositories directly.

## Getting started

Requirements: [uv](https://docs.astral.sh/uv/) (it installs Python 3.13 for you) and GNU make.

```bash
make install   # install dependencies from uv.lock
make dev       # API on http://127.0.0.1:8000 with reload (docs: /api/v1/docs)
make check     # everything CI checks: format, lint, mypy --strict, import-linter, tests
make test      # tests only, with the 85% coverage gate on backend/dbx/services
make help      # list all targets
```

`make check-fast` runs the same checks without tests (used by hooks). Backend-only targets are prefixed `be-`.

Health endpoints:

* `GET /healthz` and `GET /api/v1/healthz`: liveness, never touches the database.
* `GET /api/v1/readyz`: readiness; returns `application/problem+json` 503 when Postgres or storage is unreachable or not configured.

Configuration comes from `DBX_*` environment variables (or a local `.env`); see `.env.example`.
