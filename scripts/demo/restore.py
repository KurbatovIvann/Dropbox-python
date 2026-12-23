"""Make the demo account hold exactly the sample files again."""

import re
from http import HTTPStatus
from pathlib import Path

from demo.api import Api, CallError, DemoError, Say

CONTENT = Path(__file__).parent / "content"
TRASHED = "Old packing list.txt"
SHARED = "Lantern Bakery/Menu.pdf"
LINK_DAYS = 30
# `restore` deletes everything in the account, so it runs for a demo account only. Nobody can own
# an address under `.example` (RFC 2606): a person's account can never match.
DEMO_EMAIL = re.compile(r"demo(-[0-9a-f]{6})?@komora\.example")
# Explicit, because `mimetypes` reads the system's tables and answers differently per machine.
CONTENT_TYPES = {
    ".csv": "text/csv",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".jpg": "image/jpeg",
    ".mp3": "audio/mpeg",
    ".mp4": "video/mp4",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".txt": "text/plain",
    ".zip": "application/zip",
}


def restore(api: Api, say: Say, content: Path = CONTENT) -> None:
    if not DEMO_EMAIL.fullmatch(api.call("GET", "/me")["email"]):
        raise DemoError("This is not a demo account. Nothing was changed.")
    _clear(api)
    say("Removed what was there.")
    ids = _upload(api, content, None)
    api.call("POST", f"/nodes/{ids[TRASHED]}/trash")
    say(f"Uploaded {len(ids)} files.")
    try:
        api.call("POST", f"/nodes/{ids[SHARED]}/link", {"days": LINK_DAYS})
    except CallError as exc:
        if exc.status != HTTPStatus.FORBIDDEN:
            raise
        say("No public link: this account's email is not verified (docs/runbooks/demo.md).")
    else:
        say(f"Shared {SHARED} for {LINK_DAYS} days.")


def _clear(api: Api) -> None:
    root = api.call("GET", "/folders/root")
    for item in root["folders"] + root["files"]:
        try:
            api.call("POST", f"/nodes/{item['id']}/trash")
        except CallError as exc:
            if exc.status != HTTPStatus.NOT_FOUND:  # a visitor was faster
                raise
    while api.call("DELETE", "/trash")["more"]:
        pass


def _upload(api: Api, folder: Path, parent_id: str | None, prefix: str = "") -> dict[str, str]:
    """Copy the folder with everything below it; ids by path."""
    ids: dict[str, str] = {}
    for item in sorted(folder.iterdir()):
        path = f"{prefix}{item.name}"
        if item.is_dir():
            made = api.call("POST", "/folders", {"name": item.name, "parent_id": parent_id})
            ids |= _upload(api, item, made["id"], f"{path}/")
        elif not item.name.startswith("."):  # .DS_Store and friends
            ids[path] = api.upload(item, CONTENT_TYPES[item.suffix], parent_id)
    return ids
