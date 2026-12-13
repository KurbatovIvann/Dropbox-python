"""DML grants for the app role `dbx_app` (DRO-20, expand only).

Production runs migrations as a DDL role (`dbx_migrator`, ADR-007) and the app as `dbx_app`,
which may read and write rows but never change the schema. This grants `dbx_app` DML on every
table and sequence in `public`, now and (through default privileges) on objects the migrating
role creates later. It grants no CREATE on the schema and no DDL of any kind.

A no-op when `dbx_app` does not exist (local, CI) or when it is the migrating role itself
(previews, where `dbx_app` owns the schema and already has every privilege).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-13
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Runs only when `dbx_app` exists and is not the migrating role. SQL is literal (no
# formatting): the role name is fixed and nothing here comes from input.
_GUARD = """
DO $grants$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dbx_app')
     AND current_user <> 'dbx_app' THEN
    {statements}
  END IF;
END
$grants$;
"""

_GRANTS = """
    GRANT USAGE ON SCHEMA public TO dbx_app;
    GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO dbx_app;
    GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO dbx_app;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public
      GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO dbx_app;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public
      GRANT USAGE, SELECT ON SEQUENCES TO dbx_app;
"""

_REVOKES = """
    ALTER DEFAULT PRIVILEGES IN SCHEMA public
      REVOKE USAGE, SELECT ON SEQUENCES FROM dbx_app;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public
      REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLES FROM dbx_app;
    REVOKE USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public FROM dbx_app;
    REVOKE SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public FROM dbx_app;
    REVOKE USAGE ON SCHEMA public FROM dbx_app;
"""


def upgrade() -> None:
    op.execute(_GUARD.replace("{statements}", _GRANTS))


def downgrade() -> None:
    op.execute(_GUARD.replace("{statements}", _REVOKES))
