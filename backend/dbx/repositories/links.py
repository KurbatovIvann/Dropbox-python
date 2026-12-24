"""Data access for `share_links` and `link_reports` (ADR-011)."""

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.repositories.models import LinkReport, Node, NodeKind, NodeStatus, ShareLink


class LinkRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, link: ShareLink) -> ShareLink:
        """Insert a link and flush, so database defaults are loaded."""
        self._session.add(link)
        await self._session.flush()
        await self._session.refresh(link)
        return link

    async def has_paused(self, node_id: uuid.UUID) -> bool:
        """Whether visitors ever got a link to this file paused, also one that has ended."""
        query = select(ShareLink.id).where(
            ShareLink.node_id == node_id, ShareLink.paused_at.is_not(None)
        )
        return await self._session.scalar(query.limit(1)) is not None

    async def list_active(self, owner_id: str, at: datetime) -> Sequence[tuple[ShareLink, Node]]:
        """The owner's links that are neither expired nor turned off, with their visible files,
        newest first. Paused ones are among them."""
        rows = await self._session.execute(
            select(ShareLink, Node)
            .join(Node, Node.id == ShareLink.node_id)
            .where(Node.owner_id == owner_id, *_active(at))
            .order_by(ShareLink.created_at.desc(), ShareLink.id)
        )
        return [(link, node) for link, node in rows]

    async def get_owned(self, link_id: uuid.UUID, owner_id: str, at: datetime) -> ShareLink | None:
        """An active link of the owner, locked until the transaction ends."""
        return await self._session.scalar(
            select(ShareLink)
            .join(Node, Node.id == ShareLink.node_id)
            .where(ShareLink.id == link_id, Node.owner_id == owner_id, *_active(at))
            .with_for_update(of=ShareLink)
        )

    async def find(
        self, token: str, at: datetime, *, max_downloads: int, for_update: bool = False
    ) -> tuple[ShareLink, Node] | None:
        """The link that works for everybody under this token, and its file."""
        query = (
            select(ShareLink, Node)
            .join(Node, Node.id == ShareLink.node_id)
            .where(
                ShareLink.token == token,
                ShareLink.paused_at.is_(None),
                ShareLink.download_count < max_downloads,
                *_active(at),
            )
        )
        if for_update:
            query = query.with_for_update(of=ShareLink)
        row = (await self._session.execute(query)).one_or_none()
        return (row[0], row[1]) if row else None

    async def report(self, link_id: uuid.UUID, reporter: str, reason: str) -> int:
        """Keep the reporter's first report; return how many reporters the link has."""
        await self._session.execute(
            insert(LinkReport)
            .values(link_id=link_id, reporter=reporter, reason=reason)
            .on_conflict_do_nothing(index_elements=[LinkReport.link_id, LinkReport.reporter])
        )
        count = await self._session.scalar(
            select(func.count()).select_from(LinkReport).where(LinkReport.link_id == link_id)
        )
        return int(count or 0)


def _active(at: datetime) -> tuple[ColumnElement[bool], ...]:
    """Not expired or turned off, and the file is ready and neither in trash nor deleted."""
    return (
        ShareLink.revoked_at.is_(None),
        ShareLink.expires_at > at,
        Node.kind == NodeKind.FILE,
        Node.status == NodeStatus.READY,
        Node.trashed_at.is_(None),
        Node.deleted_at.is_(None),
    )
