#!/usr/bin/env bash
set -euo pipefail

DATA_DIR="${SC_DATA_DIR:?SC_DATA_DIR required}"
NET_NAME="${SC_NET_NAME:-lancache_macvlan}"
CACHE_IP="${SC_CACHE_IP:?SC_CACHE_IP required}"
DNS_IP="${SC_DNS_IP:?SC_DNS_IP required}"
WORKER_IP="${SC_WORKER_IP:?SC_WORKER_IP required}"
PROXY_URL="${SC_PROXY_URL:-}"
RATE="${PREFILL_RATE:-8mbit}"
PREFILL_VER="3.7.2"
PREFILL_BASE="$DATA_DIR/steamprefill"
ATTEMPT_LOG="$PREFILL_BASE/prefill_attempt.log"

TTY_FLAGS=""
if [ -t 0 ]; then
  TTY_FLAGS="-it"
fi

apply_rate() {
  if [ "$RATE" = "0" ] || [ "$RATE" = "0mbit" ]; then
    docker exec lancache-monolithic bash -c 'rm -f /etc/nginx/conf.d/99_prefill_rate.conf && nginx -s reload' >/dev/null 2>&1 || true
  else
    local mbit="${RATE%mbit}"
    local total_kb=$(( mbit * 128 ))
    local per_conn_kb=$(( total_kb / 32 ))
    if [ "$per_conn_kb" -lt 16 ]; then
      per_conn_kb=16
    fi
    docker exec lancache-monolithic bash -c "echo 'proxy_limit_rate ${per_conn_kb}k;' > /etc/nginx/conf.d/99_prefill_rate.conf && nginx -t >/dev/null 2>&1 && nginx -s reload" >/dev/null 2>&1 || true
  fi
}

clear_rate() {
  docker exec lancache-monolithic bash -c 'rm -f /etc/nginx/conf.d/99_prefill_rate.conf && nginx -s reload' >/dev/null 2>&1 || true
}

if [ "${1:-}" = "prefill" ]; then
  apply_rate
  trap clear_rate EXIT
fi

run_worker() {
  docker rm -f steamprefill-worker >/dev/null 2>&1 || true
  local proxy_args=()
  if [ -n "$PROXY_URL" ]; then
    proxy_args+=(-e "HTTP_PROXY=$PROXY_URL" -e "HTTPS_PROXY=$PROXY_URL")
  fi
  docker run --rm $TTY_FLAGS \
    --name steamprefill-worker \
    --network "$NET_NAME" \
    --ip "$WORKER_IP" \
    --dns "$DNS_IP" \
    -e DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1 \
    "${proxy_args[@]}" \
    -e "NO_PROXY=${CACHE_IP},${DNS_IP},127.0.0.1,localhost,lancache.steamcontent.com,.lancache.net" \
    -e "PREFILL_RATE=$RATE" \
    -v "$PREFILL_BASE:/steamprefill" \
    -w "/steamprefill/SteamPrefill-${PREFILL_VER}-linux-x64" \
    steamprefill-runtime:local \
    ./SteamPrefill "$@"
}

if [ "${1:-}" = "prefill" ]; then
  ALT_CELLS=(151 34 153)
  attempt=0
  for cid in "${ALT_CELLS[@]}"; do
    attempt=$((attempt + 1))
    start_ts=$(date +%s)
    echo "[PREFILL] 使用官方节点 CellID=${cid} (${attempt}/3)..."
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
  echo "[PREFILL] 尝试默认自动分配节点..."
  run_worker "$@"
else
  run_worker "$@"
fi
