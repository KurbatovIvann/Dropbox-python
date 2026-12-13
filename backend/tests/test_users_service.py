"""UserService: allowlist and verified email before any users row (DRO-23)."""

from typing import Any, ClassVar

import pytest

from dbx.core.auth import Claims
from dbx.core.problems import ProblemError
from dbx.repositories.models import User
from dbx.services import users
from dbx.services.users import CurrentUser, UserService

ALLOWED = frozenset({"alice@example.com"})


class FakeSession:
    def __init__(self) -> None:
        self.commits = 0

    async def commit(self) -> None:
        self.commits += 1


class FakeUserRepository:
    created: ClassVar[list[tuple[str, str]]] = []

    def __init__(self, session: Any) -> None:
        pass

    async def get_or_create(self, user_id: str, email: str) -> User:
        self.created.append((user_id, email))
        return User(id=user_id, email=email)


@pytest.fixture
def repo(monkeypatch: pytest.MonkeyPatch) -> type[FakeUserRepository]:
    FakeUserRepository.created = []
    monkeypatch.setattr(users, "UserRepository", FakeUserRepository)
    return FakeUserRepository


async def test_allowed_verified_user_is_created_and_committed(
    repo: type[FakeUserRepository],
) -> None:
    session = FakeSession()
    service = UserService(session, ALLOWED)  # type: ignore[arg-type]

    user = await service.current_user(Claims("sub-1", " Alice@Example.COM ", email_verified=True))

    assert user == CurrentUser(id="sub-1", email="alice@example.com")
    assert repo.created == [("sub-1", "alice@example.com")]
    assert session.commits == 1


@pytest.mark.parametrize(
    "claims",
    [
        Claims("sub-1", "mallory@example.com", email_verified=True),
        Claims("sub-1", "alice@example.com", email_verified=False),
    ],
    ids=["not-invited", "unverified"],
)
async def test_rejected_users_get_403_and_no_row(
    repo: type[FakeUserRepository], claims: Claims
) -> None:
    service = UserService(FakeSession(), ALLOWED)  # type: ignore[arg-type]

    with pytest.raises(ProblemError) as exc:
        await service.current_user(claims)

    assert exc.value.status == 403
    assert repo.created == []


async def test_empty_allowlist_lets_nobody_in(repo: type[FakeUserRepository]) -> None:
    service = UserService(FakeSession(), frozenset())  # type: ignore[arg-type]

    with pytest.raises(ProblemError):
        await service.current_user(Claims("sub-1", "alice@example.com", email_verified=True))
