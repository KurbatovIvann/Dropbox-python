#!/usr/bin/env python3
"""PreToolUse hook: refuse edits to files an agent must never change by hand (ADR-008, DRO-9).

Refused (exit 2, the reason goes back to the agent):
- `.env` files with real values: `.env`, `.env.local`, `.env.production`, ... (`.env.example`
  is the documented template and stays editable);
- generated code: any `*.gen.*` file, or a file whose first lines say it is generated
  (TanStack `routeTree.gen.ts`, the openapi-typescript client);
- applied migrations: a `.py` file under `backend/migrations/` that already exists on
  `origin/main` (or `main`). A migration that only exists on your branch is still editable.

Covers Edit, Write, MultiEdit and NotebookEdit. Bash writes are not inspected: the rule is
still in CLAUDE.md, and review catches the rest.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ENV_TEMPLATE = ".env.example"
GENERATED_NAME = re.compile(r"\.gen\.[A-Za-z0-9]+$")
GENERATED_HEADER = re.compile(
    r"@generated|auto-?generated|automatically generated"
    r"|do not (?:edit|make (?:any |direct )?changes)",
    re.IGNORECASE,
)
HEADER_LINES = 10
MIGRATIONS_DIR = "backend/migrations/"
MIGRATION_CONFIG = {"env.py", "__init__.py"}
MAIN_REFS = ("origin/main", "main")


def _project_dir() -> Path:
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd()).resolve()


def _relative(path: str, root: Path) -> str | None:
    """Repo-relative POSIX path, or None when the file is outside the project."""
    full = (root / path).resolve() if not Path(path).is_absolute() else Path(path).resolve()
    try:
        return full.relative_to(root).as_posix()
    except ValueError:
        return None


def _is_generated(rel: str, root: Path) -> bool:
    if GENERATED_NAME.search(rel):
        return True
    try:
        with (root / rel).open(encoding="utf-8", errors="ignore") as fh:
            head = "".join(fh.readline() for _ in range(HEADER_LINES))
    except OSError:
        return False  # a new file has no header yet
    return bool(GENERATED_HEADER.search(head))


def _on_main(rel: str, root: Path) -> bool:
    for ref in MAIN_REFS:
        result = subprocess.run(  # noqa: S603 - fixed git arguments, no shell
            ["git", "cat-file", "-e", f"{ref}:{rel}"],  # noqa: S607 - git from PATH
            cwd=root,
            capture_output=True,
            check=False,
        )
        if result.returncode == 0:
            return True
    return False


def check(path: str, root: Path) -> str | None:
    """Return a reason to refuse the edit, or None when it is allowed."""
    rel = _relative(path, root)
    if rel is None:
        return None
    name = rel.rsplit("/", 1)[-1]
    if name.startswith(".env") and name != ENV_TEMPLATE:
        return (
            f"`{rel}` holds real configuration or secrets. Never edit `.env*` files; "
            f"add new `DBX_*` variables to `{ENV_TEMPLATE}` and ask the human for values."
        )
    if _is_generated(rel, root):
        return (
            f"`{rel}` is generated code. Change its source (routes, OpenAPI schema) "
            "and run the generator instead of editing it by hand."
        )
    if (
        rel.startswith(MIGRATIONS_DIR)
        and rel.endswith(".py")
        and name not in MIGRATION_CONFIG
        and _on_main(rel, root)
    ):
        return (
            f"`{rel}` is an applied migration (it is on main). Never edit an applied "
            "migration: write a new one (expand → migrate → contract)."
        )
    return None


def main() -> None:
    payload = json.load(sys.stdin)
    tool_input = payload.get("tool_input") or {}
    path = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not path:
        return
    reason = check(str(path), _project_dir())
    if reason:
        print(f"Blocked by protect_paths hook: {reason}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
