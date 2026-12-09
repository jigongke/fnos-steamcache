#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
WORK="/tmp/steamcache-aio-fpk"
rm -rf "$WORK"
mkdir -p "$WORK"
cd "$WORK"
/usr/trim/bin/fnpack create steamcache -t native
BASE="$WORK/steamcache"

mkdir -p "$BASE/app/server" "$BASE/app/www" "$BASE/app/scripts" "$BASE/app/docker" "$BASE/app/ui/images"
cp "$SCRIPT_DIR/app/server/server.py" "$BASE/app/server/server.py"
cp "$SCRIPT_DIR/app/www/index.html" "$BASE/app/www/index.html"
cp "$SCRIPT_DIR/app/scripts/"*.sh "$BASE/app/scripts/"
cp "$SCRIPT_DIR/app/docker/Dockerfile.prefill" "$BASE/app/docker/Dockerfile.prefill"
cp "$SCRIPT_DIR/manifest" "$BASE/manifest"
cp "$SCRIPT_DIR/ui/config" "$BASE/app/ui/config"
cp "$SCRIPT_DIR/config/privilege" "$BASE/config/privilege"
cp "$SCRIPT_DIR/cmd/main" "$BASE/cmd/main"
chmod +x "$BASE/app/server/server.py" "$BASE/cmd/main" "$BASE/app/scripts/"*.sh

python3 - <<'PY'
import struct, zlib
def make_png(size, path):
    w = h = size
    cx, cy = w * 0.5, h * 0.5
    r_outer = w * 0.42
    rows = []
    for y in range(h):
        row = bytearray([0])
        for x in range(w):
            bg_r = int(27 - (y / h) * 6)
            bg_g = int(40 - (y / h) * 14)
            bg_b = int(56 - (y / h) * 23)
            dist = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
            r, g, b, a = bg_r, bg_g, bg_b, 255
            if abs(dist - r_outer * 0.72) <= w * 0.065 or dist <= r_outer * 0.34:
                r, g, b = 102, 192, 244
            elif abs(y - cy) <= w * 0.06 and x < cx:
                r, g, b = 164, 208, 7
            row.extend((r, g, b, a))
        rows.append(bytes(row))
    raw = b"".join(rows)
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(png)

base = "/tmp/steamcache-aio-fpk/steamcache"
make_png(64, f"{base}/ICON.PNG")
make_png(256, f"{base}/ICON_256.PNG")
make_png(64, f"{base}/app/ui/images/icon_64.png")
make_png(256, f"{base}/app/ui/images/icon_256.png")
PY

/usr/trim/bin/fnpack build --nosign -d "$BASE"
cp -f "$WORK/steamcache.fpk" "$SCRIPT_DIR/steamcache-aio-2.0.0.fpk"
echo "Built: $SCRIPT_DIR/steamcache-aio-2.0.0.fpk"
