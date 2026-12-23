"""The demo login: made here, kept in one private file on this computer, never printed."""

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

from demo.api import Auth, CallError, DemoError

FIRST_EMAIL = "demo@komora.example"
LOGIN_FILE = Path.home() / ".config" / "komora" / "demo.env"


@dataclass(frozen=True, slots=True)
class Login:
    email: str
    password: str = field(repr=False)


def read_login(path: Path) -> Login:
    try:
        lines = path.read_text().splitlines()
    except FileNotFoundError:
        raise DemoError(f"There is no login in {path}. Run `create` first.") from None
    values = dict(line.split("=", 1) for line in lines if "=" in line)
    try:
        return Login(values["EMAIL"], values["PASSWORD"])
    except KeyError as exc:
        raise DemoError(f"{path} has no {exc.args[0]} line.") from None


def create_login(auth: Auth, path: Path, *, replace: bool) -> Login:
    """Sign a demo account up under a random password.

    The login is on disk before the request leaves: a full disk must not cost us the account.
    """
    if path.exists() and not replace:
        raise DemoError(f"{path} already holds a login. Use `create --replace` for a new account.")
    # The old address stays taken, so a replacement gets one of its own.
    email = f"demo-{secrets.token_hex(3)}@komora.example" if replace else FIRST_EMAIL
    login = Login(email, secrets.token_urlsafe(18))
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    draft = path.with_name(f"{path.name}.new")
    draft.unlink(missing_ok=True)
    descriptor = os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as file:
        file.write(f"EMAIL={login.email}\nPASSWORD={login.password}\n")
    try:
        auth.sign_up(login.email, login.password)
    except CallError as exc:
        draft.unlink()
        raise DemoError(
            f"Sign-up was refused ({exc}). If {FIRST_EMAIL} is taken, use `create --replace`."
        ) from None
    draft.replace(path)
    return login
