"""DRO-115 acceptance: who gets the demo's token, and what a broken connection costs."""

from pathlib import Path

import httpx
import pytest

from demo.account import read_login
from demo.tests.test_demo import FakeSite, Run, login_file, run, site

__all__ = ["login_file", "run", "site"]  # fixtures


def test_the_token_goes_to_the_api_only(
    run: Run, site: FakeSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, bool]] = []
    answer = FakeSite.__call__

    def watch(self: FakeSite, request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, "authorization" in request.headers))
        return answer(self, request)

    monkeypatch.setattr(FakeSite, "__call__", watch)
    assert run("create") == 0

    with_token = {host for host, has_token in seen if has_token}
    assert len(with_token) == 1
    assert "storage.test" not in with_token
    assert "storage.test" in {host for host, _ in seen}


def test_nothing_is_deleted_when_the_account_cannot_be_checked(
    run: Run, site: FakeSite, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run("create") == 0
    before = site.paths()
    answer = FakeSite.__call__
    changes: list[str] = []

    def no_me(self: FakeSite, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/me"):
            return httpx.Response(429)
        if "/api/v1/" in request.url.path and request.method != "GET":
            changes.append(request.url.path)
        return answer(self, request)

    monkeypatch.setattr(FakeSite, "__call__", no_me)

    assert run("restore") == 1
    assert changes == []
    assert site.paths() == before
    assert "answered 429" in capsys.readouterr().err


def test_a_lost_answer_to_sign_up_keeps_the_password_and_does_not_print_it(
    run: Run,
    login_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    answer = FakeSite.__call__

    def lost(self: FakeSite, request: httpx.Request) -> httpx.Response:
        response = answer(self, request)
        if request.url.path.endswith("/sign-up/email"):
            raise httpx.ReadTimeout("timed out")
        return response

    monkeypatch.setattr(FakeSite, "__call__", lost)
    assert run("create") == 1

    assert not login_file.exists()
    draft = login_file.with_name("demo.env.new")
    login = read_login(draft)
    assert draft.stat().st_mode & 0o077 == 0
    output = capsys.readouterr()
    assert login.password not in output.out + output.err
