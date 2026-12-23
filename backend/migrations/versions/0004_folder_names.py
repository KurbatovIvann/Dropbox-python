"""Nodes: folder names are unique within one place (DRO-101, expand only).

One owner cannot have two folders of the same name in the same parent. NULLS NOT DISTINCT
(Postgres 15+) makes the root, whose `parent_id` is null, one place like any other. Files may
share a name. Nothing could create a folder before this revision, so no row can violate it.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "uq_nodes_folder_name",
        "nodes",
        ["owner_id", "parent_id", "name"],
        unique=True,
        postgresql_where=sa.text("kind = 'folder' AND deleted_at IS NULL"),
        postgresql_nulls_not_distinct=True,
    )


def downgrade() -> None:
    op.drop_index("uq_nodes_folder_name", table_name="nodes")
