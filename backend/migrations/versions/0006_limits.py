"""Limits for open sign-up: quota, verified email, rate counters (DRO-110, expand only).

* New accounts get 250 MB: only the column default changes, existing rows keep their quota.
* `users.email_verified` mirrors the token. Until now only verified users got a row, so every
  existing one is verified.
* `rate_counters`: how often `key` was used in the window that began at `window_start`.
* `rate_salts`: one random salt a day. An IP address appears in a key only hashed with it.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("users", "quota_bytes", server_default=sa.text("262144000"))
    op.add_column(
        "users",
        sa.Column("email_verified", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.execute("UPDATE users SET email_verified = true")
    op.create_table(
        "rate_counters",
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("key", "window_start", name=op.f("pk_rate_counters")),
    )
    op.create_index("ix_rate_counters_window_start", "rate_counters", ["window_start"])
    op.create_table(
        "rate_salts",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("salt", sa.LargeBinary(), nullable=False),
        sa.PrimaryKeyConstraint("day", name=op.f("pk_rate_salts")),
    )


def downgrade() -> None:
    op.drop_table("rate_salts")
    op.drop_index("ix_rate_counters_window_start", table_name="rate_counters")
    op.drop_table("rate_counters")
    op.drop_column("users", "email_verified")
    op.alter_column("users", "quota_bytes", server_default=sa.text("1073741824"))
