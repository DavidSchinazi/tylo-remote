#!/usr/bin/env python3
"""Draws the PWA icons (web/icons/*.png) with no dependencies: a thin white ring and a warm dot on charcoal."""

import math
import pathlib
import struct
import zlib

OUT = pathlib.Path(__file__).resolve().parent.parent / "web" / "icons"


def png(size: int) -> bytes:
    rows = []
    c = size / 2
    ring_r, ring_w, dot_r = size * 0.30, size * 0.035, size * 0.085
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            # Background: vertical charcoal gradient.
            t = y / size
            bg = (int(0x3A - 0x1A * t), int(0x3B - 0x1A * t), int(0x3E - 0x1A * t))
            d = math.hypot(x + 0.5 - c, y + 0.5 - c)
            ring = max(0.0, min(1.0, ring_w / 2 + 0.5 - abs(d - ring_r)))
            dot = max(0.0, min(1.0, dot_r + 0.5 - d))
            r, g, b = bg
            r, g, b = (r + (255 - r) * ring, g + (255 - g) * ring, b + (255 - b) * ring)
            r, g, b = (r + (255 - r) * dot, g + (90 - g) * dot, b + (0 - b) * dot)
            row += bytes((int(r), int(g), int(b)))
        rows.append(bytes(row))
    raw = zlib.compress(b"".join(rows), 9)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", raw)
        + chunk(b"IEND", b"")
    )


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for size in (180, 192, 512):
        (OUT / f"icon-{size}.png").write_bytes(png(size))
        print(f"wrote icon-{size}.png")
