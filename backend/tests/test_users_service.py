"""UserService: allowlist and verified email before any users row (DRO-23)."""

from datetime import datetime
from typing import Any, ClassVar

import pytest

from dbx.core.auth import Claims
from dbx.core.problems import ProblemError
from dbx.repositories.models import User
from dbx.services import rate_limits, users
from dbx.services.rate_limits import ACCOUNTS, ACCOUNTS_PER_IP
from dbx.services.users import CurrentUser, UserService
from tests.fake_repositories import FakeRateRepository

ALLOWED = frozenset({"alice@example.com"})


class FakeSession:
    def __init__(self) -> None:
        self.commits = self.rollbacks = 0
        self.uses: dict[tuple[str, datetime], int] = {}

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1


class FakeUserRepository:
    created: ClassVar[list[tuple[str, str]]] = []
    rows: ClassVar[dict[str, User]] = {}

    def __init__(self, session: Any) -> None:
        pass

    async def get(self, user_id: str) -> User | None:
        return self.rows.get(user_id)

    async def create(self, user_id: str, email: str, *, email_verified: bool) -> bool:
        self.created.append((user_id, email))
        self.rows[user_id] = User(id=user_id, email=email, email_verified=email_verified)
        return True


@pytest.fixture
def repo(monkeypatch: pytest.MonkeyPatch) -> type[FakeUserRepository]:
    FakeUserRepository.created = []
    FakeUserRepository.rows = {}
    monkeypatch.setattr(rate_limits, "RateRepository", FakeRateRepository)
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


def alice(sub: str = "sub-1") -> Claims:
    return Claims(sub, "alice@example.com", email_verified=True)


async def test_only_the_first_request_counts_as_a_new_account(
    repo: type[FakeUserRepository],
) -> None:
    session = FakeSession()
    service = UserService(session, ALLOWED)  # type: ignore[arg-type]

    for _ in range(3):
        await service.current_user(alice(), "203.0.113.7")

    assert len(repo.created) == 1
    assert sorted(session.uses.values()) == [1, 1]
    assert not any("203.0.113.7" in key for key, _ in session.uses)


async def test_new_accounts_are_limited_per_address_and_in_total(
    repo: type[FakeUserRepository],
) -> None:
    session = FakeSession()
    service = UserService(session, ALLOWED)  # type: ignore[arg-type]
    for n in range(ACCOUNTS_PER_IP.count):
        await service.current_user(alice(f"a{n}"), "203.0.113.7")

    with pytest.raises(ProblemError) as exc:
        await service.current_user(alice("one more"), "203.0.113.7")

    assert exc.value.status == 429
    assert 0 < int(exc.value.headers["Retry-After"]) <= 86_401
    assert session.rollbacks == 1  # neither the row nor the count is kept
    await service.current_user(alice("a0"), "203.0.113.7")  # who has an account stays in

    for n in range(ACCOUNTS.count - ACCOUNTS_PER_IP.count):
        await service.current_user(alice(f"b{n}"), f"198.51.{n}.1")
    with pytest.raises(ProblemError) as exc:
        await service.current_user(alice("the last"), "192.0.2.1")
    assert (exc.value.status, exc.value.detail) == (429, ACCOUNTS.detail)


async def test_a_token_refreshes_whether_the_email_is_verified(
    repo: type[FakeUserRepository],
) -> None:
    repo.rows["sub-1"] = User(id="sub-1", email="alice@example.com", email_verified=False)

    await UserService(FakeSession(), ALLOWED).current_user(alice())  # type: ignore[arg-type]

    assert repo.rows["sub-1"].email_verified is True
