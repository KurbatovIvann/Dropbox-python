# Komora

Komora is a web app for storing files, in the spirit of Dropbox. You put files in folders, find
them again, get deleted ones back, and share a file with a link that expires. The name is
Ukrainian for a storeroom.

**AI agents wrote the code, the tests, the reviews and the deploy pipeline.** Ivan Kurbatov set
the goal, made the main decisions and defined the rules the agents work under. The project was
made for a performance review, so how it was built matters as much as the app.

Small tasks now go from an approved issue to production without a person: a controller in GitHub
Actions starts one Claude session to write the code, another to review it, and a third if something needs
repair. In the trial all ten tasks were merged that way, in 11 to 22 minutes each.
[How it works and where it stops](docs/process.md).

**Try it:** <https://dropbox-python.vercel.app>. Ivan gives out the login of the demo account.

![The list of files with the strip that shows used space](docs/images/files.jpg)

| Viewer | Page behind a shared link | Phone, dark theme |
| -- | -- | -- |
| ![A picture open in the viewer](docs/images/viewer.jpg) | ![A shared picture as a visitor sees it](docs/images/shared-link.jpg) | <img src="docs/images/phone-dark.jpg" alt="The list of files on a phone" width="220"> |

The pictures were taken on 24 December 2026 from a local run of the same code with the
[demo files](scripts/demo/content), not from the live site.

## If you have fifteen minutes

| Time | Read or do | What it shows |
| -- | -- | -- |
| 5 min | [Demo script](docs/demo-script.md) | The product, step by step |
| 8 min | [How the work is done](docs/process.md) | The path from an issue to production, the trials of the pipeline, its limits, what went wrong |
| 2 min | [PR #131](https://github.com/KurbatovIvann/Dropbox-python/pull/131) | One task that the pipeline took from Linear to `main` in 15 minutes, without a person |

To go deeper: [why these tools and what they cost](docs/decisions.md), the [rules for every agent](CLAUDE.md), the [agent roles](.claude/agents), the
[review checklist](REVIEW.md), the [map of risky paths](policy/tiers.yml), the
[releases](https://github.com/KurbatovIvann/Dropbox-python/releases) and the
[deploy runs](https://github.com/KurbatovIvann/Dropbox-python/actions/workflows/deploy.yml).

## What works

All of this was in production on 26 December 2026, 09:25 UTC, with release v0.23.14.

| Feature | Good to know |
| -- | -- |
| Upload by button or by dropping files, with progress | Files go to the open folder, and the page says which one. Up to 250 MB for a new account |
| Folders, rename, move, search by name, recent files | Search covers files and folders everywhere, best matches first |
| Viewer for pictures and PDFs, file details, download | Other kinds of files can be downloaded |
| Links that expire after 1, 7 or 30 days, with a page for the visitor | The visitor needs no account; the owner can turn a link off at any time |
| Loading states on pages, buttons and dialogs | The free hosting can be slow to wake up, so every wait is shown |
| Trash with restore | Items are deleted for good after 30 days |
| A strip that shows what takes up the space, by kind of file | It also filters the list |
| List and grid, light and dark theme, phone layout | |
| Sign-up open to anyone, without a code | Creating a public link needs a confirmed email |

File versions, team spaces and desktop sync were left out on purpose.

## How it is built

| Part | Choice |
| -- | -- |
| Frontend | React 19, strict TypeScript, Vite, TanStack Router and Query, Tailwind CSS |
| Backend | Python 3.13, FastAPI, SQLAlchemy, Alembic |
| Database and sign-in | Neon Postgres, Neon Auth |
| Files | Cloudflare R2. The browser uploads and downloads directly through links signed for a few minutes, so file contents never pass through the API |
| Hosting | Vercel for the site and the API, GitHub Actions for checks and deploys |
| Monitoring | Better Stack checks every five minutes that the site answers; unhandled errors of the API go to Sentry |

No service was bought for the project: hosting, database and storage run on free plans, and the
agents run on a Claude subscription.

## Run it locally

You need [uv](https://docs.astral.sh/uv/), Node.js 22 or newer with pnpm 10, Docker and GNU make.

```bash
make install
cp .env.example .env
make services-up   # Postgres and MinIO in Docker
make be-migrate    # create the tables
make dev           # site on http://localhost:5173, API docs on http://127.0.0.1:8000/api/v1/docs
make check         # formatting, linters, types and unit tests
```

Sign in with any email and password: locally the dev server stands in for Neon Auth.
[docs/development.md](docs/development.md) has the rest: layout, CI, tests and conventions.
