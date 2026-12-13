"""Data access for `nodes`."""

import uuid
from collections.abc import Sequence

from sqlalchemy import select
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
