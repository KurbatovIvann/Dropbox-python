"""Nodes: trash (DRO-107, expand only).

Three nullable columns. `deleted_at` cannot serve: nodes that have it already lost their object.

* `trashed_at`: when the item went to trash.
* `trash_root_id`: the item the user trashed. The whole subtree of a trashed folder carries the
  folder's id (the folder too), so a restore brings back exactly what went together.
* `purge_started_at`: "delete forever" began. From then on an object may be gone, so the item
  cannot be restored, only deleted (again).

The unique index on folder names is replaced, so that a trashed folder frees its name: the new
index is created before the old one goes, and no data changes. The partial index on
`trashed_at` serves the purge of old trash.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("nodes", sa.Column("trashed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("nodes", sa.Column("trash_root_id", sa.Uuid(), nullable=True))
    op.add_column("nodes", sa.Column("purge_started_at", sa.DateTime(timezone=True), nullable=True))
    op.create_foreign_key(
        op.f("fk_nodes_trash_root_id_nodes"), "nodes", "nodes", ["trash_root_id"], ["id"]
    )
    op.create_index(
        "ix_nodes_trashed",
        "nodes",
        ["trashed_at"],
        postgresql_where=sa.text("trashed_at IS NOT NULL AND deleted_at IS NULL"),
    )
    op.create_index(
        "uq_nodes_visible_folder_name",
        "nodes",
        ["owner_id", "parent_id", "name"],
        unique=True,
        postgresql_where=sa.text("kind = 'folder' AND deleted_at IS NULL AND trashed_at IS NULL"),
        postgresql_nulls_not_distinct=True,
    )
    op.drop_index("uq_nodes_folder_name", table_name="nodes")


def downgrade() -> None:
    # Fails, changing nothing, if a trashed folder shares its name with a visible one: the old
    # schema cannot hold both.
    op.create_index(
        "uq_nodes_folder_name",
        "nodes",
        ["owner_id", "parent_id", "name"],
        unique=True,
        postgresql_where=sa.text("kind = 'folder' AND deleted_at IS NULL"),
        postgresql_nulls_not_distinct=True,
    )
    op.drop_index("uq_nodes_visible_folder_name", table_name="nodes")
    op.drop_index("ix_nodes_trashed", table_name="nodes")
    op.drop_constraint(op.f("fk_nodes_trash_root_id_nodes"), "nodes", type_="foreignkey")
    op.drop_column("nodes", "purge_started_at")
    op.drop_column("nodes", "trash_root_id")
    op.drop_column("nodes", "trashed_at")
