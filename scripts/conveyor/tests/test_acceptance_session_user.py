"""DRO-87 acceptance tests (QA, ADR-010), written from the issue's "Done when". They add what
test_host.py / test_conveyor.py / test_config.py do not already check; no network, no real
second user (the runbook's WSL smoke test covers the real switch of user).

Done when -> tests:
1. Sessions run as a dedicated user with its own Claude login, no gh or SSH credentials, no write
   access to the checkout, the state dir or Ivan's home:
   test_host.py::test_runs_claude_as_the_session_user_with_a_clean_env,
   test_conveyor.py::test_no_session_runs_unless_the_session_user_is_isolated, and here
   test_dw1_probe_names_every_reachable_owner_path_and_credential,
   test_dw1_probe_names_every_writable_path_below_the_checkout.
2. The conveyor keeps running as Ivan; fetches the session's commit, checks it and pushes:
   test_host.py::test_push_takes_the_branch_as_a_bundle_never_from_the_session_repo,
   test_host.py::test_worktree_then_push_only_the_claimed_branch.
3. One-time setup script (sudo); the runbook gives the single command and the one login:
   the test_dw3_* tests here.
4. Cross-user fetch/push path, and sessions as Ivan's own user refused:
   test_host.py::test_push_takes_the_branch_as_a_bundle_never_from_the_session_repo,
   test_host.py::test_sessions_never_run_as_the_owner,
   test_host.py::test_prepare_refuses_a_missing_owner_or_root_session_user.
"""

import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

from conveyor import host as host_module
from conveyor.config import ROOT, Config
from conveyor.host import LocalHost

SETUP = ROOT / "scripts" / "conveyor" / "setup-session-user.sh"
RUNBOOK = ROOT / "docs" / "runbooks" / "conveyor.md"
MAKEFILE = ROOT / "Makefile"


@pytest.fixture
def host(tmp_path: Path) -> LocalHost:
    """A fake `sudo -n -u dbx-agent --` that runs the command as the test user, so every owner
    path the test user can write is one the isolation probe must report."""
    sudo = tmp_path / "sudo"
    sudo.write_text('#!/bin/sh\nshift 4\nexec "$@"\n')
    sudo.chmod(sudo.stat().st_mode | stat.S_IEXEC)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    agent_home = tmp_path / "agent"
    (agent_home / "conveyor" / "repo" / ".git").mkdir(parents=True)
    cfg = Config(
        repo_dir=checkout, state_dir=tmp_path / "state", session_home=agent_home, sudo_bin=str(sudo)
    )
    return LocalHost(cfg)


# ------------------------------------------------------------------ Done when 1
# Given the session user can write the checkout, the state dir or Ivan's home, or holds a gh or
# SSH credential, When the conveyor prepares sessions, Then it names each problem.
def test_dw1_probe_names_every_reachable_owner_path_and_credential(
    host: LocalHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = host.cfg
    owner_home = cfg.repo_dir.parent / "owner-home"
    owner_home.mkdir()
    monkeypatch.setenv("HOME", str(owner_home))  # the owner's home, as the conveyor sees it
    cfg.state_dir.mkdir(parents=True)
    (cfg.agent_home / ".ssh").mkdir(parents=True)
    (cfg.agent_home / ".ssh" / "id_ed25519").write_text("key")
    (cfg.agent_home / ".config" / "gh").mkdir(parents=True)
    (cfg.agent_home / ".config" / "gh" / "hosts.yml").write_text("github.com: {}")
    monkeypatch.setattr(host, "_agent_uid", lambda: 54321)
    monkeypatch.setattr(host_module, "wsl_interop_enabled", lambda: False)
    problems = host.prepare_sessions()
    # The fake sudo keeps the test user, who can write all three: the probe must catch each.
    assert f"dbx-agent can write {cfg.repo_dir}" in problems
    assert f"dbx-agent can write {cfg.state_dir}" in problems
    assert f"dbx-agent can write {owner_home}" in problems
    assert f"dbx-agent can enter the owner's home {owner_home}" in problems
    assert any("has a credential at" in p and ".ssh" in p for p in problems)
    assert any("has a credential at" in p and "hosts.yml" in p for p in problems)


# Given the session user can write paths below the checkout top that steer the owner's git or
# hold the conveyor's own code, When the conveyor prepares sessions, Then it names each of them.
WRITE_PROBE_SUBPATHS = (
    ".git",
    ".git/config",
    ".git/hooks",
    ".git/refs",
    ".git/objects",
    "scripts",
    "scripts/conveyor",
    "Makefile",
)


def test_dw1_probe_names_every_writable_path_below_the_checkout(
    host: LocalHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = host.cfg.repo_dir
    for sub in (".git/hooks", ".git/refs", ".git/objects", "scripts/conveyor"):
        (checkout / sub).mkdir(parents=True)
    (checkout / ".git" / "config").write_text("[core]\n")
    (checkout / "Makefile").write_text("all:\n")
    monkeypatch.setattr(host, "_agent_uid", lambda: 54321)
    monkeypatch.setattr(host_module, "wsl_interop_enabled", lambda: False)
    problems = host.prepare_sessions()
    # The fake sudo keeps the test user, who owns and can write every one of them.
    for sub in WRITE_PROBE_SUBPATHS:
        assert f"dbx-agent can write {checkout / sub}" in problems, sub


# ------------------------------------------------------------------ Done when 3
# The single command: `make conveyor-session-user` runs the setup script with sudo.
def test_dw3_make_target_runs_the_setup_script_with_sudo() -> None:
    text = MAKEFILE.read_text()
    match = re.search(r"(?m)^conveyor-session-user:.*\n\t(.+)$", text)
    assert match is not None
    assert match.group(1).strip() == "sudo bash scripts/conveyor/setup-session-user.sh"


def test_dw3_setup_script_is_valid_bash() -> None:
    subprocess.run(["bash", "-n", str(SETUP)], check=True, timeout=30)  # noqa: S603, S607


# Given the script is run without sudo (or as root directly), Then it stops before any change.
def test_dw3_setup_script_needs_sudo_from_the_owners_account() -> None:
    env = {k: v for k, v in os.environ.items() if k != "SUDO_USER"}
    proc = subprocess.run(  # noqa: S603 - test-only, fixed argv
        ["bash", str(SETUP)], env=env, capture_output=True, text=True, timeout=30,  # noqa: S607
        check=False,
    )  # fmt: skip
    assert proc.returncode != 0
    assert "run with sudo" in proc.stderr
    assert "==" not in proc.stdout  # no step started


def test_dw3_setup_script_refuses_unknown_options() -> None:
    proc = subprocess.run(  # noqa: S603 - test-only, fixed argv
        ["bash", str(SETUP), "--bogus"], capture_output=True, text=True, timeout=30,  # noqa: S607
        check=False,
    )  # fmt: skip
    assert proc.returncode == 2 and "unknown option" in proc.stderr


# The script creates the user the conveyor expects, with the layout the conveyor uses, and
# never hands it a credential of the owner.
def test_dw3_setup_script_matches_the_conveyor_and_copies_no_credential() -> None:
    text = SETUP.read_text()
    default = Config()
    assert re.search(rf"(?m)^AGENT={re.escape(default.session_user)}$", text)
    assert "~/conveyor/repo" in text and "~/conveyor/worktrees" in text
    assert "~/conveyor/session" in text
    assert "passwd -l" in text  # locked password
    assert re.search(r"NOPASSWD: ALL", text) and "(%s)" in text  # owner -> dbx-agent only
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    for cred in (".config/gh", ".ssh", ".git-credentials", ".claude.json", "gh auth"):
        assert cred not in code, f"setup script touches {cred}"
    assert not re.search(r"\b(cp|rsync|install)\b[^\n]*\$OWNER_HOME", code)


# The runbook tells Ivan the single command and the one `claude` login as dbx-agent.
def test_dw3_runbook_gives_the_command_and_the_login() -> None:
    text = RUNBOOK.read_text()
    setup = text[text.index("### Session user (once)") :]
    assert "`make conveyor-session-user`" in setup
    assert "sudo -iu dbx-agent claude" in setup
    assert "/login" in setup
