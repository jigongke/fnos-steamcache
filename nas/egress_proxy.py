#!/usr/bin/env python3
"""Minimal multithreaded HTTP + HTTPS CONNECT forward proxy for .233 egress."""
import select
import socket
import sys
import threading
import urllib.parse


def relay(a, b):
    try:
        while True:
            r, _, _ = select.select([a, b], [], [], 60)
            if not r:
                break
            for s in r:
                data = s.recv(65536)
                if not data:
                    return
                dst = b if s is a else a
                dst.sendall(data)
    except Exception:
        pass
    finally:
        for s in (a, b):
            try:
                s.close()
            except Exception:
                pass


def handle_client(conn):
    upstream = None
    try:
        conn.settimeout(15)
        buf = b""
        while b"\r\n\r\n" not in buf and len(buf) < 65536:
            chunk = conn.recv(4096)
            if not chunk:
                return
            buf += chunk
        head_end = buf.find(b"\r\n\r\n")
        if head_end < 0:
            return
        head_bytes = buf[:head_end]
        rest = buf[head_end + 4:]
        lines = head_bytes.decode("latin1").split("\r\n")
        if not lines or len(lines[0].split()) < 2:
            return
        method, target = lines[0].split()[:2]
        version = lines[0].split()[2] if len(lines[0].split()) > 2 else "HTTP/1.1"

        if method.upper() == "CONNECT":
            host, _, port_s = target.partition(":")
            port = int(port_s) if port_s.isdigit() else 443
            upstream = socket.create_connection((host, port), timeout=15)
            conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            if rest:
                upstream.sendall(rest)
            conn.settimeout(None)
            upstream.settimeout(None)
            relay(conn, upstream)
            upstream = None
            return

        parsed = urllib.parse.urlsplit(target)
        host = parsed.hostname
        if not host:
            for ln in lines[1:]:
                if ln.lower().startswith("host:"):
                    hv = ln.split(":", 1)[1].strip()
                    host, _, p_s = hv.partition(":")
                    port = int(p_s) if p_s.isdigit() else 80
                    break
            else:
                return
        else:
            port = parsed.port or 80

        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        new_lines = [f"{method} {path} {version}"]
        for ln in lines[1:]:
            if not ln.lower().startswith("proxy-connection:"):
                new_lines.append(ln)
        raw_req = ("\r\n".join(new_lines) + "\r\n\r\n").encode("latin1") + rest
        upstream = socket.create_connection((host, port), timeout=15)
        upstream.sendall(raw_req)
        conn.settimeout(None)
        upstream.settimeout(None)
        relay(conn, upstream)
        upstream = None
    except Exception:
        try:
            conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
        except Exception:
            pass
    finally:
        for s in (conn, upstream):
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass


def main():
    host = sys.argv[1] if len(sys.argv) > 1 else "0.0.0.0"
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 17890
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((host, port))
    srv.listen(128)
    while True:
        conn, _ = srv.accept()
        t = threading.Thread(target=handle_client, args=(conn,), daemon=True)
        t.start()


if __name__ == "__main__":
    main()
