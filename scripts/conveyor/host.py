"""What the conveyor runs on the machine: `git`, `sudo` and `claude`, behind an interface.

Trust split (security review of PR #44, B1; DRO-87): `claude` sessions run as a dedicated
Linux user (`Config.session_user`) that has its own `claude` login and no GitHub or SSH
credential, and cannot write the checkout, the conveyor state or the owner's home. Sessions
work in that user's own clone. Only this module, running as the owner outside any session,
uses the owner's `gh` and git credentials: to read the kill switch, take the session's commit
(as a bundle, never by reading the session user's repository), check it and push it.
"""

from __future__ import annotations

import contextlib
import os
import pwd
import re
import select
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from conveyor import git_dir
from conveyor.config import Config
from conveyor.errors import FetchError, HostError
from conveyor.github import GitHub, GitHubCli
from conveyor.pulls import SHA
from conveyor.sandbox import (
    ISOLATION_PROBE,
    locked_settings,
    session_caches,
    session_env,
    toolchain_dirs,
    windows_drives,
    wsl_interop_enabled,
)
from conveyor.sessions import BASH_RULE, LINEAR_RULE, Session, SessionResult, parse_session

TRAILER = "Agent-PR: open"
MAIN_REF = "refs/conveyor/main"  # main as the Steward reads its critical paths
MAX_BUNDLE_BYTES = 512 * 1024 * 1024
# File modes a review session may not push: symlinks and submodules (git diff --raw).
FORBIDDEN_MODES = frozenset({"120000", "160000"})
MAX_PUSHED_COMMITS = 20
# Exit code of coreutils `timeout` when the limit is hit (137 after its follow-up SIGKILL).
TIMEOUT_EXIT = frozenset({124, 137})
BUNDLE_HEADERS = frozenset({b"# v2 git bundle\n", b"# v3 git bundle\n"})
SMOKE_MARK = "conveyor smoke test"
SMOKE_PROMPT = f"""Smoke test of the conveyor sandbox (DRO-87); no Linear, no issue. Run
`make check-fast`. If it passes, run `git commit --allow-empty -m "{SMOKE_MARK}"`. Answer with
the last lines of the make output."""
SMOKE_TOOLS = ("Bash(make:*)", "Bash(git:*)")


@dataclass(frozen=True)
class BranchDiff:
    """What a session committed on top of a PR head, read by host git (DRO-77)."""

    sha: str  # the new tip
    changes: tuple[tuple[str, str], ...]  # (status letter, path), renames split in D + A
    patch: str  # `git diff -U0 --no-renames`, prefixes pinned to a/ and b/
    has_merges: bool
    commits: int = 1  # commits between the PR head and the new tip


class Host(Protocol):
    @property
    def github(self) -> GitHub: ...
    def prepare_sessions(self) -> list[str]: ...
    def create_worktree(self, branch: str) -> Path: ...
    def clean(self, branches: Sequence[str]) -> tuple[list[str], list[str]]: ...
    def git_fingerprint(self) -> str: ...
    def check_git_dir(self) -> None: ...
    def run_session(self, session: Session) -> SessionResult: ...
    def push_branch(self, worktree: Path, branch: str) -> None: ...
    def pr_worktree(self, branch: str, sha: str, name: str) -> Path: ...
    def remove_worktree(self, path: Path) -> None: ...
    def push_fast_forward(
        self,
        local_branch: str,
        branch: str,
        base_sha: str,
        allowed: Callable[[str], bool],
        expected_tip: str | None = None,
    ) -> str | None: ...
    def branch_diff(self, base_sha: str, local_branch: str) -> BranchDiff: ...
    def main_file(self, path: str) -> str | None: ...


def _stop_group(proc: subprocess.Popen[str] | subprocess.Popen[bytes], grace_s: float = 10) -> None:
    """SIGTERM the session's process group, SIGKILL it after `grace_s`, and never wait forever
    on a pipe that an escaped descendant still holds."""
    for sig, wait in ((signal.SIGTERM, grace_s), (signal.SIGKILL, 30.0)):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, sig)
        try:
            proc.communicate(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


def _stop_without_reading(proc: subprocess.Popen[bytes], grace_s: float = 1) -> None:
    """Like `_stop_group`, but only waits for the exit: never reads the process's output."""
    for sig, wait in ((signal.SIGTERM, grace_s), (signal.SIGKILL, 30.0)):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, sig)
        try:
            proc.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


class LocalHost:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        # Fixed URL for fetch and push, whatever `origin` says (it may be an SSH URL, which
        # host git does not allow). Tests point it at a local bare repository.
        self.push_url = f"https://github.com/{cfg.repo}.git"
        # Transports host git may use: no ext::, ssh or file remotes a session could plant.
        self.protocols: tuple[str, ...] = ("https",)
        # Bounds on the session user's bundle export (tests lower them).
        self.export_timeout_s = 300.0
        self.max_bundle_bytes = MAX_BUNDLE_BYTES
        self._main_fetched = False
        self.github: GitHub = GitHubCli(cfg, self._run)

    def _git(self) -> tuple[str, ...]:
        """Host git: no hooks, no fsmonitor, only the allowed transports."""
        allow = [a for p in self.protocols for a in ("-c", f"protocol.{p}.allow=always")]
        return (
            "git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
            "-c", "protocol.allow=never", *allow,
            "-c", "core.alternateRefsCommand=true",
            # No auto gc/maintenance: `fetch` would start a detached `gc --auto` that outlives
            # the timeout and runs `worktree prune`/`prune` while a session plants symlinks
            # (security round 8).
            "-c", "gc.auto=0", "-c", "maintenance.auto=false",
        )  # fmt: skip

    def _run(self, *args: str, cwd: Path | None = None, timeout: int = 120) -> str:
        """Run a command as the owner, in the checkout."""
        step = " ".join(a for a in args if not a.startswith("-") and "=" not in a)[:40]
        try:
            proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
                args,
                check=False,
                cwd=cwd or self.cfg.repo_dir,
                # GIT_DIR/GIT_COMMON_DIR pin the repository: nothing planted in .git (a
                # `commondir` file) may redirect host git.
                env={
                    **os.environ,
                    "GIT_NO_REPLACE_OBJECTS": "1",
                    "GIT_DIR": str(self.cfg.repo_dir / ".git"),
                    "GIT_COMMON_DIR": str(self.cfg.repo_dir / ".git"),
                },
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise HostError(f"{step} timed out") from exc
        if proc.returncode != 0:
            raise HostError(f"{step} failed", proc.stderr.strip()[-300:])
        return proc.stdout

    # ------------------------------------------------------------------ the session user
    def _as_agent(self, argv: Sequence[str], cwd: Path | None = None) -> list[str]:
        """argv that runs `argv` as the session user with only `session_env`: `sudo -n` (the
        setup script's sudoers rule; never a password prompt), then `env -i` so not one
        variable of the owner's environment reaches the command."""
        cfg = self.cfg
        env = session_env(cfg.agent_home, cfg.session_dir, *self._author())
        chdir = ["-C", str(cwd)] if cwd else []
        return [
            cfg.sudo_bin, "-n", "-u", cfg.session_user, "--",
            "/usr/bin/env", "-i", *chdir, *(f"{k}={v}" for k, v in sorted(env.items())), *argv,
        ]  # fmt: skip

    def _agent_run(self, *argv: str, cwd: Path | None = None, timeout: int = 300) -> str:
        step = " ".join(a for a in argv if not a.startswith("-"))[:40]
        try:
            proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
                self._as_agent(argv, cwd),
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired as exc:
            raise HostError(f"{step} timed out (as {self.cfg.session_user})") from exc
        if proc.returncode != 0:
            raise HostError(f"{step} failed (as {self.cfg.session_user})", proc.stderr[-300:])
        return proc.stdout

    def _agent_uid(self) -> int | None:
        try:
            return pwd.getpwnam(self.cfg.session_user).pw_uid
        except KeyError:
            return None

    def _kill_leftovers(self) -> None:
        """Stop every process of the session user once a session ends: a session must not
        leave a daemon behind. Only the conveyor runs as that user (one pass at a time)."""
        uid = self._agent_uid()
        if uid is None or uid in {0, os.geteuid()}:
            return
        with contextlib.suppress(HostError, OSError):
            self._agent_run("/usr/bin/pkill", "-KILL", "-U", str(uid), timeout=60)

    def prepare_sessions(self) -> list[str]:
        """Before any session: is the session user really isolated? Then bring its clone up to
        date. Returns problems, each fixed wording; empty means sessions may run."""
        cfg = self.cfg
        uid = self._agent_uid()
        if uid is None:
            return [f"user {cfg.session_user} does not exist: run `make conveyor-session-user`"]
        if uid in {0, os.geteuid()}:
            return [f"user {cfg.session_user} is root or the owner; sessions need their own user"]
        problems = []
        if wsl_interop_enabled() and not cfg.allow_wsl_interop:
            problems.append(
                "WSL interop is on and CONVEYOR_ALLOW_WSL_INTEROP=false: any user can start "
                "Windows programs as the owner (runbook, 'Session user')"
            )
        try:
            out = self._agent_run(
                "/bin/sh", "-c", ISOLATION_PROBE, "probe",
                str(Path.home()), str(cfg.repo_dir), str(cfg.state_dir), *windows_drives(),
                timeout=60,
            )  # fmt: skip
        except (HostError, OSError) as exc:
            return [*problems, f"cannot run commands as {cfg.session_user} ({exc})"]
        problems += [f"{cfg.session_user} {line}" for line in out.splitlines() if line.strip()]
        if problems:
            return problems
        try:
            # allowWrite paths must exist for the sandbox to let a session write them.
            dirs = [str(d) for d in session_caches(cfg.session_dir).values()]
            self._agent_run("/bin/mkdir", "-p", *dirs, str(cfg.session_dir / "gh-empty"))
            self._agent_run("git", "fetch", "--quiet", "origin", "main", cwd=cfg.agent_clone)
            self._agent_run(
                "git", "checkout", "--quiet", "--force", "--detach", "refs/remotes/origin/main",
                cwd=cfg.agent_clone,
            )  # fmt: skip
            self._agent_run("git", "worktree", "prune", cwd=cfg.agent_clone)
            # corepack ignores the sandbox's HTTP proxy, so inside a session it cannot download
            # the pinned pnpm (EAI_AGAIN, smoke test 2026-12-23). Fetch it here, outside the
            # sandbox, into the sessions' COREPACK_HOME; sessions then find it cached.
            # The owner cannot read the session user's home, so the user checks for package.json.
            self._agent_run(
                "/bin/sh", "-c", "test ! -f package.json || corepack install",
                cwd=cfg.agent_clone, timeout=300,
            )  # fmt: skip
        except (HostError, OSError) as exc:
            return [f"could not update the clone of {cfg.session_user} ({exc})"]
        return []

    # ------------------------------------------------------------------ owner side
    def create_worktree(self, branch: str) -> Path:
        """A fresh worktree on `branch` in the session user's clone, made by that user. Fails if
        the branch or the directory already exists."""
        cfg = self.cfg
        path = cfg.worktree_dir / branch
        try:
            self._agent_run("git", "fetch", "--quiet", "origin", "main", cwd=cfg.agent_clone)
        except HostError as exc:
            raise FetchError("could not fetch main", exc.detail) from exc
        self._agent_run(
            "git", "worktree", "add", "--quiet", "--no-track", "-b", branch, str(path),
            "refs/remotes/origin/main", cwd=cfg.agent_clone,
        )  # fmt: skip
        return path

    def git_fingerprint(self) -> str:
        return git_dir.fingerprint(self.cfg.repo_dir)

    def check_git_dir(self) -> None:
        git_dir.check(self.cfg.repo_dir)

    def _author(self) -> tuple[str, str]:
        """The checkout's git author, for the session's commits (the relay keys on the pusher)."""
        try:
            name = self._run("git", "config", "user.name").strip()
            email = self._run("git", "config", "user.email").strip()
        except (HostError, OSError, subprocess.TimeoutExpired):
            return "dbx-conveyor", "conveyor@localhost"
        return name or "dbx-conveyor", email or "conveyor@localhost"

    def run_session(self, session: Session) -> SessionResult:
        cfg = self.cfg
        hidden = [str(Path.home()), str(cfg.repo_dir), str(cfg.state_dir), "/mnt"]
        claude = [
            cfg.claude_bin, "-p", session.prompt,
            "--agent", session.agent,
            "--max-turns", str(session.max_turns),
            "--output-format", "json",
            "--permission-mode", session.permission_mode,
            "--settings", locked_settings(
                cfg.agent_clone, cfg.session_dir, hidden, toolchain_dirs(cfg.agent_home),
                session.allowed_domains,
            ),
            "--allowedTools", ",".join(session.tools),
            "--append-system-prompt", f"{BASH_RULE} {LINEAR_RULE}",
        ]  # fmt: skip
        # `timeout` runs as the session user and stops its whole process group; the owner
        # cannot signal that user's processes, only sudo.
        limit = ["/usr/bin/timeout", "-k", "30", str(session.timeout_s)]
        # Output goes to a file, not a pipe: a process the session left behind must not hold
        # the pass open after `claude` exits.
        with tempfile.TemporaryFile(mode="w+") as out:
            try:
                proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
                    self._as_agent([*limit, *claude], cwd=session.cwd),
                    stdin=subprocess.DEVNULL, stdout=out,
                    stderr=subprocess.DEVNULL, text=True, start_new_session=True,
                )  # fmt: skip
            except OSError as exc:
                return SessionResult(
                    "failure", f"could not start the session: {type(exc).__name__}"
                )
            try:
                proc.wait(timeout=session.timeout_s + 90)
            except subprocess.TimeoutExpired:
                _stop_group(proc)
                return SessionResult("timeout", f"killed after {session.timeout_s} s")
            finally:
                self._kill_leftovers()
            out.seek(0)
            stdout = out.read()
        if proc.returncode in TIMEOUT_EXIT:
            return SessionResult("timeout", f"killed after {session.timeout_s} s")
        return parse_session(proc.returncode, stdout)

    def _export_bundle(self, branch: str, dest: Path) -> None:
        """`git bundle create` run by the session user, streamed into a file the owner holds.
        The owner never reads the session user's repository or runs git in it. The session
        user controls that writer (its git, its clone, FIFOs in it), so the export is bounded
        three ways: `timeout` as the session user, a deadline checked around every read
        (`select`), and a size cap. A stalled or endless stream is stopped, never waited on."""
        limit = int(self.export_timeout_s)
        argv = self._as_agent(
            ["/usr/bin/timeout", "-k", "5", str(max(1, limit)),
             "git", "bundle", "create", "--quiet", "-", f"refs/heads/{branch}"],
            cwd=self.cfg.agent_clone,
        )  # fmt: skip
        deadline = time.monotonic() + self.export_timeout_s
        written = 0
        proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, start_new_session=True,
        )  # fmt: skip
        assert proc.stdout is not None  # noqa: S101 - stdout=PIPE
        fd = proc.stdout.fileno()
        try:
            with dest.open("wb") as out:
                while True:
                    left = deadline - time.monotonic()
                    if left <= 0 or not select.select([fd], [], [], left)[0]:
                        raise HostError("exporting the session's branch timed out")
                    chunk = os.read(fd, 1 << 20)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > self.max_bundle_bytes:
                        raise HostError("the session's branch is too large to export")
                    out.write(chunk)
            try:
                code = proc.wait(timeout=max(1.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired as exc:
                raise HostError("exporting the session's branch timed out") from exc
            if code in TIMEOUT_EXIT:
                raise HostError("exporting the session's branch timed out")
            if code != 0:
                raise HostError(
                    "could not export the claimed branch: it does not exist or is unreadable"
                )
        except BaseException:
            # Close our end first: a descendant the session user detached (setsid) may keep
            # streaming, and nothing may read it into memory while the export is stopped.
            proc.stdout.close()
            self._kill_leftovers()
            _stop_without_reading(proc)
            raise
        finally:
            proc.stdout.close()
            self._kill_leftovers()
        # Fetch reads a path as a bundle only if it is one; a `gitdir:` file would point git at
        # a repository the session user picks (security review round 1, F2).
        with dest.open("rb") as f:
            header = f.readline(64)
        if header not in BUNDLE_HEADERS:
            raise HostError("the session's export is not a git bundle")

    def fetch_branch(self, branch: str) -> str:
        """Bring `branch` of the session user's clone into `refs/conveyor/<branch>` of the
        checkout, objects checked (fsck), and return its sha. Only that one ref is fetched, so
        extra refs in the bundle are ignored; missing prerequisites fail the fetch. The caller
        removes the private ref (`drop_private_ref`)."""
        self.check_git_dir()
        git = self._git()
        private = f"refs/conveyor/{branch}"
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.cfg.state_dir) as tmp:
            bundle = Path(tmp) / "session.bundle"
            self._export_bundle(branch, bundle)
            try:
                self._run(
                    # The bundle is the program's own file, checked above to be a bundle.
                    *git, "-c", "protocol.file.allow=always",
                    "-c", "fetch.fsckObjects=true", "-c", "transfer.fsckObjects=true",
                    "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                    "--no-auto-maintenance", str(bundle),
                    f"+refs/heads/{branch}:{private}", timeout=300,
                )  # fmt: skip
            except HostError as exc:
                raise HostError("the session's branch failed the fetch checks", exc.detail) from exc
        return self._run(*git, "rev-parse", "--verify", f"{private}^{{commit}}").strip()

    def drop_private_ref(self, branch: str) -> None:
        with contextlib.suppress(HostError, OSError, subprocess.TimeoutExpired):
            self._run(*self._git(), "update-ref", "-d", f"refs/conveyor/{branch}")

    def push_branch(self, worktree: Path, branch: str) -> None:
        """Take `branch` from the session user's clone (`fetch_branch`), verify the relay
        trailer on its tip and push that sha to the fixed URL and refspec, never main; no
        hooks, no fsmonitor."""
        del worktree  # deliberately unused: only the branch ref counts
        git = self._git()
        try:
            sha = self.fetch_branch(branch)
            message = self._run(*git, "log", "-1", "--format=%B", sha)
            if TRAILER not in (line.strip() for line in message.splitlines()):
                raise HostError(f"the last commit has no '{TRAILER}' trailer")
            self._run(
                *git, "push", "--no-verify", "--quiet", self.push_url,
                f"{sha}:refs/heads/{branch}", timeout=300,
            )  # fmt: skip
        finally:
            self.drop_private_ref(branch)

    def smoke(self) -> str:
        """One real session as the session user, by hand (runbook, before DRO-76): the probe,
        a throwaway worktree, a sandboxed Implementer session that runs `make check-fast` and
        commits, then the export and fetch checks. Pushes nothing; removes the worktree, its
        branch and the private ref. Returns what went wrong, or "" when everything worked."""
        if problems := self.prepare_sessions():
            return "the session user is not isolated: " + "; ".join(problems)
        branch = f"conveyor-smoke-{int(time.time())}"
        try:
            worktree = self.create_worktree(branch)
            result = self.run_session(
                Session("implementer", SMOKE_PROMPT, worktree, SMOKE_TOOLS, 40, 1800)
            )
            if result.outcome != "success":
                return f"the session ended: {result.outcome} ({result.detail})"
            sha = self.fetch_branch(branch)
            message = self._run(*self._git(), "log", "-1", "--format=%B", sha)
            return "" if SMOKE_MARK in message else "the session did not commit"
        except (HostError, OSError) as exc:
            return f"{exc} {getattr(exc, 'detail', '')}".strip()
        finally:
            self.drop_private_ref(branch)
            with contextlib.suppress(HostError, OSError):
                path = str(self.cfg.worktree_dir / branch)
                clone = self.cfg.agent_clone
                self._agent_run("git", "worktree", "remove", "--force", path, cwd=clone)
                self._agent_run("git", "branch", "-D", branch, cwd=clone)

    def clean(self, branches: Sequence[str]) -> tuple[list[str], list[str]]:
        """As the session user: remove the worktrees and local branches of `branches` (work
        that is already on GitHub), prune stale worktree entries, then prune the sessions'
        own uv cache and pnpm store (copy mode puts a full `.venv` and `node_modules` in every
        worktree, and the caches grow forever otherwise). Returns the branches removed and one
        line per step that failed; the rest still runs."""
        cfg = self.cfg
        clone = cfg.agent_clone
        removed: list[str] = []
        problems: list[str] = []
        for branch in branches:
            path = cfg.worktree_dir / branch
            try:
                if path.exists():
                    self._agent_run("git", "worktree", "remove", "--force", str(path), cwd=clone)
                with contextlib.suppress(HostError):  # already gone: nothing to delete
                    self._agent_run(
                        "git", "show-ref", "--verify", "--quiet", f"refs/heads/{branch}", cwd=clone
                    )
                    self._agent_run("git", "branch", "-D", "--quiet", branch, cwd=clone)
                removed.append(branch)
            except (HostError, OSError) as exc:
                problems.append(f"could not remove {branch}: {exc}")
        # The sessions' own caches only: session_env points UV_CACHE_DIR and the pnpm store
        # there. pnpm comes from the clone's packageManager pin through corepack.
        steps = (
            ("git", "worktree", "prune"),
            ("uv", "cache", "prune"),
            ("pnpm", "store", "prune"),
        )
        for step in steps:
            try:
                self._agent_run(*step, cwd=clone, timeout=900)
            except (HostError, OSError) as exc:
                problems.append(f"{' '.join(step)}: {exc}")
        return removed, problems

    # ------------------------------------------------------------ review stage (DRO-75)

    def _review_root(self) -> Path:
        return self.cfg.worktree_dir / "review"

    def pr_worktree(self, branch: str, sha: str, name: str) -> Path:
        """A fresh worktree at the PR's HEAD `sha` on the local branch `conveyor/<name>/<branch>`
        (reset if it exists) in the session user's clone, made by that user (DRO-87), so each
        role starts clean. Also refreshes `origin/main` for the session's diff. The worktree is
        added at the sha itself, never at a ref the session user could move, so the content is
        that commit's (replace objects are off in session_env)."""
        if not SHA.fullmatch(sha) or not re.fullmatch(r"[a-z]+", name):
            raise HostError("bad sha or worktree name")
        cfg = self.cfg
        path = self._review_root() / f"{name}-{branch}"
        self.remove_worktree(path)
        self._agent_run(
            "git", "-c", "gc.auto=0", "-c", "maintenance.auto=false", "fetch", "--quiet",
            "--no-tags", "origin", "+refs/heads/main:refs/remotes/origin/main",
            f"+refs/heads/{branch}:refs/conveyor/pr/{branch}", cwd=cfg.agent_clone,
        )  # fmt: skip
        self._agent_run(
            "git", "worktree", "add", "--quiet", "--no-track", "-B", f"conveyor/{name}/{branch}",
            str(path), f"{sha}^{{commit}}", cwd=cfg.agent_clone,
        )  # fmt: skip
        return path

    def remove_worktree(self, path: Path) -> None:
        """Delete a review worktree as the session user (it owns it; rm never follows links)
        and prune git's record of it in that user's clone."""
        if path.parent != self._review_root() or not re.fullmatch(
            r"[a-z]+-dro-[a-z0-9-]+", path.name
        ):
            raise HostError("refusing to remove a worktree outside the review directory")
        clone = self.cfg.agent_clone
        self._agent_run("/bin/rm", "-rf", "--", str(path))
        self._agent_run("git", "worktree", "prune", cwd=clone)

    def push_fast_forward(
        self,
        local_branch: str,
        branch: str,
        base_sha: str,
        allowed: Callable[[str], bool],
        expected_tip: str | None = None,
    ) -> str | None:
        """Push the commits a session added on `local_branch` (in the session user's clone) on
        top of `base_sha` (the PR's HEAD) to `branch`. None if it added none. The branch comes
        over as a bundle into a private ref of the checkout (`fetch_branch`, objects checked);
        every check runs there, as the owner, never in the session user's repository. Refuses
        (HostError) unless `base_sha` is an ancestor of the new tip, at most MAX_PUSHED_COMMITS
        were added, none is a merge, and every commit on its own touches only paths `allowed`
        accepts and adds no symlink or submodule. Pushed by sha without force, so GitHub
        rejects it if the branch moved meanwhile."""
        if not SHA.fullmatch(base_sha):
            raise HostError("bad base sha")
        git = self._git()
        try:
            tip = self.fetch_branch(local_branch)
            if expected_tip is not None and tip != expected_tip:  # the Steward checked this sha
                raise HostError("the session's branch moved after its commits were checked")
            if tip == base_sha:
                return None
            try:
                self._run(*git, "merge-base", "--is-ancestor", base_sha, tip)
            except HostError as exc:
                raise HostError("the session's commits do not build on the PR's head") from exc
            commits = self._run(*git, "rev-list", "--parents", f"{base_sha}..{tip}").split("\n")
            parents = [c.split() for c in commits if c.strip()]
            if len(parents) > MAX_PUSHED_COMMITS:
                raise HostError(f"the session added more than {MAX_PUSHED_COMMITS} commits")
            if any(len(c) != len(("sha", "parent")) for c in parents):  # no merge commits
                raise HostError("the session added a merge commit")
            # Every commit on its own, so a change undone by a later commit is refused too.
            for sha, parent in parents:
                raw = self._run(*git, "diff-tree", "-r", "--raw", "--no-renames", "-z", parent, sha)
                self._check_paths(raw, allowed)
            self._run(
                *git, "push", "--no-verify", "--quiet", self.push_url,
                f"{tip}:refs/heads/{branch}", timeout=300,
            )  # fmt: skip
            return tip
        finally:
            self.drop_private_ref(local_branch)

    @staticmethod
    def _check_paths(raw: str, allowed: Callable[[str], bool]) -> None:
        """`git diff-tree -r --raw -z` output: refuse symlinks, submodules and paths that
        `allowed` rejects."""
        fields = raw.split("\0")
        for meta, path in zip(fields[0::2], fields[1::2], strict=False):
            if not meta:
                continue
            modes = meta.lstrip(":").split()[:2]
            if FORBIDDEN_MODES.intersection(modes):
                raise HostError(f"the session added a symlink or submodule: {path[:120]}")
            if not allowed(path):
                raise HostError(f"the session changed a path it may not change: {path[:120]}")

    # ------------------------------------------------------------------ Steward (DRO-77)
    def main_file(self, path: str) -> str | None:
        """A file of main, fetched by the owner from the fixed URL into a private ref (the
        owner's `origin/main` is no longer refreshed since DRO-87), or None if it cannot be
        read. Never the working tree or a PR: the Steward's critical paths come from main."""
        git = self._git()
        try:
            if not self._main_fetched:  # once per host: a pass reads a few files
                self.check_git_dir()
                self._run(
                    *git, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                    "--no-auto-maintenance", self.push_url, f"+refs/heads/main:{MAIN_REF}",
                )  # fmt: skip
                self._main_fetched = True
            return self._run(*git, "show", f"{MAIN_REF}:{path}")
        except HostError:
            return None

    def branch_diff(self, base_sha: str, local_branch: str) -> BranchDiff:
        """What the session committed on `local_branch` (in the session user's clone) since
        `base_sha` (the PR head it started from). The branch comes over as a checked bundle
        (`fetch_branch`) and is read with host git in the owner's checkout, never in the session
        user's repository; push_fast_forward fetches it again and pushes only this sha."""
        if not SHA.fullmatch(base_sha):
            raise HostError("bad base sha")
        try:
            return self._branch_diff(base_sha, self.fetch_branch(local_branch))
        finally:
            self.drop_private_ref(local_branch)

    def _branch_diff(self, base_sha: str, sha: str) -> BranchDiff:
        git = self._git()
        try:
            self._run(*git, "merge-base", "--is-ancestor", base_sha, sha)
        except HostError as exc:
            raise HostError(
                "the Steward's commits do not build on the PR head", exc.detail
            ) from exc
        merges = self._run(*git, "rev-list", "--min-parents=2", f"{base_sha}..{sha}").strip()
        commits = int(self._run(*git, "rev-list", "--count", f"{base_sha}..{sha}").strip() or 0)
        names = self._run(*git, "diff", "--name-status", "--no-renames", "-z", base_sha, sha)
        fields = names.split("\0")
        changes = tuple(
            (fields[i][:1], fields[i + 1]) for i in range(0, len(fields) - 1, 2) if fields[i]
        )
        # Pinned output: no repository or user setting may change prefixes, quoting or drivers.
        patch = self._run(
            *git, "-c", "core.quotePath=false", "-c", "diff.noprefix=false",
            "-c", "diff.mnemonicPrefix=false", "diff", "--no-renames", "--no-color",
            "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/",
            "-U0", base_sha, sha,
        )  # fmt: skip
        return BranchDiff(sha, changes, patch, bool(merges), commits)
