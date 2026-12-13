"""The signed-in user's profile."""

from fastapi import APIRouter
from pydantic import BaseModel

from dbx.api.deps import CurrentUserDep

router = APIRouter(tags=["me"])


class Me(BaseModel):
    id: str
    email: str


@router.get("/me", summary="The signed-in user (created on first call)")
async def me(user: CurrentUserDep) -> Me:
    return Me(id=user.id, email=user.email)
