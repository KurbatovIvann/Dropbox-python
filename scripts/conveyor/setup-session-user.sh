#!/usr/bin/env bash
# One-time setup of the Linux user that conveyor sessions run as (DRO-87).
#
#   make conveyor-session-user        # = sudo bash scripts/conveyor/setup-session-user.sh
#
# Then, once: `sudo -iu dbx-agent claude`, `/login`, `/mcp` -> linear -> Authenticate, exit.
# Safe to run again: every step checks first. Options:
#   --disable-interop  also turn WSL interop off (stronger isolation; code ., explorer.exe and
#                      Windows credential helpers stop working from WSL). Default: left on,
#                      an accepted risk (DRO-87; docs/runbooks/conveyor.md, "Session user")
#
# What it does:
#   1. installs bubblewrap and socat (Claude Code's Bash sandbox) and git/curl/xz;
#   2. creates the user dbx-agent: own group, locked password, no sudo, not in docker or the
#      owner's group, home 0750;
#   3. takes every permission for others off the owner's home (chmod o-rwx), so dbx-agent
#      cannot enter it;
#   4. lets the owner (only) run commands as dbx-agent without a password (/etc/sudoers.d);
#   5. on WSL: Windows drives mounted owner-only (umask 077); interop off only if asked;
#   6. as dbx-agent: uv + Python 3.13, Node 22 (checksum-verified) with corepack, the claude
#      CLI, a clone of the public repository at ~/conveyor/repo, and the Linear MCP server.
# It never copies a credential to dbx-agent: that user gets its own claude login only.
set -euo pipefail

AGENT=dbx-agent
REPO_URL=https://github.com/KurbatovIvann/Dropbox-python.git
NODE_VERSION=v22.24.0
LINEAR_MCP=https://mcp.linear.app/mcp
DISABLE_INTEROP=0

for arg in "$@"; do
  case "$arg" in
    --disable-interop) DISABLE_INTEROP=1 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

say() { printf '\n== %s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "run with sudo: make conveyor-session-user"
OWNER=${SUDO_USER:-}
[ -n "$OWNER" ] && [ "$OWNER" != root ] || die "run with sudo from your own account, not as root"
[ "$OWNER" != "$AGENT" ] || die "the owner cannot be $AGENT"
OWNER_HOME=$(getent passwd "$OWNER" | cut -d: -f6)
[ -d "$OWNER_HOME" ] || die "no home for $OWNER"

say "1/6 packages"
need=()
for pkg in bubblewrap socat git curl ca-certificates xz-utils; do
  dpkg -s "$pkg" >/dev/null 2>&1 || need+=("$pkg")
done
if [ "${#need[@]}" -gt 0 ]; then
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${need[@]}"
fi

say "2/6 user $AGENT"
if ! id "$AGENT" >/dev/null 2>&1; then
  useradd --create-home --user-group --shell /bin/bash "$AGENT"
fi
passwd -l "$AGENT" >/dev/null
for group in sudo admin wheel docker "$(id -gn "$OWNER")"; do
  if id -nG "$AGENT" | tr ' ' '\n' | grep -qx "$group"; then
    [ "$group" = "$AGENT" ] || gpasswd -d "$AGENT" "$group" >/dev/null
  fi
done
AGENT_HOME=$(getent passwd "$AGENT" | cut -d: -f6)
chmod 0750 "$AGENT_HOME"

say "3/6 owner home $OWNER_HOME"
chmod o-rwx "$OWNER_HOME"

say "4/6 sudoers: $OWNER may run commands as $AGENT"
rule=$(mktemp)
printf '# DRO-87: the conveyor (run by %s) starts sessions as %s. Nothing else.\n%s ALL=(%s) NOPASSWD: ALL\n' \
  "$OWNER" "$AGENT" "$OWNER" "$AGENT" > "$rule"
visudo -cf "$rule" >/dev/null || die "sudoers rule failed validation"
install -m 0440 -o root -g root "$rule" /etc/sudoers.d/dbx-conveyor
rm -f "$rule"

say "5/6 WSL"
RESTART=0
if grep -qi microsoft /proc/version 2>/dev/null; then
  if [ -f /etc/wsl.conf ] && [ ! -f /etc/wsl.conf.before-dro-87 ]; then
    cp /etc/wsl.conf /etc/wsl.conf.before-dro-87
  fi
  changed=$(DISABLE_INTEROP=$DISABLE_INTEROP python3 -I - <<'PY'
import configparser, os
path = "/etc/wsl.conf"
cfg = configparser.ConfigParser()
cfg.optionxform = str
cfg.read(path)
changed = False
if not cfg.has_section("automount"):
    cfg.add_section("automount")
opts = cfg.get("automount", "options", fallback="").strip().strip('"')
parts = [p for p in opts.split(",") if p]
if not any(p.startswith("umask=") for p in parts):
    parts.append("umask=077")
    cfg.set("automount", "options", '"' + ",".join(parts) + '"')
    changed = True
if os.environ["DISABLE_INTEROP"] == "1":
    if not cfg.has_section("interop"):
        cfg.add_section("interop")
    if cfg.get("interop", "enabled", fallback="true").strip().lower() != "false":
        cfg.set("interop", "enabled", "false")
        changed = True
if changed:
    with open(path, "w") as f:
        cfg.write(f)
print("yes" if changed else "no")
PY
)
  [ "$changed" = yes ] && RESTART=1
  echo "/etc/wsl.conf: $([ "$changed" = yes ] && echo updated || echo already set)"
else
  echo "not WSL: nothing to do"
fi

say "6/6 tools and clone for $AGENT"
# Start in the agent home: the inherited cwd is the checkout under /home/kurba (mode 750),
# where uv fails with EACCES while looking for uv.toml in parent directories.
as_agent() { sudo -u "$AGENT" -H env -i HOME="$AGENT_HOME" USER="$AGENT" \
  PATH="$AGENT_HOME/.local/bin:$AGENT_HOME/.local/node/bin:/usr/local/bin:/usr/bin:/bin" \
  LANG=C.UTF-8 bash -euo pipefail -c "cd ~ || exit; $1"; }

as_agent 'mkdir -p ~/.local/bin ~/conveyor/worktrees ~/conveyor/session/{uv-cache,pnpm-store,corepack,cache}'
as_agent 'command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh'
as_agent 'uv python install 3.13'
as_agent "
  if [ \"\$(node --version 2>/dev/null)\" != $NODE_VERSION ]; then
    tmp=\$(mktemp -d); cd \"\$tmp\"
    file=node-$NODE_VERSION-linux-x64.tar.xz
    curl -fsSLO https://nodejs.org/dist/$NODE_VERSION/\$file
    curl -fsSL https://nodejs.org/dist/$NODE_VERSION/SHASUMS256.txt | grep \" \$file\$\" | sha256sum -c -
    rm -rf ~/.local/node && mkdir -p ~/.local/node
    tar -xJf \$file -C ~/.local/node --strip-components=1
    cd / && rm -rf \"\$tmp\"
  fi
  corepack enable --install-directory ~/.local/bin"
as_agent 'command -v claude >/dev/null || curl -fsSL https://claude.ai/install.sh | bash'
as_agent "[ -d ~/conveyor/repo/.git ] || git clone --quiet $REPO_URL ~/conveyor/repo"
as_agent "claude mcp get linear >/dev/null 2>&1 || claude mcp add --scope user --transport http linear $LINEAR_MCP"

say "done"
cat <<EOF
Next, once (as $AGENT, in this terminal):
  sudo -iu $AGENT claude
    /login                     sign in to Claude (the same account is fine)
    /mcp  -> linear -> Authenticate
    /exit
EOF
if [ "$RESTART" = 1 ]; then
  cat <<'EOF'
WSL settings changed: in Windows PowerShell run `wsl --shutdown`, then open WSL again.
EOF
fi
echo "Then check: make conveyor-dry-run   (refuses with the reason if anything is still open)"
