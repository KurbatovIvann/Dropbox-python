"""CLI: `python -m conveyor [--dry-run|--smoke|--clean|--trust]` with PYTHONPATH=scripts
(see `make conveyor`).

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
from conveyor.errors import HostError
from conveyor.host import LocalHost
from conveyor.state import AlreadyRunningError, RunLog, single_run


def _out(message: str) -> None:
    print(f"conveyor: {message}", flush=True)


def _trust(conveyor: Conveyor) -> int:
    try:
        conveyor.trust()
    except HostError as exc:
        _out(f"not trusted: {exc}; remove it and see where it pointed first")
        return 1
    except OSError as exc:  # e.g. a chmod 000 config.worktree (QA round 9 of #44)
        _out(f"not trusted: cannot read {exc.filename or exc}; fix its permissions first")
        return 1
    _out("current git config, hooks and conveyor code recorded as trusted")
    return 0


def _smoke(cfg: Config) -> int:
    """One real sandboxed session as the session user; pushes nothing (runbook, DRO-87)."""
    try:
        with single_run(cfg.state_dir):
            problem = LocalHost(cfg).smoke()
    except AlreadyRunningError as exc:
        problem = f"a conveyor pass holds {exc}"
    _out(f"smoke test failed: {problem}" if problem else "smoke test passed")
    return 1 if problem else 0


def _clean(conveyor: Conveyor, cfg: Config) -> int:
    """Remove finished worktrees and prune the session caches (weekly timer, DRO-76)."""
    try:
        with single_run(cfg.state_dir):
            return conveyor.clean()
    except AlreadyRunningError as exc:
        _out(f"a conveyor pass holds {exc}; cleaning next time")
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="conveyor", description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run", action="store_true", help="print what would be claimed; change nothing"
    )
    mode.add_argument(
        "--smoke",
        action="store_true",
        help="run one sandboxed session as the session user (make check-fast + a commit); "
        "push nothing",
    )
    mode.add_argument(
        "--clean",
        action="store_true",
        help="remove worktrees whose branch was pushed and prune the session package caches",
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
    if args.trust or args.smoke or args.clean:
        return (
            _trust(conveyor) if args.trust else _smoke(cfg) if args.smoke else _clean(conveyor, cfg)
        )
    if args.dry_run:  # no lock: a dry run writes nothing, so it cannot collide
        return conveyor.run(dry_run=True)
    try:
        with single_run(cfg.state_dir):
            return conveyor.run(dry_run=False)
    except AlreadyRunningError as exc:
        _out(f"another conveyor pass holds {exc}; exiting")
        return 0


if __name__ == "__main__":
    sys.exit(main())
