"""What a session may see, reach and write (DRO-87)."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path

from conveyor.git_dir import GIT_WRITABLE

# Hosts sandboxed Bash may reach: package registries only (Linear and Anthropic are reached by
# the claude process itself, which the Bash sandbox does not wrap).
SANDBOX_DOMAINS = (
    "pypi.org",
    "files.pythonhosted.org",
    "registry.npmjs.org",
)
# In the session user's home (`~` there): its own Claude token and anything that would be a
# credential if one ever appeared. Sandboxed Bash and the Read tool never see them.
CREDENTIAL_PATHS = (
    "~/.config/gh",
    "~/.ssh",
    "~/.git-credentials",
    "~/.claude",
    "~/.claude.json",
    "~/.aws",
)
WSL_INTEROP = Path("/proc/sys/fs/binfmt_misc/WSLInterop")

# Run as the session user: prints one line per problem with its isolation. Fixed script and
# fixed binaries; paths come as arguments. `test` exits 0 when the condition holds.
ISOLATION_PROBE = r"""
owner_home=$1 repo=$2 state=$3; shift 3
test -x "$owner_home" && echo "can enter the owner's home $owner_home"
for p in "$owner_home" "$repo" "$state" "$repo/.git" "$repo/.git/config" "$repo/.git/hooks" \
         "$repo/.git/refs" "$repo/.git/objects" "$repo/scripts" "$repo/scripts/conveyor" \
         "$repo/Makefile"; do
  test -w "$p" && echo "can write $p"
done
for p in "$owner_home/.config/gh" "$owner_home/.ssh" "$owner_home/.claude"; do
  test -r "$p" && echo "can read $p"
done
for p in "$HOME/.config/gh/hosts.yml" "$HOME/.git-credentials" "$HOME/.ssh"; do
  test -e "$p" && echo "has a credential at $p"
done
test -n "$(ls -A "$HOME/.ssh" 2>/dev/null)" && echo "has files in ~/.ssh"
for s in /var/run/docker.sock /run/docker.sock; do test -w "$s" && echo "can use $s"; done
/usr/bin/sudo -n true 2>/dev/null && echo "can use sudo"
for d in "$@"; do test -x "$d" && echo "can enter the Windows drive $d"; done
command -v claude >/dev/null || echo "has no claude on PATH"
test -d "$HOME/conveyor/repo/.git" || echo "has no clone at ~/conveyor/repo"
exit 0
"""


def session_caches(session_dir: Path) -> dict[str, Path]:
    """Package caches that only sessions use, in the session user's home: copied, never
    hardlinked, so nothing a session writes ends up in code the owner runs."""
    return {
        "UV_CACHE_DIR": session_dir / "uv-cache",
        "npm_config_store_dir": session_dir / "pnpm-store",
        "COREPACK_HOME": session_dir / "corepack",
        "XDG_CACHE_HOME": session_dir / "cache",
    }


def agent_path(home: Path) -> str:
    """PATH of the session user: the tools the setup script installed in its home, then the
    system. Never the owner's PATH, whose directories the session user cannot read."""
    return f"{home}/.local/bin:{home}/.local/node/bin:/usr/local/bin:/usr/bin:/bin"


def toolchain_dirs(home: Path) -> list[str]:
    """Where `make check` finds uv, its Pythons, node and pnpm in the session user's home
    (layout of setup-session-user.sh), re-opened for reading inside the sandbox."""
    return [
        str(home / ".local" / "bin"),
        str(home / ".local" / "node"),
        str(home / ".local" / "share" / "uv" / "python"),
        str(home / ".local" / "share" / "uv" / "tools"),
    ]


def locked_settings(
    clone_dir: Path,
    session_dir: Path,
    hidden: Sequence[str] = (),
    read_dirs: Sequence[str] = (),
    extra_domains: Sequence[str] = (),
) -> str:
    """`--settings` for every session; command-line settings outrank user and project files.

    The dedicated user is the boundary (DRO-87); this is defence in depth on top of it:
    - no bypass or auto mode;
    - no hooks at all: command hooks run outside the sandbox, and the worktree's project hooks
      run `make`, whose Makefile the session can edit;
    - file tools stay inside the working directory, and credential files are denied by name;
    - Bash runs in the Claude Code sandbox, with no unsandboxed fallback, refusing to start
      without it: no reads of the session user's own Claude login, the owner's home or the
      Windows drives; writes only in the worktree, the clone's object store and the
      sessions' caches; network only to package registries."""
    git_dir = clone_dir / ".git"
    denied = [*CREDENTIAL_PATHS, *hidden]
    # In permission rules `/x` is relative to the working directory; `//x` is absolute.
    rules = [p if p.startswith("~") else "/" + p for p in denied]
    return json.dumps(
        {
            "disableAllHooks": True,
            "permissions": {
                "disableBypassPermissionsMode": "disable",
                "disableAutoMode": "disable",
                "blockReadsOutsideWorkingDirectories": True,
                "blockWritesOutsideWorkingDirectories": True,
                "deny": [f"Read({p})" for p in rules] + [f"Read({p}/**)" for p in rules],
            },
            "sandbox": {
                "enabled": True,
                "failIfUnavailable": True,
                "allowUnsandboxedCommands": False,
                "filesystem": {
                    "denyRead": denied,
                    # The read block hides the home dir; the toolchain must stay readable.
                    "allowRead": list(read_dirs),
                    # Commits write objects and refs to the clone, never its config or hooks:
                    # in .git only what a commit in a linked worktree writes.
                    "allowWrite": [
                        *(str(git_dir / p) for p in GIT_WRITABLE),
                        *(str(d) for d in session_caches(session_dir).values()),
                    ],
                    "denyWrite": [str(git_dir / "config"), str(git_dir / "hooks")],
                },
                # extra_domains: the PR's preview host, for QA's e2e run only (DRO-75).
                "network": {"allowedDomains": [*SANDBOX_DOMAINS, *extra_domains]},
            },
        },
        sort_keys=True,
    )


def session_env(home: Path, session_dir: Path, name: str, email: str) -> dict[str, str]:
    """The whole environment of a command run as the session user, built from nothing (`env -i`):
    nothing of the owner's environment reaches it. No GitHub token, no SSH agent, an empty
    `gh` config, no global or system git config, the author in variables, and every push URL
    to GitHub rewritten to nowhere. Git may commit and fetch (public repository) but not push."""
    env = {
        "HOME": str(home),
        "USER": home.name,
        "LOGNAME": home.name,
        "PATH": agent_path(home),
        "LANG": "C.UTF-8",
        "SHELL": "/bin/bash",
    }
    env.update({key: str(path) for key, path in session_caches(session_dir).items()})
    env.update(
        # Copy, never hardlink, out of the caches.
        UV_LINK_MODE="copy",
        npm_config_package_import_method="copy",
        COREPACK_ENABLE_DOWNLOAD_PROMPT="0",
        GH_CONFIG_DIR=str(session_dir / "gh-empty"),
        GIT_CONFIG_GLOBAL="/dev/null",
        GIT_AUTHOR_NAME=name,
        GIT_AUTHOR_EMAIL=email,
        GIT_COMMITTER_NAME=name,
        GIT_COMMITTER_EMAIL=email,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_SSH_COMMAND="/bin/false",
        GIT_ASKPASS="/bin/false",
        SSH_ASKPASS="/bin/false",
        # An empty helper value resets any helper the repository's own config names, and every
        # push URL to GitHub is rewritten to nowhere; fetch still works (public repository).
        GIT_CONFIG_COUNT="5",
        GIT_CONFIG_KEY_0="credential.helper",
        GIT_CONFIG_VALUE_0="",
        GIT_CONFIG_KEY_1="url.file:///dev/null.pushInsteadOf",
        GIT_CONFIG_VALUE_1="git@github.com:",
        GIT_CONFIG_KEY_2="url.file:///dev/null/.pushInsteadOf",
        GIT_CONFIG_VALUE_2="https://github.com/",
        # No detached auto gc/maintenance after a session's commit: it would outlive the
        # session (it daemonizes) and rewrite the clone while the next step reads it.
        GIT_CONFIG_KEY_3="gc.auto",
        GIT_CONFIG_VALUE_3="0",
        GIT_CONFIG_KEY_4="maintenance.auto",
        GIT_CONFIG_VALUE_4="false",
    )
    return env


def windows_drives(mnt: Path = Path("/mnt")) -> list[str]:
    """WSL's Windows drive mounts (/mnt/c, ...): the session user must not enter them."""
    if not mnt.is_dir():
        return []
    return sorted(str(d) for d in mnt.iterdir() if re.fullmatch(r"[a-z]", d.name))


def wsl_interop_enabled(flag: Path = WSL_INTEROP) -> bool:
    """WSL interop runs any Windows executable as the owner's Windows user, whichever Linux user
    starts it, so it would bypass the session user (DRO-87)."""
    try:
        return flag.read_text().splitlines()[0].strip() == "enabled"
    except (OSError, IndexError):
        return False
