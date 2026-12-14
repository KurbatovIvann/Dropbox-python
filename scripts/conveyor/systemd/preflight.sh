#!/bin/sh
# ExecStartPre of the conveyor units (DRO-76, security review round 1): the timer runs the
# owner's checkout as the owner, so it must only ever run reviewed code. Refuse to start unless
# the checkout is on main, its HEAD is origin/main or an ancestor of it (nothing local that
# was not merged), and no tracked file is changed. `make conveyor-install` copies this file out
# of the checkout to ~/.local/libexec/dbx-conveyor/, so a checked-out branch cannot change it.
# Usage: preflight.sh <checkout>
set -eu
repo=$1
fail() {
  echo "dbx-conveyor: not starting: $*; switch the checkout $repo back to a clean, pulled main" >&2
  exit 1
}
g() { git -C "$repo" -c core.fsmonitor=false -c core.hooksPath=/dev/null "$@"; }

branch=$(g symbolic-ref --quiet --short HEAD) || fail "HEAD is detached"
[ "$branch" = main ] || fail "the checkout is on '$branch', not main"
g merge-base --is-ancestor HEAD refs/remotes/origin/main \
  || fail "HEAD has commits that are not on origin/main"
[ -z "$(g status --porcelain --untracked-files=no)" ] || fail "tracked files are changed"
exit 0
