"""Nodes: the name as search compares it, and an index for it (DRO-123, expand only).

* `nodes.search_name` is generated from `name`: composed (NFC) and in lower case by ICU rules.
  Adding it rewrites the table under an exclusive lock. Production has under a hundred rows.
* `ix_nodes_search` holds every column a search reads, so it scans one owner's entries in the
  index alone. An owner has at most 2,000 of them. A trigram index would need the extension
  pg_trgm, which the migration role may not create or restore from a backup, and it does not
  help with two-letter searches.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "nodes",
        sa.Column(
            "search_name",
            sa.Text(collation="C"),
            sa.Computed('lower(normalize(name, NFC) COLLATE "und-x-icu")', persisted=True),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_nodes_search",
        "nodes",
        ["owner_id"],
        postgresql_include=["search_name", "kind", "status", "created_at", "id"],
        postgresql_where=sa.text("deleted_at IS NULL AND trashed_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_nodes_search", table_name="nodes")
    op.drop_column("nodes", "search_name")
