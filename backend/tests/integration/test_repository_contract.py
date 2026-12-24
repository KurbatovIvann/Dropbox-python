"""The contract that the fake repositories are held to, on real Postgres."""

import os

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.repositories.models import Node
from dbx.repositories.nodes import NodeRepository
from dbx.repositories.rates import RateRepository
from dbx.repositories.trash import TrashRepository
from dbx.repositories.users import UserRepository
from tests.repository_contract import Repositories, RepositoryContract

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1", reason="needs DBX_INTEGRATION=1 with Postgres"
)


class TestSqlRepositories(RepositoryContract):
    @pytest.fixture
    async def repos(self, session: AsyncSession) -> Repositories:
        async def save(node: Node) -> None:
            session.add(node)
            await session.flush()

        users = UserRepository(session)
        for name in ("alice", "bob"):
            await users.create(name, f"{name}@example.com", email_verified=True)
        return Repositories(
            nodes=NodeRepository(session),
            trash=TrashRepository(session),
            users=users,
            rates=RateRepository(session),
            save=save,
        )
