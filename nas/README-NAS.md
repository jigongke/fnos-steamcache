# NAS 端脚本详细说明 (`nas-scripts` 分支)

本分支专用于飞牛 NAS（fnOS）宿主机侧的 Lancache + SteamPrefill 调度与控制脚本归档。

## 脚本清单

| 文件 | 作用 |
| :--- | :--- |
| `install-nas.sh` | 一键初始化目录、构建 `steamprefill-runtime:local`、拉起 Lancache 集群并启用 `lancache-panel.service` |
| `docker-compose.yml` | `lancache-monolithic` + `lancache-dns` + `lancache-mihomo`（`macvlan` 独立 IP，保留宿主机 IP 防 ARP 冲突） |
| `Dockerfile` | 基于 `debian:bookworm-slim`（中科大源）安装 `libssl3`、`ca-certificates`、`iproute2` |
| `run-prefill.sh` | 动态写入 `lancache-monolithic` Nginx `proxy_limit_rate`（仅限外网回源），并带 10 个国内区 `--cellid` 自动重试 |
| `run-priority.sh` | 两段式优先下载调度脚本：先单拉目标 AppID，退出时由 `trap` 自动恢复完整队列继续拉取 |
| `panel_api.py` | 监听 `18483` 端口的纯 Python 标准库后端 API，负责速率采样、缓存索引、商店搜索与任务启停 |
| `lancache-panel.service` | `systemd` 守护单元，开机自启 `panel_api.py` |

## 限速换算规则 (`proxy_limit_rate`)
- `SteamPrefill` 默认 8 并发连接，脚本自动按 `per_conn_kb = mbit * 128 / 8` 写入 `/etc/nginx/conf.d/99_prefill_rate.conf`：
  - `1 MB/s` (`8mbit`) → `proxy_limit_rate 128k;`
  - `2 MB/s` (`16mbit`) → `proxy_limit_rate 256k;`
  - `0` → 移除配置文件，不限速
- 本地缓存命中（`HIT`）与局域网 PC 拉取均不受此限制。

## API 接口一览 (`18483` 端口)
- `GET /api/status`：返回运行状态、网络/峰值/磁盘速率、60 点历史数据、缓存占用、`/vol1` 剩余空间、cron 状态与日志。
- `GET /api/apps`：返回队列中每个游戏的 `appid`、`name`、`cached_text`、`status`、`cached_complete`。
- `GET /api/search?q=...`：通过 `lancache-mihomo` 网络命名空间代理查询 Steam 商店中/英文结果。
- `GET /api/owned?q=...`：读取 `游戏列表.txt` 筛选已拥有游戏。
- `POST /api/apps/add` / `POST /api/apps/remove`：增删下载队列（含重复队列拦截）。
- `POST /api/control`：支持 `start`、`stop`、`prioritize`（含缓存索引防重确认）、`set_cron`。
