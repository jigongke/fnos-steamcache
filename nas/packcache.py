#!/usr/bin/env python3
"""Zero-copy sequential .pack chunk cache server for Steam / Lancache."""
import glob
import json
import os
import re
import socket
import struct
import sys
import threading

PACK_DIR = "/vol1/1000/游戏缓存/packcache"
REC_FMT = "<20sQII"
REC_SIZE = struct.calcsize(REC_FMT)
CHUNK_RE = re.compile(r"^/depot/([0-9]+)/chunk/([0-9a-fA-F]{40})$")


class PackStore:
    def __init__(self, pack_dir=PACK_DIR):
        self.pack_dir = pack_dir
        self.lock = threading.RLock()
        self.depots = {}  # depot_id -> (fd, {sha1_bytes: (offset, length)}, pack_size)
        self.hits = 0
        self.misses = 0
        self.hit_bytes = 0
        self.reload()

    def reload(self):
        new_depots = {}
        os.makedirs(self.pack_dir, exist_ok=True)
        for idx_path in sorted(glob.glob(os.path.join(self.pack_dir, "depot_*.idx"))):
            base = os.path.basename(idx_path)
            m = re.match(r"^depot_(\d+)\.idx$", base)
            if not m:
                continue
            depot_id = int(m.group(1))
            pack_path = os.path.join(self.pack_dir, f"depot_{depot_id}.pack")
            if not os.path.exists(pack_path):
                continue
            try:
                fd = os.open(pack_path, os.O_RDONLY)
                try:
                    # Steam requests chunks in manifest order, not pack order: disable
                    # kernel heuristic readahead (3-6 MB amplification on this NAS).
                    os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_RANDOM)
                except Exception:
                    pass
                pack_size = os.fstat(fd).st_size
                index = {}
                with open(idx_path, "rb") as f:
                    data = f.read()
                count = len(data) // REC_SIZE
                for i in range(count):
                    sha1_b, off, length, _ = struct.unpack_from(REC_FMT, data, i * REC_SIZE)
                    if off + length <= pack_size and length > 0:
                        index[sha1_b] = (off, length)
                new_depots[depot_id] = (fd, index, pack_size)
            except Exception:
                pass

        with self.lock:
            old = self.depots
            self.depots = new_depots
        for fd, _, _ in old.values():
            try:
                os.close(fd)
            except Exception:
                pass
        return len(new_depots)

    def lookup(self, depot_id, sha1_bytes):
        with self.lock:
            entry = self.depots.get(depot_id)
            if not entry:
                self.misses += 1
                return None
            fd, index, _ = entry
            loc = index.get(sha1_bytes)
            if loc is None:
                self.misses += 1
                return None
            self.hits += 1
            self.hit_bytes += loc[1]
            return fd, loc[0], loc[1]

    def stats(self):
        with self.lock:
            depots = len(self.depots)
            chunks = sum(len(v[1]) for v in self.depots.values())
            total_bytes = sum(v[2] for v in self.depots.values())
            return {
                "depots": depots,
                "chunks": chunks,
                "total_gb": round(total_bytes / (1024 ** 3), 3),
                "hits": self.hits,
                "misses": self.misses,
                "hit_gb": round(self.hit_bytes / (1024 ** 3), 3),
            }


def send_all(conn, data):
    conn.sendall(data)


def sendfile_all(conn_fd, file_fd, offset, length):
    remaining = length
    pos = offset
    while remaining > 0:
        sent = os.sendfile(conn_fd, file_fd, pos, remaining)
        if sent <= 0:
            raise EOFError("sendfile returned 0")
        pos += sent
        remaining -= sent


def handle_client(conn, store):
    try:
        conn.settimeout(30)
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        conn_fd = conn.fileno()
        buf = b""
        while True:
            while b"\r\n\r\n" not in buf:
                if len(buf) > 16384:
                    return
                chunk = conn.recv(4096)
                if not chunk:
                    return
                buf += chunk
            head_end = buf.find(b"\r\n\r\n")
            head = buf[:head_end].decode("latin1", errors="replace")
            buf = buf[head_end + 4:]
            lines = head.split("\r\n")
            if not lines:
                return
            parts = lines[0].split()
            if len(parts) < 2:
                return
            method, target = parts[0].upper(), parts[1]
            path = target.split("?", 1)[0]

            keep_alive = True
            for ln in lines[1:]:
                if ln.lower().startswith("connection:") and "close" in ln.lower():
                    keep_alive = False
                    break
            conn_hdr = "keep-alive" if keep_alive else "close"

            if method == "GET" and path == "/_stats":
                body = json.dumps(store.stats()).encode("utf-8")
                hdr = (
                    f"HTTP/1.1 200 OK\r\n"
                    f"Content-Type: application/json\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    f"Connection: {conn_hdr}\r\n\r\n"
                ).encode("ascii")
                send_all(conn, hdr + body)
            elif method == "POST" and path == "/_reload":
                n = store.reload()
                body = json.dumps({"ok": True, "depots": n}).encode("utf-8")
                hdr = (
                    f"HTTP/1.1 200 OK\r\n"
                    f"Content-Type: application/json\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    f"Connection: {conn_hdr}\r\n\r\n"
                ).encode("ascii")
                send_all(conn, hdr + body)
            elif method in ("GET", "HEAD"):
                m = CHUNK_RE.match(path)
                if m:
                    depot_id = int(m.group(1))
                    sha1_b = bytes.fromhex(m.group(2))
                    res = store.lookup(depot_id, sha1_b)
                    if res is not None:
                        file_fd, off, length = res
                        hdr = (
                            f"HTTP/1.1 200 OK\r\n"
                            f"Content-Type: application/octet-stream\r\n"
                            f"Content-Length: {length}\r\n"
                            f"X-PackCache: HIT\r\n"
                            f"Connection: {conn_hdr}\r\n\r\n"
                        ).encode("ascii")
                        send_all(conn, hdr)
                        if method == "GET":
                            try:
                                # one exact 1 MB async read instead of heuristic readahead
                                os.posix_fadvise(file_fd, off, length, os.POSIX_FADV_WILLNEED)
                            except Exception:
                                pass
                            sendfile_all(conn_fd, file_fd, off, length)
                        if not keep_alive:
                            return
                        continue
                hdr = (
                    f"HTTP/1.1 404 Not Found\r\n"
                    f"Content-Length: 0\r\n"
                    f"X-PackCache: MISS\r\n"
                    f"Connection: {conn_hdr}\r\n\r\n"
                ).encode("ascii")
                send_all(conn, hdr)
            else:
                hdr = (
                    f"HTTP/1.1 405 Method Not Allowed\r\n"
                    f"Content-Length: 0\r\n"
                    f"Connection: {conn_hdr}\r\n\r\n"
                ).encode("ascii")
                send_all(conn, hdr)

            if not keep_alive:
                return
    except Exception:
        pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


def main():
    host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 18080
    store = PackStore(PACK_DIR)
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((host, port))
    srv.listen(512)
    while True:
        conn, _ = srv.accept()
        t = threading.Thread(target=handle_client, args=(conn, store), daemon=True)
        t.start()


if __name__ == "__main__":
    main()
