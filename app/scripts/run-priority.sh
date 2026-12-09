#!/usr/bin/env bash
set -euo pipefail
APPID="${1:?APPID required}"
RATE="${2:-16mbit}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
DATA_DIR="${SC_DATA_DIR:?SC_DATA_DIR required}"
BASE="$DATA_DIR/steamprefill"
CFG="$BASE/SteamPrefill-3.7.2-linux-x64/Config/selectedAppsToPrefill.json"
QUEUE="$BASE/queue_apps.json"
LOG="$BASE/prefill.log"

restore_cfg() {
  if [ -f "$QUEUE" ]; then
    cp -f "$QUEUE" "$CFG"
  fi
}
trap restore_cfg EXIT

mkdir -p "$(dirname "$CFG")"
echo "[$APPID]" > "$CFG"
PREFILL_RATE="$RATE" "$SCRIPT_DIR/run-prefill.sh" prefill --no-ansi > "$LOG" 2>&1 || true

restore_cfg
PREFILL_RATE="$RATE" "$SCRIPT_DIR/run-prefill.sh" prefill --no-ansi >> "$LOG" 2>&1 || true
