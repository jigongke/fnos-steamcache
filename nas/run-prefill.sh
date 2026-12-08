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
  ATTEMPT_LOG="/vol1/1000/游戏缓存/steamprefill/prefill_attempt.log"
  # 直接优先香港(151)/东京(34)/新加坡(153)官方 CDN，避免大陆三方 CDN 拉清单报 403
  ALT_CELLS=(151 34 153)
  attempt=0
  for cid in "${ALT_CELLS[@]}"; do
    attempt=$((attempt + 1))
    start_ts=$(date +%s)
    echo "[PREFILL] 使用官方节点 CellID=${cid} (${attempt}/3)（出口 .233，分片直连 Lancache）..."
    rc=0
    run_worker "$@" --cellid "$cid" 2>&1 | tee "$ATTEMPT_LOG" || rc=${PIPESTATUS[0]}
    if [ "$rc" -eq 0 ] && ! grep -qE "Unable to download manifests!|Skipping app\.\.\." "$ATTEMPT_LOG"; then
      exit 0
    fi
    elapsed=$(( $(date +%s) - start_ts ))
    if [ "$elapsed" -ge 120 ]; then
      echo "[PREFILL] CellID=${cid} 已运行 ${elapsed}s，停止继续换节点重试（避免大游戏重复从 0% 重扫）"
      exit 1
    fi
    echo "[PREFILL] CellID=${cid} 未完成或拉取清单失败（耗时 ${elapsed}s），切换下一个节点..."
  done
  exit 1
else
  run_worker "$@"
fi
