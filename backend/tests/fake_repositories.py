"""In-memory stand-ins for the repositories (unit tests, no Postgres).

`repository_contract.py` holds them to what the real ones do.
"""

import uuid
from collections.abc import Callable, Collection, Sequence
from datetime import UTC, date, datetime

import pytest

from dbx.repositories.models import DEFAULT_QUOTA_BYTES, Node, NodeKind, NodeStatus, User
from dbx.services import (
    files,
    folders,
    organise,
    rate_limits,
    search,
    trash,
    trash_purge,
    upload_sweep,
    uploads,
)

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


class FakeSession:
    """The in-memory database the fake repositories read and write."""

    def __init__(self) -> None:
        self.users: dict[str, User] = {}
        self.nodes: dict[uuid.UUID, Node] = {}
        self.uses: dict[tuple[str, datetime], int] = {}
        self.commits = 0
        self.locks: list[str] = []
        self.on_lock: Callable[[], None] | None = None

    async def commit(self) -> None:
        self.commits += 1

    async def flush(self) -> None:
        """Nothing is buffered here."""

    async def save(self, node: Node) -> None:
        self.nodes[node.id] = node

    def add_user(self, user_id: str, used: int = 0, reserved: int = 0) -> User:
        user = User(
            id=user_id,
            email=f"{user_id}@example.com",
            email_verified=True,
            quota_bytes=DEFAULT_QUOTA_BYTES,
            used_bytes=used,
            reserved_bytes=reserved,
        )
        self.users[user_id] = user
        return user


class FakeUserRepository:
    def __init__(self, session: FakeSession) -> None:
        self._s = session

    async def get_for_update(self, user_id: str) -> User | None:
        self._s.locks.append(f"user:{user_id}")
        if self._s.on_lock:
            self._s.on_lock()
        return self._s.users.get(user_id)

    async def lock_global_quota(self) -> None:
        self._s.locks.append("global")

    async def total_bytes(self) -> int:
        return sum(u.used_bytes + u.reserved_bytes for u in self._s.users.values())

    async def unverified_bytes(self) -> int:
        return sum(
            u.used_bytes + u.reserved_bytes for u in self._s.users.values() if not u.email_verified
        )


class FakeRateRepository:
    def __init__(self, session: FakeSession) -> None:
        self._s = session

    async def add(self, key: str, window_start: datetime) -> int:
        self._s.uses[key, window_start] = self._s.uses.get((key, window_start), 0) + 1
        return self._s.uses[key, window_start]

    async def salt(self, day: date) -> bytes:
        return day.isoformat().encode()

    async def delete_before(self, at: datetime) -> None:
        self._s.uses = {key: n for key, n in self._s.uses.items() if key[1] >= at}


class FakeNodeRepository:
    def __init__(self, session: FakeSession) -> None:
        self._s = session

    async def add(self, node: Node) -> Node:
        node.created_at = NOW
        self._s.nodes[node.id] = node
        return node

    async def get_owned(
        self,
        node_id: uuid.UUID,
        owner_id: str,
        *,
        for_update: bool = False,
        with_trashed: bool = False,
    ) -> Node | None:
        node = self._s.nodes.get(node_id)
        if node is None or node.owner_id != owner_id or node.deleted_at is not None:
            return None
        return node if with_trashed or node.trashed_at is None else None

    async def get_for_update(self, node_id: uuid.UUID) -> Node | None:
        self._s.locks.append(f"node:{node_id}")
        return self._s.nodes.get(node_id)

    async def list_unreleased_uploads(
        self, created_before: datetime, hidden_created_before: datetime, limit: int
    ) -> list[Node]:
        held = [
            n
            for n in self._s.nodes.values()
            if n.status == NodeStatus.PENDING
            and n.released_at is None
            and n.kind == NodeKind.FILE
            and n.storage_key is not None
            and n.created_at < (hidden_created_before if n.deleted_at else created_before)
        ]
        return sorted(held, key=lambda n: (n.created_at, n.id))[:limit]

    async def list_released_uploads(self, limit: int) -> list[Node]:
        released = [
            n
            for n in self._s.nodes.values()
            if n.status == NodeStatus.PENDING
            and n.released_at is not None
            and n.storage_key is not None
        ]
        return sorted(released, key=lambda n: n.created_at)[:limit]

    async def take_deleted_files(
        self, created_before: datetime, limit: int, at: datetime
    ) -> list[Node]:
        watched = [
            n
            for n in self._s.nodes.values()
            if n.status == NodeStatus.READY
            and n.deleted_at is not None
            and n.kind == NodeKind.FILE
            and n.storage_key is not None
            and n.created_at < created_before
        ]
        watched.sort(key=lambda n: (n.released_at is not None, n.released_at or at, n.created_at))
        owners = [n.owner_id for n in watched]
        turns = [owners[:i].count(owner) for i, owner in enumerate(owners)]
        ordered = sorted(zip(turns, watched, strict=True), key=lambda pair: pair[0])
        taken = [node for _, node in ordered[:limit]]
        for node in taken:
            node.released_at = at
        return taken

    async def list_ready_files(self, owner_id: str) -> list[Node]:
        ready = [
            n
            for n in self._visible(owner_id)
            if n.kind == NodeKind.FILE and n.status == NodeStatus.READY
        ]
        return sorted(ready, key=lambda n: n.created_at, reverse=True)

    async def search(
        self, owner_id: str, words: Sequence[str], offset: int, limit: int
    ) -> tuple[list[Node], int]:
        """Folders first, without the ranking: that is an integration test's job."""
        found = [
            n
            for n in self._visible(owner_id)
            if (n.kind == NodeKind.FOLDER or n.status == NodeStatus.READY)
            and all(w.casefold() in n.name.casefold() for w in words)
        ]
        found.sort(key=lambda n: n.kind != NodeKind.FOLDER)
        page = found[offset : offset + limit]
        return page, len(found) if page else 0

    async def list_ancestors(self, owner_id: str, folder_ids: Collection[uuid.UUID]) -> list[Node]:
        paths = [await self.list_path(owner_id, id_) for id_ in folder_ids]
        return list({node.id: node for path in paths for node in path}.values())

    async def folder_totals(
        self, owner_id: str, folder_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, tuple[int, int]]:
        """Of direct files only."""
        own = [n.id for n in self._visible(owner_id) if n.id in folder_ids]
        inside = {id_: await self.list_files_in_folder(owner_id, id_) for id_ in own}
        return {id_: (len(files), sum(n.size for n in files)) for id_, files in inside.items()}

    def _live(self, owner_id: str) -> list[Node]:
        return [
            n for n in self._s.nodes.values() if n.owner_id == owner_id and n.deleted_at is None
        ]

    def _visible(self, owner_id: str) -> list[Node]:
        return [n for n in self._live(owner_id) if n.trashed_at is None]

    async def count_owned(self, owner_id: str) -> int:
        return len(self._live(owner_id))

    async def folder_name_taken(
        self,
        owner_id: str,
        parent_id: uuid.UUID | None,
        name: str,
        *,
        ignore: uuid.UUID | None = None,
    ) -> bool:
        return any(
            n.kind == NodeKind.FOLDER
            and n.parent_id == parent_id
            and n.name == name
            and n.id != ignore
            for n in self._visible(owner_id)
        )

    async def list_files_in_folder(self, owner_id: str, folder_id: uuid.UUID | None) -> list[Node]:
        return [n for n in await self.list_ready_files(owner_id) if n.parent_id == folder_id]

    async def list_path(self, owner_id: str, folder_id: uuid.UUID) -> list[Node]:
        path: list[Node] = []
        step: uuid.UUID | None = folder_id
        while step is not None and self._s.nodes[step].owner_id == owner_id:
            path.insert(0, self._s.nodes[step])
            step = path[0].parent_id
        return path

    async def list_subfolders(
        self, owner_id: str, folder_id: uuid.UUID | None
    ) -> list[tuple[Node, int, int]]:
        """Totals of direct files only; the whole subtree is an integration test's job."""
        found = [
            n
            for n in self._visible(owner_id)
            if n.kind == NodeKind.FOLDER and n.parent_id == folder_id
        ]
        out = []
        for folder in sorted(found, key=lambda n: n.name.lower()):
            inside = await self.list_files_in_folder(owner_id, folder.id)
            out.append((folder, len(inside), sum(n.size for n in inside)))
        return out


class FakeTrashRepository:
    def __init__(self, session: FakeSession) -> None:
        self._s = session

    def _in_trash(self, owner_id: str, root_id: uuid.UUID | None = None) -> list[Node]:
        return [
            n
            for n in self._s.nodes.values()
            if n.owner_id == owner_id
            and n.trashed_at is not None
            and n.deleted_at is None
            and root_id in (None, n.trash_root_id)
        ]

    def _files(self, owner_id: str, root_id: uuid.UUID | None = None) -> list[Node]:
        return [
            n
            for n in self._in_trash(owner_id, root_id)
            if n.kind == NodeKind.FILE and n.status == NodeStatus.READY
        ]

    async def get_root(self, root_id: uuid.UUID, owner_id: str) -> Node | None:
        return next((n for n in self._in_trash(owner_id, root_id) if n.id == root_id), None)

    async def list_roots(self, owner_id: str) -> list[tuple[Node, Node | None, int, int]]:
        out = []
        latest_first = sorted(self._in_trash(owner_id), key=lambda n: n.trashed_at or NOW)[::-1]
        for node in latest_first:
            if node.trash_root_id == node.id:
                files = self._files(owner_id, node.id)
                folder = self._s.nodes[node.parent_id] if node.parent_id else None
                out.append((node, folder, len(files), sum(f.size for f in files)))
        return out

    async def trash_tree(self, node: Node, at: datetime) -> None:
        tree = [node]
        for parent in tree:  # grows while it is walked
            tree += [
                n
                for n in self._s.nodes.values()
                if n.parent_id == parent.id and n.deleted_at is None and n.trashed_at is None
            ]
        for n in tree:
            n.trashed_at, n.trash_root_id = at, node.id

    async def restore_group(self, owner_id: str, root_id: uuid.UUID) -> None:
        for n in self._in_trash(owner_id, root_id):
            n.trashed_at = n.trash_root_id = None

    async def start_purge(self, owner_id: str, root_id: uuid.UUID | None, at: datetime) -> None:
        for n in self._in_trash(owner_id, root_id):
            n.purge_started_at = n.purge_started_at or at
            if n.status == NodeStatus.PENDING:
                n.deleted_at = at

    async def list_files_to_purge(
        self, owner_id: str, root_id: uuid.UUID | None, limit: int
    ) -> list[Node]:
        return [n for n in self._files(owner_id, root_id) if n.purge_started_at][:limit]

    async def list_expired(
        self, trashed_before: datetime, limit: int
    ) -> list[tuple[uuid.UUID, str]]:
        found = [
            (n.trashed_at, n)
            for n in self._s.nodes.values()
            if n.trashed_at is not None
            and n.deleted_at is None
            and n.trash_root_id == n.id
            and (n.trashed_at < trashed_before or n.purge_started_at is not None)
        ]
        found.sort(key=lambda pair: pair[0])
        return [(n.id, n.owner_id) for _, n in found][:limit]

    async def lock_files(self, owner_id: str, ids: Sequence[uuid.UUID]) -> list[Node]:
        return [n for n in self._files(owner_id) if n.id in ids]

    async def finish_purge(self, owner_id: str, at: datetime) -> None:
        busy = {n.trash_root_id for n in self._in_trash(owner_id) if n.kind == NodeKind.FILE}
        for n in self._in_trash(owner_id):
            if n.purge_started_at and n.kind == NodeKind.FOLDER and n.trash_root_id not in busy:
                n.deleted_at = at


def use_fake_repositories(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(uploads, "UserRepository", FakeUserRepository)
    monkeypatch.setattr(uploads, "NodeRepository", FakeNodeRepository)
    monkeypatch.setattr(files, "NodeRepository", FakeNodeRepository)
    monkeypatch.setattr(files, "UserRepository", FakeUserRepository)
    monkeypatch.setattr(search, "NodeRepository", FakeNodeRepository)
    monkeypatch.setattr(folders, "UserRepository", FakeUserRepository)
    monkeypatch.setattr(folders, "NodeRepository", FakeNodeRepository)
    monkeypatch.setattr(organise, "UserRepository", FakeUserRepository)
    monkeypatch.setattr(organise, "NodeRepository", FakeNodeRepository)
    monkeypatch.setattr(trash, "UserRepository", FakeUserRepository)
    monkeypatch.setattr(trash, "NodeRepository", FakeNodeRepository)
    monkeypatch.setattr(rate_limits, "RateRepository", FakeRateRepository)
    monkeypatch.setattr(trash, "TrashRepository", FakeTrashRepository)
    monkeypatch.setattr(trash_purge, "UserRepository", FakeUserRepository)
    monkeypatch.setattr(trash_purge, "TrashRepository", FakeTrashRepository)
    monkeypatch.setattr(upload_sweep, "UserRepository", FakeUserRepository)
    monkeypatch.setattr(upload_sweep, "NodeRepository", FakeNodeRepository)
