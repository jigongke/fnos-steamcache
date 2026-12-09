# Steam 缓存库 All-in-One (`fnos-steamcache-aio` v2.0.0)

面向飞牛 fnOS 用户的**开箱即用一体包**：将 Lancache + Steam-Only DNS + SteamPrefill + 定时调度 + Web 控制台全部整合进单个 `.fpk`，**全程无需 SSH**，零硬编码路径与网段。

## 新用户开箱使用流程（3 步）
1. **安装 FPK**：在飞牛桌面「应用中心 → 设置 → 手动安装应用」上传 `steamcache-aio-2.0.0.fpk`。
2. **一键部署缓存环境**：打开「Steam 缓存库」→ 点击右上角 **「⚙ 待部署 / 环境配置」**（已自动探测网卡、子网与网关）→ 确认缓存目录和空闲 IP → 点击 **「🚀 保存并一键部署」**（自动拉起 Lancache、Steam-Only DNS 并初始化 SteamPrefill 运行环境）。
3. **浏览器内登录 Steam**：点击右上角 **「🔑 Steam 登录」** → 启动交互式登录，依次输入 Steam 账号、密码与 Steam Guard 验证码即可完成绑定，随后搜索游戏加入队列即可开始预热。

## 存储介质建议
- **纯机械硬盘**：Steam 命中速度约 40–70 MB/s（随机 1 MB 小文件寻道受限）。
- **机械盘 + SSD 缓存 / 纯固态（推荐）**：可稳定跑满千兆 / 2.5G 内网（100–250+ MB/s）。
