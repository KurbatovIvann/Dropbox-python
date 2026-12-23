"""Data access for `nodes`."""

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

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
        self, node_id: uuid.UUID, owner_id: str, *, for_update: bool = False
    ) -> Node | None:
        """The node if it exists, is not deleted and belongs to `owner_id`; else None.

        `for_update` locks the row until the transaction ends and reloads its columns.
        """
        query = select(Node).where(
            Node.id == node_id, Node.owner_id == owner_id, Node.deleted_at.is_(None)
        )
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

    async def list_ready_files(self, owner_id: str) -> Sequence[Node]:
        """The owner's ready, non-deleted files, newest first."""
        result = await self._session.scalars(
            select(Node)
            .where(
                Node.owner_id == owner_id,
                Node.kind == NodeKind.FILE,
                Node.status == NodeStatus.READY,
                Node.deleted_at.is_(None),
            )
            .order_by(Node.created_at.desc(), Node.id)
        )
        return result.all()
