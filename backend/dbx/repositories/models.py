"""SQLAlchemy models: the metadata schema (ADR-004). Migrations in backend/migrations mirror it."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    MetaData,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Stable constraint names, so autogenerate and hand-written migrations agree.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

DEFAULT_QUOTA_BYTES = 1024**3  # 1 GiB per user (spec, ADR-004 proposal)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class NodeKind(enum.StrEnum):
    FILE = "file"
    FOLDER = "folder"


class NodeStatus(enum.StrEnum):
    PENDING = "pending"
    READY = "ready"


class User(Base):
    """Profile and quota. `id` is the `sub` of the Neon Auth token (ADR-006)."""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("used_bytes >= 0 AND reserved_bytes >= 0", name="bytes_non_negative"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    email: Mapped[str] = mapped_column(Text)
    quota_bytes: Mapped[int] = mapped_column(
        BigInteger, server_default=text(str(DEFAULT_QUOTA_BYTES))
    )
    used_bytes: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    reserved_bytes: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Node(Base):
    """A file or a folder. `parent_id` null = the owner's root."""

    __tablename__ = "nodes"
    __table_args__ = (
        CheckConstraint("size >= 0", name="size_non_negative"),
        Index("ix_nodes_owner_id_parent_id", "owner_id", "parent_id"),
        # One folder name per place; the root (null parent) is one place too (DRO-101).
        Index(
            "uq_nodes_visible_folder_name",
            "owner_id",
            "parent_id",
            "name",
            unique=True,
            postgresql_where=text("kind = 'folder' AND deleted_at IS NULL AND trashed_at IS NULL"),
            postgresql_nulls_not_distinct=True,
        ),
        # Old trash, for its purge (DRO-107).
        Index(
            "ix_nodes_trashed",
            "trashed_at",
            postgresql_where=text("trashed_at IS NOT NULL AND deleted_at IS NULL"),
        ),
        # The stale-upload sweep's candidates (DRO-38).
        Index(
            "ix_nodes_unreleased_uploads",
            "created_at",
            postgresql_where=text("status = 'pending' AND released_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    parent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("nodes.id"))
    kind: Mapped[NodeKind] = mapped_column(
        Enum(NodeKind, name="node_kind", values_callable=lambda e: [m.value for m in e])
    )
    name: Mapped[str] = mapped_column(String(255))
    size: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    content_type: Mapped[str | None] = mapped_column(Text)
    # Null for a folder, and for a released upload or a deleted file once no late object can
    # land under its key.
    storage_key: Mapped[str | None] = mapped_column(Text)
    status: Mapped[NodeStatus] = mapped_column(
        Enum(NodeStatus, name="node_status", values_callable=lambda e: [m.value for m in e])
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # In trash since; hidden, but its object is kept and counted. The whole group that went to
    # trash together has the id of the item the user trashed in `trash_root_id`.
    trashed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    trash_root_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("nodes.id"))
    # "Delete forever" began: the object may be gone, so the item can never be restored.
    purge_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set when a pending upload's reservation is released without counting it (a size
    # mismatch, or the stale-upload sweep). A pending node with this null still holds `size`
    # bytes in `users.reserved_bytes`, whether it is soft-deleted or not. On a ready file it
    # is null until the file is deleted forever; then it is when the sweep last looked for a
    # late object under its key.
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
