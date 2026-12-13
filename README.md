# Dropbox-python

A Dropbox-like file storage app (FastAPI + React), built by AI agents through an autonomous SDLC.

Planning and work tracking live in Linear (team DRO).

## Repository layout

| Path | What |
| -- | -- |
| `web/` | React 19 SPA: Vite, strict TypeScript, TanStack Router + Query, Tailwind CSS v4 + shadcn/ui |
| `Makefile` | The single entry point: `make help` lists the targets (`fe-*` frontend, `be-*` backend) |

## Frontend (`web/`)

Requirements: Node.js 22+ and pnpm 10 (`corepack enable` picks the version pinned in `web/package.json`).

```sh
make dev              # Vite dev server on http://localhost:5173 (proxies /api to :8000)
make check            # Prettier check, ESLint, tsc --noEmit, Vitest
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
