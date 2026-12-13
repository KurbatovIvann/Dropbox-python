#!/usr/bin/env bash
# Migrate this preview's Neon branch before the preview goes live (DRO-24).
#
# Runs first in the Vercel buildCommand (vercel.json). Only preview builds migrate here:
# production migrations belong to the deploy workflow (ADR-007, DRO-20), so any other
# VERCEL_ENV (production, development, unset) is a no-op.
#
# The Neon-Managed Vercel integration injects per-deployment DATABASE_URL (pooled) and
# DATABASE_URL_UNPOOLED (direct) for the preview's own `preview/<git-branch>` Neon branch.
# Alembic needs the direct URL, passed as DBX_MIGRATIONS_DATABASE_URL (backend/migrations/env.py).
# A failed migration exits non-zero and fails the build; Alembic's error is in the build log.
# Never print the URLs: they carry the password.
set -euo pipefail

if [[ "${VERCEL_ENV:-}" != "preview" ]]; then
  echo "preview-migrate: skipped (VERCEL_ENV=${VERCEL_ENV:-unset}; only preview builds migrate)"
  exit 0
fi

url="${DATABASE_URL_UNPOOLED:-}"
if [[ -z "$url" ]]; then
  echo "preview-migrate: DATABASE_URL_UNPOOLED is not set; is the Neon integration connected to Preview?" >&2
  exit 1
fi
if [[ "$url" == *-pooler.* ]]; then
  echo "preview-migrate: DATABASE_URL_UNPOOLED points at a pooler host; Alembic needs the direct URL" >&2
  exit 1
fi

export DBX_MIGRATIONS_DATABASE_URL="$url"
# Runtime dependencies only, exactly as locked, in a venv outside the deployed tree.
export UV_LOCKED=1 UV_NO_DEV=1
export UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/dbx-migrate-venv"

echo "preview-migrate: alembic upgrade head on this preview's Neon branch (direct URL)"
exec make be-migrate
