#!/usr/bin/env bash
set -euo pipefail
APPID="$1"
RATE="$2"
BASE="/vol1/1000/游戏缓存/steamprefill"
CFG="$BASE/SteamPrefill-3.7.2-linux-x64/Config/selectedAppsToPrefill.json"
QUEUE="$BASE/queue_apps.json"
LOG="$BASE/prefill.log"

restore_cfg() {
  if [ -f "$QUEUE" ]; then
    cp -f "$QUEUE" "$CFG"
  fi
}
trap restore_cfg EXIT

echo "[$APPID]" > "$CFG"
PREFILL_RATE="$RATE" "$BASE/run-prefill.sh" prefill --no-ansi > "$LOG" 2>&1 || true

restore_cfg
PREFILL_RATE="$RATE" "$BASE/run-prefill.sh" prefill --no-ansi >> "$LOG" 2>&1 || true