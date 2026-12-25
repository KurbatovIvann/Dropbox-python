"""What the services rely on in the repositories, checked on both implementations.

The unit tests of the services run on fake repositories, so those tests are worth something only
while a fake behaves like the SQL. `RepositoryContract` holds the cases, `test_fake_repositories`
runs them in memory and `integration/test_repository_contract` runs them on Postgres.

Two things are simpler in the fakes on purpose, and are integration tests' work only: the ranking
of a search, and folder totals below the first level.
"""

import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from dbx.repositories.models import Node, NodeKind, NodeStatus
from dbx.repositories.nodes import NodeRepository
from dbx.repositories.rates import RateRepository
from dbx.repositories.trash import TrashRepository
from dbx.repositories.users import UserRepository
from tests.fake_repositories import NOW

HOUR = timedelta(hours=1)


@dataclass(frozen=True)
class Repositories:
    """The four repositories on a database where alice and bob have signed up."""

    nodes: NodeRepository
    trash: TrashRepository
    users: UserRepository
    rates: RateRepository
    save: Callable[[Node], Awaitable[None]]

    async def file(self, name: str, parent: Node | None = None, **values: Any) -> Node:
        return await self._node(name, parent, NodeKind.FILE, values)

    async def folder(self, name: str, parent: Node | None = None, **values: Any) -> Node:
        return await self._node(name, parent, NodeKind.FOLDER, values)

    async def _node(
        self, name: str, parent: Node | None, kind: NodeKind, values: dict[str, Any]
    ) -> Node:
        node = Node(
            **{
                "id": uuid.uuid4(),
                "owner_id": "alice",
                "parent_id": parent.id if parent else None,
                "kind": kind,
                "name": name,
                "size": 0 if kind == NodeKind.FOLDER else 10,
                "storage_key": None if kind == NodeKind.FOLDER else name,
                "status": NodeStatus.READY,
                "created_at": NOW,
                **values,
            }
        )
        await self.save(node)
        return node

    async def now(self, node: Node) -> Node:
        """The row as it is after a bulk change."""
        fresh = await self.nodes.get_for_update(node.id)
        assert fresh is not None
        return fresh


def names(nodes: Iterable[Node]) -> list[str]:
    return [node.name for node in nodes]


class RepositoryContract:
    """Subclasses give the `repos` fixture."""

    async def test_only_the_owner_finds_a_node_and_only_while_it_is_there(
        self, repos: Repositories
    ) -> None:
        file = await repos.file("a")
        deleted = await repos.file("b", deleted_at=NOW)
        trashed = await repos.file("c", trashed_at=NOW)

        assert await repos.nodes.get_owned(file.id, "alice") is file
        assert await repos.nodes.get_owned(file.id, "bob") is None
        assert await repos.nodes.get_owned(deleted.id, "alice", with_trashed=True) is None
        assert await repos.nodes.get_owned(trashed.id, "alice") is None
        assert await repos.nodes.get_owned(trashed.id, "alice", with_trashed=True) is trashed

    async def test_ready_files_come_newest_first(self, repos: Repositories) -> None:
        folder = await repos.folder("docs")
        await repos.file("old", folder, created_at=NOW - HOUR)
        await repos.file("new")
        await repos.file("unfinished", status=NodeStatus.PENDING)
        await repos.file("trashed", trashed_at=NOW)
        await repos.file("bobs", owner_id="bob")

        assert names(await repos.nodes.list_ready_files("alice")) == ["new", "old"]
        assert names(await repos.nodes.list_files_in_folder("alice", folder.id)) == ["old"]
        assert names(await repos.nodes.list_files_in_folder("alice", None)) == ["new"]
        assert await repos.nodes.count_owned("alice") == 5

    async def test_folders_come_by_name_with_their_files_counted(self, repos: Repositories) -> None:
        for name in ("b", "C", "a"):
            await repos.folder(name)
        docs = await repos.folder("docs")
        await repos.file("one", docs, size=3)
        await repos.file("two", docs, size=4)
        await repos.file("unfinished", docs, status=NodeStatus.PENDING)

        rows = await repos.nodes.list_subfolders("alice", None)

        assert [(node.name, count, size) for node, count, size in rows] == [
            ("a", 0, 0),
            ("b", 0, 0),
            ("C", 0, 0),
            ("docs", 2, 7),
        ]
        assert await repos.nodes.folder_totals("alice", [docs.id]) == {docs.id: (2, 7)}
        assert await repos.nodes.folder_totals("bob", [docs.id]) == {}

    async def test_a_path_goes_from_the_top_and_stays_with_the_owner(
        self, repos: Repositories
    ) -> None:
        top = await repos.folder("top")
        middle = await repos.folder("middle", top)
        low = await repos.folder("low", middle)

        assert names(await repos.nodes.list_path("alice", low.id)) == ["top", "middle", "low"]
        assert await repos.nodes.list_path("bob", low.id) == []
        above = await repos.nodes.list_ancestors("alice", {low.id, middle.id})
        assert sorted(names(above)) == ["low", "middle", "top"]

    async def test_a_folder_name_is_taken_only_by_a_visible_folder_in_the_same_place(
        self, repos: Repositories
    ) -> None:
        docs = await repos.folder("docs")
        await repos.folder("inner", docs)
        await repos.folder("gone", trashed_at=NOW)
        await repos.file("file")

        async def taken(name: str, parent: Node | None = None, **ignore: uuid.UUID) -> bool:
            parent_id = parent.id if parent else None
            return await repos.nodes.folder_name_taken("alice", parent_id, name, **ignore)

        assert await taken("docs")
        assert await taken("inner", docs)
        assert not await taken("docs", ignore=docs.id)
        for free in ("Docs", "inner", "gone", "file"):
            assert not await taken(free), free

    async def test_search_wants_every_word_and_counts_all_pages(self, repos: Repositories) -> None:
        await repos.file("Trip to Rome.pdf")
        await repos.folder("Rome trip")
        await repos.file("Rome.pdf")
        await repos.file("trip rome", trashed_at=NOW)

        found, total = await repos.nodes.search("alice", ["trip", "rome"], 0, 10)
        assert (names(found), total) == (["Rome trip", "Trip to Rome.pdf"], 2)
        found, total = await repos.nodes.search("alice", ["trip", "rome"], 1, 1)
        assert (names(found), total) == (["Trip to Rome.pdf"], 2)
        assert await repos.nodes.search("alice", ["trip"], 5, 10) == ([], 0)

    async def test_the_sweep_gets_uploads_oldest_first_and_hidden_ones_sooner(
        self, repos: Repositories
    ) -> None:
        async def upload(name: str, hours: int, **values: Any) -> None:
            at = NOW - hours * HOUR
            await repos.file(name, status=NodeStatus.PENDING, created_at=at, **values)

        await upload("waiting", 2)
        await upload("stale", 5)
        await upload("cancelled", 2, deleted_at=NOW)
        await upload("released", 9, deleted_at=NOW, released_at=NOW)
        await upload("settled", 9, deleted_at=NOW, released_at=NOW, storage_key=None)

        async def unreleased(limit: int) -> list[str]:
            return names(
                await repos.nodes.list_unreleased_uploads(NOW - 4 * HOUR, NOW - HOUR, limit)
            )

        assert await unreleased(10) == ["stale", "cancelled"]
        assert await unreleased(1) == ["stale"]
        assert names(await repos.nodes.list_released_uploads(10)) == ["released"]

    async def test_the_sweep_gets_files_only_and_the_lower_id_first_at_the_same_time(
        self, repos: Repositories
    ) -> None:
        held: dict[str, Any] = {"status": NodeStatus.PENDING, "created_at": NOW - 5 * HOUR}
        await repos.folder("folder", storage_key="folder", **held)
        for number in (2, 3, 1):
            await repos.file(f"id {number}", id=uuid.UUID(int=number), **held)

        found = await repos.nodes.list_unreleased_uploads(NOW - 4 * HOUR, NOW - HOUR, 10)

        assert names(found) == ["id 1", "id 2", "id 3"]

    async def test_deleted_files_are_checked_in_turns_by_owner(self, repos: Repositories) -> None:
        old = NOW - 9 * HOUR
        for name, owner, hours in (("a1", "alice", 3), ("a2", "alice", 2), ("b1", "bob", 1)):
            at = old - hours * HOUR
            await repos.file(name, owner_id=owner, deleted_at=NOW, created_at=at)
        await repos.file("recent", deleted_at=NOW)

        async def take(limit: int, at: datetime) -> list[str]:
            return sorted(names(await repos.nodes.take_deleted_files(NOW - HOUR, limit, at)))

        assert await take(2, NOW) == ["a1", "b1"]
        assert await take(1, NOW + HOUR) == ["a2"]
        assert await take(10, NOW + 2 * HOUR) == ["a1", "a2", "b1"]

    async def test_a_tree_goes_to_trash_and_comes_back_as_one_group(
        self, repos: Repositories
    ) -> None:
        docs = await repos.folder("docs")
        inner = await repos.folder("inner", docs)
        file = await repos.file("file", inner, size=5)
        alone = await repos.file("alone", docs)
        await repos.trash.trash_tree(alone, NOW - HOUR)
        await repos.trash.trash_tree(docs, NOW)

        assert (await repos.now(file)).trash_root_id == docs.id
        assert (await repos.now(alone)).trash_root_id == alone.id
        assert await repos.trash.get_root(inner.id, "alice") is None
        assert await repos.trash.get_root(docs.id, "bob") is None
        rows = await repos.trash.list_roots("alice")
        assert [
            (node.name, folder and folder.name, count, size) for node, folder, count, size in rows
        ] == [("docs", None, 1, 5), ("alone", "docs", 1, 10)]

        await repos.trash.restore_group("alice", docs.id)

        assert (await repos.now(file)).trashed_at is None
        assert (await repos.now(alone)).trashed_at == NOW - HOUR

    async def test_a_purge_marks_a_group_and_ends_with_its_folders(
        self, repos: Repositories
    ) -> None:
        docs = await repos.folder("docs")
        file = await repos.file("file", docs)
        unfinished = await repos.file("unfinished", docs, status=NodeStatus.PENDING)
        other = await repos.file("other")
        await repos.trash.trash_tree(docs, NOW)
        await repos.trash.trash_tree(other, NOW)

        await repos.trash.start_purge("alice", docs.id, NOW)

        assert (await repos.now(unfinished)).deleted_at == NOW
        assert (await repos.now(other)).purge_started_at is None
        assert names(await repos.trash.list_files_to_purge("alice", None, 10)) == ["file"]
        assert names(await repos.trash.lock_files("alice", [file.id, unfinished.id])) == ["file"]

        await repos.trash.finish_purge("alice", NOW)
        assert (await repos.now(docs)).deleted_at is None  # a file is left

        (await repos.now(file)).deleted_at = NOW
        await repos.save(file)
        await repos.trash.finish_purge("alice", NOW)
        assert (await repos.now(docs)).deleted_at == NOW

    async def test_expired_items_come_oldest_first_and_only_the_ones_trashed_themselves(
        self, repos: Repositories
    ) -> None:
        async def trashed(name: str, hours: int, **values: Any) -> Node:
            node = await repos.folder(name, **values)
            await repos.file(f"in {name}", node, owner_id=node.owner_id)
            await repos.trash.trash_tree(node, NOW - hours * HOUR)
            return node

        second = await trashed("second", 5)
        first = await trashed("first", 6, owner_id="bob")
        await trashed("recent", 1)
        begun = await trashed("begun", 0)
        await repos.trash.start_purge("alice", begun.id, NOW)

        expired = await repos.trash.list_expired(NOW - 2 * HOUR, 10)

        assert list(expired) == [(first.id, "bob"), (second.id, "alice"), (begun.id, "alice")]
        assert len(await repos.trash.list_expired(NOW - 2 * HOUR, 1)) == 1

    async def test_bytes_are_summed_over_everyone(self, repos: Repositories) -> None:
        for user_id, used, reserved in (("alice", 5, 1), ("bob", 10, 2)):
            user = await repos.users.get_for_update(user_id)
            assert user is not None
            user.used_bytes, user.reserved_bytes = used, reserved
            user.email_verified = user_id == "alice"

        assert await repos.users.total_bytes() == 18
        assert await repos.users.unverified_bytes() == 12
        assert await repos.users.get_for_update("nobody") is None

    async def test_uses_are_counted_per_key_and_window(self, repos: Repositories) -> None:
        assert [await repos.rates.add("k", NOW) for _ in range(3)] == [1, 2, 3]
        assert await repos.rates.add("other", NOW) == 1
        assert await repos.rates.add("k", NOW + HOUR) == 1

        await repos.rates.delete_before(NOW + HOUR)

        assert await repos.rates.add("k", NOW) == 1
        assert await repos.rates.add("k", NOW + HOUR) == 2

    async def test_a_salt_lasts_a_day(self, repos: Repositories) -> None:
        today = await repos.rates.salt(NOW.date())

        assert await repos.rates.salt(NOW.date()) == today
        assert await repos.rates.salt((NOW + 24 * HOUR).date()) != today
