"""Nodes: `released_at` marks an upload whose reservation was released (DRO-38, expand only).

A pending upload holds `size` bytes in `users.reserved_bytes` until it is either counted
(status `ready`) or released (this column set). Without the marker a soft-deleted pending node
could be a released size mismatch or an expired upload still holding its bytes, and the
stale-upload sweep could release twice. The partial index serves the sweep's selection.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("nodes", sa.Column("released_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(
        "ix_nodes_unreleased_uploads",
        "nodes",
        ["created_at"],
        unique=False,
        postgresql_where=sa.text("status = 'pending' AND released_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_nodes_unreleased_uploads", table_name="nodes")
    op.drop_column("nodes", "released_at")
