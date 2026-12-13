#!/usr/bin/env python3
"""Stop hook: do not let an agent finish while `make check-fast` is red (ADR-008, DRO-9).

- Green: the agent may stop. The working tree's hash is cached in the git dir, so stopping
  again on an unchanged tree costs one `git write-tree`, not a full check.
- Red: stopping is blocked and the tail of the output goes back to the agent as the reason.
- Loop guard: after MAX_BLOCKS blocks in a row in one session the agent may stop, with a
  note to hand off with `needs-human` instead of looping on the subscription limit.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

MAX_BLOCKS = 3
MAX_OUTPUT = 8000
TIMEOUT_S = 170
STATE_DIR = "claude-hooks"


def _git(root: Path, *args: str, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(  # noqa: S603 - fixed git arguments, no shell
        ["git", *args],  # noqa: S607 - git from PATH
        cwd=root,
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return result.stdout.strip()


def tree_hash(root: Path) -> str:
    """Hash of the working tree (tracked + untracked, minus ignored) without touching the index."""
    index = Path(_git(root, "rev-parse", "--git-path", "index"))
    index = index if index.is_absolute() else root / index
    with tempfile.TemporaryDirectory() as tmp:
        tmp_index = Path(tmp) / "index"
        if index.exists():
            shutil.copy2(index, tmp_index)
        env = {**os.environ, "GIT_INDEX_FILE": str(tmp_index)}
        _git(root, "add", "-A", env=env)
        return _git(root, "write-tree", env=env)


def tail(text: str, limit: int = MAX_OUTPUT) -> str:
    return text if len(text) <= limit else "…(truncated)\n" + text[-limit:]


class State:
    """Small key files under <git dir>/claude-hooks/."""

    def __init__(self, root: Path) -> None:
        path = Path(_git(root, "rev-parse", "--git-path", STATE_DIR))
        self.dir = path if path.is_absolute() else root / path
        self.dir.mkdir(parents=True, exist_ok=True)

    def read(self, name: str) -> str:
        try:
            return (self.dir / name).read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def write(self, name: str, value: str) -> None:
        (self.dir / name).write_text(value, encoding="utf-8")


def decide(*, green: bool, blocks_so_far: int) -> tuple[bool, int]:
    """Return (block?, new consecutive-block count)."""
    if green:
        return False, 0
    if blocks_so_far >= MAX_BLOCKS:
        return False, 0
    return True, blocks_so_far + 1


def main() -> None:
    payload = json.load(sys.stdin)
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd()).resolve()
    try:
        state = State(root)
        tree = tree_hash(root)
    except (subprocess.CalledProcessError, OSError):
        return  # not a git checkout: nothing to verify
    if state.read("green-tree") == tree:
        return
    session = "".join(
        c for c in str(payload.get("session_id", "default")) if c.isalnum() or c in "-_"
    )
    counter = f"blocks-{session or 'default'}"
    try:
        result = subprocess.run(
            ["make", "--no-print-directory", "--keep-going", "check-fast"],  # noqa: S607 - make from PATH
            cwd=root,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
            check=False,
        )
        green, output = result.returncode == 0, result.stdout + result.stderr
    except subprocess.TimeoutExpired:
        green, output = False, f"`make check-fast` did not finish in {TIMEOUT_S}s."
    block, count = decide(green=green, blocks_so_far=int(state.read(counter) or 0))
    state.write(counter, str(count))
    if green:
        state.write("green-tree", tree)
        return
    if block:
        reason = (
            f"`make check-fast` is red (attempt {count} of {MAX_BLOCKS}). Fix it before you "
            "finish; `make format` fixes formatting.\n" + tail(output)
        )
        print(json.dumps({"decision": "block", "reason": reason}))
        return
    print(
        f"`make check-fast` is still red after {MAX_BLOCKS} attempts. Stopping is allowed: "
        "hand off with `needs-human` and the failing output instead of looping.",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
