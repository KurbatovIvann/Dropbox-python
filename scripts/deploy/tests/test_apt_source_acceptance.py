"""Acceptance tests for DRO-86 (a broken runner apt source must not stop the deploy), written by QA.

One section per "Done when" criterion. The step's `run` script is taken from the real
.github/workflows/deploy.yml and executed with bash the way GitHub runs it
(`bash --noprofile --norc -eo pipefail`), against a temporary copy of /etc/apt/sources.list.d/
and a `sudo` stub that records what it is asked to do.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github" / "workflows" / "deploy.yml"
STEP = "Drop the runner's Microsoft apt source"
BROWSER = "Install Playwright Chromium"
SOURCES_DIR = "/etc/apt/sources.list.d/"

# What the hosted runner image ships (ubuntu-24.04): one-line and deb822 Microsoft sources.
MS_LIST = (
    "deb [arch=amd64,arm64,armhf] https://packages.microsoft.com/ubuntu/24.04/prod noble main\n"
)
MS_SOURCES = (
    "Types: deb\n"
    "URIs: https://packages.microsoft.com/repos/azure-cli/\n"
    "Suites: noble\n"
    "Components: main\n"
)
UBUNTU_SOURCES = (
    "Types: deb\n"
    "URIs: http://azure.archive.ubuntu.com/ubuntu/\n"
    "Suites: noble noble-updates noble-backports\n"
    "Components: main universe restricted multiverse\n"
)
OTHER_LIST = "deb [arch=amd64] https://download.docker.com/linux/ubuntu noble stable\n"
# GitHub runs a `run:` script as `bash --noprofile --norc -eo pipefail {0}`.
BASH = [shutil.which("bash") or "/bin/bash", "--noprofile", "--norc", "-eo", "pipefail"]
MS_HOST = re.compile(r"(^|[/\s])packages\.microsoft\.com(/|\s|$)", re.MULTILINE)


def workflow() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(WORKFLOW.read_text())
    return data


def deploy_steps() -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = workflow()["jobs"]["deploy"]["steps"]
    return steps


def step_script() -> str:
    (step,) = [s for s in deploy_steps() if s.get("name") == STEP]
    run: str = step["run"]
    return run


def run_step(tmp_path: Path, sources: Path, extra: str = "") -> subprocess.CompletedProcess[str]:
    """Run the real step script with the sources dir redirected and `sudo` stubbed."""
    script = step_script()
    assert script.count(SOURCES_DIR) == 1, "the step must name the sources dir exactly once"
    script = script.replace(SOURCES_DIR, f"{sources}/")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    sudo = bin_dir / "sudo"
    sudo.write_text(
        f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "{tmp_path}/sudo.log"\nexec "$@"\n'
    )
    sudo.chmod(0o755)
    body = tmp_path / "step.sh"
    body.write_text(script + extra)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    return bash(body, env)


def bash(script: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - test-written script, fixed interpreter
        [*BASH, str(script)], capture_output=True, text=True, env=env, check=False
    )


def runner_sources(tmp_path: Path) -> Path:
    sources = tmp_path / "sources.list.d"
    sources.mkdir()
    (sources / "microsoft-prod.list").write_text(MS_LIST)
    (sources / "azure-cli.sources").write_text(MS_SOURCES)
    (sources / "ubuntu.sources").write_text(UBUNTU_SOURCES)
    (sources / "docker.list").write_text(OTHER_LIST)
    return sources


# A stand-in for `apt-get update` as run by `playwright install --with-deps`: exit 100 (what the
# runner saw on 2026-12-14) while any source still points at packages.microsoft.com.
FAKE_APT_UPDATE = """
if grep -rqF packages.microsoft.com "{sources}/"; then
  echo "E: repository 'https://packages.microsoft.com/ubuntu/24.04/prod' is not signed." >&2
  exit 100
fi
echo "apt-get update: ok"
"""


# --- Criterion 1 ---------------------------------------------------------------------------
# Given a runner image whose Microsoft apt source is broken, When deploy.yml installs the smoke
# browser, Then the step succeeds and the deploy continues.


def test_the_drop_step_runs_right_before_the_browser_install() -> None:
    names = [s.get("name", "") for s in deploy_steps()]
    assert names.index(STEP) + 1 == names.index(BROWSER)
    step = deploy_steps()[names.index(STEP)]
    # Nothing can make the step a no-op or hide its failure.
    assert set(step) == {"name", "run"}


def test_broken_microsoft_sources_no_longer_fail_the_apt_update(tmp_path: Path) -> None:
    sources = runner_sources(tmp_path)
    apt = FAKE_APT_UPDATE.format(sources=sources)

    result = run_step(tmp_path, sources, extra=apt)

    assert result.returncode == 0, result.stderr
    assert re.search(r"^apt-get update: ok$", result.stdout, re.MULTILINE)


def test_without_the_step_the_same_runner_fails(tmp_path: Path) -> None:
    """Control: the fake apt update does fail on these sources, so the test above is meaningful."""
    sources = runner_sources(tmp_path)
    script = tmp_path / "apt.sh"
    script.write_text(FAKE_APT_UPDATE.format(sources=sources))
    result = bash(script)
    assert result.returncode == 100


def test_both_microsoft_source_formats_are_removed_and_reported(tmp_path: Path) -> None:
    sources = runner_sources(tmp_path)

    result = run_step(tmp_path, sources)

    assert result.returncode == 0, result.stderr
    assert not (sources / "microsoft-prod.list").exists()
    assert not (sources / "azure-cli.sources").exists()
    assert re.search(r"^::notice title=deploy::removed 2 ", result.stdout, re.MULTILINE)
    assert not any(MS_HOST.search(f.read_text()) for f in sources.iterdir())


@pytest.mark.parametrize("state", ["empty", "missing", "no-microsoft"])
def test_a_runner_without_a_microsoft_source_is_left_alone(tmp_path: Path, state: str) -> None:
    sources = tmp_path / "sources.list.d"
    if state != "missing":
        sources.mkdir()
    if state == "no-microsoft":
        (sources / "ubuntu.sources").write_text(UBUNTU_SOURCES)

    result = run_step(tmp_path, sources)

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert not (tmp_path / "sudo.log").exists(), "nothing to delete means no sudo call"
    if state == "no-microsoft":
        assert (sources / "ubuntu.sources").read_text() == UBUNTU_SOURCES


def test_file_names_with_spaces_are_handled(tmp_path: Path) -> None:
    sources = tmp_path / "sources.list.d"
    sources.mkdir()
    (sources / "microsoft prod.list").write_text(MS_LIST)

    result = run_step(tmp_path, sources)

    assert result.returncode == 0, result.stderr
    assert list(sources.iterdir()) == []


# --- Criterion 2 ---------------------------------------------------------------------------
# The fix touches only the deploy workflow's browser install. Every other apt source and every
# other step stay as they are.


def test_every_other_apt_source_stays_byte_for_byte(tmp_path: Path) -> None:
    sources = runner_sources(tmp_path)
    nested = sources / "keep.d"
    nested.mkdir()
    (nested / "note.txt").write_text("unrelated\n")

    result = run_step(tmp_path, sources)

    assert result.returncode == 0, result.stderr
    assert (sources / "ubuntu.sources").read_text() == UBUNTU_SOURCES
    assert (sources / "docker.list").read_text() == OTHER_LIST
    assert (nested / "note.txt").read_text() == "unrelated\n"
    remaining = sorted(p.relative_to(sources) for p in sources.rglob("*"))
    assert remaining == [
        Path("docker.list"),
        Path("keep.d"),
        Path("keep.d/note.txt"),
        Path("ubuntu.sources"),
    ]


def test_sudo_only_ever_removes_files_inside_the_sources_dir(tmp_path: Path) -> None:
    sources = runner_sources(tmp_path)

    result = run_step(tmp_path, sources)

    assert result.returncode == 0, result.stderr
    calls = (tmp_path / "sudo.log").read_text().splitlines()
    assert len(calls) == 1
    argv = calls[0].split(" ")
    assert argv[:3] == ["rm", "-f", "--"]
    removed = sorted(Path(p) for p in argv[3:])
    assert removed == [sources / "azure-cli.sources", sources / "microsoft-prod.list"]


def test_the_step_does_not_touch_the_main_sources_list_or_run_apt() -> None:
    script = step_script()
    assert not re.search(r"/etc/apt/sources\.list(\s|$|\")", script)
    assert not re.search(r"\bapt(-get)?\s+(update|install|remove|purge)\b", script)
    assert not re.search(r"\b(sed|tee|mv|chmod)\b", script)


def test_the_browser_install_itself_is_unchanged() -> None:
    names = [s.get("name", "") for s in deploy_steps()]
    browser = deploy_steps()[names.index(BROWSER)]
    assert browser == {"name": BROWSER, "run": "make fe-e2e-install"}


def test_only_the_deploy_job_gets_the_step() -> None:
    jobs = workflow()["jobs"]
    owners = [
        job for job, spec in jobs.items() for s in spec.get("steps", []) if s.get("name") == STEP
    ]
    assert owners == ["deploy"]
