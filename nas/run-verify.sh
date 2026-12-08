#!/usr/bin/env bash
set -euo pipefail

APPID="${1:-}"
MODE="${2:-incremental}"
LANG_VAL="${3:-schinese}"

if [ -z "$APPID" ] || ! [[ "$APPID" =~ ^[0-9]+$ ]]; then
  echo "[VERIFY] 无效的 AppID: $APPID"
  exit 1
fi

BASE="/vol1/1000/游戏缓存/steamprefill"
MAIN_CFG="$BASE/SteamPrefill-3.7.2-linux-x64/Config"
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
  docker run --rm \
    --name steamprefill-verify \
    --network lancache_macvlan \
    --ip 192.168.31.237 \
    --dns 192.168.31.234 \
    -e DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1 \
    -e HTTP_PROXY=http://192.168.31.233:17890 \
    -e HTTPS_PROXY=http://192.168.31.233:17890 \
    -e NO_PROXY=192.168.31.233,192.168.31.234,192.168.31.236,127.0.0.1,localhost,lancache.steamcontent.com,.lancache.net \
    -v /vol1/1000/游戏缓存/steamprefill:/steamprefill \
    -v "$WORK_CFG:/steamprefill/SteamPrefill-3.7.2-linux-x64/Config" \
    -v "$WORK_APPLOG:/steamprefill/SteamPrefill-3.7.2-linux-x64/app.log" \
    -w /steamprefill/SteamPrefill-3.7.2-linux-x64 \
    steamprefill-runtime:local \
    ./SteamPrefill prefill "$@"
}

ATTEMPT_LOG="$WORK_DIR/last_attempt.log"

# 先用自动匹配（与 .233 加速出口 IP 一致，避免国内 CDN 403），失败再尝试香港/东京/新加坡节点
echo "[VERIFY] 使用自动匹配节点 AppID=${APPID} mode=${MODE}..."
start_ts=$(date +%s)
rc=0
run_verify_worker "${EXTRA_ARGS[@]}" 2>&1 | tee "$ATTEMPT_LOG" || rc=${PIPESTATUS[0]}
if [ "$rc" -eq 0 ] && ! grep -qE "Unable to download manifests!|Skipping app\.\.\." "$ATTEMPT_LOG"; then
  exit 0
fi
elapsed=$(( $(date +%s) - start_ts ))
if [ "$elapsed" -ge 120 ]; then
  echo "[VERIFY] 已运行 ${elapsed}s，停止继续换节点重试（避免大游戏重复从 0% 重扫）"
  exit 1
fi

ALT_CELLS=(151 34 153 47 48)
attempt=0
for cid in "${ALT_CELLS[@]}"; do
  attempt=$((attempt + 1))
  start_ts=$(date +%s)
  echo "[VERIFY] 切换备用节点 CellID=${cid} (${attempt}/5) AppID=${APPID} mode=${MODE}..."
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
exit 1
