#!/usr/bin/env bash
set -euo pipefail
RATE="${PREFILL_RATE:-8mbit}"
TTY_FLAGS=""
if [ -t 0 ]; then
  TTY_FLAGS="-it"
fi

clear_rate() {
  local pid
  pid=$(docker inspect -f '{{.State.Pid}}' lancache-monolithic 2>/dev/null || true)
  if [ -n "$pid" ] && [ "$pid" != "0" ]; then
    nsenter -t "$pid" -n tc qdisc del dev eth0 ingress >/dev/null 2>&1 || true
  fi
  docker exec lancache-monolithic bash -c 'rm -f /etc/nginx/conf.d/99_prefill_rate.conf && nginx -s reload' >/dev/null 2>&1 || true
}

apply_rate() {
  local pid
  pid=$(docker inspect -f '{{.State.Pid}}' lancache-monolithic 2>/dev/null || true)
  if [ -n "$pid" ] && [ "$pid" != "0" ]; then
    nsenter -t "$pid" -n tc qdisc del dev eth0 ingress >/dev/null 2>&1 || true
  fi
  if [ "$RATE" = "0" ]; then
    docker exec lancache-monolithic bash -c 'rm -f /etc/nginx/conf.d/99_prefill_rate.conf && nginx -s reload' >/dev/null 2>&1 || true
  else
    local mbit="${RATE%mbit}"
    local total_kb=$(( mbit * 128 ))
    local per_conn_kb=$(( total_kb / 8 ))
    if [ "$per_conn_kb" -lt 32 ]; then
      per_conn_kb=32
    fi
    docker exec lancache-monolithic bash -c "echo 'proxy_limit_rate ${per_conn_kb}k;' > /etc/nginx/conf.d/99_prefill_rate.conf && nginx -t >/dev/null 2>&1 && nginx -s reload"
  fi
}

trap clear_rate EXIT
apply_rate

run_worker() {
  docker rm -f steamprefill-worker >/dev/null 2>&1 || true
  docker run --rm $TTY_FLAGS \
    --name steamprefill-worker \
    --network lancache_macvlan \
    --ip 192.168.31.235 \
    --dns 192.168.31.234 \
    -e DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1 \
    -e HTTP_PROXY=http://192.168.31.236:7890 \
    -e HTTPS_PROXY=http://192.168.31.236:7890 \
    -e NO_PROXY=192.168.31.233,192.168.31.234,192.168.31.236,127.0.0.1,localhost,.steamcontent.com,.lancache.net,.pphimalayanrt.com,.eccdnx.com,.8686c.com \
    -e PREFILL_RATE="$RATE" \
    -v /vol1/1000/游戏缓存/steamprefill:/steamprefill \
    -w /steamprefill/SteamPrefill-3.7.2-linux-x64 \
    steamprefill-runtime:local \
    ./SteamPrefill "$@"
}

if [ "${1:-}" = "prefill" ]; then
  LANG_ARGS=(--lang schinese)
  for arg in "$@"; do
    if [ "$arg" = "--lang" ] || [[ "$arg" == --lang=* ]]; then
      LANG_ARGS=()
      break
    fi
  done
  CN_CELLS=(47 48 49 50 144 143 141 113 145 146)
  attempt=0
  for cid in "${CN_CELLS[@]}"; do
    attempt=$((attempt + 1))
    start_ts=$(date +%s)
    echo "[CN-CDN] 尝试国内节点 CellID=${cid} (${attempt}/10)..."
    if run_worker "$@" "${LANG_ARGS[@]}" --cellid "$cid"; then
      exit 0
    fi
    elapsed=$(( $(date +%s) - start_ts ))
    if [ "$elapsed" -ge 120 ]; then
      echo "[CN-CDN] CellID=${cid} 已运行 ${elapsed}s，停止继续换节点重试（避免大游戏重复从 0% 重扫）"
      exit 1
    fi
    echo "[CN-CDN] CellID=${cid} 未完成或连接异常（耗时 ${elapsed}s），切换下一个节点..."
  done
  echo "[CN-CDN] 10 次国内节点尝试均未完成，回退默认自动分配..."
  run_worker "$@" "${LANG_ARGS[@]}"
else
  run_worker "$@"
fi