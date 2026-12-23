"""Data access for the trash: nodes with `trashed_at` (DRO-107)."""

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import ColumnElement, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from dbx.repositories.models import Node, NodeKind, NodeStatus


class TrashRepository:
    """Bulk changes skip loaded objects: lock and reload a node before using it after one."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_root(self, root_id: uuid.UUID, owner_id: str) -> Node | None:
        """The item the owner trashed, locked; None for what only went along with its folder."""
        return await self._session.scalar(
            select(Node)
            .where(Node.id == root_id, *_in_trash(owner_id), Node.trash_root_id == Node.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    async def list_roots(self, owner_id: str) -> list[tuple[Node, Node | None, int, int]]:
        """What the owner trashed, latest first: the item, the folder it was in, and the number
        and total size of the ready files that went with it (itself included)."""
        folder = aliased(Node)
        totals = (
            select(
                Node.trash_root_id,
                func.count().label("file_count"),
                func.sum(Node.size).label("size"),
            )
            .where(*_ready_files(owner_id))
            .group_by(Node.trash_root_id)
            .subquery()
        )
        rows = await self._session.execute(
            select(
                Node,
                folder,
                func.coalesce(totals.c.file_count, 0),
                func.coalesce(totals.c.size, 0),
            )
            .outerjoin(folder, Node.parent_id == folder.id)
            .outerjoin(totals, totals.c.trash_root_id == Node.id)
            .where(*_in_trash(owner_id), Node.trash_root_id == Node.id)
            .order_by(Node.trashed_at.desc(), Node.id)
        )
        return [(node, parent, int(count), int(size)) for node, parent, count, size in rows]

    async def trash_tree(self, node: Node, at: datetime) -> None:
        """Trash the node and everything visible below it as one group. Items below that were
        trashed on their own before keep their group."""
        tree = (
            select(Node.id)
            .where(Node.id == node.id, Node.owner_id == node.owner_id)
            .cte("tree", recursive=True)
        )
        below = aliased(Node)
        tree = tree.union(
            select(below.id).where(
                below.parent_id == tree.c.id,
                below.owner_id == node.owner_id,
                below.deleted_at.is_(None),
                below.trashed_at.is_(None),
            )
        )
        await self._update(
            (Node.id.in_(select(tree.c.id)), Node.trashed_at.is_(None)),
            trashed_at=at,
            trash_root_id=node.id,
        )

    async def restore_group(self, owner_id: str, root_id: uuid.UUID) -> None:
        await self._update(
            (*_in_trash(owner_id), Node.trash_root_id == root_id),
            trashed_at=None,
            trash_root_id=None,
        )

    async def start_purge(self, owner_id: str, root_id: uuid.UUID | None, at: datetime) -> None:
        """Mark a group (null = the whole trash) as being deleted for good. Its unfinished
        uploads are cancelled: the stale-upload sweep releases their reservations."""
        group = [*_in_trash(owner_id)]
        if root_id is not None:
            group.append(Node.trash_root_id == root_id)
        await self._update((*group, Node.purge_started_at.is_(None)), purge_started_at=at)
        await self._update((*group, Node.status == NodeStatus.PENDING), deleted_at=at)

    async def list_files_to_purge(
        self, owner_id: str, root_id: uuid.UUID | None, limit: int
    ) -> Sequence[Node]:
        """Files of a group (null = any) marked by `start_purge` whose bytes still count."""
        query = select(Node).where(*_ready_files(owner_id), Node.purge_started_at.is_not(None))
        if root_id is not None:
            query = query.where(Node.trash_root_id == root_id)
        return (await self._session.scalars(query.order_by(Node.id).limit(limit))).all()

    async def list_expired(
        self, trashed_before: datetime, limit: int
    ) -> Sequence[tuple[uuid.UUID, str]]:
        """Items (id, owner) trashed before that time, or whose deletion began, oldest first."""
        rows = await self._session.execute(
            select(Node.id, Node.owner_id)
            .where(
                Node.trashed_at.is_not(None),
                Node.deleted_at.is_(None),
                Node.trash_root_id == Node.id,
                or_(Node.trashed_at < trashed_before, Node.purge_started_at.is_not(None)),
            )
            .order_by(Node.trashed_at, Node.id)
            .limit(limit)
        )
        return [(node_id, owner_id) for node_id, owner_id in rows]

    async def lock_files(self, owner_id: str, ids: Sequence[uuid.UUID]) -> Sequence[Node]:
        """Those of the files that are still in the trash, locked and reloaded."""
        result = await self._session.scalars(
            select(Node)
            .where(*_ready_files(owner_id), Node.id.in_(ids))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.all()

    async def finish_purge(self, owner_id: str, at: datetime) -> None:
        """Delete the marked folders of every group that has no file left."""
        file = aliased(Node)
        await self._update(
            (
                *_in_trash(owner_id),
                Node.kind == NodeKind.FOLDER,
                Node.purge_started_at.is_not(None),
                ~select(file.id)
                .where(
                    file.trash_root_id == Node.trash_root_id,
                    file.kind == NodeKind.FILE,
                    file.deleted_at.is_(None),
                )
                .exists(),
            ),
            deleted_at=at,
        )

    async def _update(self, where: tuple[ColumnElement[bool], ...], **values: object) -> None:
        await self._session.execute(
            update(Node).where(*where).values(**values).execution_options(synchronize_session=False)
        )


def _in_trash(owner_id: str) -> tuple[ColumnElement[bool], ...]:
    return (Node.owner_id == owner_id, Node.trashed_at.is_not(None), Node.deleted_at.is_(None))


def _ready_files(owner_id: str) -> tuple[ColumnElement[bool], ...]:
    return (*_in_trash(owner_id), Node.kind == NodeKind.FILE, Node.status == NodeStatus.READY)
