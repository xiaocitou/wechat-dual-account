# -*- coding: utf-8 -*-
"""Generate two chat-bubble ICO files (green / blue) using only the standard library."""
import os
import struct
import zlib

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(ROOT, "icons")


def make_png(size, bg, fg):
    r, g, b = bg
    fr, fg_, fb = fg
    rows = []
    radius = max(2, size // 5)
    for y in range(size):
        row = bytearray([0])  # PNG filter type 0
        for x in range(size):
            cx = min(max(x, radius), size - 1 - radius)
            cy = min(max(y, radius), size - 1 - radius)
            inside = (x - cx) ** 2 + (y - cy) ** 2 <= radius ** 2
            if not inside:
                row.extend([0, 0, 0, 0])
                continue
            bx, by = size / 2, size * 0.46
            rx, ry = size * 0.30, size * 0.20
            bubble = ((x - bx) / rx) ** 2 + ((y - by) / ry) ** 2 <= 1.0
            tail = (abs(x - (bx - rx * 0.35)) < size * 0.09) and (
                by + ry * 0.6 <= y <= by + ry * 1.25
            )
            if bubble or tail:
                row.extend([fr, fg_, fb, 255])
            else:
                row.extend([r, g, b, 255])
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def make_ico(path, bg, fg):
    sizes = [16, 24, 32, 48, 64, 128, 256]
    pngs = [(s, make_png(s, bg, fg)) for s in sizes]
    header = struct.pack("<HHH", 0, 1, len(pngs))
    offset = 6 + 16 * len(pngs)
    entries = b""
    data = b""
    for s, png in pngs:
        dim = 0 if s >= 256 else s
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset)
        data += png
        offset += len(png)
    with open(path, "wb") as f:
        f.write(header + entries + data)
    print("wrote", path, os.path.getsize(path), "bytes")


def generate():
    """Generate the default green/blue chat-bubble icons; returns their paths."""
    os.makedirs(OUT_DIR, exist_ok=True)
    green = os.path.join(OUT_DIR, "wechat_green.ico")
    blue = os.path.join(OUT_DIR, "wechat_blue.ico")
    make_ico(green, (7, 193, 96), (255, 255, 255))
    make_ico(blue, (30, 90, 200), (255, 255, 255))
    return green, blue


def main():
    generate()


if __name__ == "__main__":
    main()
