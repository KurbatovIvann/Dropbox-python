"""Is the checkout still what its owner trusts? Read as plain files, never by running git."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from pathlib import Path

from conveyor.errors import HostError

# packed-refs is rewritten through a lock file at the .git top level, so ref deletes fail in
# sessions; commits, resets and new branches work.
GIT_WRITABLE = ("objects", "refs", "logs", "worktrees")


def _included(configs: list[Path]) -> list[Path]:
    """Files that `include.path` / `includeIf.*.path` pull into these git configs (one level)."""
    found: list[Path] = []
    for config in configs:
        if not config.is_file():
            continue
        for match in re.finditer(
            r"(?m)^\s*path\s*=\s*(.+?)\s*$", config.read_text(errors="replace")
        ):
            raw = match.group(1).strip('"')
            path = Path(raw).expanduser()
            found.append(path if path.is_absolute() else config.parent / path)
    return found


def git_symlinks(git_dir: Path) -> list[Path]:
    """Paths in the parts of `.git` sessions may write that host git must not touch: symlinks
    (host git would follow one and write a ref or reflog outside the sandbox, security round
    6), FIFOs, sockets and other non-regular files (git blocks on a FIFO, round 8),
    directories that are not rwx for the owner (they could hide a symlink from the scan,
    round 7) and anything the scan could not read. Git creates none of these. Fails closed."""
    found: list[Path] = []

    def unreadable(err: OSError) -> None:
        found.append(Path(err.filename) if err.filename else git_dir)

    for part in GIT_WRITABLE:
        top = git_dir / part
        if top.is_symlink():
            found.append(top)
            continue
        if not top.exists():
            continue
        for root, dirs, files in os.walk(top, onerror=unreadable):
            here = Path(root)
            # A directory without x lists its names but cannot lstat them (PermissionError,
            # QA round 8); a racing prune removes one. Either way: report, never raise.
            try:
                if stat.S_IMODE(here.lstat().st_mode) & stat.S_IRWXU != stat.S_IRWXU:
                    found.append(here)
                    continue
                found += [here / n for n in dirs if (here / n).is_symlink()]
                found += [here / n for n in files if not stat.S_ISREG((here / n).lstat().st_mode)]
            except OSError:
                found.append(here)
    return sorted(set(found))


def fingerprint(repo_dir: Path) -> str:
    """A hash of what the program trusts and a session could change: every git config and
    hook file a host git command reads, and the conveyor's own code. Computed without
    running git. Checked after each session and, saved, at the start of the next pass."""
    common = repo_dir / ".git"
    home = Path.home()
    xdg = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    files = [common / "config", home / ".gitconfig", xdg / "git" / "config"]
    # Must stay absent: it would redirect the repository (host git also pins GIT_DIR).
    files.append(common / "commondir")
    # Must stay absent too: alternates make host fetch run git in a session-chosen repo.
    files.append(common / "objects" / "info" / "alternates")
    for folder in (common / "hooks", repo_dir / "scripts" / "conveyor"):
        if folder.is_dir():
            files += sorted(p for p in folder.rglob("*") if "__pycache__" not in p.parts)
    files += sorted(common.glob("worktrees/*/config.worktree"))
    files.append(repo_dir / "Makefile")
    # Modules that `PYTHONPATH=scripts` puts ahead of the standard library (json.py,
    # sitecustomize.py, ...) in the host process.
    scripts = repo_dir / "scripts"
    if scripts.is_dir():
        files += sorted(p for p in scripts.glob("*") if p.is_file())
        files += sorted(scripts.glob("*/__init__.py"))  # packages shadow modules too
    files += _included(files[:3])
    # One line per file, so a tripped latch can name what changed.
    lines = []
    for f in files:
        body = f.read_bytes() if f.is_file() else b"<absent>"
        lines.append(f"{hashlib.sha256(body).hexdigest()}  {f}")
    lines += [f"symlink  {link}" for link in git_symlinks(common)]
    if scripts.is_dir():  # a new package or module next to conveyor changes the import path
        names = ",".join(sorted(p.name for p in scripts.iterdir() if p.name != "__pycache__"))
        lines.append(f"{hashlib.sha256(names.encode()).hexdigest()}  {scripts}/*")
    return "\n".join(lines)


def check(repo_dir: Path) -> None:
    """Raise HostError if .git holds what host git must not touch (symlinks, locked
    directories, alternates). Checked before trusting, before a pass picks anything, and
    right before host git writes refs."""
    common = repo_dir / ".git"
    try:
        planted = bool(git_symlinks(common)) or os.path.lexists(
            common / "objects" / "info" / "alternates"
        )
    except OSError:
        planted = True
    if planted:
        raise HostError(
            "the repository's .git holds a symlink, a locked directory or alternates;"
            " not touching it"
        )
