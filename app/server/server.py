#!/usr/bin/env python3
"""fnOS Steam Cache All-in-One Backend (v2.0.0) - Zero hardcoding, built-in scheduler & PTY Steam login."""
import argparse
import ipaddress
import json
import os
import pty
import re
import select
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import ThreadingMixIn

APP_DEST = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG_VAR = os.environ.get("TRIM_PKGVAR", os.path.join(APP_DEST, "var"))
WWW_DIR = os.path.join(APP_DEST, "www")
SCRIPTS_DIR = os.path.join(APP_DEST, "scripts")
DOCKER_DIR = os.path.join(APP_DEST, "docker")
PREFILL_VER = "3.7.2"

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07")
STATE_LOCK = threading.Lock()
SPEED_HISTORY = [0.0] * 60
CURRENT_SPEED_MB = 0.0
PEAK_SPEED_MB = 0.0
CURRENT_DISK_MB = 0.0
HISTORY_POINTS = [{"ts": "--:--:--", "game": "", "net_mb": 0.0, "disk_mb": 0.0} for _ in range(60)]
CACHE_BYTES = 0
VOL_FREE_BYTES = 0
WORKER_RUNNING = False
ACTIVE_RATE_MB = None
CACHE_INDEX = {"completed_appids": [], "depots_done": [], "depot_bytes": {}}
ACCESS_LOG_INODE = None
ACCESS_LOG_OFFSET = 0
SEEN_CHUNKS = set()
DEPOT_BYTES_MEM = {}
LAST_DU_TS = 0.0
_TOTALS_CACHE = {"sig": None, "data": {}}
LAST_CRON_RUN = 0.0

DEPLOY_LOCK = threading.Lock()
DEPLOY_STATE = {"running": False, "ok": None, "lines": []}

LOGIN_LOCK = threading.Lock()
LOGIN_SESSION = {"proc": None, "master_fd": None, "running": False, "output": "", "done": False}


def detect_host_network():
    nic = "enp2s0-ovs"
    host_ip = "192.168.1.100"
    gateway = "192.168.1.1"
    subnet = "192.168.1.0/24"
    try:
        r = subprocess.run(["ip", "route", "show", "default"], capture_output=True, text=True, timeout=3)
        m = re.search(r"default via (\S+) dev (\S+)", r.stdout)
        if m:
            gateway = m.group(1)
            nic = m.group(2)
        r2 = subprocess.run(["ip", "-4", "-o", "addr", "show", "dev", nic], capture_output=True, text=True, timeout=3)
        m2 = re.search(r"inet (\d+\.\d+\.\d+\.\d+)/(\d+)", r2.stdout)
        if m2:
            host_ip = m2.group(1)
            prefix = int(m2.group(2))
            net = ipaddress.IPv4Network(f"{host_ip}/{prefix}", strict=False)
            subnet = str(net)
    except Exception:
        pass
    parts = host_ip.split(".")
    base = ".".join(parts[:3]) if len(parts) == 4 else "192.168.1"
    return {
        "nic": nic,
        "host_ip": host_ip,
        "gateway": gateway,
        "subnet": subnet,
        "ip_range": f"{base}.232/29",
        "cache_ip": f"{base}.233",
        "dns_ip": f"{base}.234",
        "worker_ip": f"{base}.235",
        "verify_ip": f"{base}.237",
    }


def settings_file():
    return os.path.join(PKG_VAR, "settings.json")


def load_settings():
    os.makedirs(PKG_VAR, exist_ok=True)
    net = detect_host_network()
    defaults = {
        "data_dir": os.path.join(PKG_VAR, "data"),
        "nic": net["nic"],
        "host_ip": net["host_ip"],
        "gateway": net["gateway"],
        "subnet": net["subnet"],
        "ip_range": net["ip_range"],
        "cache_ip": net["cache_ip"],
        "dns_ip": net["dns_ip"],
        "worker_ip": net["worker_ip"],
        "verify_ip": net["verify_ip"],
        "upstream_dns": "223.5.5.5;119.29.29.29",
        "cache_disk_size": "1500g",
        "proxy_url": "",
        "cron_enabled": False,
        "cron_interval_hours": 6,
        "cron_rate_mb": 2.0,
    }
    p = settings_file()
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                saved = json.load(f)
                if isinstance(saved, dict):
                    defaults.update(saved)
        except Exception:
            pass
    return defaults


def save_settings(cfg):
    os.makedirs(PKG_VAR, exist_ok=True)
    p = settings_file()
    tmp = f"{p}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)


def paths():
    cfg = load_settings()
    data_dir = cfg["data_dir"]
    sp_base = os.path.join(data_dir, "steamprefill")
    sp_app = os.path.join(sp_base, f"SteamPrefill-{PREFILL_VER}-linux-x64")
    lc_base = os.path.join(data_dir, "lancache")
    return {
        "cfg": cfg,
        "data_dir": data_dir,
        "sp_base": sp_base,
        "sp_bin": os.path.join(sp_app, "SteamPrefill"),
        "apps_file": os.path.join(sp_app, "Config", "selectedAppsToPrefill.json"),
        "depots_file": os.path.join(sp_app, "Config", "successfullyDownloadedDepots.json"),
        "account_file": os.path.join(sp_app, "Config", "account.config"),
        "app_log": os.path.join(sp_app, "app.log"),
        "queue_file": os.path.join(sp_base, "queue_apps.json"),
        "names_file": os.path.join(sp_base, "app_names.json"),
        "index_file": os.path.join(sp_base, "cache_index.json"),
        "totals_file": os.path.join(sp_base, "app_totals.json"),
        "log_file": os.path.join(sp_base, "prefill.log"),
        "verify_log": os.path.join(sp_base, "verify.log"),
        "verify_state": os.path.join(sp_base, "verify_state.json"),
        "lc_base": lc_base,
        "compose_file": os.path.join(lc_base, "docker-compose.yml"),
        "cache_dir": os.path.join(lc_base, "cache"),
        "access_log": os.path.join(lc_base, "logs", "access.log"),
        "pack_dir": os.path.join(data_dir, "packcache"),
        "lock_file": os.path.join(PKG_VAR, "steamprefill.lock"),
        "verify_lock": os.path.join(PKG_VAR, "steamprefill-verify.lock"),
    }


def script_env(cfg, extra=None):
    env = os.environ.copy()
    env.update({
        "SC_DATA_DIR": cfg["data_dir"],
        "SC_NET_NAME": "lancache_macvlan",
        "SC_CACHE_IP": cfg["cache_ip"],
        "SC_DNS_IP": cfg["dns_ip"],
        "SC_WORKER_IP": cfg["worker_ip"],
        "SC_VERIFY_IP": cfg["verify_ip"],
        "SC_PROXY_URL": cfg.get("proxy_url", ""),
    })
    if extra:
        env.update(extra)
    return env


def _read_id_list(path):
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            return [int(x) for x in json.load(f) if str(x).isdigit()]
    except Exception:
        return []


def _write_id_list(path, appids):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(appids, f)
    os.replace(tmp, path)


def load_queue_apps():
    P = paths()
    if os.path.exists(P["queue_file"]):
        return _read_id_list(P["queue_file"])
    apps = _read_id_list(P["apps_file"])
    if apps:
        _write_id_list(P["queue_file"], apps)
    return apps


def save_queue_apps(appids, sync_cfg=True):
    P = paths()
    _write_id_list(P["queue_file"], appids)
    if sync_cfg:
        _write_id_list(P["apps_file"], appids)


def is_priority_stage1():
    P = paths()
    res = subprocess.run(["pgrep", "-f", "run-priority.sh"], capture_output=True, text=True)
    return res.returncode == 0 and len(_read_id_list(P["apps_file"])) == 1 and len(load_queue_apps()) > 1


def load_names():
    P = paths()
    if os.path.exists(P["names_file"]):
        try:
            with open(P["names_file"], "r", encoding="utf-8") as f:
                d = json.load(f)
                if isinstance(d, dict):
                    return {str(k): str(v) for k, v in d.items()}
        except Exception:
            pass
    return {}


def save_names(names):
    P = paths()
    os.makedirs(os.path.dirname(P["names_file"]), exist_ok=True)
    tmp = f"{P['names_file']}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(names, f, ensure_ascii=False, indent=2)
    os.replace(tmp, P["names_file"])


def _norm_game_name(s):
    s = re.sub(r"\s*\([^)]*\)\s*$", "", str(s or ""))
    s = s.replace("™", "").replace("®", "")
    return re.sub(r"\s+", " ", s).strip().lower()


def load_app_totals():
    P = paths()
    sig = None
    if os.path.exists(P["app_log"]):
        try:
            st = os.stat(P["app_log"])
            sig = (st.st_mtime, st.st_size)
        except Exception:
            sig = None
    if _TOTALS_CACHE["sig"] is not None and _TOTALS_CACHE["sig"] == sig and _TOTALS_CACHE["data"]:
        return dict(_TOTALS_CACHE["data"])
    totals = {}
    if os.path.exists(P["totals_file"]):
        try:
            with open(P["totals_file"], "r", encoding="utf-8") as f:
                d = json.load(f)
                if isinstance(d, dict):
                    totals.update({str(k): float(v) for k, v in d.items()})
        except Exception:
            pass
    if sig is not None:
        cur = ""
        try:
            with open(P["app_log"], "r", encoding="utf-8", errors="replace") as f:
                for ln in f:
                    m = re.search(r"Starting\s+(.+)$", ln)
                    if m:
                        cand = m.group(1).strip()
                        if not cand.lower().startswith("login"):
                            cur = _norm_game_name(cand)
                        continue
                    m2 = re.search(r"Downloading\s+([0-9.]+)\s*(GiB|MiB|KiB|GB|MB|KB)\s+from\s+\d+\s+chunks", ln)
                    if m2 and cur:
                        val = float(m2.group(1))
                        unit = m2.group(2)
                        mb = val * 1024.0 if unit in ("GiB", "GB") else (val / 1024.0 if unit in ("KiB", "KB") else val)
                        totals[cur] = round(mb, 2)
        except Exception:
            pass
        try:
            os.makedirs(os.path.dirname(P["totals_file"]), exist_ok=True)
            tmp = f"{P['totals_file']}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(totals, f, ensure_ascii=False)
            os.replace(tmp, P["totals_file"])
        except Exception:
            pass
    _TOTALS_CACHE["sig"] = sig
    _TOTALS_CACHE["data"] = dict(totals)
    return totals


def match_total_mb(name, totals_map):
    n = _norm_game_name(name)
    if not n:
        return 0.0
    if n in totals_map:
        return float(totals_map[n])
    for k, v in totals_map.items():
        if k and (k in n or n.startswith(k[:8])):
            return float(v)
    return 0.0


def fmt_size(mb):
    if mb >= 1024:
        return f"{mb/1024:.2f} GB"
    if mb >= 1:
        return f"{int(mb)} MB"
    return "0 MB"


def fmt_size_pair(total_mb, downloaded_mb):
    if total_mb >= 1:
        if total_mb >= 1024 and downloaded_mb >= 1024:
            return f"{total_mb/1024:.2f} / {downloaded_mb/1024:.2f} GB"
        return f"{fmt_size(total_mb)} / {fmt_size(downloaded_mb)}"
    return f"-- / {fmt_size(downloaded_mb)}"


def proxy_get_json(url, timeout=8):
    cfg = load_settings()
    proxy = cfg.get("proxy_url", "").strip()
    if proxy:
        try:
            res = subprocess.run(
                ["curl", "-fsS", "--connect-timeout", "3", "-m", str(min(6, timeout)), "-x", proxy, url],
                capture_output=True, text=True, timeout=min(7, timeout + 1)
            )
            if res.returncode == 0 and res.stdout.strip():
                return json.loads(res.stdout)
        except Exception:
            pass
    try:
        res = subprocess.run(
            ["docker", "exec", "lancache-monolithic", "curl", "-fsS", "--connect-timeout", "2", "-m", "3", url],
            capture_output=True, text=True, timeout=4
        )
        if res.returncode == 0 and res.stdout.strip():
            return json.loads(res.stdout)
    except Exception:
        pass
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=min(5, timeout)) as resp:
        return json.loads(resp.read().decode("utf-8"))


def resolve_app_name(appid, names_cache):
    key = str(appid)
    if key in names_cache and names_cache[key]:
        return names_cache[key]
    try:
        data = proxy_get_json(f"https://store.steampowered.com/api/appdetails?appids={appid}&l=schinese", timeout=6)
        entry = data.get(key, {})
        if entry.get("success") and entry.get("data", {}).get("name"):
            names_cache[key] = entry["data"]["name"]
            save_names(names_cache)
            return names_cache[key]
    except Exception:
        pass
    return f"App {appid}"


def parse_log_file(log_path):
    if not os.path.exists(log_path):
        return {"current_game": "", "progress": 0, "completed": [], "lines": []}
    try:
        with open(log_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            sz = f.tell()
            f.seek(max(0, sz - 65536))
            raw = f.read().decode("utf-8", errors="replace")
    except Exception:
        return {"current_game": "", "progress": 0, "completed": [], "lines": []}
    raw = ANSI_RE.sub("", raw).replace("\r", "\n")
    raw_lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    dedup = []
    for ln in raw_lines:
        if dedup and ln.startswith("Downloading..:") and dedup[-1].startswith("Downloading..:"):
            dedup[-1] = ln
        elif not dedup or ln != dedup[-1]:
            dedup.append(ln)
    current_game, progress, completed = "", 0, []
    for ln in dedup:
        m = re.search(r"Starting\s+(.+)$", ln)
        if m:
            cand = m.group(1).strip()
            if not cand.lower().startswith("login"):
                current_game = cand
                progress = 0
        m2 = re.search(r"Downloading\.\.:\s*(\d+)%", ln)
        if m2:
            progress = int(m2.group(1))
        if ("Up to date!" in ln or "Prefill complete!" in ln or "Downloading..: 100%" in ln) and current_game:
            if current_game not in completed:
                completed.append(current_game)
    return {"current_game": current_game, "progress": progress, "completed": completed, "lines": dedup[-60:]}


def load_cache_index():
    P = paths()
    if os.path.exists(P["index_file"]):
        try:
            with open(P["index_file"], "r", encoding="utf-8") as f:
                d = json.load(f)
                if isinstance(d, dict):
                    return {
                        "completed_appids": [int(x) for x in d.get("completed_appids", [])],
                        "depots_done": [int(x) for x in d.get("depots_done", [])],
                        "depot_bytes": {str(k): int(v) for k, v in d.get("depot_bytes", {}).items()},
                    }
        except Exception:
            pass
    return {"completed_appids": [], "depots_done": [], "depot_bytes": {}}


def save_cache_index(idx):
    P = paths()
    os.makedirs(os.path.dirname(P["index_file"]), exist_ok=True)
    tmp = f"{P['index_file']}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(idx, f, ensure_ascii=False)
    os.replace(tmp, P["index_file"])


def refresh_cache_index():
    global CACHE_INDEX, ACCESS_LOG_INODE, ACCESS_LOG_OFFSET, CACHE_BYTES
    P = paths()
    idx = load_cache_index()
    saved_depot_bytes = dict(idx.get("depot_bytes", {}))
    completed = set(idx.get("completed_appids", []))
    depots_done = set(idx.get("depots_done", []))
    if os.path.exists(P["depots_file"]):
        try:
            with open(P["depots_file"], "r", encoding="utf-8") as f:
                for k in json.load(f).keys():
                    if str(k).isdigit():
                        depots_done.add(int(k))
        except Exception:
            pass
    if os.path.exists(P["access_log"]):
        try:
            st = os.stat(P["access_log"])
            if ACCESS_LOG_INODE != st.st_ino or st.st_size < ACCESS_LOG_OFFSET:
                ACCESS_LOG_INODE = st.st_ino
                ACCESS_LOG_OFFSET = 0
                SEEN_CHUNKS.clear()
                DEPOT_BYTES_MEM.clear()
            if st.st_size > ACCESS_LOG_OFFSET:
                pat = re.compile(r'"GET /depot/(\d+)/chunk/([0-9a-fA-F]+)(?:\?[^"]*)?\s+HTTP/[^"]+"\s+200\s+(\d+)')
                with open(P["access_log"], "r", encoding="utf-8", errors="replace") as f:
                    f.seek(ACCESS_LOG_OFFSET)
                    for ln in f:
                        m = pat.search(ln)
                        if m:
                            key = (m.group(1), m.group(2))
                            if key not in SEEN_CHUNKS:
                                SEEN_CHUNKS.add(key)
                                DEPOT_BYTES_MEM[m.group(1)] = DEPOT_BYTES_MEM.get(m.group(1), 0) + int(m.group(3))
                    ACCESS_LOG_OFFSET = f.tell()
        except Exception:
            pass
    depot_bytes = dict(saved_depot_bytes)
    for k, v in DEPOT_BYTES_MEM.items():
        if v > depot_bytes.get(k, 0):
            depot_bytes[k] = v
    if os.path.isdir(P["pack_dir"]):
        try:
            for fn in os.listdir(P["pack_dir"]):
                pm = re.match(r"^depot_(\d+)\.pack$", fn)
                if pm:
                    psz = os.path.getsize(os.path.join(P["pack_dir"], fn))
                    if psz > depot_bytes.get(pm.group(1), 0):
                        depot_bytes[pm.group(1)] = psz
        except Exception:
            pass
    est_bytes = sum(depot_bytes.values())
    if est_bytes > CACHE_BYTES:
        CACHE_BYTES = est_bytes
    log_info = parse_log_file(P["log_file"])
    if log_info["completed"]:
        names_cache = load_names()
        for aid in load_queue_apps():
            nm = names_cache.get(str(aid), "").lower()
            for comp in log_info["completed"]:
                if comp.lower() in nm or nm.startswith(comp.lower()[:8]):
                    completed.add(aid)
    new_idx = {"completed_appids": sorted(completed), "depots_done": sorted(depots_done), "depot_bytes": depot_bytes}
    save_cache_index(new_idx)
    with STATE_LOCK:
        CACHE_INDEX = new_idx


def get_app_cache_info(appid, idx):
    completed = set(idx.get("completed_appids", []))
    depots_done = set(idx.get("depots_done", []))
    depot_bytes = idx.get("depot_bytes", {})
    total_b = 0
    done = appid in completed
    for d in range(appid, appid + 10):
        if d in depots_done:
            done = True
        total_b += int(depot_bytes.get(str(d), 0))
    return {"cached_complete": done, "cached_mb": round(total_b / (1024 * 1024), 1)}


def apply_live_rate(rate_mb):
    global ACTIVE_RATE_MB
    ACTIVE_RATE_MB = rate_mb
    if rate_mb <= 0:
        subprocess.run(["docker", "exec", "lancache-monolithic", "bash", "-c", "rm -f /etc/nginx/conf.d/99_prefill_rate.conf && nginx -s reload"], capture_output=True, timeout=5)
        return
    per_conn_kb = max(16, int(round(rate_mb * 1024 / 32)))
    cmd = f"echo 'proxy_limit_rate {per_conn_kb}k;' > /etc/nginx/conf.d/99_prefill_rate.conf && nginx -t >/dev/null 2>&1 && nginx -s reload"
    subprocess.run(["docker", "exec", "lancache-monolithic", "bash", "-c", cmd], capture_output=True, timeout=5)


def stop_workers():
    global ACTIVE_RATE_MB
    ACTIVE_RATE_MB = None
    subprocess.run(["pkill", "-f", "run-priority.sh"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["pkill", "-f", "run-prefill.sh"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["docker", "rm", "-f", "steamprefill-worker"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["docker", "exec", "lancache-monolithic", "bash", "-c", "rm -f /etc/nginx/conf.d/99_prefill_rate.conf && nginx -s reload"], capture_output=True, timeout=5)
    P = paths()
    if os.path.exists(P["queue_file"]):
        os.makedirs(os.path.dirname(P["apps_file"]), exist_ok=True)
        shutil.copyfile(P["queue_file"], P["apps_file"])


def is_verify_running():
    try:
        ps = subprocess.run(["docker", "ps", "--filter", "name=^steamprefill-verify$", "--format", "{{.Names}}"], capture_output=True, text=True, timeout=3)
        return "steamprefill-verify" in ps.stdout.strip().splitlines()
    except Exception:
        return False


def stop_verify_worker():
    subprocess.run(["pkill", "-f", "run-verify.sh"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["docker", "rm", "-f", "steamprefill-verify"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def read_verify_state():
    P = paths()
    if os.path.exists(P["verify_state"]):
        try:
            with open(P["verify_state"], "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"appid": 0, "name": "", "mode": "incremental"}


def write_verify_state(data):
    P = paths()
    os.makedirs(os.path.dirname(P["verify_state"]), exist_ok=True)
    tmp = f"{P['verify_state']}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, P["verify_state"])


def render_compose(cfg):
    up_space = cfg["upstream_dns"].replace(";", " ")
    up_semi = cfg["upstream_dns"].replace(" ", ";")
    return f"""services:
  lancache:
    image: lancachenet/monolithic:latest
    container_name: lancache-monolithic
    restart: unless-stopped
    environment:
      - CACHE_DISK_SIZE={cfg['cache_disk_size']}
      - CACHE_INDEX_SIZE=200m
      - CACHE_MAX_AGE=3650d
      - MIN_FREE_DISK=50g
      - UPSTREAM_DNS={up_space}
      - TZ=Asia/Shanghai
    volumes:
      - ./cache:/data/cache
      - ./logs:/data/logs
    networks:
      lancache_net:
        ipv4_address: {cfg['cache_ip']}
    logging:
      driver: json-file
      options:
        max-size: "10m"
        max-file: "3"

  dns:
    image: lancachenet/lancache-dns:latest
    container_name: lancache-dns
    restart: unless-stopped
    environment:
      - USE_GENERIC_CACHE=false
      - STEAMCACHE_IP={cfg['cache_ip']}
      - UPSTREAM_DNS={up_semi}
      - TZ=Asia/Shanghai
    networks:
      lancache_net:
        ipv4_address: {cfg['dns_ip']}
    logging:
      driver: json-file
      options:
        max-size: "10m"
        max-file: "3"

networks:
  lancache_net:
    name: lancache_macvlan
    driver: macvlan
    driver_opts:
      parent: {cfg['nic']}
    ipam:
      config:
        - subnet: {cfg['subnet']}
          gateway: {cfg['gateway']}
          ip_range: {cfg['ip_range']}
          aux_addresses:
            nas_host: {cfg['host_ip']}
"""


def get_stack_status():
    P = paths()
    containers = {}
    try:
        r = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}|{{.Status}}"], capture_output=True, text=True, timeout=4)
        for ln in r.stdout.splitlines():
            if "|" in ln:
                nm, st = ln.split("|", 1)
                containers[nm] = st
    except Exception:
        pass
    img_ok = subprocess.run(["docker", "image", "inspect", "steamprefill-runtime:local"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    with DEPLOY_LOCK:
        dep = {"running": DEPLOY_STATE["running"], "ok": DEPLOY_STATE["ok"], "lines": list(DEPLOY_STATE["lines"][-40:])}
    return {
        "lancache_up": containers.get("lancache-monolithic", "").startswith("Up"),
        "dns_up": containers.get("lancache-dns", "").startswith("Up"),
        "prefill_bin": os.path.exists(P["sp_bin"]),
        "prefill_img": img_ok,
        "logged_in": os.path.exists(P["account_file"]),
        "deploy": dep,
    }


def deploy_stack_bg():
    with DEPLOY_LOCK:
        if DEPLOY_STATE["running"]:
            return
        DEPLOY_STATE["running"] = True
        DEPLOY_STATE["ok"] = None
        DEPLOY_STATE["lines"] = ["[DEPLOY] 开始初始化 Steam 缓存库一体环境..."]

    def _log(msg):
        with DEPLOY_LOCK:
            DEPLOY_STATE["lines"].append(msg)

    def _run():
        try:
            P = paths()
            cfg = P["cfg"]
            os.makedirs(P["lc_base"], exist_ok=True)
            os.makedirs(P["cache_dir"], exist_ok=True)
            os.makedirs(os.path.dirname(P["access_log"]), exist_ok=True)
            os.makedirs(P["sp_base"], exist_ok=True)
            with open(P["compose_file"], "w", encoding="utf-8") as f:
                f.write(render_compose(cfg))
            _log(f"[DEPLOY] 已生成 {P['compose_file']}")
            p1 = subprocess.Popen(
                ["docker", "compose", "-f", P["compose_file"], "up", "-d"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
            )
            for ln in p1.stdout:
                _log(ln.rstrip())
            rc1 = p1.wait()
            if rc1 != 0:
                raise RuntimeError(f"docker compose up 失败 (exit {rc1})")
            _log("[DEPLOY] Lancache 与 Steam-Only DNS 启动完成")

            ensure_sh = os.path.join(SCRIPTS_DIR, "ensure-prefill.sh")
            p2 = subprocess.Popen(
                ["bash", ensure_sh, cfg["data_dir"], DOCKER_DIR, cfg.get("proxy_url", "")],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
            )
            for ln in p2.stdout:
                _log(ln.rstrip())
            rc2 = p2.wait()
            if rc2 != 0:
                raise RuntimeError(f"SteamPrefill 初始化失败 (exit {rc2})")
            _log("[DEPLOY] 全部组件初始化完成！现在可以点击「🔑 Steam 登录」完成账号绑定。")
            with DEPLOY_LOCK:
                DEPLOY_STATE["ok"] = True
        except Exception as e:
            _log(f"[ERROR] {e}")
            with DEPLOY_LOCK:
                DEPLOY_STATE["ok"] = False
        finally:
            with DEPLOY_LOCK:
                DEPLOY_STATE["running"] = False

    threading.Thread(target=_run, daemon=True).start()


def stop_login_session():
    with LOGIN_LOCK:
        proc = LOGIN_SESSION["proc"]
        fd = LOGIN_SESSION["master_fd"]
        LOGIN_SESSION["proc"] = None
        LOGIN_SESSION["master_fd"] = None
        LOGIN_SESSION["running"] = False
    if proc:
        try:
            proc.terminate()
        except Exception:
            pass
    if fd is not None:
        try:
            os.close(fd)
        except Exception:
            pass
    subprocess.run(["docker", "rm", "-f", "steamprefill-login"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def start_login_session():
    stop_login_session()
    P = paths()
    cfg = P["cfg"]
    if not os.path.exists(P["sp_bin"]):
        return False, "请先点击「⚙ 环境配置」完成一键部署"
    master_fd, slave_fd = pty.openpty()
    proxy_args = []
    if cfg.get("proxy_url"):
        proxy_args += ["-e", f"HTTP_PROXY={cfg['proxy_url']}", "-e", f"HTTPS_PROXY={cfg['proxy_url']}"]
    cmd = [
        "docker", "run", "--rm", "-it",
        "--name", "steamprefill-login",
        "--network", "lancache_macvlan",
        "--ip", cfg["verify_ip"],
        "--dns", cfg["dns_ip"],
        "-e", "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1",
        *proxy_args,
        "-e", f"NO_PROXY={cfg['cache_ip']},{cfg['dns_ip']},127.0.0.1,localhost,lancache.steamcontent.com,.lancache.net",
        "-v", f"{P['sp_base']}:/steamprefill",
        "-w", f"/steamprefill/SteamPrefill-{PREFILL_VER}-linux-x64",
        "steamprefill-runtime:local",
        "./SteamPrefill", "select-apps", "--no-ansi",
    ]
    proc = subprocess.Popen(cmd, stdin=slave_fd, stdout=slave_fd, stderr=slave_fd, close_fds=True)
    os.close(slave_fd)
    with LOGIN_LOCK:
        LOGIN_SESSION["proc"] = proc
        LOGIN_SESSION["master_fd"] = master_fd
        LOGIN_SESSION["running"] = True
        LOGIN_SESSION["done"] = False
        LOGIN_SESSION["output"] = "[LOGIN] 正在启动 Steam 交互式登录...\n"

    def _reader():
        try:
            while True:
                r, _, _ = select.select([master_fd], [], [], 0.5)
                if r:
                    try:
                        chunk = os.read(master_fd, 4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    txt = ANSI_RE.sub("", chunk.decode("utf-8", errors="replace")).replace("\r", "")
                    with LOGIN_LOCK:
                        LOGIN_SESSION["output"] = (LOGIN_SESSION["output"] + txt)[-16000:]
                        if "Select apps" in txt or "Logged into Steam" in txt:
                            LOGIN_SESSION["done"] = True
                if proc.poll() is not None:
                    break
        finally:
            with LOGIN_LOCK:
                LOGIN_SESSION["running"] = False
            try:
                os.close(master_fd)
            except Exception:
                pass

    threading.Thread(target=_reader, daemon=True).start()
    return True, "started"


def get_worker_rx_bytes():
    res = subprocess.run(["docker", "exec", "steamprefill-worker", "cat", "/sys/class/net/eth0/statistics/rx_bytes"], capture_output=True, text=True, timeout=3)
    return int(res.stdout.strip()) if res.returncode == 0 else None


def read_disk_write_bytes():
    total = 0
    try:
        pat = re.compile(r"^(sd[a-z]+|nvme\d+n\d+)$")
        with open("/proc/diskstats", "r", encoding="utf-8") as f:
            for ln in f:
                parts = ln.split()
                if len(parts) >= 10 and pat.match(parts[2]):
                    total += int(parts[9])
    except Exception:
        return None
    return total * 512


def sampler_and_scheduler_loop():
    global CURRENT_SPEED_MB, PEAK_SPEED_MB, CURRENT_DISK_MB, CACHE_BYTES, VOL_FREE_BYTES, WORKER_RUNNING, LAST_DU_TS, LAST_CRON_RUN
    last_rx = last_disk = last_ts = None
    tick = 0
    while True:
        try:
            P = paths()
            cfg = P["cfg"]
            ps = subprocess.run(["docker", "ps", "--filter", "name=^steamprefill-worker$", "--format", "{{.Names}}"], capture_output=True, text=True, timeout=3)
            running = "steamprefill-worker" in ps.stdout.strip().splitlines()
            now = time.monotonic()
            disk_b = read_disk_write_bytes()
            disk_mb = round((disk_b - last_disk) / (now - last_ts) / 1048576, 2) if (disk_b is not None and last_disk is not None and last_ts and now > last_ts and disk_b >= last_disk) else 0.0
            last_disk = disk_b
            speed_mb = 0.0
            if running:
                rx = get_worker_rx_bytes()
                if rx is not None and last_rx is not None and last_ts and now > last_ts and rx >= last_rx:
                    speed_mb = round((rx - last_rx) / (now - last_ts) / 1048576, 2)
                last_rx = rx
            else:
                last_rx = None
            last_ts = now
            cur_g = parse_log_file(P["log_file"]).get("current_game", "") if running else ""
            with STATE_LOCK:
                WORKER_RUNNING = running
                CURRENT_SPEED_MB = speed_mb
                CURRENT_DISK_MB = disk_mb
                if speed_mb > PEAK_SPEED_MB:
                    PEAK_SPEED_MB = speed_mb
                SPEED_HISTORY.append(speed_mb)
                del SPEED_HISTORY[:-60]
                HISTORY_POINTS.append({"ts": time.strftime("%H:%M:%S"), "game": cur_g, "net_mb": speed_mb, "disk_mb": disk_mb})
                del HISTORY_POINTS[:-60]

            if tick % 7 == 0:
                if (time.monotonic() - LAST_DU_TS >= 600 or LAST_DU_TS == 0.0) and os.path.isdir(P["cache_dir"]):
                    try:
                        du = subprocess.run(["du", "-sb", P["cache_dir"]], capture_output=True, text=True, timeout=20)
                        if du.returncode == 0:
                            CACHE_BYTES = int(du.stdout.split()[0])
                            LAST_DU_TS = time.monotonic()
                    except Exception:
                        pass
                try:
                    target_dir = P["data_dir"] if os.path.exists(P["data_dir"]) else PKG_VAR
                    st = os.statvfs(target_dir)
                    VOL_FREE_BYTES = st.f_bavail * st.f_frsize
                except Exception:
                    pass
                refresh_cache_index()

            # Built-in scheduler (no host /etc/cron.d/ needed!)
            if cfg.get("cron_enabled") and not running and os.path.exists(P["account_file"]):
                interval_s = max(1, int(cfg.get("cron_interval_hours", 6))) * 3600
                if LAST_CRON_RUN == 0.0:
                    LAST_CRON_RUN = time.time()
                elif time.time() - LAST_CRON_RUN >= interval_s:
                    LAST_CRON_RUN = time.time()
                    rate_mb = float(cfg.get("cron_rate_mb", 2.0))
                    mbit = "0" if rate_mb <= 0 else f"{max(1, int(round(rate_mb * 8)))}mbit"
                    run_sh = os.path.join(SCRIPTS_DIR, "run-prefill.sh")
                    cmd = f"/usr/bin/flock -n '{P['lock_file']}' bash '{run_sh}' prefill --no-ansi >> '{P['log_file']}' 2>&1 &"
                    subprocess.Popen(["bash", "-c", cmd], env=script_env(cfg, {"PREFILL_RATE": mbit}))
        except Exception:
            pass
        tick += 1
        time.sleep(2)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _clean_path(self):
        parsed = urllib.parse.urlparse(self.path)
        p = parsed.path
        if p.startswith("/app/steamcache"):
            p = p[len("/app/steamcache"):] or "/"
        return p, urllib.parse.parse_qs(parsed.query)

    def send_json(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        return json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}

    def do_GET(self):
        p, qs = self._clean_path()
        P = paths()
        cfg = P["cfg"]

        if p in ("/", "/index.html"):
            idx_path = os.path.join(WWW_DIR, "index.html")
            if os.path.exists(idx_path):
                with open(idx_path, "rb") as f:
                    body = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

        if p == "/api/settings":
            self.send_json(200, {"settings": cfg})
            return

        if p == "/api/stack/status":
            self.send_json(200, get_stack_status())
            return

        if p == "/api/login/status":
            with LOGIN_LOCK:
                self.send_json(200, {
                    "running": LOGIN_SESSION["running"],
                    "done": LOGIN_SESSION["done"],
                    "logged_in": os.path.exists(P["account_file"]),
                    "output": LOGIN_SESSION["output"],
                })
            return

        if p == "/api/status":
            with STATE_LOCK:
                running, speed_mb, peak_mb, disk_mb = WORKER_RUNNING, CURRENT_SPEED_MB, PEAK_SPEED_MB, CURRENT_DISK_MB
                history, hpoints, cache_b, free_b = list(SPEED_HISTORY), list(HISTORY_POINTS), CACHE_BYTES, VOL_FREE_BYTES
            self.send_json(200, {
                "running": running,
                "speed_mb": speed_mb,
                "peak_mb": peak_mb,
                "disk_mb": disk_mb,
                "speed_history": history,
                "history_points": hpoints,
                "worker_rate_mb": ACTIVE_RATE_MB if running else None,
                "cache_bytes": cache_b,
                "vol1_free_bytes": free_b,
                "cron": {
                    "enabled": bool(cfg.get("cron_enabled")),
                    "interval_hours": int(cfg.get("cron_interval_hours", 6)),
                    "rate_mb": float(cfg.get("cron_rate_mb", 2.0)),
                },
                "log": parse_log_file(P["log_file"]),
                "stack": get_stack_status(),
            })
            return

        if p == "/api/apps":
            appids = load_queue_apps()
            names_cache = load_names()
            log_info = parse_log_file(P["log_file"])
            completed_set = set(log_info["completed"])
            cur_game = log_info["current_game"]
            totals_map = load_app_totals()
            with STATE_LOCK:
                idx = dict(CACHE_INDEX)
            items = []
            for aid in appids:
                name = resolve_app_name(aid, names_cache)
                cinfo = get_app_cache_info(aid, idx)
                mb = cinfo["cached_mb"]
                total_mb = match_total_mb(name, totals_map)
                is_cur = bool(cur_game and (cur_game.lower() in name.lower() or name.lower().startswith(cur_game.lower()[:8])))
                if cinfo["cached_complete"] and mb > total_mb:
                    total_mb = mb
                elif cinfo["cached_complete"] and total_mb >= 1 and mb < 1:
                    mb = total_mb
                elif is_cur and total_mb < 1 and log_info["progress"] >= 5 and mb >= 10:
                    total_mb = mb / (log_info["progress"] / 100.0)
                dl_text = fmt_size(mb)
                status = "等待中"
                if is_cur:
                    status = f"下载中 {log_info['progress']}% ({dl_text})" if WORKER_RUNNING else f"已暂停 ({dl_text})"
                elif cinfo["cached_complete"] or any(c.lower() in name.lower() for c in completed_set):
                    status = "已缓存/最新"
                elif mb >= 1:
                    status = "已部分缓存"
                items.append({
                    "appid": aid, "name": name,
                    "cached_text": fmt_size_pair(total_mb, mb),
                    "total_text": fmt_size(total_mb) if total_mb >= 1 else "--",
                    "downloaded_text": dl_text,
                    "total_mb": round(total_mb, 2),
                    "status": status, "cached_complete": cinfo["cached_complete"], "cached_mb": mb,
                })
            self.send_json(200, {"apps": items})
            return

        if p == "/api/search":
            q = (qs.get("q", [""])[0]).strip()
            if not q:
                self.send_json(200, {"results": []})
                return
            try:
                data = proxy_get_json(f"https://store.steampowered.com/api/storesearch/?term={urllib.parse.quote(q)}&l=schinese&cc=CN", timeout=8)
                self.send_json(200, {"results": [{"appid": it["id"], "name": it["name"]} for it in data.get("items", [])[:20]]})
            except Exception as e:
                self.send_json(500, {"error": str(e), "results": []})
            return

        if p == "/api/verify/status":
            st = read_verify_state()
            v_log = parse_log_file(P["verify_log"])
            self.send_json(200, {
                "running": is_verify_running(),
                "appid": st.get("appid", 0), "name": st.get("name", ""),
                "mode": st.get("mode", "incremental"),
                "progress": v_log["progress"], "current_game": v_log["current_game"], "lines": v_log["lines"],
            })
            return

        self.send_json(404, {"error": "not found"})

    def do_POST(self):
        p, _ = self._clean_path()
        body = self.read_json()
        P = paths()
        cfg = P["cfg"]

        if p == "/api/settings":
            for k in ("data_dir", "nic", "host_ip", "gateway", "subnet", "ip_range", "cache_ip", "dns_ip", "worker_ip", "verify_ip", "upstream_dns", "cache_disk_size", "proxy_url"):
                if k in body:
                    cfg[k] = str(body[k]).strip()
            save_settings(cfg)
            self.send_json(200, {"ok": True, "settings": cfg})
            return

        if p == "/api/stack/deploy":
            if isinstance(body, dict) and body:
                for k in ("data_dir", "nic", "host_ip", "gateway", "subnet", "ip_range", "cache_ip", "dns_ip", "worker_ip", "verify_ip", "upstream_dns", "cache_disk_size", "proxy_url"):
                    if k in body:
                        cfg[k] = str(body[k]).strip()
                save_settings(cfg)
            deploy_stack_bg()
            self.send_json(200, {"ok": True})
            return

        if p == "/api/login/start":
            ok, msg = start_login_session()
            self.send_json(200 if ok else 400, {"ok": ok, "message": msg})
            return

        if p == "/api/login/send":
            text = str(body.get("text", ""))
            with LOGIN_LOCK:
                fd = LOGIN_SESSION["master_fd"]
            if fd is None:
                self.send_json(400, {"ok": False, "error": "登录会话未运行"})
                return
            try:
                os.write(fd, (text + "\n").encode("utf-8"))
                self.send_json(200, {"ok": True})
            except Exception as e:
                self.send_json(500, {"ok": False, "error": str(e)})
            return

        if p == "/api/login/stop":
            stop_login_session()
            self.send_json(200, {"ok": True})
            return

        if p == "/api/apps/add":
            try:
                appid = int(body.get("appid"))
            except Exception:
                self.send_json(400, {"error": "invalid appid"})
                return
            appids = load_queue_apps()
            if appid in appids:
                self.send_json(200, {"ok": False, "already_in_queue": True, "message": "该游戏已在下载队列中", "apps": appids})
                return
            appids.append(appid)
            save_queue_apps(appids, sync_cfg=(not is_priority_stage1()))
            names = load_names()
            if body.get("name"):
                names[str(appid)] = str(body["name"])
                save_names(names)
            else:
                resolve_app_name(appid, names)
            self.send_json(200, {"ok": True, "apps": appids})
            return

        if p == "/api/apps/remove":
            try:
                appid = int(body.get("appid"))
            except Exception:
                self.send_json(400, {"error": "invalid appid"})
                return
            appids = [x for x in load_queue_apps() if x != appid]
            save_queue_apps(appids, sync_cfg=(not is_priority_stage1()))
            self.send_json(200, {"ok": True, "apps": appids})
            return

        if p == "/api/start":
            rate_mb = float(body.get("rate_mb", 2))
            if WORKER_RUNNING:
                apply_live_rate(rate_mb)
                self.send_json(200, {"ok": True, "hot_reloaded": True, "rate_mb": rate_mb})
                return
            mbit = "0" if rate_mb <= 0 else f"{max(1, int(round(rate_mb * 8)))}mbit"
            os.makedirs(P["sp_base"], exist_ok=True)
            run_sh = os.path.join(SCRIPTS_DIR, "run-prefill.sh")
            cmd = f"/usr/bin/flock -n '{P['lock_file']}' bash '{run_sh}' prefill --no-ansi > '{P['log_file']}' 2>&1 &"
            subprocess.Popen(["bash", "-c", cmd], env=script_env(cfg, {"PREFILL_RATE": mbit}))
            apply_live_rate(rate_mb)
            self.send_json(200, {"ok": True, "rate_mb": rate_mb})
            return

        if p == "/api/stop":
            stop_workers()
            self.send_json(200, {"ok": True})
            return

        if p == "/api/priority":
            try:
                appid = int(body.get("appid"))
            except Exception:
                self.send_json(400, {"error": "invalid appid"})
                return
            rate_mb = float(body.get("rate_mb", 2))
            appids = [x for x in load_queue_apps() if x != appid]
            appids.insert(0, appid)
            save_queue_apps(appids, sync_cfg=False)
            stop_workers()
            mbit = "0" if rate_mb <= 0 else f"{max(1, int(round(rate_mb * 8)))}mbit"
            prio_sh = os.path.join(SCRIPTS_DIR, "run-priority.sh")
            cmd = f"/usr/bin/flock -n '{P['lock_file']}' bash '{prio_sh}' {appid} {mbit} &"
            subprocess.Popen(["bash", "-c", cmd], env=script_env(cfg, {"PREFILL_RATE": mbit}))
            apply_live_rate(rate_mb)
            self.send_json(200, {"ok": True, "appid": appid})
            return

        if p == "/api/cron":
            cfg["cron_enabled"] = bool(body.get("enabled", False))
            cfg["cron_interval_hours"] = max(1, int(body.get("interval_hours", 6)))
            cfg["cron_rate_mb"] = float(body.get("rate_mb", 2.0))
            save_settings(cfg)
            self.send_json(200, {"ok": True})
            return

        if p == "/api/verify/start":
            try:
                appid = int(body.get("appid"))
            except Exception:
                self.send_json(400, {"error": "invalid appid"})
                return
            mode = str(body.get("mode") or "incremental").strip()
            if mode not in ("incremental", "force"):
                mode = "incremental"
            if is_verify_running():
                self.send_json(409, {"ok": False, "error": "已有独立校验任务正在运行中"})
                return
            names = load_names()
            name = resolve_app_name(appid, names)
            write_verify_state({"appid": appid, "name": name, "mode": mode})
            v_sh = os.path.join(SCRIPTS_DIR, "run-verify.sh")
            cmd = f"/usr/bin/flock -n '{P['verify_lock']}' bash '{v_sh}' {appid} {mode} > '{P['verify_log']}' 2>&1 &"
            subprocess.Popen(["bash", "-c", cmd], env=script_env(cfg))
            self.send_json(200, {"ok": True, "appid": appid, "name": name, "mode": mode})
            return

        if p == "/api/verify/stop":
            stop_verify_worker()
            self.send_json(200, {"ok": True})
            return

        self.send_json(404, {"error": "not found"})


class UnixHTTPServer(ThreadingMixIn, ThreadingHTTPServer):
    address_family = socket.AF_UNIX
    daemon_threads = True

    def server_bind(self):
        if os.path.exists(self.server_address):
            os.unlink(self.server_address)
        self.socket.bind(self.server_address)
        os.chmod(self.server_address, 0o666)
        self.server_name = "localhost"
        self.server_port = 0


def main():
    global APP_DEST, PKG_VAR, WWW_DIR, SCRIPTS_DIR, DOCKER_DIR
    ap = argparse.ArgumentParser()
    ap.add_argument("--sock", default="")
    ap.add_argument("--port", type=int, default=18484)
    ap.add_argument("--www", default="")
    ap.add_argument("--appdest", default="")
    ap.add_argument("--pkgvar", default="")
    args = ap.parse_args()
    if args.appdest:
        APP_DEST = args.appdest
        SCRIPTS_DIR = os.path.join(APP_DEST, "scripts")
        DOCKER_DIR = os.path.join(APP_DEST, "docker")
    if args.pkgvar:
        PKG_VAR = args.pkgvar
    if args.www:
        WWW_DIR = args.www

    threading.Thread(target=sampler_and_scheduler_loop, daemon=True).start()
    if args.sock:
        u_srv = UnixHTTPServer(args.sock, Handler)
        threading.Thread(target=u_srv.serve_forever, daemon=True).start()
    t_srv = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    t_srv.serve_forever()


if __name__ == "__main__":
    main()
