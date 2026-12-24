"""The fake repositories keep the contract of the real ones."""

import pytest

from tests.fake_repositories import (
    FakeNodeRepository,
    FakeRateRepository,
    FakeSession,
    FakeTrashRepository,
    FakeUserRepository,
)
from tests.repository_contract import Repositories, RepositoryContract


class TestFakeRepositories(RepositoryContract):
    @pytest.fixture
    def repos(self, db: FakeSession) -> Repositories:
        return Repositories(
            nodes=FakeNodeRepository(db),  # type: ignore[arg-type]
            trash=FakeTrashRepository(db),  # type: ignore[arg-type]
            users=FakeUserRepository(db),  # type: ignore[arg-type]
            rates=FakeRateRepository(db),  # type: ignore[arg-type]
            save=db.save,
        )
