"""Acceptance tests for DRO-50 written by QA from the issue's Done-when, not from the code.

They pin the wiring the unit tests of `vercel_preview` cannot see: which PR events start a
preview without a new push, that main's copy runs with the token, and that the PR-side workflow
holds no secret.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = ROOT / ".github" / "workflows"


def load(name: str) -> dict[Any, Any]:
    data = yaml.safe_load((WORKFLOWS / name).read_text())
    assert isinstance(data, dict)
    return data


def triggers(workflow: dict[Any, Any]) -> dict[str, Any]:
    # PyYAML reads the bare key `on` as the boolean True.
    on = workflow.get("on", workflow.get(True))
    assert isinstance(on, dict)
    return on


def test_ready_and_label_events_request_a_preview_without_a_push() -> None:
    """Done-when: marking a PR ready or adding `preview` triggers a preview, no new push."""
    on = triggers(load("preview-request.yml"))
    types = set(on["pull_request"]["types"])
    assert {"ready_for_review", "labeled"} <= types
    # A push to a ready PR must still get its new HEAD previewed.
    assert {"opened", "reopened", "synchronize"} <= types
    assert on["pull_request"]["branches"] == ["main"]


def test_pr_side_workflow_holds_no_secret_and_no_permission() -> None:
    text = (WORKFLOWS / "preview-request.yml").read_text()
    workflow = load("preview-request.yml")
    assert "secrets." not in text
    assert "actions/checkout" not in text
    assert workflow["permissions"] == {}


def test_trigger_runs_mains_copy_after_the_request() -> None:
    workflow = load("preview-trigger.yml")
    on = triggers(workflow)
    assert set(on) == {"workflow_run"}
    assert on["workflow_run"]["workflows"] == ["preview-request"]
    assert on["workflow_run"]["types"] == ["completed"]
    # The name matched by `workflows:` above is the real name of the request workflow.
    assert load("preview-request.yml")["name"] == "preview-request"

    job = workflow["jobs"]["trigger"]
    checkout = next(s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/"))
    assert checkout["with"]["ref"] == "${{ github.event.repository.default_branch }}"
    assert checkout["with"]["persist-credentials"] is False


def test_trigger_respects_kill_switch_and_ignores_forks() -> None:
    condition = load("preview-trigger.yml")["jobs"]["trigger"]["if"]
    assert "vars.AGENTS_PAUSED != 'true'" in condition
    assert "github.event.workflow_run.conclusion == 'success'" in condition
    assert "head_repository.full_name == github.repository" in condition


def test_trigger_passes_event_values_through_env_only() -> None:
    """Branch and SHA come from the PR event: never interpolated into the shell script."""
    job = load("preview-trigger.yml")["jobs"]["trigger"]
    run_step = next(s for s in job["steps"] if "run" in s)
    assert "${{" not in run_step["run"]
    assert "deploy.vercel_preview trigger" in run_step["run"]
    env = run_step["env"]
    assert env["HEAD_BRANCH"] == "${{ github.event.workflow_run.head_branch }}"
    assert env["HEAD_SHA"] == "${{ github.event.workflow_run.head_sha }}"
    assert "secrets.VERCEL_TOKEN" in env["VERCEL_TOKEN"]
    assert job["environment"]["name"] == "production"


def test_agent_protocol_documents_the_preview_label() -> None:
    """Done-when (alternative wording): the protocol documents the one step that builds a draft."""
    text = (ROOT / "CLAUDE.md").read_text()
    assert "add the label `preview`" in text
