"""Public links to files and reports about them (DRO-111, expand only).

* `share_links`: a link works until it expires, is turned off (`revoked_at`) or is paused after
  reports (`paused_at`), and only while its file is visible.
* `link_reports`: one row per link and reporter. A reporter is an IP address hashed with the salt
  of that day (see `rate_salts`), never the address.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "share_links",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("node_id", sa.Uuid(), nullable=False),
        sa.Column("token", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("paused_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("download_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.ForeignKeyConstraint(
            ["node_id"], ["nodes.id"], name=op.f("fk_share_links_node_id_nodes")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_share_links")),
        sa.UniqueConstraint("token", name=op.f("uq_share_links_token")),
    )
    op.create_index("ix_share_links_node_id", "share_links", ["node_id"])
    op.create_table(
        "link_reports",
        sa.Column("link_id", sa.Uuid(), nullable=False),
        sa.Column("reporter", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["link_id"], ["share_links.id"], name=op.f("fk_link_reports_link_id_share_links")
        ),
        sa.PrimaryKeyConstraint("link_id", "reporter", name=op.f("pk_link_reports")),
    )


def downgrade() -> None:
    op.drop_table("link_reports")
    op.drop_index("ix_share_links_node_id", table_name="share_links")
    op.drop_table("share_links")
