"""`create` makes the demo account, `restore` puts its sample files back."""

import argparse
import contextlib
import os
import sys

import httpx

from demo.account import LOGIN_FILE, Login, create_login, read_login
from demo.api import Api, Auth, CallError, DemoError
from demo.restore import restore

SITE = os.environ.get("DEMO_SITE", "https://dropbox-python.vercel.app")
# Public: every visitor's browser talks to it.
AUTH_URL = os.environ.get(
    "DEMO_AUTH_URL",
    "https://ep-still-snow-bg4svtwv.neonauth.c-9.eu-central-1.aws.neon.tech/neondb/auth",
)
TIMEOUT_S = 60


def fill(http: httpx.Client, auth: Auth, login: Login) -> None:
    try:
        jwt = auth.sign_in(login.email, login.password)
    except CallError as exc:
        raise DemoError(
            f"Could not sign in as the demo user ({exc}). If a visitor changed the password, "
            "run `create --replace`; if email codes are on, see docs/runbooks/sign-up.md."
        ) from None
    try:
        restore(Api(http, SITE, jwt), print)
    finally:
        with contextlib.suppress(DemoError, httpx.HTTPError):  # the content is what matters
            auth.sign_out()


def main() -> int:
    parser = argparse.ArgumentParser(prog="demo", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="make the account and fill it")
    create.add_argument("--replace", action="store_true", help="a new account and password")
    commands.add_parser("restore", help="delete everything in it and fill it again")
    arguments = parser.parse_args()
    try:
        with httpx.Client(timeout=TIMEOUT_S) as http:
            auth = Auth(http, AUTH_URL, SITE)
            if arguments.command == "create":
                login = create_login(auth, LOGIN_FILE, replace=arguments.replace)
                print(f"The account exists. Its login is in {LOGIN_FILE}")
            else:
                login = read_login(LOGIN_FILE)
            fill(http, auth, login)
    except DemoError as exc:
        print(exc, file=sys.stderr)
        return 1
    except httpx.HTTPError as exc:  # its text may hold a presigned URL
        print(f"The connection failed ({type(exc).__name__}). Run it again.", file=sys.stderr)
        return 1
    print("The demo account is ready.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
