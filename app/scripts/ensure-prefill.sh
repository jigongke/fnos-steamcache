#!/usr/bin/env bash
set -euo pipefail
DATA_DIR="${1:?DATA_DIR required}"
DOCKER_DIR="${2:?DOCKER_DIR required}"
PROXY_URL="${3:-}"
PREFILL_VER="3.7.2"
PREFILL_DIR="$DATA_DIR/steamprefill/SteamPrefill-${PREFILL_VER}-linux-x64"
ZIP_URL="https://github.com/tpill90/steam-lancache-prefill/releases/download/v${PREFILL_VER}/SteamPrefill-${PREFILL_VER}-linux-x64.zip"

mkdir -p "$DATA_DIR/steamprefill" "$DATA_DIR/lancache/cache" "$DATA_DIR/lancache/logs" "$DATA_DIR/packcache"

if [ ! -x "$PREFILL_DIR/SteamPrefill" ]; then
  echo "[SETUP] 正在下载 SteamPrefill v${PREFILL_VER}..."
  TMP_ZIP="/tmp/SteamPrefill-${PREFILL_VER}.zip"
  CURL_ARGS=(-fsSL --retry 2 --connect-timeout 15 -o "$TMP_ZIP")
  if [ -n "$PROXY_URL" ]; then
    CURL_ARGS+=(-x "$PROXY_URL")
  fi
  curl "${CURL_ARGS[@]}" "$ZIP_URL"
  mkdir -p "$PREFILL_DIR"
  python3 - "$TMP_ZIP" "$PREFILL_DIR" <<'PY'
import sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as zf:
    zf.extractall(sys.argv[2])
PY
  chmod +x "$PREFILL_DIR/SteamPrefill"
  rm -f "$TMP_ZIP"
  echo "[SETUP] SteamPrefill v${PREFILL_VER} 解压完成"
else
  echo "[SETUP] SteamPrefill v${PREFILL_VER} 已就绪"
fi

if ! docker image inspect steamprefill-runtime:local >/dev/null 2>&1; then
  echo "[SETUP] 正在构建 steamprefill-runtime:local 轻量运行镜像..."
  BUILD_ARGS=(build -t steamprefill-runtime:local -f "$DOCKER_DIR/Dockerfile.prefill")
  if [ -n "$PROXY_URL" ]; then
    BUILD_ARGS+=(--build-arg "HTTP_PROXY=$PROXY_URL" --build-arg "HTTPS_PROXY=$PROXY_URL")
  fi
  docker "${BUILD_ARGS[@]}" "$DOCKER_DIR"
  echo "[SETUP] 镜像构建完成"
else
  echo "[SETUP] steamprefill-runtime:local 镜像已就绪"
fi
