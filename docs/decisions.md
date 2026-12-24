# Tools and decisions

Why the project uses what it uses, what was turned down, and what each choice costs. The full
decision log is in a private Linear workspace; this page is the part a reader of the code needs.

## Two rules behind the choices

- **A tool has to stop a mistake that would cost something here.** The author of most changes is an
  agent, so a rule that lives only in a document gets broken sooner or later. What matters is checked
  by a machine, and the check has the same name on a laptop, in an agent's session and in CI.
- **The cheapest place first.** The same mistake is caught by the editor hook in seconds, by
  `make check` in a minute or two, by CI in a few minutes, and by the staged deploy before any visitor.

## Python

| Choice | Why | Turned down |
| -- | -- | -- |
| **uv** | One tool for Python itself, the lockfile and the virtual environment; Vercel installs from the same `uv.lock` | pip-tools, Poetry |
| **ruff** | Formatter, import order and lint in one fast tool, so it can run after every edit. `pyproject.toml` says why each rule family is on | black, isort and flake8 with plugins |
| **mypy --strict** on the app, the tests and the scripts | The tests break too when a signature changes. Pydantic and SQLAlchemy are both typed for it | ty: 1.0 came out two weeks before the project began |
| **import-linter** | The layers `api → services → repositories → core` are a rule that fails the build, not a drawing. Only the API may import FastAPI | Code review alone |
| **pytest** on fakes and on real services | See "Tests" below | Mocking SQLAlchemy |

## The application

| Choice | Why | What it costs |
| -- | -- | -- |
| **FastAPI and SQLAlchemy 2, async** | A request mostly waits for the database. The OpenAPI schema comes from the code | Two calls at once on one session are an error, so each request has its own session |
| **The browser talks to storage directly**, through links signed for minutes | Vercel takes at most 4.5 MB in a request, and passing files through would be paid time. The storage itself refuses a file of another size than the signed one: [measured](../spikes/dro-13/README.md) on R2 and MinIO | The API learns that a file has arrived only when it asks. So an upload has three steps, and an hourly job settles the uploads that nobody finished |
| **Counters of used and reserved bytes** on the user's row | The quota check reads one row and holds when uploads run at once | Every change of a file has to change the counter in the same transaction, under a lock taken in one order everywhere |
| **One `nodes` table** for files and folders | Rename, move, search and trash are written once | Paths and folder sizes need recursive queries |
| **Services raise errors with a meaning**; one table turns them into status codes | The hourly job runs the same code without HTTP | One more file to read |
| **Rate limits in Postgres** | They must hold across serverless processes, and there is no other shared store to run | One write for each limited request |
| **Neon Auth**, and our own check of its token | Passwords and sessions are the part where our mistake would hurt most | Depends on one vendor. If its keys cannot be fetched, a new process answers 503 |
| **No connection pool in the app** | A function can be frozen at any time; Neon's pooler keeps the connections | A new connection for each request, about the time of a few round trips inside one region |

## The web app

| Choice | Why | Turned down |
| -- | -- | -- |
| **React and Vite, no server rendering** | Everything is behind a sign-in, so there is nothing for search engines. FastAPI is already the server | Next.js: a second server layer |
| **TanStack Query and Router** | Server data is most of the state; the cache, retries and typed addresses come ready | A global store |
| **Types generated from the API's own schema** | A renamed field fails the type check. pytest and `pnpm typecheck` both fail when the committed files are old | A generated client: the calls are few and short |
| **shadcn/ui and Tailwind** | The components are our code, so the design is ours to change | A component library with its own look |

## Tests

| Layer | Runs on | What it is for |
| -- | -- | -- |
| Services and API | Repositories and storage in memory | Every rule and every error answer, in seconds |
| Contract | The same cases on those fakes and on Postgres | The fakes cannot drift away from the SQL |
| Integration | Postgres 18 and MinIO in Docker | Queries, locks, races between requests, migrations up and down |
| Acceptance | Both of the above | Written from the specification by another agent than the one who wrote the code |
| Smoke | The staged copy before visitors get it, then the live site | The app starts and opens in a browser; then a real sign-in and upload |

The coverage gate (85%) is on `services/` only: that is where the rules are, and a gate on the rest
would ask for tests of wiring.

## Security and supply chain

- gitleaks before a commit and in CI, CodeQL, pip-audit and pnpm audit, Dependabot, lockfiles only.
- GitHub Actions are pinned to a commit, not to a tag that somebody can move.
- The API connects as a database role that cannot change the schema. Migrations use another role, and
  only during a deploy.
- Unhandled errors go to Sentry with their type and place in the code. Messages, variables, addresses
  and requests are left out, because they can hold a file name or a signed link.

## Left out on purpose

- **A task queue.** One small job an hour and a little work after a request are enough at this size.
- **Redis.** The only shared state is rate limits, and Postgres holds them.
- **A generic repository or unit-of-work layer.** A session already is a unit of work.
- **Tracing.** One service and one database: the logs and Sentry say enough.

How the work itself is organised (roles, risk levels, reviews, deploys) is in
[process.md](process.md).
