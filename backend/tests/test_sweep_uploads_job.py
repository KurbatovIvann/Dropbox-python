"""`python -m dbx.jobs.sweep_uploads`: settings, exit codes and the summary log (DRO-38)."""

import logging
import re
import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from dbx.core.config import Settings
from dbx.core.errors import UnavailableError
from dbx.jobs import sweep_uploads
from dbx.repositories.models import Node, NodeKind, NodeStatus
from dbx.services.trash_purge import PurgeReport
from dbx.services.upload_sweep import SweepReport
from tests.fake_repositories import FakeSession
from tests.fake_storage import FakeStorage

DB_URL = "postgresql+asyncpg://u:p@db.test/dbx"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)  # no .env file
    for name in ("DBX_DATABASE_URL", "DATABASE_URL", "DBX_SWEEP_MIN_AGE_HOURS"):
        monkeypatch.delenv(name, raising=False)


def test_an_invalid_setting_names_the_field_but_not_the_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DBX_DATABASE_URL", DB_URL)
    monkeypatch.setenv("DBX_SWEEP_MIN_AGE_HOURS", "0.25")  # shorter than a slow PUT

    with pytest.raises(UnavailableError, match="sweep_min_age_hours") as exc:
        sweep_uploads.load_settings()

    assert "0.25" not in str(exc.value)


def test_a_minimum_age_below_24_hours_exits_2(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("DBX_DATABASE_URL", DB_URL)
    monkeypatch.setenv("DBX_SWEEP_MIN_AGE_HOURS", "24")
    assert sweep_uploads.load_settings().sweep_min_age == timedelta(hours=24)

    monkeypatch.setenv("DBX_SWEEP_MIN_AGE_HOURS", "23")

    assert sweep_uploads.main() == sweep_uploads.EXIT_CONFIG
    assert "sweep not run: Invalid settings: sweep_min_age_hours" in caplog.text


def test_without_a_database_url_it_exits_2(caplog: pytest.LogCaptureFixture) -> None:
    assert sweep_uploads.main() == sweep_uploads.EXIT_CONFIG
    assert "sweep not run: The database is not configured." in caplog.text


def test_without_storage_it_exits_2_and_does_not_reach_the_database(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("DBX_DATABASE_URL", DB_URL)
    monkeypatch.setenv("DBX_STORAGE_BUCKET", "")

    assert sweep_uploads.main() == sweep_uploads.EXIT_CONFIG
    assert "sweep not run: File storage is not configured." in caplog.text


async def test_the_age_and_the_batch_size_come_from_the_settings(
    monkeypatch: pytest.MonkeyPatch, db: FakeSession, storage: FakeStorage
) -> None:
    now = datetime.now(UTC)
    for hours in (47, 49, 50, 51):
        node = Node(
            id=uuid.uuid4(),
            owner_id="alice",
            kind=NodeKind.FILE,
            size=1,
            status=NodeStatus.PENDING,
            created_at=now - timedelta(hours=hours),
        )
        node.storage_key = str(hours)
        db.nodes[node.id] = node
    db.users["alice"].reserved_bytes = 4
    monkeypatch.setattr(sweep_uploads, "new_session", lambda _: nullcontext(db))
    monkeypatch.setattr(sweep_uploads, "open_storage", lambda _: storage)

    settings = Settings(_env_file=None, sweep_min_age_hours=48, sweep_batch_size=2)
    first, _ = await sweep_uploads.sweep(settings)
    second, _ = await sweep_uploads.sweep(settings)

    assert (first.released, second.released) == (2, 1)
    assert db.users["alice"].reserved_bytes == 1


@pytest.mark.parametrize(
    ("report", "purge", "code"),
    [
        (
            SweepReport(scanned=3, counted=1, released=2),
            PurgeReport(expired=1, purged=4),
            sweep_uploads.EXIT_OK,
        ),
        (SweepReport(scanned=1, failed=1), PurgeReport(), sweep_uploads.EXIT_FAILURES),
        (SweepReport(), PurgeReport(expired=1, unpurged=2), sweep_uploads.EXIT_FAILURES),
    ],
)
def test_main_logs_counts_and_exits_by_failures(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    report: SweepReport,
    purge: PurgeReport,
    code: int,
) -> None:
    monkeypatch.setenv("DBX_DATABASE_URL", DB_URL)
    caplog.set_level(logging.INFO, logger=sweep_uploads.log.name)

    async def fake_sweep(_: object) -> tuple[SweepReport, PurgeReport]:
        return report, purge

    monkeypatch.setattr(sweep_uploads, "sweep", fake_sweep)

    assert sweep_uploads.main() == code
    assert f"scanned={report.scanned} counted={report.counted}" in caplog.text
    assert f"failed={report.failed}" in caplog.text
    # scripts/deploy/sweep.sh greps the line with exactly this pattern.
    (line,) = re.findall(r"sweep done: [a-z0-9= ]+$", caplog.messages[-1])
    assert line.endswith(f"expired={purge.expired} purged={purge.purged} unpurged={purge.unpurged}")
