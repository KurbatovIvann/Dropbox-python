# Komora

Komora is a web app for storing files, in the spirit of Dropbox. You put files in folders, find
them again, get deleted ones back, and share a file with a link that expires. The name is
Ukrainian for a storeroom.

**AI agents wrote the code, the tests, the reviews and the deploy pipeline.** Ivan Kurbatov set
the goal, made the main decisions and defined the rules the agents work under. The project was
made for a performance review, so how it was built matters as much as the app.

**Try it:** <https://dropbox-python.vercel.app>. Ivan gives out the login of the demo account.

## If you have ten minutes

| Time | Read or do | What it shows |
| -- | -- | -- |
| 4 min | [Demo script](docs/demo-script.md) | The product, step by step |
| 4 min | [How the work is done](docs/process.md) | The path from an issue to production, who decides what, the numbers, what went wrong |
| 2 min | [PR #73](https://github.com/KurbatovIvann/Dropbox-python/pull/73) | One task that the local pipeline took from Linear to three green reviews |

To go deeper: the [rules for every agent](CLAUDE.md), the [agent roles](.claude/agents), the
[review checklist](REVIEW.md), the [map of risky paths](policy/tiers.yml), the
[releases](https://github.com/KurbatovIvann/Dropbox-python/releases) and the
[deploy runs](https://github.com/KurbatovIvann/Dropbox-python/actions/workflows/deploy.yml).

## What works

This table describes 23 December 2026, 18:05 UTC, when the latest release was v0.12.0.

| Feature | State |
| -- | -- |
| Upload by button or by dropping files anywhere, with progress | In production |
| Folders, rename, move, search by file name, recent files | In production |
| Trash with restore; items are deleted for good after 30 days | In production |
| List and grid, light and dark theme, phone layout | In production |
| A strip that shows what takes up the space, by kind of file | In production |
| Links that expire after 1, 7 or 30 days, and a page to manage them | Merged, waiting for a deploy |
| Viewer for pictures and PDFs, with download | Merged, waiting for a deploy |
| File details and download in the item menu | Being built (DRO-104) |
| Page for people who open a shared link | Being built (DRO-113) |
| Sign-up open to anyone | In review ([PR #82](https://github.com/KurbatovIvann/Dropbox-python/pull/82)); by invitation until then |

File versions, team spaces and desktop sync were left out on purpose.

## How it is built

| Part | Choice |
| -- | -- |
| Frontend | React 19, strict TypeScript, Vite, TanStack Router and Query, Tailwind CSS |
| Backend | Python 3.13, FastAPI, SQLAlchemy, Alembic |
| Database and sign-in | Neon Postgres, Neon Auth |
| Files | Cloudflare R2. The browser uploads and downloads directly through links signed for a few minutes, so file contents never pass through the API |
| Hosting | Vercel for the site and the API, GitHub Actions for checks and deploys |
| Monitoring | Better Stack checks every five minutes that the site answers |

No service was bought for the project: hosting, database and storage run on free plans, and the
agents run on a Claude subscription.

## Run it locally

You need [uv](https://docs.astral.sh/uv/), Node.js 22 or newer with pnpm 10, Docker and GNU make.

```bash
make install
cp .env.example .env
make services-up   # Postgres and MinIO in Docker
make dev           # site on http://localhost:5173, API docs on http://127.0.0.1:8000/api/v1/docs
make check         # formatting, linters, types and unit tests
```

[docs/development.md](docs/development.md) has the rest: layout, CI, tests and conventions.
