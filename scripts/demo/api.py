"""The demo user's calls to Neon Auth and to the public API.

Errors carry a method, a path and a status only: never a body, a query string or a header, which
may hold the password, a token or a presigned URL.
"""

from collections.abc import Callable
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

JWT_HEADER = "set-auth-jwt"


class DemoError(Exception):
    """A message that is safe to print."""


class CallError(DemoError):
    def __init__(self, method: str, url: str, status: int) -> None:
        super().__init__(f"{method} {urlsplit(url).path} answered {status}")
        self.status = status


class Auth:
    """Neon Auth (managed Better Auth): the session is a cookie, the JWT comes in a header."""

    def __init__(self, http: httpx.Client, base_url: str, site: str) -> None:
        self._http = http
        self._base = base_url.rstrip("/")
        self._headers = {"Origin": site}  # Neon Auth accepts trusted origins only

    def sign_up(self, email: str, password: str) -> None:
        self._post("/sign-up/email", {"email": email, "password": password, "name": "Komora demo"})

    def sign_in(self, email: str, password: str) -> str:
        """The JWT for the API."""
        self._post("/sign-in/email", {"email": email, "password": password})
        url = f"{self._base}/get-session"
        response = self._http.get(url, headers=self._headers)
        jwt = response.headers.get(JWT_HEADER)
        if response.status_code != HTTPStatus.OK or not jwt:
            raise CallError("GET", url, response.status_code)
        return str(jwt)

    def sign_out(self) -> None:
        self._post("/sign-out", {})

    def _post(self, path: str, body: dict[str, str]) -> None:
        url = f"{self._base}{path}"
        response = self._http.post(url, json=body, headers=self._headers)
        if response.status_code != HTTPStatus.OK:
            raise CallError("POST", url, response.status_code)


class Api:
    def __init__(self, http: httpx.Client, site: str, jwt: str) -> None:
        self._http = http
        self._base = f"{site.rstrip('/')}/api/v1"
        self._headers = {"Authorization": f"Bearer {jwt}"}

    def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        url = f"{self._base}{path}"
        response = self._http.request(method, url, json=body, headers=self._headers)
        if not response.is_success:
            raise CallError(method, url, response.status_code)
        return response.json() if response.content else None

    def upload(self, file: Path, content_type: str, parent_id: str | None) -> str:
        data = file.read_bytes()
        ticket = self.call(
            "POST",
            "/uploads",
            {
                "name": file.name,
                "size": len(data),
                "content_type": content_type,
                "parent_id": parent_id,
            },
        )
        stored = self._http.put(ticket["upload_url"], content=data, headers=ticket["headers"])
        if not stored.is_success:
            raise DemoError(f"Storage answered {stored.status_code} for {file.name}")
        self.call("POST", f"/uploads/{ticket['file_id']}/complete")
        return str(ticket["file_id"])


type Say = Callable[[str], None]
