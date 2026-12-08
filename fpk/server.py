#!/usr/bin/env python3
import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import ThreadingMixIn

BASE_DIR = "/vol1/1000/游戏缓存/steamprefill"
CACHE_DIR = "/vol1/1000/游戏缓存/lancache/cache"
PACK_DIR = "/vol1/1000/游戏缓存/packcache"
ACCESS_LOG = "/vol1/1000/游戏缓存/lancache/logs/access.log"
LOG_FILE = os.path.join(BASE_DIR, "prefill.log")
APP_LOG_FILE = os.path.join(BASE_DIR, "SteamPrefill-3.7.2-linux-x64/app.log")
TOTALS_FILE = os.path.join(BASE_DIR, "app_totals.json")
_TOTALS_CACHE = {"sig": None, "data": {}}
APPS_FILE = os.path.join(BASE_DIR, "SteamPrefill-3.7.2-linux-x64/Config/selectedAppsToPrefill.json")
DEPOTS_FILE = os.path.join(BASE_DIR, "SteamPrefill-3.7.2-linux-x64/Config/successfullyDownloadedDepots.json")
QUEUE_FILE = os.path.join(BASE_DIR, "queue_apps.json")
NAMES_FILE = os.path.join(BASE_DIR, "app_names.json")
INDEX_FILE = os.path.join(BASE_DIR, "cache_index.json")
OWNED_FILE = os.path.join(BASE_DIR, "游戏列表.txt")
RUN_SCRIPT = os.path.join(BASE_DIR, "run-prefill.sh")
PRIORITY_SCRIPT = os.path.join(BASE_DIR, "run-priority.sh")
VERIFY_SCRIPT = os.path.join(BASE_DIR, "run-verify.sh")
VERIFY_LOG = os.path.join(BASE_DIR, "verify.log")
VERIFY_LOCK = "/var/lock/steamprefill-verify.lock"
VERIFY_STATE_FILE = os.path.join(BASE_DIR, "verify_state.json")
CRON_FILE = "/etc/cron.d/steamprefill"
LOCK_FILE = "/var/lock/steamprefill.lock"

WWW_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "www")

DEFAULT_NAMES = {
    "1238810": "Battlefield V (战地风云 5)",
    "1867240": "WARDOGS",
    "236390": "War Thunder (战争雷霆)",
    "381210": "Dead by Daylight (黎明杀机)",
    "730": "Counter-Strike 2 (CS2)",
    "413150": "Stardew Valley (星露谷物语)",
}

STATE_LOCK = threading.Lock()
SPEED_HISTORY = [0.0] * 60
CURRENT_SPEED_MB = 0.0
PEAK_SPEED_MB = 0.0
CURRENT_DISK_MB = 0.0
HISTORY_POINTS = [{"ts": "--:--:--", "game": "", "net_mb": 0.0, "disk_mb": 0.0} for _ in range(60)]
CACHE_BYTES = 0
VOL1_FREE_BYTES = 0
WORKER_RUNNING = False
RATE_TOOL = os.path.join(BASE_DIR, "prefill-rate.sh")
RATE_STATE = "/run/fnos-steamprefill-rate"
CACHE_INDEX = {"completed_appids": [], "depots_done": [], "depot_bytes": {}}
ACCESS_LOG_INODE = None
ACCESS_LOG_OFFSET = 0
SEEN_CHUNKS = set()
DEPOT_BYTES_MEM = {}
LAST_DU_TS = 0.0


def load_names():
    names = dict(DEFAULT_NAMES)
    if os.path.exists(NAMES_FILE):
        try:
            with open(NAMES_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    names.update({str(k): str(v) for k, v in data.items()})
        except Exception:
            pass
    return names


def save_names(names):
    tmp = NAMES_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(names, f, ensure_ascii=False, indent=2)
    os.replace(tmp, NAMES_FILE)


def _read_id_list(path):
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return [int(x) for x in data if str(x).isdigit()]
    except Exception:
        return []


def _write_id_list(path, appids):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(appids, f)
    os.replace(tmp, path)


def _norm_game_name(s):
    s = re.sub(r"\s*\([^)]*\)\s*$", "", str(s or ""))
    s = s.replace("™", "").replace("®", "")
    return re.sub(r"\s+", " ", s).strip().lower()


def load_app_totals():
    sig = None
    if os.path.exists(APP_LOG_FILE):
        try:
            st = os.stat(APP_LOG_FILE)
            sig = (st.st_mtime, st.st_size)
        except Exception:
            sig = None
    if _TOTALS_CACHE["sig"] is not None and _TOTALS_CACHE["sig"] == sig and _TOTALS_CACHE["data"]:
        return dict(_TOTALS_CACHE["data"])
    totals = {}
    if os.path.exists(TOTALS_FILE):
        try:
            with open(TOTALS_FILE, "r", encoding="utf-8") as f:
                d = json.load(f)
                if isinstance(d, dict):
                    totals.update({str(k): float(v) for k, v in d.items()})
        except Exception:
            pass
    if sig is not None:
        cur = ""
        try:
            with open(APP_LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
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
                        if unit in ("GiB", "GB"):
                            mb = val * 1024.0
                        elif unit in ("KiB", "KB"):
                            mb = val / 1024.0
                        else:
                            mb = val
                        totals[cur] = round(mb, 2)
        except Exception:
            pass
        try:
            tmp = f"{TOTALS_FILE}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(totals, f, ensure_ascii=False)
            os.replace(tmp, TOTALS_FILE)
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


def load_queue_apps():
    if os.path.exists(QUEUE_FILE):
        return _read_id_list(QUEUE_FILE)
    apps = _read_id_list(APPS_FILE)
    if apps:
        _write_id_list(QUEUE_FILE, apps)
    return apps


def save_queue_apps(appids, sync_cfg=True):
    _write_id_list(QUEUE_FILE, appids)
    if sync_cfg:
        _write_id_list(APPS_FILE, appids)


def is_priority_stage1():
    res = subprocess.run(["pgrep", "-f", "run-priority.sh"], capture_output=True, text=True)
    return res.returncode == 0 and len(_read_id_list(APPS_FILE)) == 1 and len(load_queue_apps()) > 1


def load_cache_index():
    if os.path.exists(INDEX_FILE):
        try:
            with open(INDEX_FILE, "r", encoding="utf-8") as f:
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
    tmp = f"{INDEX_FILE}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(idx, f, ensure_ascii=False)
    os.replace(tmp, INDEX_FILE)


def refresh_cache_index():
    global CACHE_INDEX, ACCESS_LOG_INODE, ACCESS_LOG_OFFSET, CACHE_BYTES
    idx = load_cache_index()
    saved_depot_bytes = dict(idx.get("depot_bytes", {}))
    completed = set(idx.get("completed_appids", []))
    depots_done = set(idx.get("depots_done", []))

    if os.path.exists(DEPOTS_FILE):
        try:
            with open(DEPOTS_FILE, "r", encoding="utf-8") as f:
                d = json.load(f)
                for k in d.keys():
                    if str(k).isdigit():
                        depots_done.add(int(k))
        except Exception:
            pass

    if os.path.exists(ACCESS_LOG):
        try:
            st = os.stat(ACCESS_LOG)
            if ACCESS_LOG_INODE != st.st_ino or st.st_size < ACCESS_LOG_OFFSET:
                ACCESS_LOG_INODE = st.st_ino
                ACCESS_LOG_OFFSET = 0
                SEEN_CHUNKS.clear()
                DEPOT_BYTES_MEM.clear()
            if st.st_size > ACCESS_LOG_OFFSET:
                pat = re.compile(r'"GET /depot/(\d+)/chunk/([0-9a-fA-F]+)(?:\?[^"]*)?\s+HTTP/[^"]+"\s+200\s+(\d+)')
                with open(ACCESS_LOG, "r", encoding="utf-8", errors="replace") as f:
                    f.seek(ACCESS_LOG_OFFSET)
                    for ln in f:
                        m = pat.search(ln)
                        if m:
                            dep = m.group(1)
                            chk = m.group(2)
                            sz = int(m.group(3))
                            key = (dep, chk)
                            if key not in SEEN_CHUNKS:
                                SEEN_CHUNKS.add(key)
                                DEPOT_BYTES_MEM[dep] = DEPOT_BYTES_MEM.get(dep, 0) + sz
                    ACCESS_LOG_OFFSET = f.tell()
        except Exception:
            pass

    depot_bytes = dict(saved_depot_bytes)
    for dep_k, dep_v in DEPOT_BYTES_MEM.items():
        if dep_v > depot_bytes.get(dep_k, 0):
            depot_bytes[dep_k] = dep_v
    if os.path.isdir(PACK_DIR):
        try:
            for fn in os.listdir(PACK_DIR):
                pm = re.match(r"^depot_(\d+)\.pack$", fn)
                if pm:
                    dep_k = pm.group(1)
                    psz = os.path.getsize(os.path.join(PACK_DIR, fn))
                    if psz > depot_bytes.get(dep_k, 0):
                        depot_bytes[dep_k] = psz
        except Exception:
            pass
    est_bytes = sum(depot_bytes.values())
    if est_bytes > CACHE_BYTES:
        CACHE_BYTES = est_bytes

    log_info = parse_log()
    if log_info["completed"]:
        names_cache = load_names()
        for aid in load_queue_apps():
            nm = names_cache.get(str(aid), "").lower()
            for comp in log_info["completed"]:
                if comp.lower() in nm or nm.startswith(comp.lower()[:8]):
                    completed.add(aid)

    new_idx = {
        "completed_appids": sorted(completed),
        "depots_done": sorted(depots_done),
        "depot_bytes": depot_bytes,
    }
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


def proxy_get_json(url, timeout=8, *, container_timeout=3):
    curl_timeout = min(timeout, container_timeout) if container_timeout is not None else timeout
    try:
        res = subprocess.run(
            ["docker", "exec", "lancache-monolithic", "curl", "-fsS", "--connect-timeout", "2", "-m", str(curl_timeout), url],
            capture_output=True, text=True, timeout=curl_timeout + 1,
        )
        if res.returncode == 0 and res.stdout.strip():
            return json.loads(res.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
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
        if entry.get("success") and "data" in entry:
            name = entry["data"].get("name", f"App {appid}")
            names_cache[key] = name
            save_names(names_cache)
            return name
    except Exception:
        pass
    return f"App {appid}"


def get_worker_rx_bytes():
    res = subprocess.run(
        ["docker", "exec", "steamprefill-worker", "cat", "/sys/class/net/eth0/statistics/rx_bytes"],
        capture_output=True, text=True, timeout=3
    )
    if res.returncode == 0:
        return int(res.stdout.strip())
    return None


def read_disk_write_bytes():
    total_sectors = 0
    try:
        pat = re.compile(r"^(sd[a-z]+|nvme\d+n\d+)$")
        with open("/proc/diskstats", "r", encoding="utf-8") as f:
            for ln in f:
                parts = ln.split()
                if len(parts) >= 10 and pat.match(parts[2]):
                    total_sectors += int(parts[9])
    except Exception:
        return None
    return total_sectors * 512


def sampler_loop():
    global CURRENT_SPEED_MB, PEAK_SPEED_MB, CURRENT_DISK_MB, CACHE_BYTES, VOL1_FREE_BYTES, WORKER_RUNNING, LAST_DU_TS
    last_rx = None
    last_disk = None
    last_ts = None
    tick = 0
    while True:
        try:
            ps = subprocess.run(
                ["docker", "ps", "--filter", "name=^steamprefill-worker$", "--format", "{{.Names}}"],
                capture_output=True, text=True, timeout=3
            )
            running = "steamprefill-worker" in ps.stdout.strip().splitlines()
            speed_mb = 0.0
            now = time.monotonic()
            disk_b = read_disk_write_bytes()
            disk_mb = 0.0
            if disk_b is not None and last_disk is not None and last_ts is not None and now > last_ts:
                dd = disk_b - last_disk
                if dd >= 0:
                    disk_mb = round(dd / (now - last_ts) / (1024 * 1024), 2)
            last_disk = disk_b

            if running:
                rx = get_worker_rx_bytes()
                if rx is not None and last_rx is not None and last_ts is not None and now > last_ts:
                    delta = rx - last_rx
                    if delta >= 0:
                        speed_mb = round(delta / (now - last_ts) / (1024 * 1024), 2)
                last_rx = rx
            else:
                last_rx = None
            last_ts = now

            cur_g = parse_log().get("current_game", "") if running else ""
            with STATE_LOCK:
                WORKER_RUNNING = running
                CURRENT_SPEED_MB = speed_mb
                CURRENT_DISK_MB = disk_mb
                if speed_mb > PEAK_SPEED_MB:
                    PEAK_SPEED_MB = speed_mb
                SPEED_HISTORY.append(speed_mb)
                if len(SPEED_HISTORY) > 60:
                    del SPEED_HISTORY[:-60]
                HISTORY_POINTS.append({"ts": time.strftime("%H:%M:%S"), "game": cur_g, "net_mb": speed_mb, "disk_mb": disk_mb})
                if len(HISTORY_POINTS) > 60:
                    del HISTORY_POINTS[:-60]

            if tick % 7 == 0:
                if time.monotonic() - LAST_DU_TS >= 600 or LAST_DU_TS == 0.0:
                    try:
                        du = subprocess.run(["du", "-sb", CACHE_DIR], capture_output=True, text=True, timeout=20)
                        if du.returncode == 0:
                            CACHE_BYTES = int(du.stdout.split()[0])
                            LAST_DU_TS = time.monotonic()
                    except Exception:
                        pass
                try:
                    st = os.statvfs("/vol1")
                    VOL1_FREE_BYTES = st.f_bavail * st.f_frsize
                except Exception:
                    pass
                refresh_cache_index()
        except Exception:
            pass
        tick += 1
        time.sleep(2)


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

    raw = raw.replace("\r", "\n")
    raw_lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    dedup = []
    for ln in raw_lines:
        if dedup and ln.startswith("Downloading..:") and dedup[-1].startswith("Downloading..:"):
            dedup[-1] = ln
        elif not dedup or ln != dedup[-1]:
            dedup.append(ln)

    current_game = ""
    progress = 0
    completed = []
    for ln in dedup:
        m = re.search(r"Starting\s+(.+)$", ln)
        if m:
            cand = m.group(1).strip()
            if cand.lower().startswith("login"):
                continue
            current_game = cand
            progress = 0
        m2 = re.search(r"Downloading\.\.:\s*(\d+)%", ln)
        if m2:
            progress = int(m2.group(1))
        if ("Up to date!" in ln or "Prefill complete!" in ln or "Downloading..: 100%" in ln) and current_game:
            if current_game not in completed:
                completed.append(current_game)

    return {
        "current_game": current_game,
        "progress": progress,
        "completed": completed,
        "lines": dedup[-60:],
    }


def parse_log():
    return parse_log_file(LOG_FILE)


def is_verify_running():
    try:
        ps = subprocess.run(
            ["docker", "ps", "--filter", "name=^steamprefill-verify$", "--format", "{{.Names}}"],
            capture_output=True, text=True, timeout=3
        )
        return "steamprefill-verify" in ps.stdout.strip().splitlines()
    except Exception:
        return False


def stop_verify_worker():
    subprocess.run(["pkill", "-f", "run-verify.sh"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["docker", "rm", "-f", "steamprefill-verify"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def read_verify_state():
    if os.path.exists(VERIFY_STATE_FILE):
        try:
            with open(VERIFY_STATE_FILE, "r", encoding="utf-8") as f:
                d = json.load(f)
                if isinstance(d, dict):
                    return d
        except Exception:
            pass
    return {"appid": 0, "name": "", "mode": "incremental", "lang": "schinese"}


def write_verify_state(data):
    tmp = f"{VERIFY_STATE_FILE}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, VERIFY_STATE_FILE)


def read_cron():
    enabled = os.path.exists(CRON_FILE)
    rate_mb = 1.0
    interval_hours = 1
    if enabled:
        try:
            with open(CRON_FILE, "r", encoding="utf-8") as f:
                txt = f.read()
            m_rate = re.search(r"PREFILL_RATE=(\d+)mbit", txt)
            if m_rate:
                rate_mb = round(int(m_rate.group(1)) / 8.0, 2)
            elif "PREFILL_RATE=0" in txt:
                rate_mb = 0.0
            m_hr = re.search(r"^\d+\s+\*/(\d+)\s+\*", txt, re.M)
            if m_hr:
                interval_hours = int(m_hr.group(1))
        except Exception:
            pass
    return {"enabled": enabled, "interval_hours": interval_hours, "rate_mb": rate_mb}


def apply_prefill_rate(rate):
    subprocess.run(["bash", RATE_TOOL, rate], capture_output=True, text=True, timeout=15, check=True)


def get_worker_rate_mb():
    try:
        with open(RATE_STATE, encoding="ascii") as state:
            rate = state.read().strip()
        if rate == "0":
            return 0.0
        if re.fullmatch(r"[1-9][0-9]{0,3}mbit", rate):
            return round(int(rate[:-4]) / 8.0, 2)
    except OSError:
        pass
    try:
        res = subprocess.run(
            ["docker", "inspect", "-f", "{{range .Config.Env}}{{println .}}{{end}}", "steamprefill-worker"],
            capture_output=True, text=True, timeout=3
        )
        if res.returncode == 0:
            for ln in res.stdout.splitlines():
                if ln.startswith("PREFILL_RATE="):
                    val = ln.split("=", 1)[1].strip()
                    if val == "0":
                        return 0.0
                    m = re.match(r"(\d+)mbit", val)
                    if m:
                        return round(int(m.group(1)) / 8.0, 2)
    except Exception:
        pass
    return None


def stop_workers():
    subprocess.run(["pkill", "-9", "-f", "run-priority.sh"], capture_output=True, timeout=5)
    subprocess.run(["pkill", "-9", "-f", "run-prefill.sh"], capture_output=True, timeout=5)
    subprocess.run(["docker", "rm", "-f", "steamprefill-worker"], capture_output=True, timeout=10)
    time.sleep(0.5)
    apply_prefill_rate("clear")
    if os.path.exists(QUEUE_FILE):
        shutil.copyfile(QUEUE_FILE, APPS_FILE)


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
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self):
        p, qs = self._clean_path()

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

        if p == "/api/status":
            with STATE_LOCK:
                running = WORKER_RUNNING
                speed_mb = CURRENT_SPEED_MB
                peak_mb = PEAK_SPEED_MB
                disk_mb = CURRENT_DISK_MB
                history = list(SPEED_HISTORY)
                hpoints = list(HISTORY_POINTS)
                cache_b = CACHE_BYTES
                free_b = VOL1_FREE_BYTES
            log_info = parse_log()
            self.send_json(200, {
                "running": running,
                "speed_mb": speed_mb,
                "peak_mb": peak_mb,
                "disk_mb": disk_mb,
                "speed_history": history,
                "history_points": hpoints,
                "worker_rate_mb": get_worker_rate_mb() if running else None,
                "cache_bytes": cache_b,
                "vol1_free_bytes": free_b,
                "cron": read_cron(),
                "log": log_info,
            })
            return

        if p == "/api/apps":
            appids = load_queue_apps()
            names_cache = load_names()
            log_info = parse_log()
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
                total_text = fmt_size(total_mb) if total_mb >= 1 else "--"
                cached_text = fmt_size_pair(total_mb, mb)
                sz_txt = f" ({dl_text})" if mb >= 1 else ""
                status = "等待中"
                if is_cur:
                    status = f"下载中 {log_info['progress']}%{sz_txt}" if WORKER_RUNNING else f"已暂停{sz_txt}"
                elif cinfo["cached_complete"] or any(c.lower() in name.lower() for c in completed_set):
                    status = "已缓存/最新"
                elif mb >= 1:
                    status = "已部分缓存"
                items.append({
                    "appid": aid,
                    "name": name,
                    "cached_text": cached_text,
                    "total_text": total_text,
                    "downloaded_text": dl_text,
                    "total_mb": round(total_mb, 2),
                    "status": status,
                    "cached_complete": cinfo["cached_complete"],
                    "cached_mb": mb,
                })
            self.send_json(200, {"apps": items})
            return

        if p == "/api/search":
            q = (qs.get("q", [""])[0]).strip()
            if not q:
                self.send_json(200, {"results": []})
                return
            try:
                term = urllib.parse.quote(q)
                data = proxy_get_json(
                    f"https://store.steampowered.com/api/storesearch/?term={term}&l=schinese&cc=CN",
                    timeout=4,
                    container_timeout=3,
                )
                results = [{"appid": it["id"], "name": it["name"]} for it in data.get("items", [])[:20]]
                self.send_json(200, {"results": results})
            except Exception as e:
                self.send_json(500, {"error": str(e), "results": []})
            return

        if p == "/api/owned":
            q = (qs.get("q", [""])[0]).strip().lower()
            games = []
            if os.path.exists(OWNED_FILE):
                with open(OWNED_FILE, "r", encoding="utf-8", errors="replace") as f:
                    for ln in f:
                        m = re.match(r"^\s*(\d+)\.\s+(.+)$", ln)
                        if m:
                            name = m.group(2).strip()
                            if not q or q in name.lower():
                                games.append({"index": int(m.group(1)), "name": name})
            self.send_json(200, {"games": games})
            return

        if p == "/api/verify/status":
            st = read_verify_state()
            v_log = parse_log_file(VERIFY_LOG)
            self.send_json(200, {
                "running": is_verify_running(),
                "appid": st.get("appid", 0),
                "name": st.get("name", ""),
                "mode": st.get("mode", "incremental"),
                "lang": st.get("lang", "schinese"),
                "progress": v_log["progress"],
                "current_game": v_log["current_game"],
                "lines": v_log["lines"],
            })
            return

        self.send_json(404, {"error": "not found"})

    def do_POST(self):
        p, _ = self._clean_path()
        body = self.read_json()

        if p == "/api/verify/start":
            try:
                appid = int(body.get("appid"))
            except Exception:
                self.send_json(400, {"error": "invalid appid"})
                return
            mode = str(body.get("mode") or "incremental").strip()
            if mode not in ("incremental", "force"):
                mode = "incremental"
            lang = str(body.get("lang") or "schinese").strip()
            if lang not in ("schinese", "english"):
                lang = "schinese"
            if is_verify_running():
                self.send_json(409, {"ok": False, "error": "已有独立校验任务正在运行中，请先停止或等待完成"})
                return
            names = load_names()
            name = resolve_app_name(appid, names)
            write_verify_state({"appid": appid, "name": name, "mode": mode, "lang": lang})
            cmd = (
                f"/usr/bin/flock -n {VERIFY_LOCK} {VERIFY_SCRIPT} {appid} {mode} {lang} "
                f"> {VERIFY_LOG} 2>&1 &"
            )
            subprocess.Popen(["bash", "-c", cmd])
            self.send_json(200, {"ok": True, "appid": appid, "name": name, "mode": mode, "lang": lang})
            return

        if p == "/api/verify/stop":
            stop_verify_worker()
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
                self.send_json(200, {"ok": False, "already_in_queue": True, "message": "该游戏已在下载队列中，无需重复添加", "apps": appids})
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

        if p == "/api/control":
            action = body.get("action")
            if action == "stop":
                stop_workers()
                self.send_json(200, {"ok": True})
                return

            if action == "start":
                rate_mb = float(body.get("rate_mb", 2))
                rate_str = "0" if rate_mb <= 0 else f"{max(1, int(round(rate_mb * 8)))}mbit"
                ps = subprocess.run(
                    ["docker", "ps", "--filter", "name=^steamprefill-worker$", "--format", "{{.Names}}"],
                    capture_output=True, text=True, timeout=3
                )
                if "steamprefill-worker" in ps.stdout.strip().splitlines():
                    try:
                        apply_prefill_rate(rate_str)
                    except (OSError, subprocess.SubprocessError):
                        self.send_json(500, {"error": "Failed to apply the upstream bandwidth limit"})
                        return
                    self.send_json(200, {"ok": True, "hot_reloaded": True, "rate": rate_str})
                    return
                stop_workers()
                time.sleep(0.5)
                cmd = (
                    f"PREFILL_RATE={rate_str} /usr/bin/flock -n {LOCK_FILE} "
                    f"{RUN_SCRIPT} prefill --no-ansi > {LOG_FILE} 2>&1"
                )
                subprocess.Popen(
                    ["bash", "-c", cmd],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    start_new_session=True
                )
                self.send_json(200, {"ok": True, "hot_reloaded": False, "rate": rate_str})
                return

            if action == "prioritize":
                try:
                    appid = int(body.get("appid"))
                except Exception:
                    self.send_json(400, {"error": "invalid appid"})
                    return
                force = bool(body.get("force", False))
                with STATE_LOCK:
                    cinfo = get_app_cache_info(appid, CACHE_INDEX)
                if cinfo["cached_complete"] and not force:
                    self.send_json(200, {
                        "ok": False,
                        "already_cached": True,
                        "message": "该游戏已命中缓存库索引且为最新版本，无需重复下载。"
                    })
                    return

                rate_mb = float(body.get("rate_mb", 2))
                rate_str = "0" if rate_mb <= 0 else f"{max(1, int(round(rate_mb * 8)))}mbit"
                appids = [x for x in load_queue_apps() if x != appid]
                appids.insert(0, appid)
                save_queue_apps(appids, sync_cfg=False)
                stop_workers()
                time.sleep(0.5)
                cmd = f"/usr/bin/flock -n {LOCK_FILE} {PRIORITY_SCRIPT} {appid} {rate_str}"
                subprocess.Popen(
                    ["bash", "-c", cmd],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    start_new_session=True
                )
                self.send_json(200, {"ok": True, "appid": appid, "rate": rate_str})
                return

            if action == "set_cron":
                enabled = bool(body.get("enabled", True))
                interval_h = max(1, min(24, int(body.get("interval_hours", 1))))
                rate_mb = float(body.get("rate_mb", 1))
                rate_str = "0" if rate_mb <= 0 else f"{max(1, int(round(rate_mb * 8)))}mbit"
                if not enabled:
                    if os.path.exists(CRON_FILE):
                        os.remove(CRON_FILE)
                else:
                    hr_expr = "*" if interval_h == 1 else f"*/{interval_h}"
                    line = (
                        f"0 {hr_expr} * * * root PREFILL_RATE={rate_str} "
                        f"/usr/bin/flock -n {LOCK_FILE} {RUN_SCRIPT} prefill --no-ansi >> {LOG_FILE} 2>&1\n"
                    )
                    with open(CRON_FILE, "w", encoding="utf-8") as f:
                        f.write(line)
                    os.chmod(CRON_FILE, 0o644)
                self.send_json(200, {"ok": True, "cron": read_cron()})
                return

        self.send_json(404, {"error": "not found"})


class UnixThreadingHTTPServer(ThreadingMixIn, socket.socket):
    daemon_threads = True

    def __init__(self, sock_path, handler_cls):
        if os.path.exists(sock_path):
            os.remove(sock_path)
        super().__init__(socket.AF_UNIX, socket.SOCK_STREAM)
        self.bind(sock_path)
        os.chmod(sock_path, 0o666)
        self.listen(64)
        self.handler_cls = handler_cls

    def serve_forever(self):
        while True:
            conn, _ = self.accept()
            t = threading.Thread(target=self._handle, args=(conn,), daemon=True)
            t.start()

    def _handle(self, conn):
        try:
            self.handler_cls(conn, ("127.0.0.1", 0), self)
        finally:
            try:
                conn.close()
            except Exception:
                pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sock", default="")
    parser.add_argument("--port", type=int, default=18484)
    parser.add_argument("--www", default="")
    args = parser.parse_args()
    if args.www:
        WWW_DIR = args.www

    load_queue_apps()
    CACHE_INDEX.update(load_cache_index())
    threading.Thread(target=sampler_loop, daemon=True).start()

    if args.sock:
        u_srv = UnixThreadingHTTPServer(args.sock, Handler)
        threading.Thread(target=u_srv.serve_forever, daemon=True).start()

    tcp_srv = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    tcp_srv.serve_forever()
