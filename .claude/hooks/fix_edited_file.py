#!/usr/bin/env python3
"""PostToolUse hook: format and lint the file an agent just edited (ADR-008, DRO-9).

- Python files: `make be-fix-files` (ruff format + ruff check --fix).
- Frontend files under `web/`: `make fe-fix-files` (Prettier + ESLint --fix).

Whatever the tools fix is fixed silently. Errors they cannot fix go back to the agent
(exit 2 with the output on stderr), so it sees them seconds after the edit, not in CI.
Files outside the project, other file types and a missing toolchain are skipped.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

PYTHON_SUFFIXES = {".py", ".pyi"}
FRONTEND_DIR = "web/"
FRONTEND_SUFFIXES = {
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".css",
    ".json",
    ".html",
    ".md",
    ".yaml",
    ".yml",
}
MAX_OUTPUT = 6000
TIMEOUT_S = 50


def _project_dir() -> Path:
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd()).resolve()


def target_for(path: str, root: Path) -> tuple[str, str] | None:
    """Return (make target, repo-relative path) for a file the hook handles, else None."""
    full = Path(path) if Path(path).is_absolute() else root / path
    try:
        rel = full.resolve().relative_to(root).as_posix()
    except ValueError:
        return None
    if any(part in {"node_modules", ".venv"} for part in rel.split("/")):
        return None
    suffix = Path(rel).suffix
    if suffix in PYTHON_SUFFIXES:
        return ("be-fix-files", rel) if (root / ".venv").is_dir() else None
    if rel.startswith(FRONTEND_DIR) and suffix in FRONTEND_SUFFIXES:
        return ("fe-fix-files", rel) if (root / "web" / "node_modules").is_dir() else None
    return None


def tail(text: str, limit: int = MAX_OUTPUT) -> str:
    return text if len(text) <= limit else "…(truncated)\n" + text[-limit:]


def main() -> None:
    payload = json.load(sys.stdin)
    tool_input = payload.get("tool_input") or {}
    path = tool_input.get("file_path")
    if not path:
        return
    root = _project_dir()
    found = target_for(str(path), root)
    if found is None or not (root / found[1]).is_file():
        return
    target, rel = found
    try:
        result = subprocess.run(  # noqa: S603 - fixed make target, path passed as one argument
            ["make", "--no-print-directory", "-s", target, f"FILES={rel}"],  # noqa: S607
            cwd=root,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired:
        print(f"fix_edited_file hook: `make {target}` timed out on {rel}", file=sys.stderr)
        return
    if result.returncode != 0:
        print(
            f"`make {target} FILES={rel}` found problems it could not fix:\n"
            + tail(result.stdout + result.stderr),
            file=sys.stderr,
        )
        sys.exit(2)


if __name__ == "__main__":
    main()
