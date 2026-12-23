"""Data access for `nodes`."""

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import ColumnElement, and_, func, literal, literal_column, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from dbx.repositories.models import Node, NodeKind, NodeStatus


class NodeRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, node: Node) -> Node:
        """Insert a node and flush, so database defaults (created_at) are loaded."""
        self._session.add(node)
        await self._session.flush()
        await self._session.refresh(node)
        return node

    async def get_owned(
        self,
        node_id: uuid.UUID,
        owner_id: str,
        *,
        for_update: bool = False,
        with_trashed: bool = False,
    ) -> Node | None:
        """The node if it exists, belongs to `owner_id` and is neither deleted nor (unless
        `with_trashed`) in trash; else None.

        `for_update` locks the row until the transaction ends and reloads its columns.
        """
        query = select(Node).where(
            Node.id == node_id, Node.owner_id == owner_id, Node.deleted_at.is_(None)
        )
        if not with_trashed:
            query = query.where(Node.trashed_at.is_(None))
        if for_update:
            query = query.with_for_update().execution_options(populate_existing=True)
        return await self._session.scalar(query)

    async def get_for_update(self, node_id: uuid.UUID) -> Node | None:
        """The node, deleted or not, locked until the transaction ends (columns reloaded)."""
        return await self._session.scalar(
            select(Node)
            .where(Node.id == node_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    async def list_unreleased_uploads(
        self, created_before: datetime, hidden_created_before: datetime, limit: int
    ) -> Sequence[Node]:
        """Pending files that still hold their reservation, oldest first.

        Soft-deleted ones qualify from `hidden_created_before` on, the others from
        `created_before` on.
        """
        result = await self._session.scalars(
            select(Node)
            .where(
                Node.status == NodeStatus.PENDING,
                Node.released_at.is_(None),
                Node.kind == NodeKind.FILE,
                Node.storage_key.is_not(None),
                or_(
                    Node.created_at < created_before,
                    and_(Node.deleted_at.is_not(None), Node.created_at < hidden_created_before),
                ),
            )
            .order_by(Node.created_at, Node.id)
            .limit(limit)
        )
        return result.all()

    async def list_released_uploads(self, limit: int) -> Sequence[Node]:
        """Released uploads whose key is still watched for a late object, oldest first."""
        result = await self._session.scalars(
            select(Node)
            .where(
                Node.status == NodeStatus.PENDING,
                Node.released_at.is_not(None),
                Node.kind == NodeKind.FILE,
                Node.storage_key.is_not(None),
            )
            .order_by(Node.created_at, Node.id)
            .limit(limit)
        )
        return result.all()

    async def take_deleted_files(
        self, created_before: datetime, limit: int, at: datetime
    ) -> Sequence[Node]:
        """Files deleted forever whose key is still watched for a late object; marks them as
        checked at that time.

        Every owner gets a turn before anyone gets a second one, and an owner's files come
        longest unchecked first: nobody can delete so many files that others are never checked.
        """
        turn = func.row_number().over(
            partition_by=Node.owner_id,
            order_by=(Node.released_at.asc().nulls_first(), Node.created_at, Node.id),
        )
        watched = (
            select(Node.id, turn.label("turn"))
            .where(
                Node.status == NodeStatus.READY,
                Node.deleted_at.is_not(None),
                Node.kind == NodeKind.FILE,
                Node.storage_key.is_not(None),
                Node.created_at < created_before,
            )
            .subquery()
        )
        result = await self._session.scalars(
            select(Node)
            .join(watched, watched.c.id == Node.id)
            .order_by(watched.c.turn, Node.released_at.asc().nulls_first(), Node.id)
            .limit(limit)
        )
        nodes = result.all()
        for node in nodes:
            node.released_at = at
        return nodes

    async def list_ready_files(self, owner_id: str) -> Sequence[Node]:
        """The owner's ready, non-deleted files, newest first."""
        result = await self._session.scalars(
            select(Node).where(*_ready_files_of(owner_id)).order_by(Node.created_at.desc(), Node.id)
        )
        return result.all()

    async def search_ready_files(
        self, owner_id: str, text: str, limit: int
    ) -> Sequence[tuple[Node, Node | None]]:
        """The owner's ready files with `text` (NFC) in the name and their folders, newest first.

        Case does not matter in any alphabet: the ICU collation folds Cyrillic whatever the
        database's own locale is. Names are compared composed (NFC), because macOS sends "й" as
        two characters. `%` and `_` in `text` stand for themselves.
        """
        pattern = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        name = func.normalize(Node.name, literal_column("NFC")).collate("und-x-icu")
        folder = aliased(Node)
        result = await self._session.execute(
            select(Node, folder)
            .outerjoin(folder, Node.parent_id == folder.id)
            .where(*_ready_files_of(owner_id), name.ilike(f"%{pattern}%", escape="\\"))
            .order_by(Node.created_at.desc(), Node.id)
            .limit(limit)
        )
        return [(node, parent) for node, parent in result]

    async def count_owned(self, owner_id: str) -> int:
        """The owner's files (unfinished uploads included) and folders, trash included."""
        count = await self._session.scalar(
            select(func.count())
            .select_from(Node)
            .where(Node.owner_id == owner_id, Node.deleted_at.is_(None))
        )
        return int(count or 0)

    async def folder_name_taken(
        self,
        owner_id: str,
        parent_id: uuid.UUID | None,
        name: str,
        *,
        ignore: uuid.UUID | None = None,
    ) -> bool:
        """Whether the owner has a folder, other than `ignore`, called exactly `name` in
        `parent_id` (null = root)."""
        query = select(Node.id).where(
            Node.owner_id == owner_id,
            Node.parent_id == parent_id,  # None renders as IS NULL
            Node.kind == NodeKind.FOLDER,
            Node.name == name,
            Node.deleted_at.is_(None),
            Node.trashed_at.is_(None),
        )
        if ignore is not None:
            query = query.where(Node.id != ignore)
        return await self._session.scalar(query) is not None

    async def list_files_in_folder(
        self, owner_id: str, folder_id: uuid.UUID | None
    ) -> Sequence[Node]:
        """The ready files directly in the folder (null = root), newest first."""
        result = await self._session.scalars(
            select(Node)
            .where(*_ready_files_of(owner_id), Node.parent_id == folder_id)
            .order_by(Node.created_at.desc(), Node.id)
        )
        return result.all()

    async def list_path(self, owner_id: str, folder_id: uuid.UUID) -> Sequence[Node]:
        """The folder and the folders above it, the topmost first."""
        path = (
            select(Node.id, Node.parent_id, literal(0).label("depth"))
            .where(Node.id == folder_id, Node.owner_id == owner_id)
            .cte("path", recursive=True)
        )
        above = aliased(Node)
        path = path.union_all(
            select(above.id, above.parent_id, path.c.depth + 1).where(
                above.id == path.c.parent_id, above.owner_id == owner_id
            )
        )
        result = await self._session.scalars(
            select(Node).join(path, Node.id == path.c.id).order_by(path.c.depth.desc())
        )
        return result.all()

    async def list_subfolders(
        self, owner_id: str, folder_id: uuid.UUID | None
    ) -> list[tuple[Node, int, int]]:
        """The folders directly in `folder_id` (null = root) by name, each with the number and
        total size of the ready files in it and everything below it."""
        tree = (
            select(Node.id.label("top_id"), Node.id.label("id"))
            .where(
                Node.owner_id == owner_id,
                Node.parent_id == folder_id,
                Node.kind == NodeKind.FOLDER,
                Node.deleted_at.is_(None),
                Node.trashed_at.is_(None),
            )
            .cte("tree", recursive=True)
        )
        below = aliased(Node)
        tree = tree.union(
            select(tree.c.top_id, below.id).where(
                below.parent_id == tree.c.id,
                below.owner_id == owner_id,
                below.kind == NodeKind.FOLDER,
                below.deleted_at.is_(None),
                below.trashed_at.is_(None),
            )
        )
        file = aliased(Node)
        totals = (
            select(
                tree.c.top_id,
                func.count().label("file_count"),
                func.sum(file.size).label("size"),
            )
            .join(file, file.parent_id == tree.c.id)
            .where(
                file.owner_id == owner_id,
                file.kind == NodeKind.FILE,
                file.status == NodeStatus.READY,
                file.deleted_at.is_(None),
                file.trashed_at.is_(None),
            )
            .group_by(tree.c.top_id)
            .subquery()
        )
        rows = await self._session.execute(
            select(Node, func.coalesce(totals.c.file_count, 0), func.coalesce(totals.c.size, 0))
            .outerjoin(totals, totals.c.top_id == Node.id)
            .where(
                Node.owner_id == owner_id,
                Node.parent_id == folder_id,
                Node.kind == NodeKind.FOLDER,
                Node.deleted_at.is_(None),
                Node.trashed_at.is_(None),
            )
            .order_by(func.lower(Node.name), Node.name)
        )
        return [(node, int(count), int(size)) for node, count, size in rows]


def _ready_files_of(owner_id: str) -> tuple[ColumnElement[bool], ...]:
    """What makes a node one of the owner's visible files."""
    return (
        Node.owner_id == owner_id,
        Node.kind == NodeKind.FILE,
        Node.status == NodeStatus.READY,
        Node.deleted_at.is_(None),
        Node.trashed_at.is_(None),
    )
