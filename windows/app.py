import ctypes
import json
import queue
import threading
import tkinter as tk
from tkinter import messagebox, ttk
import urllib.error
import urllib.parse
import urllib.request

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass

# Steam Dark Theme Palette
BG_TOP = "#171a21"
BG_MAIN = "#1b2838"
BG_CARD = "#2a475e"
BG_PANEL = "#16202d"
BG_INPUT = "#101822"
FG_TEXT = "#c7d5e0"
FG_MUTED = "#8f98a0"
FG_BLUE = "#66c0f4"
FG_GREEN = "#a4d007"
BTN_GREEN = "#5c7e10"
BTN_GREEN_HOVER = "#759e16"
BTN_BLUE = "#2b5c82"
BTN_RED = "#8b2626"

DEFAULT_HOST = "192.168.31.232:18483"


def api_request(host, path, method="GET", payload=None, timeout=8):
    url = f"http://{host}{path}"
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fmt_bytes(b):
    if not b:
        return "0 GB"
    gb = b / (1024 ** 3)
    if gb >= 1024:
        return f"{gb / 1024:.2f} TB"
    return f"{gb:.2f} GB"


class SteamCacheApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Steam NAS 缓存管理器")
        self.root.geometry("1120x740")
        self.root.minsize(960, 640)
        self.root.configure(bg=BG_MAIN)

        self.host_var = tk.StringVar(value=DEFAULT_HOST)
        self.dl_rate_var = tk.StringVar(value="2 MB/s")
        self.cron_enabled_var = tk.BooleanVar(value=True)
        self.cron_rate_var = tk.StringVar(value="1 MB/s")
        self.cron_interval_var = tk.StringVar(value="1 小时")
        self.appid_var = tk.StringVar()
        self.search_var = tk.StringVar()
        self.owned_filter_var = tk.StringVar()

        self.ui_queue = queue.Queue()
        self.last_apps_sig = None
        self.search_results = []
        self.owned_games = []
        self._cron_synced = False
        self.history_points = []
        self.tooltip_win = None

        self._setup_styles()
        self._build_ui()
        self._start_poller()
        self._load_owned_async()
        self.root.after(100, self._process_queue)

    def _setup_styles(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TFrame", background=BG_MAIN)
        style.configure("Card.TFrame", background=BG_CARD)
        style.configure("Panel.TFrame", background=BG_PANEL)
        style.configure(
            "Treeview",
            background=BG_PANEL,
            foreground=FG_TEXT,
            fieldbackground=BG_PANEL,
            borderwidth=0,
            rowheight=28,
            font=("Microsoft YaHei UI", 10),
        )
        style.configure(
            "Treeview.Heading",
            background=BG_TOP,
            foreground=FG_BLUE,
            borderwidth=0,
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        style.map("Treeview", background=[("selected", "#2d4c66")], foreground=[("selected", "#ffffff")])

        style.configure(
            "Steam.Horizontal.TProgressbar",
            troughcolor=BG_INPUT,
            background=FG_BLUE,
            borderwidth=0,
            thickness=14,
        )
        style.configure("TNotebook", background=BG_MAIN, borderwidth=0)
        style.configure(
            "TNotebook.Tab",
            background=BG_TOP,
            foreground=FG_MUTED,
            padding=(14, 6),
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", BG_CARD)],
            foreground=[("selected", "#ffffff")],
        )

    def _btn(self, parent, text, cmd, bg=BTN_BLUE, fg="#ffffff", width=None):
        b = tk.Button(
            parent,
            text=text,
            command=cmd,
            bg=bg,
            fg=fg,
            activebackground=FG_BLUE,
            activeforeground="#000000",
            relief="flat",
            bd=0,
            padx=12,
            pady=5,
            cursor="hand2",
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        if width:
            b.configure(width=width)
        return b

    def _build_ui(self):
        # 1. Top Header Bar
        top = tk.Frame(self.root, bg=BG_TOP, height=54)
        top.pack(fill="x", side="top")
        top.pack_propagate(False)

        tk.Label(
            top, text="STEAM NAS 缓存控制台", bg=BG_TOP, fg="#ffffff",
            font=("Microsoft YaHei UI", 13, "bold")
        ).pack(side="left", padx=16)

        self.conn_label = tk.Label(
            top, text="● 连接中...", bg=BG_TOP, fg=FG_MUTED,
            font=("Microsoft YaHei UI", 9, "bold")
        )
        self.conn_label.pack(side="left", padx=8)

        self.storage_label = tk.Label(
            top, text="缓存: --  |  /vol1 剩余: --", bg=BG_TOP, fg=FG_BLUE,
            font=("Microsoft YaHei UI", 9)
        )
        self.storage_label.pack(side="right", padx=16)

        host_box = tk.Frame(top, bg=BG_TOP)
        host_box.pack(side="right", padx=8)
        tk.Label(host_box, text="NAS:", bg=BG_TOP, fg=FG_MUTED, font=("Microsoft YaHei UI", 9)).pack(side="left")
        tk.Entry(
            host_box, textvariable=self.host_var, width=19, bg=BG_INPUT, fg=FG_TEXT,
            insertbackground=FG_TEXT, relief="flat", font=("Consolas", 9)
        ).pack(side="left", padx=4, ipady=3)

        # 2. Live Download Hero Card
        hero = tk.Frame(self.root, bg=BG_CARD, padx=16, pady=12)
        hero.pack(fill="x", padx=14, pady=(12, 8))

        hero_top = tk.Frame(hero, bg=BG_CARD)
        hero_top.pack(fill="x")

        left_info = tk.Frame(hero_top, bg=BG_CARD)
        left_info.pack(side="left", fill="x", expand=True)

        self.status_badge = tk.Label(
            left_info, text="状态未知", bg=BG_TOP, fg=FG_MUTED,
            font=("Microsoft YaHei UI", 9, "bold"), padx=8, pady=2
        )
        self.status_badge.pack(anchor="w")

        self.cur_game_label = tk.Label(
            left_info, text="等待任务...", bg=BG_CARD, fg="#ffffff",
            font=("Microsoft YaHei UI", 15, "bold")
        )
        self.cur_game_label.pack(anchor="w", pady=(4, 2))

        self.pct_label = tk.Label(
            left_info, text="进度: 0%", bg=BG_CARD, fg=FG_TEXT,
            font=("Microsoft YaHei UI", 10)
        )
        self.pct_label.pack(anchor="w")

        right_speed = tk.Frame(hero_top, bg=BG_CARD)
        right_speed.pack(side="right", padx=(12, 0))

        metrics_row = tk.Frame(right_speed, bg=BG_CARD)
        metrics_row.pack(fill="x", pady=(0, 4))

        m1 = tk.Frame(metrics_row, bg=BG_CARD)
        m1.pack(side="left", padx=(0, 22))
        tk.Label(m1, text="▮▮ 网络", bg=BG_CARD, fg="#1a9fff", font=("Microsoft YaHei UI", 8, "bold")).pack(anchor="w")
        self.net_val_label = tk.Label(m1, text="0.00 MB/s", bg=BG_CARD, fg="#ffffff", font=("Microsoft YaHei UI", 12, "bold"))
        self.net_val_label.pack(anchor="w")

        m2 = tk.Frame(metrics_row, bg=BG_CARD)
        m2.pack(side="left", padx=(0, 22))
        tk.Label(m2, text="▮▮ 峰值", bg=BG_CARD, fg="#1a9fff", font=("Microsoft YaHei UI", 8, "bold")).pack(anchor="w")
        self.peak_val_label = tk.Label(m2, text="0.00 MB/s", bg=BG_CARD, fg="#ffffff", font=("Microsoft YaHei UI", 12, "bold"))
        self.peak_val_label.pack(anchor="w")

        m3 = tk.Frame(metrics_row, bg=BG_CARD)
        m3.pack(side="left")
        tk.Label(m3, text="━ 磁盘使用量", bg=BG_CARD, fg="#55c42e", font=("Microsoft YaHei UI", 8, "bold")).pack(anchor="w")
        self.disk_val_label = tk.Label(m3, text="0.00 MB/s", bg=BG_CARD, fg="#ffffff", font=("Microsoft YaHei UI", 12, "bold"))
        self.disk_val_label.pack(anchor="w")

        self.graph_canvas = tk.Canvas(
            right_speed, width=440, height=76, bg="#0e141b", highlightthickness=1, highlightbackground="#1f2d3d"
        )
        self.graph_canvas.pack()
        self.graph_canvas.bind("<Motion>", self._on_graph_hover)
        self.graph_canvas.bind("<Leave>", self._on_graph_leave)

        self.progress_bar = ttk.Progressbar(
            hero, style="Steam.Horizontal.TProgressbar", maximum=100, mode="determinate"
        )
        self.progress_bar.pack(fill="x", pady=(10, 8))

        # Control Strip
        ctrl = tk.Frame(hero, bg=BG_CARD)
        ctrl.pack(fill="x")

        self._btn(ctrl, "▶ 开始 / 应用限速", self.on_start, bg=BTN_GREEN).pack(side="left", padx=(0, 8))
        self._btn(ctrl, "■ 停止拉取", self.on_stop, bg=BTN_RED).pack(side="left", padx=(0, 16))

        tk.Label(ctrl, text="下载限速:", bg=BG_CARD, fg=FG_TEXT, font=("Microsoft YaHei UI", 9)).pack(side="left")
        dl_cb = ttk.Combobox(
            ctrl, textvariable=self.dl_rate_var, width=9, state="readonly",
            values=["1 MB/s", "2 MB/s", "5 MB/s", "10 MB/s", "不限速"]
        )
        dl_cb.pack(side="left", padx=(4, 18))

        tk.Checkbutton(
            ctrl, text="自动轮询更新", variable=self.cron_enabled_var,
            bg=BG_CARD, fg=FG_TEXT, selectcolor=BG_INPUT, activebackground=BG_CARD,
            activeforeground="#ffffff", font=("Microsoft YaHei UI", 9)
        ).pack(side="left")

        ttk.Combobox(
            ctrl, textvariable=self.cron_interval_var, width=7, state="readonly",
            values=["1 小时", "2 小时", "4 小时", "12 小时", "24 小时"]
        ).pack(side="left", padx=4)

        tk.Label(ctrl, text="轮询限速:", bg=BG_CARD, fg=FG_TEXT, font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(6, 2))
        ttk.Combobox(
            ctrl, textvariable=self.cron_rate_var, width=8, state="readonly",
            values=["1 MB/s", "2 MB/s", "5 MB/s", "不限速"]
        ).pack(side="left", padx=4)

        self._btn(ctrl, "保存轮询设置", self.on_save_cron, bg=BTN_BLUE).pack(side="left", padx=6)

        # 3. Main Split Body (draggable PanedWindow)
        body = tk.PanedWindow(
            self.root, orient="horizontal", bg=BG_MAIN,
            sashwidth=6, sashrelief="flat", bd=0, opaqueresize=True
        )
        body.pack(fill="both", expand=True, padx=14, pady=(0, 12))

        # Left Pane: Download Queue
        left = tk.Frame(body, bg=BG_PANEL, width=580)
        body.add(left, minsize=420, stretch="always")

        lhead = tk.Frame(left, bg=BG_TOP, padx=10, pady=8)
        lhead.pack(fill="x")
        tk.Label(
            lhead, text="缓存下载队列 (已选游戏 · 可拖动中间分隔条)", bg=BG_TOP, fg=FG_BLUE,
            font=("Microsoft YaHei UI", 10, "bold")
        ).pack(side="left")
        self._btn(lhead, "移除选中", self.on_remove_selected, bg=BTN_RED).pack(side="right")
        self._btn(lhead, "⬆ 优先下载", self.on_prioritize_selected, bg=BTN_BLUE).pack(side="right", padx=(0, 6))

        tree_wrap = tk.Frame(left, bg=BG_PANEL)
        tree_wrap.pack(fill="both", expand=True, padx=6, pady=6)
        q_scroll = ttk.Scrollbar(tree_wrap, orient="vertical")
        q_scroll.pack(side="right", fill="y")

        self.queue_tree = ttk.Treeview(
            tree_wrap, columns=("appid", "name", "cached", "status"),
            show="headings", yscrollcommand=q_scroll.set
        )
        q_scroll.configure(command=self.queue_tree.yview)
        self.queue_tree.heading("appid", text="AppID")
        self.queue_tree.heading("name", text="游戏名称")
        self.queue_tree.heading("cached", text="已下载")
        self.queue_tree.heading("status", text="状态")
        self.queue_tree.column("appid", width=92, minwidth=80, anchor="center", stretch=False)
        self.queue_tree.column("name", width=210, minwidth=140, anchor="w", stretch=True)
        self.queue_tree.column("cached", width=95, minwidth=75, anchor="e", stretch=False)
        self.queue_tree.column("status", width=155, minwidth=110, anchor="center", stretch=True)
        self.queue_tree.pack(side="left", fill="both", expand=True)

        self.queue_menu = tk.Menu(self.root, tearoff=0, bg=BG_TOP, fg=FG_TEXT, activebackground=BTN_BLUE, activeforeground="#ffffff")
        self.queue_menu.add_command(label="⬆ 优先下载此游戏", command=self.on_prioritize_selected)
        self.queue_menu.add_command(label="✕ 移除此游戏", command=self.on_remove_selected)
        self.queue_tree.bind("<Button-3>", self._show_queue_menu)

        add_bar = tk.Frame(left, bg=BG_TOP, padx=8, pady=8)
        add_bar.pack(fill="x")
        tk.Label(add_bar, text="按 AppID 添加:", bg=BG_TOP, fg=FG_MUTED, font=("Microsoft YaHei UI", 9)).pack(side="left")
        e_id = tk.Entry(
            add_bar, textvariable=self.appid_var, width=12, bg=BG_INPUT, fg="#ffffff",
            insertbackground="#ffffff", relief="flat", font=("Consolas", 10)
        )
        e_id.pack(side="left", padx=6, ipady=3)
        e_id.bind("<Return>", lambda _e: self.on_add_appid())
        self._btn(add_bar, "+ 添加", self.on_add_appid, bg=BTN_GREEN).pack(side="left")

        # Right Pane: Notebook (Search / Owned / Logs)
        right = tk.Frame(body, bg=BG_PANEL, width=480)
        body.add(right, minsize=360, stretch="always")

        nb = ttk.Notebook(right)
        nb.pack(fill="both", expand=True)

        # Tab 1: Search Steam Store
        tab_search = tk.Frame(nb, bg=BG_PANEL, padx=8, pady=8)
        nb.add(tab_search, text="搜索添加游戏")

        sbar = tk.Frame(tab_search, bg=BG_PANEL)
        sbar.pack(fill="x", pady=(0, 8))
        e_search = tk.Entry(
            sbar, textvariable=self.search_var, bg=BG_INPUT, fg="#ffffff",
            insertbackground="#ffffff", relief="flat", font=("Microsoft YaHei UI", 10)
        )
        e_search.pack(side="left", fill="x", expand=True, ipady=4, padx=(0, 6))
        e_search.bind("<Return>", lambda _e: self.on_search())
        self._btn(sbar, "搜索 Steam 商店", self.on_search, bg=BTN_BLUE).pack(side="left")

        self.search_list = tk.Listbox(
            tab_search, bg=BG_INPUT, fg=FG_TEXT, selectbackground="#2d4c66",
            selectforeground="#ffffff", relief="flat", font=("Microsoft YaHei UI", 10)
        )
        self.search_list.pack(fill="both", expand=True)
        self.search_list.bind("<Double-Button-1>", lambda _e: self.on_add_from_search())
        self._btn(tab_search, "+ 加入下载队列", self.on_add_from_search, bg=BTN_GREEN).pack(anchor="e", pady=(8, 0))

        # Tab 2: Owned Library
        tab_owned = tk.Frame(nb, bg=BG_PANEL, padx=8, pady=8)
        nb.add(tab_owned, text="我的游戏库")

        obar = tk.Frame(tab_owned, bg=BG_PANEL)
        obar.pack(fill="x", pady=(0, 8))
        tk.Label(obar, text="筛选:", bg=BG_PANEL, fg=FG_MUTED, font=("Microsoft YaHei UI", 9)).pack(side="left")
        e_fil = tk.Entry(
            obar, textvariable=self.owned_filter_var, bg=BG_INPUT, fg="#ffffff",
            insertbackground="#ffffff", relief="flat", font=("Microsoft YaHei UI", 10)
        )
        e_fil.pack(side="left", fill="x", expand=True, ipady=4, padx=6)
        e_fil.bind("<KeyRelease>", lambda _e: self._refresh_owned_list())

        self.owned_list = tk.Listbox(
            tab_owned, bg=BG_INPUT, fg=FG_TEXT, selectbackground="#2d4c66",
            selectforeground="#ffffff", relief="flat", font=("Microsoft YaHei UI", 10)
        )
        self.owned_list.pack(fill="both", expand=True)
        self.owned_list.bind("<Double-Button-1>", lambda _e: self.on_add_from_owned())
        self._btn(tab_owned, "匹配 AppID 并加入队列", self.on_add_from_owned, bg=BTN_GREEN).pack(anchor="e", pady=(8, 0))

        # Tab 3: Live Logs
        tab_log = tk.Frame(nb, bg=BG_PANEL, padx=8, pady=8)
        nb.add(tab_log, text="实时日志")
        self.log_text = tk.Text(
            tab_log, bg=BG_INPUT, fg=FG_TEXT, relief="flat",
            font=("Consolas", 9), state="disabled", wrap="word"
        )
        self.log_text.pack(fill="both", expand=True)

    def _parse_rate(self, text):
        if "不限" in text:
            return 0.0
        return float(text.split()[0])

    def _start_poller(self):
        def loop():
            import time
            while True:
                host = self.host_var.get().strip()
                try:
                    st = api_request(host, "/api/status", timeout=5)
                    ap = api_request(host, "/api/apps", timeout=6)
                    self.ui_queue.put(("status", st, ap))
                except Exception as e:
                    self.ui_queue.put(("err", str(e)))
                time.sleep(2)
        threading.Thread(target=loop, daemon=True).start()

    def _load_owned_async(self):
        def job():
            try:
                res = api_request(self.host_var.get().strip(), "/api/owned", timeout=6)
                self.ui_queue.put(("owned", res.get("games", [])))
            except Exception:
                pass
        threading.Thread(target=job, daemon=True).start()

    def _process_queue(self):
        try:
            while True:
                msg = self.ui_queue.get_nowait()
                kind = msg[0]
                if kind == "status":
                    self._apply_status(msg[1], msg[2])
                elif kind == "err":
                    self.conn_label.configure(text="● 未连接", fg="#e05d5d")
                elif kind == "owned":
                    self.owned_games = msg[1]
                    self._refresh_owned_list()
                elif kind == "search":
                    self.search_results = msg[1]
                    self.search_list.delete(0, "end")
                    for item in self.search_results:
                        self.search_list.insert("end", f"[{item['appid']}]  {item['name']}")
                elif kind == "notify":
                    messagebox.showinfo("提示", msg[1])
                elif kind == "warn":
                    messagebox.showwarning("注意", msg[1])
                elif kind == "confirm_force":
                    _, aid, rt, text = msg
                    if messagebox.askyesno("命中缓存库索引", f"{text}\n\n是否仍要强制检查更新？"):
                        host = self.host_var.get().strip()
                        def force_job():
                            try:
                                api_request(host, "/api/control", method="POST", payload={"action": "prioritize", "appid": aid, "rate_mb": rt, "force": True})
                                self.last_apps_sig = None
                            except Exception as e:
                                self.ui_queue.put(("warn", f"强制启动失败: {e}"))
                        self._bg(force_job)
        except queue.Empty:
            pass
        self.root.after(150, self._process_queue)

    def _apply_status(self, st, ap):
        self.conn_label.configure(text="● 已连接 NAS", fg=FG_GREEN)
        self.storage_label.configure(
            text=f"缓存已用: {fmt_bytes(st.get('cache_bytes', 0))}  |  /vol1 剩余: {fmt_bytes(st.get('vol1_free_bytes', 0))}"
        )

        running = st.get("running", False)
        speed = float(st.get("speed_mb", 0.0))
        peak = float(st.get("peak_mb", 0.0))
        disk = float(st.get("disk_mb", 0.0))
        log = st.get("log", {})
        cur_game = log.get("current_game") or ("准备中..." if running else "空闲待机")
        pct = int(log.get("progress", 0))
        w_rate = st.get("worker_rate_mb")

        if running:
            lim_txt = "不限速" if w_rate == 0 else (f"限速 {w_rate:g} MB/s" if w_rate else "运行中")
            self.status_badge.configure(text=f"正在拉取 · {lim_txt}", bg=BTN_GREEN, fg="#ffffff")
        else:
            self.status_badge.configure(text="空闲待机", bg=BG_TOP, fg=FG_MUTED)

        self.cur_game_label.configure(text=cur_game)
        self.pct_label.configure(text=f"当前游戏进度: {pct}%")
        self.progress_bar["value"] = pct
        self.net_val_label.configure(text=f"{speed:.2f} MB/s")
        self.peak_val_label.configure(text=f"{peak:.2f} MB/s")
        self.disk_val_label.configure(text=f"{disk:.2f} MB/s")
        self.history_points = st.get("history_points") or [
            {"ts": "--:--:--", "game": cur_game, "net_mb": v, "disk_mb": 0.0}
            for v in st.get("speed_history", [])
        ]
        self._draw_graph(self.history_points)

        if not self._cron_synced and "cron" in st:
            self._cron_synced = True
            c = st["cron"]
            self.cron_enabled_var.set(bool(c.get("enabled", True)))
            ih = int(c.get("interval_hours", 1))
            self.cron_interval_var.set(f"{ih} 小时")
            rm = float(c.get("rate_mb", 1.0))
            self.cron_rate_var.set("不限速" if rm <= 0 else f"{int(round(rm))} MB/s")

        # Update queue table only if changed
        apps = ap.get("apps", [])
        sig = json.dumps(apps, sort_keys=True)
        if sig != self.last_apps_sig:
            self.last_apps_sig = sig
            sel = self.queue_tree.selection()
            sel_aid = self.queue_tree.item(sel[0], "values")[0] if sel else None
            for row in self.queue_tree.get_children():
                self.queue_tree.delete(row)
            for item in apps:
                iid = self.queue_tree.insert("", "end", values=(
                    item["appid"], item["name"], item.get("cached_text", "0 MB"), item["status"]
                ))
                if sel_aid and str(item["appid"]) == str(sel_aid):
                    self.queue_tree.selection_set(iid)

        # Update log viewer
        lines = log.get("lines", [])
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.insert("end", "\n".join(lines))
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _draw_graph(self, points):
        c = self.graph_canvas
        c.delete("all")
        if not points:
            return
        w, h = 440, 76
        for gy in (19, 38, 57):
            c.create_line(0, gy, w, gy, fill="#1a2533")
        max_val = max(max((max(p.get("net_mb", 0.0), p.get("disk_mb", 0.0)) for p in points), default=0.0), 2.0)
        n = len(points)
        step = w / max(n, 1)
        line_coords = []
        for i, pt in enumerate(points):
            net_v = float(pt.get("net_mb", 0.0))
            disk_v = float(pt.get("disk_mb", 0.0))
            bh = (net_v / max_val) * (h - 10)
            x0 = i * step + 1
            x1 = max(x0 + 1, (i + 1) * step - 1)
            if bh > 0.5:
                c.create_rectangle(x0, h - bh, x1, h, fill="#1a9fff", outline="")
            ly = h - 4 - (disk_v / max_val) * (h - 10)
            line_coords.extend([(x0 + x1) / 2, ly])
        if len(line_coords) >= 4:
            c.create_line(*line_coords, fill="#55c42e", width=2, smooth=True)

    def _on_graph_hover(self, event):
        pts = self.history_points
        if not pts:
            return
        w, h = 440, 76
        idx = min(max(int(event.x / (w / len(pts))), 0), len(pts) - 1)
        pt = pts[idx]
        max_val = max(max((max(p.get("net_mb", 0.0), p.get("disk_mb", 0.0)) for p in pts), default=0.0), 2.0)
        step = w / len(pts)
        cx = (idx + 0.5) * step
        cy = h - 4 - (float(pt.get("disk_mb", 0.0)) / max_val) * (h - 10)
        c = self.graph_canvas
        c.delete("hover_dot")
        c.create_oval(cx - 3.5, cy - 3.5, cx + 3.5, cy + 3.5, fill="#ffffff", outline="#55c42e", width=1.5, tags="hover_dot")

        gname = pt.get("game") or "空闲"
        msg = f"{gname}\n{pt.get('ts', '--:--:--')}\n网络  {pt.get('net_mb', 0.0):.2f} MB/s\n磁盘使用量: {pt.get('disk_mb', 0.0):.2f} MB/s"
        if self.tooltip_win is None or not tk.Toplevel.winfo_exists(self.tooltip_win):
            tw = tk.Toplevel(self.root)
            tw.overrideredirect(True)
            tw.attributes("-topmost", True)
            tw.configure(bg="#3d4450", padx=10, pady=7)
            self.tooltip_label = tk.Label(tw, text=msg, bg="#3d4450", fg="#e6ecf2", justify="left", font=("Microsoft YaHei UI", 9))
            self.tooltip_label.pack()
            self.tooltip_win = tw
        else:
            self.tooltip_label.configure(text=msg)
        self.tooltip_win.geometry(f"+{event.x_root + 14}+{event.y_root - 72}")

    def _on_graph_leave(self, _event):
        self.graph_canvas.delete("hover_dot")
        if self.tooltip_win is not None and tk.Toplevel.winfo_exists(self.tooltip_win):
            self.tooltip_win.destroy()
        self.tooltip_win = None

    def _refresh_owned_list(self):
        q = self.owned_filter_var.get().strip().lower()
        self.owned_list.delete(0, "end")
        for g in self.owned_games:
            if not q or q in g["name"].lower():
                self.owned_list.insert("end", f"{g['index']:>3}. {g['name']}")

    def _bg(self, fn):
        threading.Thread(target=fn, daemon=True).start()

    def on_start(self):
        rate = self._parse_rate(self.dl_rate_var.get())
        host = self.host_var.get().strip()
        def job():
            try:
                api_request(host, "/api/control", method="POST", payload={"action": "start", "rate_mb": rate})
            except Exception as e:
                self.ui_queue.put(("warn", f"启动失败: {e}"))
        self._bg(job)

    def on_stop(self):
        host = self.host_var.get().strip()
        def job():
            try:
                api_request(host, "/api/control", method="POST", payload={"action": "stop"})
            except Exception as e:
                self.ui_queue.put(("warn", f"停止失败: {e}"))
        self._bg(job)

    def on_save_cron(self):
        enabled = self.cron_enabled_var.get()
        interval = int(self.cron_interval_var.get().split()[0])
        rate = self._parse_rate(self.cron_rate_var.get())
        host = self.host_var.get().strip()
        def job():
            try:
                api_request(
                    host, "/api/control", method="POST",
                    payload={"action": "set_cron", "enabled": enabled, "interval_hours": interval, "rate_mb": rate}
                )
                self.ui_queue.put(("notify", "定时轮询设置已保存！"))
            except Exception as e:
                self.ui_queue.put(("warn", f"保存失败: {e}"))
        self._bg(job)

    def on_add_appid(self):
        raw = self.appid_var.get().strip()
        if not raw.isdigit():
            messagebox.showwarning("注意", "请输入纯数字 Steam AppID（例如 413150）")
            return
        self.appid_var.set("")
        self._add_app(int(raw), None)

    def _add_app(self, appid, name):
        host = self.host_var.get().strip()
        def job():
            try:
                res = api_request(host, "/api/apps/add", method="POST", payload={"appid": appid, "name": name})
                if res.get("already_in_queue"):
                    self.ui_queue.put(("notify", res.get("message", "该游戏已在下载队列中")))
                else:
                    self.last_apps_sig = None
            except Exception as e:
                self.ui_queue.put(("warn", f"添加失败: {e}"))
        self._bg(job)

    def _show_queue_menu(self, event):
        row = self.queue_tree.identify_row(event.y)
        if row:
            self.queue_tree.selection_set(row)
            self.queue_menu.tk_popup(event.x_root, event.y_root)

    def on_prioritize_selected(self):
        sel = self.queue_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先在左侧队列中选中要优先下载的游戏")
            return
        appid = int(self.queue_tree.item(sel[0], "values")[0])
        rate = self._parse_rate(self.dl_rate_var.get())
        host = self.host_var.get().strip()
        def job():
            try:
                res = api_request(host, "/api/control", method="POST", payload={"action": "prioritize", "appid": appid, "rate_mb": rate})
                if res.get("already_cached"):
                    self.ui_queue.put(("confirm_force", appid, rate, res.get("message", "该游戏已命中缓存库索引，是否强制重拉？")))
                else:
                    self.last_apps_sig = None
            except Exception as e:
                self.ui_queue.put(("warn", f"优先下载启动失败: {e}"))
        self._bg(job)

    def on_remove_selected(self):
        sel = self.queue_tree.selection()
        if not sel:
            return
        appid = int(self.queue_tree.item(sel[0], "values")[0])
        host = self.host_var.get().strip()
        def job():
            try:
                api_request(host, "/api/apps/remove", method="POST", payload={"appid": appid})
                self.last_apps_sig = None
            except Exception as e:
                self.ui_queue.put(("warn", f"移除失败: {e}"))
        self._bg(job)

    def on_search(self):
        q = self.search_var.get().strip()
        if not q:
            return
        host = self.host_var.get().strip()
        def job():
            try:
                res = api_request(host, f"/api/search?q={urllib.parse.quote(q)}", timeout=10)
                self.ui_queue.put(("search", res.get("results", [])))
            except Exception as e:
                self.ui_queue.put(("warn", f"搜索失败: {e}"))
        self._bg(job)

    def on_add_from_search(self):
        sel = self.search_list.curselection()
        if not sel:
            return
        item = self.search_results[sel[0]]
        self._add_app(int(item["appid"]), item["name"])

    def on_add_from_owned(self):
        sel = self.owned_list.curselection()
        if not sel:
            return
        line = self.owned_list.get(sel[0])
        name = line.split(".", 1)[1].strip()
        host = self.host_var.get().strip()
        def job():
            try:
                res = api_request(host, f"/api/search?q={urllib.parse.quote(name)}", timeout=10)
                results = res.get("results", [])
                if not results:
                    self.ui_queue.put(("warn", f"未在 Steam 商店匹配到 {name}，请用 AppID 手动添加"))
                    return
                best = results[0]
                api_request(host, "/api/apps/add", method="POST", payload={"appid": int(best["appid"]), "name": best["name"]})
                self.last_apps_sig = None
                self.ui_queue.put(("notify", f"已加入队列: [{best['appid']}] {best['name']}"))
            except Exception as e:
                self.ui_queue.put(("warn", f"添加失败: {e}"))
        self._bg(job)


if __name__ == "__main__":
    root = tk.Tk()
    SteamCacheApp(root)
    root.mainloop()
