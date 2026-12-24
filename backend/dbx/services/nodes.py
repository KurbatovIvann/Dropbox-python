"""Rules shared by everything that puts a file or a folder somewhere (DRO-101)."""

import unicodedata
import uuid

from dbx.core.problems import ProblemError
from dbx.repositories.models import Node, NodeKind
from dbx.repositories.nodes import NodeRepository

MAX_NAME_CHARS = 255
# Files and folders per account, trash included; bounds the list and the folder sizes.
MAX_NODES = 2000
# They reorder the text around them, so that "gpj.exe" can be shown as "exe.jpg".
_BIDI_CONTROLS = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def validate_name(name: str, what: str = "file") -> str:
    """1-255 characters, not only spaces, no `/` and nothing that cannot be shown; 422 otherwise."""
    if not name.strip() or len(name) > MAX_NAME_CHARS:
        raise ProblemError(422, detail=f"A {what} name has 1 to {MAX_NAME_CHARS} characters.")
    # Cc: control characters. Cs: half of a surrogate pair, which is not valid text.
    if "/" in name or any(
        ch in _BIDI_CONTROLS or unicodedata.category(ch) in {"Cc", "Cs"} for ch in name
    ):
        raise ProblemError(422, detail=f"A {what} name cannot contain '/' or control characters.")
    return name


async def get_folder(nodes: NodeRepository, owner_id: str, folder_id: uuid.UUID) -> Node:
    """The owner's folder; 404 for a file, another user's id or an unknown id."""
    node = await nodes.get_owned(folder_id, owner_id)
    if node is None or node.kind != NodeKind.FOLDER:
        raise ProblemError(404, detail="Folder not found.")
    return node


async def check_place(nodes: NodeRepository, owner_id: str, parent_id: uuid.UUID | None) -> None:
    """Whether one more item fits in the account and `parent_id` (null = root) can hold it.

    Call it under the user row lock, so that two requests cannot both take the last place.
    """
    if parent_id is not None:
        await get_folder(nodes, owner_id, parent_id)
    if await nodes.count_owned(owner_id) >= MAX_NODES:
        raise ProblemError(
            409,
            title="Too many items",
            detail=f"An account holds at most {MAX_NODES:,} files and folders, "
            "trash included. Delete something forever first.",
        )


async def check_folder_name(
    nodes: NodeRepository,
    owner_id: str,
    parent_id: uuid.UUID | None,
    name: str,
    *,
    ignore: uuid.UUID | None = None,
) -> None:
    """409 when another folder than `ignore` has this name in `parent_id` (null = root).

    Call it under the user row lock; the unique index `uq_nodes_visible_folder_name` guards the rule
    against any code that skips the lock.
    """
    if await nodes.folder_name_taken(owner_id, parent_id, name, ignore=ignore):
        raise ProblemError(
            409, title="Name taken", detail="A folder with this name already exists here."
        )
