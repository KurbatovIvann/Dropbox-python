"""The signed-in user's profile and storage."""

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends
from pydantic import BaseModel, Field

from dbx.api.deps import CurrentUserDep
from dbx.services.cleanup import RequestCleanup, get_request_cleanup
from dbx.services.users import AccountService, get_account_service

router = APIRouter(tags=["me"])


class Me(BaseModel):
    id: str
    email: str
    email_verified: bool
    quota_bytes: int
    used_bytes: int = Field(description="Ready files, trash included")
    reserved_bytes: int = Field(description="Unfinished uploads; they count toward the quota")


@router.get("/me", summary="The signed-in user (created on first call)")
async def me(
    user: CurrentUserDep,
    accounts: Annotated[AccountService, Depends(get_account_service)],
    cleanup: Annotated[RequestCleanup, Depends(get_request_cleanup)],
    background: BackgroundTasks,
) -> Me:
    # Every visit to the app starts here, so this is where the cleanup gets its turn.
    background.add_task(cleanup.run)
    return Me.model_validate(await accounts.get(user.id), from_attributes=True)
