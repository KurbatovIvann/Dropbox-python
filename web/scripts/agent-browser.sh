#!/usr/bin/env bash
# Run Vercel agent-browser with a Chromium that is already on the machine (ADR-008, DRO-11).
#
# Usage (from the repo root, with `make dev` running):
#   pnpm --dir web ab open http://localhost:5173/
#   pnpm --dir web ab snapshot -i
#   pnpm --dir web ab click @e3
#   pnpm --dir web ab screenshot            # saved to web/.screenshots/
#   pnpm --dir web ab screenshot "$PWD/web/.screenshots/home.png"   # relative paths resolve from web/
#   pnpm --dir web ab close
#
# Why a wrapper:
# - `agent-browser install` downloads Chrome for Testing, which the cloud network allowlist blocks.
#   We reuse the Playwright Chromium instead: /opt/pw-browsers in Claude Code cloud containers,
#   ~/.cache/ms-playwright after `make fe-e2e-install` on a laptop or WSL.
# - Chromium refuses to start as root without --no-sandbox (cloud containers run as root).
# - In the cloud, Chromium still tries www.google.com and chromereleases.googleblog.com on start;
#   the proxy rejects them and that is harmless (the page under test is on localhost).
#
# Every setting can be overridden with the agent-browser env vars:
# AGENT_BROWSER_EXECUTABLE_PATH, AGENT_BROWSER_ARGS, AGENT_BROWSER_SCREENSHOT_DIR.
set -euo pipefail

find_chromium() {
  local roots=()
  [[ -n "${PLAYWRIGHT_BROWSERS_PATH:-}" ]] && roots+=("$PLAYWRIGHT_BROWSERS_PATH")
  roots+=("/opt/pw-browsers" "$HOME/.cache/ms-playwright")
  local root candidate
  for root in "${roots[@]}"; do
    candidate=$(ls -d "$root"/chromium-*/chrome-linux*/chrome 2>/dev/null | sort -V | tail -n 1 || true)
    if [[ -n "$candidate" && -x "$candidate" ]]; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  return 1
}

if [[ -z "${AGENT_BROWSER_EXECUTABLE_PATH:-}" ]]; then
  if chromium=$(find_chromium); then
    export AGENT_BROWSER_EXECUTABLE_PATH="$chromium"
  else
    echo "agent-browser.sh: no Playwright Chromium found; run 'make fe-e2e-install' or set AGENT_BROWSER_EXECUTABLE_PATH" >&2
    exit 1
  fi
fi

if [[ -z "${AGENT_BROWSER_ARGS:-}" ]]; then
  if [[ "$(id -u)" == "0" || "${AB_NO_SANDBOX:-0}" == "1" ]]; then
    export AGENT_BROWSER_ARGS="--no-sandbox"
  fi
fi

web_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
export AGENT_BROWSER_SCREENSHOT_DIR="${AGENT_BROWSER_SCREENSHOT_DIR:-$web_dir/.screenshots}"
# agent-browser does not create missing folders.
mkdir -p "$AGENT_BROWSER_SCREENSHOT_DIR"

exec "$web_dir/node_modules/.bin/agent-browser" "$@"
