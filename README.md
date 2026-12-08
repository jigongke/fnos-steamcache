# fnOS Steam 缓存库控制台 (`fnos-steamcache`)

专为 **飞牛 NAS（fnOS）** 打造的局域网 Steam 游戏缓存与可视化管理系统，集成 **Lancache + SteamPrefill + fnOS 原生 `.fpk` 应用 + Windows Steam 风格 `.exe` 客户端**。

---

## 核心特性

1. **Docker `macvlan` 独立 IP 部署（零端口冲突）**
   - 不占用飞牛 Web 面板的 `80` / `443` / `5666` 端口。
   - 缓存服务（`192.168.31.233`）、DNS 服务（`192.168.31.234`）、SteamPrefill（`192.168.31.235`）、代理（`192.168.31.236`）各占独立局域网 IP，并保留宿主机 `.232` 防止 ARP 冲突。
2. **零丢包平滑限速（仅限外网，本地 HIT 不限速）**
   - 动态向 `lancache-monolithic` 写入 Nginx `proxy_limit_rate`，仅对首次外网回源（`MISS`）限速，已缓存命中的分片（`HIT`）跑满内网带宽。
3. **缓存库索引匹配 & 防重复下载**
   - 自动扫描 `successfullyDownloadedDepots.json` 与 `lancache/logs/access.log` 生成 `cache_index.json`，实时展示每个游戏已入库大小与完成状态，点击优先下载已缓存游戏时弹窗防重提醒。
4. **Steam 风格实时监控面板（支持 Windows EXE 与 fnOS 原生 FPK）**
   - 实时 **网络速率 / 峰值 / 磁盘写入速率** 指标与双图层详情图（蓝色柱状 + 绿色磁盘曲线 + 鼠标悬停浮窗）。
   - 支持 **中英文 Steam 商店搜索**、**我的游戏库匹配**、**按 AppID 添加**、**⬆ 优先下载**（单游戏优先拉完后自动恢复队列）、**每小时增量轮询** 及 **实时日志**。

---

## 目录结构

```text
fnos-steamcache/
├── nas/                        # NAS 端部署脚本与后端控制服务
│   ├── docker-compose.yml      # Lancache + DNS + Mihomo (macvlan)
│   ├── Dockerfile              # SteamPrefill 轻量运行镜像
│   ├── run-prefill.sh          # Nginx 平滑限速 + 国内 10 CellID 重试
│   ├── run-priority.sh         # 单游戏优先下载两段式调度脚本
│   ├── panel_api.py            # HTTP 控制 API (18483 端口)
│   ├── lancache-panel.service  # systemd 守护服务
│   └── install-nas.sh          # NAS 一键初始化脚本
├── fpk/                        # 飞牛 NAS 原生 .fpk 安装包源码
│   ├── server.py               # 同时监听 app.sock 网关与 18484 端口
│   ├── index.html              # Steam 深色风格 Web 控制台
│   ├── manifest / cmd / ui / config
│   └── build_fpk.sh            # 使用 fnpack 打包 .fpk 脚本
└── windows/                    # Windows 桌面客户端源码
    ├── app.py                  # tkinter Steam 风格桌面客户端
    └── build.ps1               # PyInstaller 打包 .exe 脚本
```

---

## 部署步骤

### 第一步：部署 NAS 端基础环境 (`nas/`)

1. **下载 `SteamPrefill`**：从官方仓库下载 `SteamPrefill-x.x.x-linux-x64.zip`，解压到 NAS `/vol1/1000/游戏缓存/steamprefill/SteamPrefill-3.7.2-linux-x64/`。
2. **检查网卡与 IP 段**：编辑 `nas/docker-compose.yml` 中的 `parent`（飞牛通常为 `enp2s0-ovs`，可用 `ip -br addr` 查看）以及 `192.168.31.x` 网段配置。
3. **运行安装脚本**：
   ```bash
   sudo bash nas/install-nas.sh
   ```
4. **首次登录 Steam 账号**（凭证会持久保存在 `Config/account.config`）：
   ```bash
   sudo /vol1/1000/游戏缓存/steamprefill/run-prefill.sh select-apps
   ```
5. **（可选）开启每小时自动增量更新（1 MB/s）**：
   ```bash
   echo '0 * * * * root PREFILL_RATE=8mbit /usr/bin/flock -n /var/lock/steamprefill.lock /vol1/1000/游戏缓存/steamprefill/run-prefill.sh prefill --no-ansi >> /vol1/1000/游戏缓存/steamprefill/prefill.log 2>&1' | sudo tee /etc/cron.d/steamprefill
   ```

---

### 第二步：安装飞牛 NAS 原生应用 (`steamcache.fpk`)

1. 从本仓库 **Releases** 下载 `steamcache.fpk`（或在 NAS 上执行 `sudo bash fpk/build_fpk.sh` 自行打包）。
2. 打开飞牛 Web 管理界面 → **应用中心** → 右上角 **「手动安装」** → 上传 `steamcache.fpk`。
3. 安装完成后，飞牛桌面会出现 **「Steam 缓存库」** 图标，点击即可在桌面内嵌打开控制台。

---

### 第三步：Windows 端使用 (`SteamCacheManager.exe` + DNS 设置)

1. 从 **Releases** 下载 `SteamCacheManager.exe`（或运行 `windows/build.ps1` 自行打包），双击运行，右上角确认 NAS 地址为 `192.168.31.232:18483`。
2. **让局域网电脑走 Lancache 缓存**：
   - 将 Windows 网卡（或路由器 DHCP）首选 DNS 设为 **`192.168.31.234`**；
   - 运行 `nslookup lancache.steamcontent.com`，返回 **`192.168.31.233`** 即生效；
   - 若本机开启了代理（如 Mihomo / Clash TUN 模式），请在规则中添加：
     ```yaml
     dns:
       fake-ip-filter:
         - "+.steamcontent.com"
         - "+.lancache.net"
       nameserver-policy:
         "+.steamcontent.com": 192.168.31.234
         "+.lancache.net": 192.168.31.234
     rules:
       - DOMAIN-SUFFIX,steamcontent.com,DIRECT
       - IP-CIDR,192.168.31.0/24,DIRECT,no-resolve
     ```

---

## 存储介质与缓存命中速度说明（重要）

Steam 下载协议会把每款游戏拆分为数万个独立的 **~1 MB 随机小文件（chunk）**。因此局域网命中缓存时的实际下载速度高度取决于 NAS 的**随机小文件读取能力**：

| NAS 存储方案 | 局域网 Steam 实测命中速度 | 说明与建议 |
| :--- | :--- | :--- |
| **纯机械硬盘（单盘 / RAID0）** | **约 40 – 70 MB/s** | 受限于机械盘磁头随机寻道，即使 2.5G 内网也难以跑满；若开启大预读窗口还容易触发读放大进一步降速。 |
| **机械盘 + SSD 读写缓存 / 纯固态（推荐）** | **100 – 250+ MB/s** | 强烈建议为缓存所在存储卷挂载 **SSD 缓存盘**或直接使用**纯固态存储池**，才能稳定跑满千兆 / 2.5G 内网。 |
| **纯机械盘进阶优化（`packcache` 顺序打包）** | **100 – 170 MB/s** | 可使用本仓库 `nas/packcache.py` + `nas/pack_migrate.py` 将散落 1 MB 碎文件合并为 `depot_<id>.pack` 并关闭内核启发式预读（`POSIX_FADV_RANDOM` + `512 KB` read_ahead + `sendfile` 零拷贝），实测可将机械 RAID0 命中拉取从 ~40 MB/s 提升至 **130+ MB/s**。 |

---

## 常见问题

- **为什么首次下载要开代理，以后不用？**  
  登录 Steam CM 服务器与查询商店名称需直连 `api.steampowered.com` / `store.steampowered.com`，国内网络易超时；实际游戏分片均通过 `NO_PROXY` 直连 Lancache (`192.168.31.233`)，不消耗代理流量。
- **为什么只限外网回源而不限本地？**  
  已缓存命中的分片会直接以千兆/2.5G 内网速度秒过，不会影响局域网电脑或断点续传扫盘速度。
