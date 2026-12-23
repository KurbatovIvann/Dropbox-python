"""`python -m dbx.jobs.sweep_uploads`: settings, exit codes and the summary log (DRO-38)."""

import logging
import re
from pathlib import Path

import pytest

from dbx.jobs import sweep_uploads
from dbx.services.trash_purge import PurgeReport
from dbx.services.upload_sweep import SweepConfigError, SweepReport

DB_URL = "postgresql+asyncpg://u:p@db.test/dbx"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)  # no .env file
    for name in ("DBX_DATABASE_URL", "DATABASE_URL", "DBX_SWEEP_MIN_AGE_HOURS"):
        monkeypatch.delenv(name, raising=False)


def test_without_a_database_url_it_is_a_config_error() -> None:
    with pytest.raises(SweepConfigError, match="database"):
        sweep_uploads.load_settings()


def test_an_invalid_setting_names_the_field_but_not_the_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DBX_DATABASE_URL", DB_URL)
    monkeypatch.setenv("DBX_SWEEP_MIN_AGE_HOURS", "0.25")  # shorter than a slow PUT

    with pytest.raises(SweepConfigError, match="sweep_min_age_hours") as exc:
        sweep_uploads.load_settings()

    assert "0.25" not in str(exc.value)


def test_a_config_error_exits_2(caplog: pytest.LogCaptureFixture) -> None:
    assert sweep_uploads.main() == sweep_uploads.EXIT_CONFIG
    assert "sweep not run" in caplog.text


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
