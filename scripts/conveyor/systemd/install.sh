#!/usr/bin/env bash
# Install, or remove, the conveyor's systemd user timers on WSL (DRO-76). Run as the owner
# (Ivan), never with sudo, from a clean checkout of main. See docs/runbooks/conveyor.md.
#
#   install.sh            check everything, run `make conveyor-smoke`, then enable the timers
#   install.sh --login    the same, but first open `claude` as the session user if its Linear
#                         MCP is not connected yet (the one interactive step)
#   install.sh --uninstall  stop and remove the timers; nothing else is touched
#
# The timer is enabled only after every check and the smoke test pass: no unit is written
# before that.
set -euo pipefail

REPO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)
UNIT_SRC="$REPO_DIR/scripts/conveyor/systemd"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNITS=(dbx-conveyor.service dbx-conveyor.timer dbx-conveyor-clean.service dbx-conveyor-clean.timer)
TIMERS=(dbx-conveyor.timer dbx-conveyor-clean.timer)
REPO="${CONVEYOR_REPO:-KurbatovIvann/Dropbox-python}"
AGENT="${CONVEYOR_SESSION_USER:-dbx-agent}"
AGENT_HOME="${CONVEYOR_SESSION_HOME:-/home/$AGENT}"

say() { printf 'conveyor-install: %s\n' "$*"; }
die() { say "$*"; say "timer NOT enabled"; exit 1; }

if [[ ${1:-} == --uninstall ]]; then
  systemctl --user disable --now "${TIMERS[@]}" 2>/dev/null || true
  for unit in "${UNITS[@]}"; do rm -f "$UNIT_DIR/$unit"; done
  systemctl --user daemon-reload
  say "timers stopped and removed; worktrees, caches and the run log are untouched"
  exit 0
fi
login=false
[[ ${1:-} == --login ]] && login=true

[[ $(id -u) -ne 0 ]] || die "run as yourself, not root: the conveyor uses your gh login"
systemctl --user show-environment >/dev/null 2>&1 \
  || die "systemd user services are not available (WSL: systemd=true in /etc/wsl.conf)"

# ---------------------------------------------------------------- checks (no change yet)
for tool in make uv gh git; do
  command -v "$tool" >/dev/null || die "$tool is not on PATH"
done
git_version=$(git --version | awk '{print $3}')
[[ $(printf '%s\n' 2.29 "$git_version" | sort -V | head -1) == 2.29 ]] \
  || die "git $git_version is too old: 2.29 or newer is needed (--no-auto-maintenance)"
branch=$(git -C "$REPO_DIR" branch --show-current)
[[ $branch == main ]] || say "warning: the checkout is on '$branch', not main"
id "$AGENT" >/dev/null 2>&1 || die "user $AGENT does not exist: run \`make conveyor-session-user\`"
gh auth status >/dev/null 2>&1 || die "gh is not signed in: run \`gh auth login\`"

agent_claude() {
  sudo -n -u "$AGENT" -- /usr/bin/env -i -C "$AGENT_HOME" HOME="$AGENT_HOME" USER="$AGENT" \
    PATH="$AGENT_HOME/.local/bin:/usr/local/bin:/usr/bin:/bin" LANG=C.UTF-8 claude "$@"
}
linear_connected() { agent_claude mcp list 2>/dev/null | grep -Eiq '^linear:.*connected'; }

if ! linear_connected; then
  $login || die "$AGENT's claude has no connected Linear MCP: run \`make conveyor-setup\`"
  cat <<MSG

conveyor-install: one interactive step. A claude prompt opens as $AGENT. In it:
  1. /login   and sign in with your Claude account (browser link)
  2. /mcp     choose linear, then Authenticate (browser link)
  3. /exit
MSG
  read -r -p "Press Enter to open it... " _
  sudo -iu "$AGENT" claude || true
  linear_connected || die "$AGENT's Linear MCP is still not connected; run \`make conveyor-setup\` again"
fi
say "$AGENT's claude is signed in and its Linear MCP is connected"

# Create the variable only when GitHub says it does not exist (404). Any other read error
# (5xx, rate limit, network) may hide a `true`: never overwrite the kill switch on a guess.
err=$(mktemp)
if paused=$(gh api "repos/$REPO/actions/variables/AGENTS_PAUSED" --jq .value 2>"$err"); then
  rm -f "$err"
  [[ ${paused,,} == false ]] \
    || say "warning: AGENTS_PAUSED is '$paused': every pass will log 'paused' until it is false"
elif grep -q 'HTTP 404' "$err"; then
  rm -f "$err"
  # The conveyor treats a missing variable as paused; create it as `false` (agents run).
  gh variable set AGENTS_PAUSED --repo "$REPO" --body false \
    || die "could not create the repository variable AGENTS_PAUSED"
  say "created the repository variable AGENTS_PAUSED=false"
else
  reason=$(tr '\n' ' ' <"$err" | cut -c1-200)
  rm -f "$err"
  die "could not read the repository variable AGENTS_PAUSED ($reason); left unchanged, retry later"
fi

# ---------------------------------------------------------------- the gate
say "running \`make conveyor-smoke\` (one real sandboxed session as $AGENT; a few minutes)"
make -C "$REPO_DIR" --no-print-directory conveyor-smoke || die "the smoke test failed (above)"

# ---------------------------------------------------------------- install
# PATH for the units: where make, uv, gh and git live now, then the system. Never the
# interactive PATH (WSL adds Windows directories with spaces).
unit_path=""
for tool in uv gh git make; do
  dir=$(dirname "$(command -v "$tool")")
  [[ $dir =~ ^/[A-Za-z0-9._/-]+$ ]] || die "unexpected characters in the path of $tool: $dir"
  [[ ":$unit_path:" == *":$dir:"* ]] || unit_path="${unit_path:+$unit_path:}$dir"
done
for dir in /usr/local/bin /usr/bin /bin; do
  [[ ":$unit_path:" == *":$dir:"* ]] || unit_path="$unit_path:$dir"
done
[[ $REPO_DIR =~ ^/[A-Za-z0-9._/-]+$ ]] || die "unexpected characters in the checkout path: $REPO_DIR"

mkdir -p "$UNIT_DIR"
for unit in "${UNITS[@]}"; do
  sed -e "s|@REPO_DIR@|$REPO_DIR|g" -e "s|@PATH@|$unit_path|g" "$UNIT_SRC/$unit" >"$UNIT_DIR/$unit"
done
systemctl --user daemon-reload
systemctl --user enable --now "${TIMERS[@]}"

# Without lingering, user timers stop when the last WSL session closes.
if [[ $(loginctl show-user "$USER" --property=Linger --value 2>/dev/null) != yes ]]; then
  loginctl enable-linger "$USER" 2>/dev/null \
    || say "warning: could not enable lingering; run \`sudo loginctl enable-linger $USER\`"
fi

say "timers enabled:"
systemctl --user list-timers "${TIMERS[@]}" --no-pager
say "logs: journalctl --user -u dbx-conveyor -f"
