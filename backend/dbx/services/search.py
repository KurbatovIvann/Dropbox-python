"""Finding the signed-in user's files by name (DRO-105)."""

import unicodedata
import uuid
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.db import get_session
from dbx.repositories.nodes import NodeRepository
from dbx.services.files import FileInfo

MAX_RESULTS = 50


@dataclass(frozen=True, slots=True)
class FoundFile:
    file: FileInfo
    folder_id: uuid.UUID | None
    folder_name: str | None


class SearchService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def files(self, owner_id: str, text: str) -> list[FoundFile]:
        """The owner's newest `MAX_RESULTS` ready files with `text` in the name."""
        found = await NodeRepository(self._session).search_ready_files(
            owner_id, unicodedata.normalize("NFC", text), MAX_RESULTS
        )
        return [
            FoundFile(
                FileInfo.of(node), folder.id if folder else None, folder.name if folder else None
            )
            for node, folder in found
        ]


def get_search_service(session: Annotated[AsyncSession, Depends(get_session)]) -> SearchService:
    return SearchService(session)
