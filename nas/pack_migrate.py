#!/usr/bin/env python3
"""Migrate Nginx slice cache files into sequential depot_<id>.pack + .idx files."""
import argparse
from collections import defaultdict
import hashlib
import os
import re
import struct

CACHE_ROOT = "/vol1/1000/游戏缓存/lancache/cache/cache"
ACCESS_LOG = "/vol1/1000/游戏缓存/lancache/logs/access.log"
PACK_DIR = "/vol1/1000/游戏缓存/packcache"
REC_FMT = "<20sQII"
REC_SIZE = struct.calcsize(REC_FMT)
SLICE_SIZE = 1048576

KEY_RE = re.compile(rb"KEY:\s*steam/depot/(\d+)/chunk/([0-9a-fA-F]{40})bytes=(\d+)-(\d+)")
CLEN_RE = re.compile(rb"(?im)^content-length:\s*(\d+)\s*$")
CRANGE_RE = re.compile(rb"(?im)^content-range:\s*bytes\s+(\d+)-(\d+)/(\d+)\s*$")
LOG_CHUNK_RE = re.compile(r'"GET /depot/(\d+)/chunk/([0-9a-fA-F]{40})')


def md5_cache_path(depot_id, sha1_hex, slice_start):
    key = f"steam/depot/{depot_id}/chunk/{sha1_hex}bytes={slice_start}-{slice_start + SLICE_SIZE - 1}"
    h = hashlib.md5(key.encode("ascii")).hexdigest()
    return os.path.join(CACHE_ROOT, h[-2:], h[-4:-2], h)


def parse_nginx_slice(path):
    if not os.path.exists(path):
        return None
    with open(path, "rb") as f:
        head = f.read(8192)
    km = KEY_RE.search(head)
    if not km:
        return None
    depot_id = int(km.group(1))
    sha1_hex = km.group(2).decode("ascii").lower()
    slice_start = int(km.group(3))

    http_idx = head.find(b"HTTP/")
    if http_idx < 0:
        return None
    hdr_end = head.find(b"\r\n\r\n", http_idx)
    if hdr_end < 0:
        return None
    body_offset = hdr_end + 4
    http_hdr = head[http_idx:hdr_end]

    file_size = os.path.getsize(path)
    actual_body_len = file_size - body_offset
    if actual_body_len <= 0:
        return None

    cl_m = CLEN_RE.search(http_hdr)
    if cl_m and int(cl_m.group(1)) != actual_body_len:
        return None

    total_len = None
    cr_m = CRANGE_RE.search(http_hdr)
    if cr_m:
        r_start = int(cr_m.group(1))
        r_end = int(cr_m.group(2))
        r_total = int(cr_m.group(3))
        if r_start != slice_start or (r_end - r_start + 1) != actual_body_len:
            return None
        total_len = r_total

    mtime = os.path.getmtime(path)
    return depot_id, sha1_hex, slice_start, body_offset, actual_body_len, total_len, mtime, path


def load_existing_hashes(idx_path):
    seen = set()
    if not os.path.exists(idx_path):
        return seen
    with open(idx_path, "rb") as f:
        data = f.read()
    for i in range(len(data) // REC_SIZE):
        sha1_b, _, _, _ = struct.unpack_from(REC_FMT, data, i * REC_SIZE)
        seen.add(sha1_b)
    return seen


def pack_depot(depot_id, chunks_map, prune=False):
    os.makedirs(PACK_DIR, exist_ok=True)
    pack_path = os.path.join(PACK_DIR, f"depot_{depot_id}.pack")
    idx_path = os.path.join(PACK_DIR, f"depot_{depot_id}.idx")
    existing = load_existing_hashes(idx_path)

    valid_chunks = []
    for sha1_hex, slices in chunks_map.items():
        sha1_b = bytes.fromhex(sha1_hex)
        if sha1_b in existing:
            continue
        slices.sort(key=lambda x: x[0])
        pos = 0
        ok = True
        expected_total = None
        for s_start, b_off, b_len, tot_len, mtime, path in slices:
            if s_start != pos:
                ok = False
                break
            if tot_len is not None:
                expected_total = tot_len
            pos += b_len
        if not ok or pos == 0:
            continue
        if expected_total is not None and pos != expected_total:
            continue
        min_mtime = min(x[4] for x in slices)
        valid_chunks.append((min_mtime, sha1_b, pos, slices))

    valid_chunks.sort(key=lambda x: x[0])
    if not valid_chunks:
        return 0, 0

    added_chunks = 0
    added_bytes = 0
    offset = os.path.getsize(pack_path) if os.path.exists(pack_path) else 0
    with open(pack_path, "ab") as pf, open(idx_path, "ab") as ixf:
        for _, sha1_b, chunk_len, slices in valid_chunks:
            buf_parts = []
            for _, b_off, b_len, _, _, path in slices:
                with open(path, "rb") as sf:
                    sf.seek(b_off)
                    buf_parts.append(sf.read(b_len))
            blob = b"".join(buf_parts)
            if len(blob) != chunk_len:
                continue
            pf.write(blob)
            ixf.write(struct.pack(REC_FMT, sha1_b, offset, chunk_len, 0))
            offset += chunk_len
            added_chunks += 1
            added_bytes += chunk_len
            if prune:
                for _, _, _, _, _, path in slices:
                    try:
                        os.remove(path)
                    except Exception:
                        pass
    return added_chunks, added_bytes


def collect_from_log(target_depot=None):
    seen_pairs = {}  # (depot_id, sha1_hex) -> order
    order = 0
    with open(ACCESS_LOG, "r", encoding="utf-8", errors="replace") as f:
        for ln in f:
            if "/chunk/" not in ln:
                continue
            m = LOG_CHUNK_RE.search(ln)
            if not m:
                continue
            dep_id = int(m.group(1))
            if target_depot and dep_id != target_depot:
                continue
            sha1_hex = m.group(2).lower()
            key = (dep_id, sha1_hex)
            if key not in seen_pairs:
                seen_pairs[key] = order
                order += 1

    by_depot = defaultdict(lambda: defaultdict(list))
    found = 0
    for (dep_id, sha1_hex), _ in seen_pairs.items():
        pos = 0
        while True:
            p = md5_cache_path(dep_id, sha1_hex, pos)
            parsed = parse_nginx_slice(p)
            if not parsed:
                break
            _, _, s_start, b_off, b_len, tot_len, mtime, path = parsed
            by_depot[dep_id][sha1_hex].append((s_start, b_off, b_len, tot_len, mtime, path))
            found += 1
            pos += SLICE_SIZE
            if tot_len is not None and pos >= tot_len:
                break
            if b_len < SLICE_SIZE:
                break
    return len(seen_pairs), found, by_depot


def collect_from_disk(target_depot=None):
    by_depot = defaultdict(lambda: defaultdict(list))
    scanned = 0
    for root, _, files in os.walk(CACHE_ROOT):
        for fn in files:
            p = os.path.join(root, fn)
            scanned += 1
            parsed = parse_nginx_slice(p)
            if not parsed:
                continue
            depot_id, sha1_hex, s_start, b_off, b_len, tot_len, mtime, path = parsed
            if target_depot and depot_id != target_depot:
                continue
            by_depot[depot_id][sha1_hex].append((s_start, b_off, b_len, tot_len, mtime, path))
    return scanned, 0, by_depot


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--depot", type=int, help="Pack a single depot ID")
    ap.add_argument("--all", action="store_true", help="Pack all depots found")
    ap.add_argument("--scan-disk", action="store_true", help="Walk full cache dir instead of MD5 log lookup")
    ap.add_argument("--prune", action="store_true", help="Remove original Nginx slice files after packing")
    args = ap.parse_args()
    if not args.depot and not args.all:
        ap.error("Specify --depot <id> or --all")

    if args.scan_disk:
        scanned, _, by_depot = collect_from_disk(args.depot)
    else:
        scanned, _, by_depot = collect_from_log(args.depot)

    total_c, total_b = 0, 0
    for dep_id in sorted(by_depot):
        c, b = pack_depot(dep_id, by_depot[dep_id], prune=args.prune)
        total_c += c
        total_b += b
        if c > 0:
            print(f"depot {dep_id}: packed {c} chunks ({b / 1048576:.2f} MB)")
    print(f"DONE: entries={scanned}, packed_chunks={total_c}, packed_mb={total_b / 1048576:.2f} MB")


if __name__ == "__main__":
    main()
