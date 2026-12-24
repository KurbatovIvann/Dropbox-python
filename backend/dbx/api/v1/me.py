"""The signed-in user's profile and storage."""

from fastapi import APIRouter, BackgroundTasks
from pydantic import BaseModel, Field

from dbx.api.deps import AccountServiceDep, CurrentUserDep, RequestCleanupDep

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
    accounts: AccountServiceDep,
    cleanup: RequestCleanupDep,
    background: BackgroundTasks,
) -> Me:
    # Every visit to the app starts here, so this is where the cleanup gets its turn.
    background.add_task(cleanup.run)
    return Me.model_validate(await accounts.get(user.id), from_attributes=True)
