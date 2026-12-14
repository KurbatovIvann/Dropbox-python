"""The checked-in path map (policy/tiers.yml) gives every path the tier ADR-003 expects."""

from pathlib import Path

import pytest

from merge_policy.policy import ChangedFile, Policy, Tier, glob_to_regex

ROOT = Path(__file__).resolve().parents[3]
POLICY = Policy.load(ROOT / "policy" / "tiers.yml")


@pytest.mark.parametrize(
    ("path", "tier"),
    [
        # low: docs and tests
        ("README.md", Tier.LOW),
        ("docs/runbook.md", Tier.LOW),
        ("backend/tests/test_health_api.py", Tier.LOW),
        ("web/e2e/smoke.spec.ts", Tier.LOW),
        ("web/src/features/files/FileList.test.tsx", Tier.LOW),
        # medium: ordinary feature code (the default)
        ("backend/dbx/api/files.py", Tier.MEDIUM),
        ("backend/dbx/services/folders.py", Tier.MEDIUM),
        ("web/src/features/files/FileList.tsx", Tier.MEDIUM),
        # high: auth, sharing, storage, migrations, dependencies, baselines
        ("backend/dbx/services/auth.py", Tier.HIGH),
        ("backend/dbx/api/auth/routes.py", Tier.HIGH),
        ("backend/dbx/services/sharing.py", Tier.HIGH),
        ("backend/dbx/repositories/storage.py", Tier.HIGH),
        ("backend/dbx/services/upload_sessions.py", Tier.HIGH),
        ("backend/dbx/core/access.py", Tier.HIGH),
        ("web/src/features/auth/LoginForm.tsx", Tier.HIGH),
        ("backend/migrations/expand/0002_add_trash.py", Tier.HIGH),
        ("pyproject.toml", Tier.HIGH),
        ("uv.lock", Tier.HIGH),
        ("web/package.json", Tier.HIGH),
        ("web/pnpm-lock.yaml", Tier.HIGH),
        ("package.json", Tier.HIGH),
        ("web/e2e/home.spec.ts-snapshots/home-chromium.png", Tier.HIGH),
        # critical: agent rules, CI and deploy, the policy itself, secrets, destructive migrations
        (".claude/agents/implementer.md", Tier.CRITICAL),
        (".claude/hooks/readonly_bash.py", Tier.CRITICAL),
        ("CLAUDE.md", Tier.CRITICAL),
        ("REVIEW.md", Tier.CRITICAL),
        (".github/CODEOWNERS", Tier.CRITICAL),
        ("CODEOWNERS", Tier.CRITICAL),
        (".github/workflows/ci.yml", Tier.CRITICAL),
        (".github/workflows/deploy.yml", Tier.CRITICAL),
        (".github/workflows/deploy-preview.yml", Tier.CRITICAL),
        (".github/rulesets/main-protection.json", Tier.CRITICAL),
        ("policy/tiers.yml", Tier.CRITICAL),
        ("scripts/merge_policy/decide.py", Tier.CRITICAL),
        ("scripts/merge_policy/tests/test_decide.py", Tier.CRITICAL),
        ("scripts/deploy/promote.sh", Tier.CRITICAL),
        ("scripts/conveyor/config.py", Tier.CRITICAL),
        ("Makefile", Tier.CRITICAL),
        ("vercel.json", Tier.CRITICAL),
        ("backend/migrations/contract/0003_drop_legacy_name.py", Tier.CRITICAL),
        (".env.production", Tier.CRITICAL),
        ("web/.env.local", Tier.CRITICAL),
    ],
)
def test_path_tier(path: str, tier: Tier) -> None:
    assert POLICY.path_tier(path) == tier


def test_every_codeowners_path_is_critical() -> None:
    """CODEOWNERS (human merge) and the tier map (no auto-merge) must agree."""
    for line in (ROOT / ".github" / "CODEOWNERS").read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        pattern = line.split()[0].lstrip("/")
        sample = pattern + "any/file.py" if pattern.endswith("/") else pattern
        assert POLICY.path_tier(sample) == Tier.CRITICAL, sample


def test_deleting_a_test_is_high() -> None:
    gone = ChangedFile("backend/tests/test_probes.py", status="removed")
    assert POLICY.file_tier(gone) == Tier.HIGH
    assert POLICY.file_tier(ChangedFile("backend/tests/test_probes.py")) == Tier.LOW


def test_rename_counts_the_old_path() -> None:
    moved = ChangedFile("docs/notes.md", status="renamed", previous_path=".claude/agents/qa.md")
    assert POLICY.file_tier(moved) == Tier.CRITICAL


def test_diff_tier_is_the_highest_file() -> None:
    files = [ChangedFile("README.md"), ChangedFile("uv.lock"), ChangedFile("backend/dbx/main.py")]
    assert POLICY.diff_tier(files) == (Tier.HIGH, "uv.lock")
    assert POLICY.diff_tier([]) == (Tier.LOW, None)


@pytest.mark.parametrize(
    ("pattern", "path", "matches"),
    [
        ("*.md", "README.md", True),
        ("*.md", "docs/README.md", False),
        ("**/*.md", "README.md", True),
        ("**/*.md", "a/b/c.md", True),
        ("docs/**", "docs/a/b.txt", True),
        ("docs/**", "docsx/a", False),
        ("a?c", "abc", True),
        ("a.c", "abc", False),
    ],
)
def test_glob(pattern: str, path: str, matches: bool) -> None:
    assert bool(glob_to_regex(pattern).match(path)) is matches


def test_required_statuses_grow_with_the_tier() -> None:
    req = POLICY.required_statuses
    for lower, higher in zip(Tier, list(Tier)[1:], strict=False):
        assert set(req[lower]) <= set(req[higher])
    assert req[Tier.HIGH] == ("ai-review", "qa", "security-review")
