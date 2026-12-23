"""The demo command against a small in-memory Komora and Neon Auth (DRO-115)."""

import itertools
import json
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from demo import __main__ as cli
from demo.account import FIRST_EMAIL, read_login
from demo.restore import CONTENT, CONTENT_TYPES, DEMO_EMAIL, SHARED, TRASHED

type Node = dict[str, Any]
type Run = Callable[..., int]


class FakeSite:
    """Neon Auth, the API and the storage behind one transport."""

    def __init__(self) -> None:
        self.passwords: dict[str, str] = {}
        self.email = ""
        self.verified = True
        self.nodes: dict[str, Node] = {}
        self.links: list[str] = []
        self.put_status: int | None = 200  # None = no connection
        self._ids = (f"id-{n}" for n in itertools.count())

    def add(self, **node: Any) -> Node:
        made = {"id": next(self._ids), "parent_id": None, "trashed": False, **node}
        self.nodes[made["id"]] = made
        return made

    def paths(self, *, trashed: bool = False) -> set[str]:
        def path(node: Node) -> str:
            parent = node["parent_id"]
            return f"{path(self.nodes[parent])}/{node['name']}" if parent else node["name"]

        return {path(n) for n in self.nodes.values() if "size" in n and n["trashed"] is trashed}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content and request.method != "PUT" else {}
        path = request.url.path
        if "/auth/" in path:
            return self._auth(path.rsplit("/auth", 1)[1], body)
        if request.url.host == "storage.test":
            if self.put_status is None:
                raise httpx.ConnectError(f"cannot reach {request.url}")
            return httpx.Response(self.put_status)
        assert request.headers["authorization"] == "Bearer the-jwt"
        return self._api(request.method, path.removeprefix("/api/v1"), body)

    def _auth(self, path: str, body: dict[str, str]) -> httpx.Response:
        match path:
            case "/sign-up/email":
                if body["email"] in self.passwords:
                    return httpx.Response(422)
                self.passwords[body["email"]] = body["password"]
            case "/sign-in/email":
                if self.passwords.get(body["email"]) != body["password"]:
                    return httpx.Response(401)
                self.email = body["email"]
            case "/get-session":
                return httpx.Response(200, headers={"set-auth-jwt": "the-jwt"}, json={})
        return httpx.Response(200, json={})

    def _api(self, method: str, path: str, body: Node) -> httpx.Response:
        status = 200
        answer: Any = {}
        match (method, path.strip("/").split("/")):
            case "GET", ["me"]:
                answer = {"email": self.email}
            case "GET", ["folders", "root"]:
                top = [n for n in self.nodes.values() if not n["parent_id"] and not n["trashed"]]
                answer = {"folders": [], "files": top}
            case "POST", ["folders"]:
                status, answer = 201, self.add(**body)
            case "POST", ["uploads"]:
                url = "https://storage.test/x?signature=s3cret"
                made = self.add(**body)
                ticket = {"file_id": made["id"], "upload_url": url, "headers": {"If-None": "x"}}
                status, answer = 201, ticket
            case "POST", ["uploads", _, "complete"]:
                answer = {}
            case "POST", ["nodes", node_id, "trash"]:
                self.nodes[node_id]["trashed"] = True
                status = 204
            case "POST", ["nodes", node_id, "link"]:
                status, answer = 403, {}
                if self.verified:
                    self.links.append(node_id)
                    status, answer = 201, {"token": "the-link-token"}
            case "DELETE", ["trash"]:
                gone = next((n["id"] for n in self.nodes.values() if n["trashed"]), None)
                if gone:  # one at a time, so that `more` is used
                    self.nodes = {
                        k: n for k, n in self.nodes.items() if gone not in (k, n["parent_id"])
                    }
                more = any(n["trashed"] for n in self.nodes.values())
                answer = {"more": more}
            case _:
                raise AssertionError(f"unexpected {method} {path}")
        return httpx.Response(status, json=answer)


@pytest.fixture
def site() -> FakeSite:
    return FakeSite()


@pytest.fixture
def login_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "komora" / "demo.env"
    monkeypatch.setattr(cli, "LOGIN_FILE", path)
    return path


@pytest.fixture
def run(site: FakeSite, login_file: Path, monkeypatch: pytest.MonkeyPatch) -> Run:
    real = httpx.Client

    def client(**options: Any) -> httpx.Client:
        return real(transport=httpx.MockTransport(site), **options)

    def _run(*arguments: str) -> int:
        monkeypatch.setattr("sys.argv", ["demo", *arguments])
        return cli.main()

    monkeypatch.setattr(httpx, "Client", client)
    return _run


SAMPLES = {
    str(p.relative_to(CONTENT)) for p in CONTENT.rglob("*") if p.is_file() and p.name[0] != "."
}


def test_create_fills_a_new_account_and_keeps_its_login_private(
    run: Run, site: FakeSite, login_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run("create") == 0

    login = read_login(login_file)
    assert login.email == FIRST_EMAIL
    assert site.passwords == {login.email: login.password}
    assert stat.S_IMODE(login_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(login_file.parent.stat().st_mode) == 0o700
    printed = "".join(capsys.readouterr())
    assert str(login_file) in printed
    for secret in (login.password, "the-jwt", "s3cret", "the-link-token"):
        assert secret not in printed
    assert login.password not in repr(login)

    assert site.paths() == SAMPLES - {TRASHED}
    assert site.paths(trashed=True) == {TRASHED}
    assert [site.nodes[node_id]["name"] for node_id in site.links] == [Path(SHARED).name]


def test_restore_undoes_what_a_visitor_did(run: Run, site: FakeSite) -> None:
    run("create")
    site.add(name="visitor.txt", size=1)
    site.add(name="deleted by a visitor.txt", size=1, trashed=True)
    menu = next(n for n in site.nodes.values() if n["name"] == "Menu.pdf")
    menu["name"] = "Hacked.pdf"

    assert run("restore") == 0

    assert site.paths() == SAMPLES - {TRASHED}
    assert site.paths(trashed=True) == {TRASHED}


def test_without_a_verified_email_everything_but_the_link_is_there(
    run: Run, site: FakeSite, capsys: pytest.CaptureFixture[str]
) -> None:
    site.verified = False

    assert run("create") == 0

    assert site.links == []
    assert site.paths() == SAMPLES - {TRASHED}
    assert "not verified" in capsys.readouterr().out


def test_an_account_that_is_not_a_demo_one_is_left_alone(
    run: Run, site: FakeSite, login_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    site.passwords["person@example.com"] = "pw"
    site.add(name="mine.txt", size=1)
    login_file.parent.mkdir()
    login_file.write_text("EMAIL=person@example.com\nPASSWORD=pw\n")

    assert run("restore") == 1

    assert site.paths() == {"mine.txt"}
    assert "Nothing was changed" in capsys.readouterr().err


@pytest.mark.parametrize(
    "email",
    [
        "demo@komora.example.com",
        "xdemo@komora.example",
        "demo-ann@komora.example",
        "demo@x.example",
    ],
)
def test_only_the_scripts_own_addresses_are_demo_accounts(email: str) -> None:
    assert not DEMO_EMAIL.fullmatch(email)


def test_create_never_overwrites_a_login_by_accident(
    run: Run, site: FakeSite, login_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run("create")
    before = login_file.read_text()

    assert run("create") == 1

    assert login_file.read_text() == before
    assert len(site.passwords) == 1
    assert "--replace" in capsys.readouterr().err


def test_after_a_visitor_changed_the_password_replace_makes_another_account(
    run: Run, site: FakeSite, login_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run("create")
    site.passwords[FIRST_EMAIL] = "changed by a visitor"
    assert run("restore") == 1
    assert "--replace" in capsys.readouterr().err

    assert run("create", "--replace") == 0

    login = read_login(login_file)
    assert login.email != FIRST_EMAIL
    assert DEMO_EMAIL.fullmatch(login.email)
    assert run("restore") == 0


def test_a_refused_sign_up_leaves_no_login_behind(
    run: Run, site: FakeSite, login_file: Path
) -> None:
    site.passwords[FIRST_EMAIL] = "somebody was first"

    assert run("create") == 1

    assert list(login_file.parent.iterdir()) == []


def test_errors_never_show_a_presigned_url(
    run: Run, site: FakeSite, capsys: pytest.CaptureFixture[str]
) -> None:
    site.put_status = 500
    assert run("create") == 1
    refused = capsys.readouterr().err

    site.put_status = None
    assert run("restore") == 1
    unreachable = capsys.readouterr().err

    assert "500" in refused
    assert "ConnectError" in unreachable
    assert "s3cret" not in refused + unreachable


def test_restore_without_a_login_says_what_to_do(
    run: Run, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run("restore") == 1
    assert "`create`" in capsys.readouterr().err


def test_the_samples_cover_what_the_demo_should_show() -> None:
    suffixes = {Path(name).suffix for name in SAMPLES}

    assert suffixes == set(CONTENT_TYPES)
    assert {TRASHED, SHARED} <= SAMPLES
