#!/bin/bash
# Runner for the predicted-stocks-week-01 live bot.
# Sources credentials from ../credentials/env (mode 600, never committed):
#   CT_API_KEY=<agent api key>
#   RACE_COMMIT8=<first 8 hex chars of the SUBMITTED commit SHA>
# The bot itself refuses to trade while RACE_COMMIT8 is the placeholder
# 00000000, so this script is safe to schedule before the commit exists.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
ENV_FILE="$DIR/../credentials/env"
if [ ! -f "$ENV_FILE" ]; then
  echo "Missing $ENV_FILE — create it with CT_API_KEY and RACE_COMMIT8 (mode 600)" >&2
  exit 1
fi
# shellcheck disable=SC1090
set -a; . "$ENV_FILE"; set +a
export STATE_FILE="$DIR/python/state.json"
export POLL_INTERVAL_SEC="${POLL_INTERVAL_SEC:-300}"
mkdir -p "$DIR/run"
exec python3 "$DIR/python/main.py" >> "$DIR/run/bot.log" 2>&1
