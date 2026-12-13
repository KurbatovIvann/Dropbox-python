"""The signed-in user's files: what the list shows (spec "List")."""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.db import get_session
from dbx.repositories.models import Node
from dbx.repositories.nodes import NodeRepository


@dataclass(frozen=True, slots=True)
class FileInfo:
    id: uuid.UUID
    name: str
    size: int
    content_type: str | None
    created_at: datetime

    @classmethod
    def of(cls, node: Node) -> "FileInfo":
        return cls(node.id, node.name, node.size, node.content_type, node.created_at)


class FileService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_files(self, owner_id: str) -> list[FileInfo]:
        """The owner's ready, non-deleted files, newest first."""
        nodes = await NodeRepository(self._session).list_ready_files(owner_id)
        return [FileInfo.of(node) for node in nodes]


def get_file_service(session: Annotated[AsyncSession, Depends(get_session)]) -> FileService:
    return FileService(session)
