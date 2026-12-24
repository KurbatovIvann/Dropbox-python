"""SQLAlchemy models: the metadata schema (ADR-004). Migrations in backend/migrations mirror it."""

import enum
import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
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

DEFAULT_QUOTA_BYTES = 250 * 1024**2  # per new user (ADR-011); the first accounts have 1 GiB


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
    # What the user's latest token said (ADR-011).
    email_verified: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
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
        # Search by name (DRO-123): it reads only this index, never the rows it does not return.
        Index(
            "ix_nodes_search",
            "owner_id",
            postgresql_include=["search_name", "kind", "status", "created_at", "id"],
            postgresql_where=text("deleted_at IS NULL AND trashed_at IS NULL"),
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
    # The name as search compares it. Postgres keeps it: composed (NFC), because macOS sends "й"
    # as two characters, and in lower case by ICU rules, whatever the database's own locale is.
    search_name: Mapped[str] = mapped_column(
        Text(collation="C"),
        Computed('lower(normalize(name, NFC) COLLATE "und-x-icu")', persisted=True),
        deferred=True,
    )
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


class RateCounter(Base):
    """How often `key` was used in the window that began at `window_start` (ADR-011)."""

    __tablename__ = "rate_counters"
    __table_args__ = (Index("ix_rate_counters_window_start", "window_start"),)

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    count: Mapped[int] = mapped_column(Integer)


class RateSalt(Base):
    """The random salt that IP addresses are hashed with on one day."""

    __tablename__ = "rate_salts"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    salt: Mapped[bytes] = mapped_column(LargeBinary)


class ShareLink(Base):
    """A public link to one file. It works until it expires, is turned off or is paused after
    reports, and only while its file is visible."""

    __tablename__ = "share_links"
    __table_args__ = (Index("ix_share_links_node_id", "node_id"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    node_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("nodes.id"))
    # Whoever knows it can open the file: never log it.
    token: Mapped[str] = mapped_column(Text, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    download_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))


class LinkReport(Base):
    """One visitor's report about a link; `reporter` is a hashed IP address."""

    __tablename__ = "link_reports"

    link_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("share_links.id"), primary_key=True)
    reporter: Mapped[str] = mapped_column(Text, primary_key=True)
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
