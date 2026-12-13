#!/usr/bin/env bash
# Turn the tail of a failed step's log into a GitHub error annotation.
# Agents in cloud sessions cannot read Actions logs, but they can read check-run
# annotations, so every failing CI job must leave its real error there.
# Usage: annotate-log.sh <title> <log file> [lines]
set -euo pipefail
title=$1
log=$2
lines=${3:-40}
[[ -s "$log" ]] || { echo "::error title=${title}::no log captured"; exit 0; }
# Strip ANSI colours, keep the tail, encode newlines and % for the workflow command.
tail -n "$lines" "$log" \
  | sed -e 's/\x1b\[[0-9;]*m//g' \
  | awk 'BEGIN{ORS="%0A"} {gsub(/%/,"%25"); gsub(/\r/,""); print}' \
  | { printf '::error title=%s::' "$title"; cat; printf '\n'; }
