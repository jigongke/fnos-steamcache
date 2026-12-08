#!/usr/bin/env bash
set -euo pipefail
RATE="${PREFILL_RATE:-8mbit}"
TTY_FLAGS=""
if [ -t 0 ]; then
  TTY_FLAGS="-it"
fi

RATE_TOOL="$(dirname "$0")/prefill-rate.sh"
if [ "${1:-}" = "prefill" ]; then
  bash "$RATE_TOOL" "$RATE"
  trap 'bash "$RATE_TOOL" clear' EXIT
fi

run_worker() {
  docker rm -f steamprefill-worker >/dev/null 2>&1 || true
  docker run --rm $TTY_FLAGS \
    --name steamprefill-worker \
    --network lancache_macvlan \
    --ip 192.168.31.235 \
    --dns 192.168.31.234 \
    -e DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1 \
    -e HTTP_PROXY=http://192.168.31.233:17890 \
    -e HTTPS_PROXY=http://192.168.31.233:17890 \
    -e NO_PROXY=192.168.31.233,192.168.31.234,192.168.31.236,127.0.0.1,localhost,lancache.steamcontent.com,.lancache.net \
    -e PREFILL_RATE="$RATE" \
    -v /vol1/1000/游戏缓存/steamprefill:/steamprefill \
    -w /steamprefill/SteamPrefill-3.7.2-linux-x64 \
    steamprefill-runtime:local \
    ./SteamPrefill "$@"
}

if [ "${1:-}" = "prefill" ]; then
  start_ts=$(date +%s)
  echo "[PREFILL] 使用自动匹配节点（经 mihomo 拉清单，分片直连 Lancache）..."
  if run_worker "$@"; then
    exit 0
  fi
  elapsed=$(( $(date +%s) - start_ts ))
  if [ "$elapsed" -ge 120 ]; then
    echo "[PREFILL] 已运行 ${elapsed}s，停止继续换节点重试（避免大游戏重复从 0% 重扫）"
    exit 1
  fi
  ALT_CELLS=(151 34 153)
  attempt=0
  for cid in "${ALT_CELLS[@]}"; do
    attempt=$((attempt + 1))
    start_ts=$(date +%s)
    echo "[PREFILL] 切换备用节点 CellID=${cid} (${attempt}/3)..."
    if run_worker "$@" --cellid "$cid"; then
      exit 0
    fi
    elapsed=$(( $(date +%s) - start_ts ))
    if [ "$elapsed" -ge 120 ]; then
      echo "[PREFILL] CellID=${cid} 已运行 ${elapsed}s，停止继续换节点重试（避免大游戏重复从 0% 重扫）"
      exit 1
    fi
  done
  exit 1
else
  run_worker "$@"
fi
