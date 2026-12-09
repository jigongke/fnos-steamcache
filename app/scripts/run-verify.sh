#!/usr/bin/env bash
set -euo pipefail

APPID="${1:-}"
MODE="${2:-incremental}"
DATA_DIR="${SC_DATA_DIR:?SC_DATA_DIR required}"
NET_NAME="${SC_NET_NAME:-lancache_macvlan}"
CACHE_IP="${SC_CACHE_IP:?SC_CACHE_IP required}"
DNS_IP="${SC_DNS_IP:?SC_DNS_IP required}"
VERIFY_IP="${SC_VERIFY_IP:?SC_VERIFY_IP required}"
PROXY_URL="${SC_PROXY_URL:-}"
PREFILL_VER="3.7.2"

if [ -z "$APPID" ] || ! [[ "$APPID" =~ ^[0-9]+$ ]]; then
  echo "[VERIFY] 无效的 AppID: $APPID"
  exit 1
fi

BASE="$DATA_DIR/steamprefill"
MAIN_CFG="$BASE/SteamPrefill-${PREFILL_VER}-linux-x64/Config"
WORK_DIR="$BASE/verify_work"
WORK_CFG="$WORK_DIR/Config"
WORK_APPLOG="$WORK_DIR/app.log"
MAIN_DEPOTS="$MAIN_CFG/successfullyDownloadedDepots.json"
WORK_DEPOTS="$WORK_CFG/successfullyDownloadedDepots.json"

mkdir -p "$WORK_CFG"
touch "$WORK_APPLOG"

if [ -f "$MAIN_CFG/account.config" ]; then
  cp -f "$MAIN_CFG/account.config" "$WORK_CFG/account.config"
fi
if [ -f "$MAIN_DEPOTS" ]; then
  cp -f "$MAIN_DEPOTS" "$WORK_DEPOTS"
else
  echo '{}' > "$WORK_DEPOTS"
fi
echo "[$APPID]" > "$WORK_CFG/selectedAppsToPrefill.json"

merge_depots() {
  python3 - "$MAIN_DEPOTS" "$WORK_DEPOTS" <<'PY' || true
import json, os, sys
main_p, work_p = sys.argv[1], sys.argv[2]
if not os.path.exists(work_p):
    sys.exit(0)
try:
    with open(work_p, "r", encoding="utf-8") as f:
        wd = json.load(f)
except Exception:
    sys.exit(0)
if not isinstance(wd, dict):
    sys.exit(0)
md = {}
if os.path.exists(main_p):
    try:
        with open(main_p, "r", encoding="utf-8") as f:
            d = json.load(f)
            if isinstance(d, dict):
                md = d
    except Exception:
        md = {}
changed = False
for k, v in wd.items():
    if isinstance(v, list):
        cur = md.get(k, [])
        if not isinstance(cur, list):
            cur = []
        merged = list(cur)
        for item in v:
            if item not in merged:
                merged.append(item)
                changed = True
        md[k] = merged
if changed:
    tmp = f"{main_p}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(md, f)
    os.replace(tmp, main_p)
PY
}
trap merge_depots EXIT

EXTRA_ARGS=(--no-ansi)
if [ "$MODE" = "force" ]; then
  EXTRA_ARGS+=(--force)
fi

run_verify_worker() {
  docker rm -f steamprefill-verify >/dev/null 2>&1 || true
  local proxy_args=()
  if [ -n "$PROXY_URL" ]; then
    proxy_args+=(-e "HTTP_PROXY=$PROXY_URL" -e "HTTPS_PROXY=$PROXY_URL")
  fi
  docker run --rm \
    --name steamprefill-verify \
    --network "$NET_NAME" \
    --ip "$VERIFY_IP" \
    --dns "$DNS_IP" \
    -e DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1 \
    "${proxy_args[@]}" \
    -e "NO_PROXY=${CACHE_IP},${DNS_IP},127.0.0.1,localhost,lancache.steamcontent.com,.lancache.net" \
    -v "$BASE:/steamprefill" \
    -v "$WORK_CFG:/steamprefill/SteamPrefill-${PREFILL_VER}-linux-x64/Config" \
    -v "$WORK_APPLOG:/steamprefill/SteamPrefill-${PREFILL_VER}-linux-x64/app.log" \
    -w "/steamprefill/SteamPrefill-${PREFILL_VER}-linux-x64" \
    steamprefill-runtime:local \
    ./SteamPrefill prefill "$@"
}

ATTEMPT_LOG="$WORK_DIR/last_attempt.log"
ALT_CELLS=(151 34 153)
attempt=0
for cid in "${ALT_CELLS[@]}"; do
  attempt=$((attempt + 1))
  start_ts=$(date +%s)
  echo "[VERIFY] 使用官方节点 CellID=${cid} (${attempt}/3) AppID=${APPID} mode=${MODE}..."
  rc=0
  run_verify_worker "${EXTRA_ARGS[@]}" --cellid "$cid" 2>&1 | tee "$ATTEMPT_LOG" || rc=${PIPESTATUS[0]}
  if [ "$rc" -eq 0 ] && ! grep -qE "Unable to download manifests!|Skipping app\.\.\." "$ATTEMPT_LOG"; then
    exit 0
  fi
  elapsed=$(( $(date +%s) - start_ts ))
  if [ "$elapsed" -ge 120 ]; then
    echo "[VERIFY] CellID=${cid} 已运行 ${elapsed}s，停止继续换节点重试（避免大游戏重复从 0% 重扫）"
    exit 1
  fi
  echo "[VERIFY] CellID=${cid} 未完成或拉取清单失败（耗时 ${elapsed}s），切换下一个节点..."
done
echo "[VERIFY] 尝试默认自动分配节点..."
run_verify_worker "${EXTRA_ARGS[@]}"
