# REVIEW.md

What the Reviewer agent checks on every PR (ADR-002, ADR-003, ADR-008). The Reviewer has fresh
context and no edit rights: it comments, it does not fix. Process rules (statuses, handoff, fix
rounds) are in the Linear doc "Agent conventions"; this file is only the review checklist.

## How to review

1. Read the issue (`DRO-<n>` in the PR title): description, acceptance criteria (Given/When/Then),
   "Agent notes", and the latest handoff comment. Then read the diff.
2. Check the PR against the checklist below. Every finding is either **Important** or **Nit**.
3. Leave findings as inline PR comments, then one summary review:
   - any Important → **Request changes**;
   - only Nits or nothing → **Approve** (comment-only if the platform does not allow approval).
4. File each Nit as a separate Linear issue (`type: chore`, same area, `risk: low`) and link it.
   Nits are never fixed on the PR branch.
5. Leave one handoff comment in the Linear issue (format: "Agent conventions" §4).

## Important vs Nit

**Important** blocks the merge. It is a correctness, security, data or contract problem, or a broken
rule from this file or an accepted ADR. Each Important comment says what is wrong, why it matters
and what would fix it.

**Nit** does not block. Naming, style the linters do not catch, a clearer test name, a small
refactor. When in doubt between the two, ask "would this cause a bug, an incident or a rule
violation?" If not, it is a Nit.

Do not comment on what CI already enforces (formatting, lint, types, import boundaries).

## Checklist

### Scope and size
- [ ] The diff does what the issue asks and nothing else. Unrelated changes are Important.
- [ ] Up to ~400 changed lines excluding tests; bigger means the work should have been split.
- [ ] The risk label is not lower than the paths require (ADR-003). A lowered tier is Important.

### Tests match acceptance criteria
- [ ] Every Given/When/Then criterion has a test that would fail without the change.
- [ ] Tests assert behaviour (status codes, response bodies, rendered UI), not implementation details.
- [ ] No test is skipped, deleted, loosened or marked `xfail` without a linked Linear issue.
- [ ] Coverage of `backend/dbx/services/` does not drop.

### Backend
- [ ] **Access control:** every new or changed endpoint that reads or writes user data calls
      `require_access` (or the dependency that replaces it) for the node it touches. A missing
      check is Important, even if the frontend never calls that endpoint.
- [ ] Layers hold: routers call services, services call repositories. No SQL or storage client in routers.
- [ ] Errors are RFC 9457 problem details with the right status; no stack traces or internals leak.
- [ ] File bytes never pass through FastAPI; uploads and downloads use presigned URLs (ADR-004).
- [ ] Input is validated by Pydantic models; IDs from the client are never trusted for ownership.
- [ ] No secrets, tokens or credentials in code, tests, fixtures or logs.

### Migrations
- [ ] **Additive only:** new tables, new nullable columns or columns with defaults, new indexes.
- [ ] No drop or rename of a column or table that holds data; that needs the expand → migrate →
      contract path and is tier `critical` (ADR-007).
- [ ] Applied migrations are not edited. The migration has a downgrade or states why not.

### Frontend
- [ ] **Screenshots:** a PR that changes UI includes before/after screenshots taken by the agent
      (agent-browser or Playwright) in the PR description. Missing screenshots are Important.
- [ ] Every interactive element has an accessible role or a `data-testid`.
- [ ] API calls go through the generated client; no hand-written types for API payloads.
- [ ] Features do not import each other; shared code lives in `components/` or `lib/`.
- [ ] Visual baseline changes (`toHaveScreenshot`) are explained and the tier is at least `high`.

### Dependencies and config
- [ ] A new dependency is justified in the PR and the tier is at least `high`.
- [ ] Lockfiles change only together with the manifest that caused it.
- [ ] Third-party GitHub Actions are pinned to a commit SHA.

## Where the other checks live

- Security review (risk `high` and `critical`): the Security agent, `.claude/agents/security.md`.
- Acceptance tests and screenshots on preview: the QA agent, `.claude/agents/qa.md`.
- Merge decision: the deterministic `merge-policy` check, not the Reviewer (ADR-003).
