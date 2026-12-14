"""CLI: `uv run python -m conveyor [--dry-run]` with PYTHONPATH=scripts (see `make conveyor`).

One pass: claim at most one ready issue and run the Implementer on it. Settings come from
`CONVEYOR_*` variables (docs/runbooks/conveyor.md). No secret: Linear is reached through the
Linear MCP server of the session user's signed-in `claude` CLI.
Exit codes: 0 done or nothing to do, 1 a step failed (see the output), 2 bad configuration.
"""

from __future__ import annotations

import argparse
import sys

from conveyor.config import Config, ConfigError
from conveyor.conveyor import Conveyor
from conveyor.host import HostError, LocalHost
from conveyor.state import AlreadyRunning, RunLog, single_run


def _out(message: str) -> None:
    print(f"conveyor: {message}", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="conveyor", description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run", action="store_true", help="print what would be claimed; change nothing"
    )
    mode.add_argument(
        "--trust",
        action="store_true",
        help="record the current git config, hooks and conveyor code as trusted, then exit",
    )
    args = parser.parse_args(argv)
    try:
        cfg = Config.from_env()
    except ConfigError as exc:
        _out(f"configuration error: {exc}")
        return 2
    conveyor = Conveyor(cfg, LocalHost(cfg), RunLog(cfg.state_dir), _out)
    if args.trust:
        try:
            conveyor.trust()
        except HostError as exc:
            _out(f"not trusted: {exc}; remove it and see where it pointed first")
            return 1
        _out("current git config, hooks and conveyor code recorded as trusted")
        return 0
    if args.dry_run:  # no lock: a dry run writes nothing, so it cannot collide
        return conveyor.run(dry_run=True)
    try:
        with single_run(cfg.state_dir):
            return conveyor.run(dry_run=False)
    except AlreadyRunning as exc:
        _out(f"another conveyor pass holds {exc}; exiting")
        return 0


if __name__ == "__main__":
    sys.exit(main())
