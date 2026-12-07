#!/usr/bin/env bash
set -euo pipefail

BASE_DIR="/vol1/1000/游戏缓存"
LANCACHE_DIR="$BASE_DIR/lancache"
PREFILL_DIR="$BASE_DIR/steamprefill"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

echo "[1/5] 创建目录结构..."
mkdir -p "$LANCACHE_DIR/cache" "$LANCACHE_DIR/logs" \
         "$PREFILL_DIR/SteamPrefill-3.7.2-linux-x64/Config"

echo "[2/5] 复制配置文件与控制脚本..."
cp "$SCRIPT_DIR/docker-compose.yml" "$LANCACHE_DIR/docker-compose.yml"
cp "$SCRIPT_DIR/Dockerfile" "$PREFILL_DIR/Dockerfile"
cp "$SCRIPT_DIR/run-prefill.sh" "$PREFILL_DIR/run-prefill.sh"
cp "$SCRIPT_DIR/run-priority.sh" "$PREFILL_DIR/run-priority.sh"
cp "$SCRIPT_DIR/panel_api.py" "$PREFILL_DIR/panel_api.py"
chmod +x "$PREFILL_DIR/run-prefill.sh" "$PREFILL_DIR/run-priority.sh" "$PREFILL_DIR/panel_api.py"

echo "[3/5] 构建 steamprefill-runtime:local 镜像..."
docker build -t steamprefill-runtime:local -f "$PREFILL_DIR/Dockerfile" "$PREFILL_DIR/SteamPrefill-3.7.2-linux-x64/Config"

echo "[4/5] 启动 Lancache 容器集群 (macvlan)..."
cd "$LANCACHE_DIR"
docker compose up -d

echo "[5/5] 注册并启动 lancache-panel.service (18483 端口)..."
cp "$SCRIPT_DIR/lancache-panel.service" /etc/systemd/system/lancache-panel.service
systemctl daemon-reload
systemctl enable --now lancache-panel.service

echo "部署完成！请确认 SteamPrefill 二进制已放入 $PREFILL_DIR/SteamPrefill-3.7.2-linux-x64/ 并完成首次登录。"
