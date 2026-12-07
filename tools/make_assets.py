"""Build the empty preview and the Triforce icon of the Draw Distance Patcher.

Pure Python, no third party modules: every pixel is painted here and written
as PNG, so the assets can be rebuilt on any machine with the portable runtime.
The four game previews come from real screenshots and are built by
tools/make_previews.py.
"""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
ASSETS = HERE.parent / "assets"

W, H = 330, 186
HORIZON = 118


def clamp(value, low=0.0, high=255.0):
    return max(low, min(high, value))


def blend(a, b, t):
    return tuple(a[i] + (b[i] - a[i]) * t for i in range(3))


def png_bytes(width, height, rows):
    raw = b"".join(b"\x00" + bytes(row) for row in rows)

    def chunk(tag, data):
        body = tag + data
        return (struct.pack(">I", len(data)) + body
                + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def canvas(width, height):
    return [bytearray(width * 3) for _ in range(height)]


def put(rows, x, y, color):
    if 0 <= x < len(rows[0]) // 3 and 0 <= y < len(rows):
        p = x * 3
        rows[y][p] = int(clamp(color[0]))
        rows[y][p + 1] = int(clamp(color[1]))
        rows[y][p + 2] = int(clamp(color[2]))


def gradient(rows, top, bottom, y0, y1):
    span = max(1, y1 - y0)
    for y in range(y0, y1 + 1):
        color = blend(top, bottom, (y - y0) / span)
        p = 0
        for _x in range(len(rows[0]) // 3):
            rows[y][p:p + 3] = bytes((int(color[0]), int(color[1]), int(color[2])))
            p += 3


def disc(rows, cx, cy, radius, color):
    r2 = radius * radius
    for y in range(int(cy - radius), int(cy + radius) + 1):
        for x in range(int(cx - radius), int(cx + radius) + 1):
            if (x - cx) ** 2 + (y - cy) ** 2 <= r2:
                put(rows, x, y, color)


def ridge(rows, base_y, amplitude, phase, color, x0=0, x1=W - 1):
    for x in range(x0, x1 + 1):
        t = x / W
        top = (base_y - amplitude * (0.55 + 0.45 * math.sin(t * 9.0 + phase))
               - amplitude * 0.35 * math.sin(t * 23.0 + phase * 2.0))
        for y in range(int(top), H):
            put(rows, x, y, color)


def tree(rows, x, base_y, height, color, wide=1.0):
    trunk = blend(color, (52, 38, 28), 0.35)
    for y in range(int(base_y - height * 0.28), int(base_y + 1)):
        put(rows, x, y, trunk)
        put(rows, x - 1, y, trunk)
    layers = 3
    for layer in range(layers):
        top = base_y - height + height * 0.28 * layer
        half = height * wide * (0.16 + 0.13 * layer)
        row_y = int(top)
        rows_down = int(height * 0.34)
        for step in range(rows_down):
            y = row_y + step
            spread = half * (1.0 - step / max(1, rows_down - 1))
            for dx in range(-int(spread), int(spread) + 1):
                put(rows, x + dx, y, color)


def rock(rows, x, base_y, width, height, color):
    for y in range(int(base_y - height), int(base_y + 1)):
        t = (base_y - y) / max(1.0, height)
        half = width * 0.5 * math.sqrt(max(0.0, 1.0 - (1.0 - t) ** 2))
        for dx in range(-int(half), int(half) + 1):
            shade = 0.92 + 0.08 * math.cos(dx / max(1.0, half) * 1.4)
            put(rows, x + dx, y, tuple(c * shade for c in color))


def scene(level, gray=False):
    """level 0 is vanilla, 1..3 add the farther objects of each preset."""
    rows = canvas(W, H)
    if gray:
        sky_top, sky_bottom = (216, 219, 223), (238, 240, 242)
        far, mid = (196, 200, 205), (176, 181, 187)
        ground_top, ground_bottom = (190, 195, 200), (166, 172, 178)
        haze = (226, 229, 233)
    else:
        sky_top, sky_bottom = (150, 206, 238), (226, 241, 250)
        far, mid = (176, 202, 219), (150, 182, 158)
        ground_top, ground_bottom = (116, 158, 92), (74, 116, 60)
        haze = (222, 238, 247)

    gradient(rows, sky_top, sky_bottom, 0, HORIZON)
    if not gray:
        disc(rows, 262, 38, 13, (255, 247, 214))

    # three ridges, farther ones lighter
    for ridge_phase, ridge_y, ridge_amp, ridge_color in (
            (0.4, HORIZON - 26, 16, far),
            (2.1, HORIZON - 12, 12, blend(far, mid, 0.55)),
            (4.2, HORIZON + 2, 9, mid)):
        ridge(rows, ridge_y, ridge_amp, ridge_phase, ridge_color)

    gradient(rows, ground_top, ground_bottom, HORIZON - 2, H - 1)
    if not gray:
        for y in range(HORIZON - 2, HORIZON + 12):
            alpha = 1.0 - (y - (HORIZON - 2)) / 14.0
            for x in range(W):
                p = x * 3
                old = tuple(rows[y][p:p + 3])
                rows[y][p:p + 3] = bytes(int(v) for v in blend(haze, old, alpha))

    # deterministic scatter: distance 0 is near, 1 is at the horizon
    limit = (0.42, 0.62, 0.80, 1.0)[level]
    trees = []
    for i in range(26):
        d = (i * 0.6180339887) % 1.0
        if d > limit:
            continue
        x = int(18 + ((i * 97) % (W - 36)))
        trees.append((d, x, 8.0 + 58.0 * (1.0 - 0.72 * d)))
    rocks = []
    for i in range(10):
        d = (i * 0.4142135623) % 1.0
        if d > limit:
            continue
        x = int(24 + ((i * 131 + 40) % (W - 48)))
        rocks.append((d, x, 4.0 + 16.0 * (1.0 - 0.7 * d)))

    items = [("tree", d, x, h) for d, x, h in trees]
    items += [("rock", d, x, h) for d, x, h in rocks]
    items.sort(key=lambda item: item[1], reverse=True)

    for kind, d, x, size in items:
        base_y = 158 - d * 36
        shade = 0.62 + 0.38 * (1.0 - d)
        if gray:
            color = (120 + 40 * (1.0 - d), 124 + 40 * (1.0 - d), 129 + 40 * (1.0 - d))
        elif kind == "tree":
            color = tuple(c * shade for c in (52, 104, 58))
        else:
            color = tuple(c * shade for c in (128, 128, 124))
        if kind == "tree":
            tree(rows, x, int(base_y), size, color, wide=0.9 + 0.2 * (1.0 - d))
        else:
            rock(rows, x, int(base_y), int(size * 1.6), int(size), color)

    return rows


def rounded_square(size, color, radius):
    rows = canvas(size, size)
    r2 = radius * radius
    for y in range(size):
        for x in range(size):
            dx = max(radius - x, 0, x - (size - 1 - radius))
            dy = max(radius - y, 0, y - (size - 1 - radius))
            if dx * dx + dy * dy <= r2:
                put(rows, x, y, color)
    return rows


# Triforce icon, same visual family as the other TromptZ patchers: one solid
# dark blue square and three gold triangles. No glow, no outline, so the mark
# stays readable in the 16 and 24 px title bar sizes.
ICON_BACKGROUND = (11, 37, 69)      # #0B2545
ICON_GOLD = (244, 196, 48)          # #F4C430


def triangle_sign(point, a, b):
    return ((point[0] - b[0]) * (a[1] - b[1])
            - (a[0] - b[0]) * (point[1] - b[1]))


def in_triangle(point, a, b, c):
    d1 = triangle_sign(point, a, b)
    d2 = triangle_sign(point, b, c)
    d3 = triangle_sign(point, c, a)
    negative = d1 < 0 or d2 < 0 or d3 < 0
    positive = d1 > 0 or d2 > 0 or d3 > 0
    return not (negative and positive)


def triforce(size):
    """The three triangles, from the outer apex to the two lower corners."""
    margin = size * 0.15
    span = size - margin * 2.0
    height = span * math.sqrt(3.0) / 2.0
    top = (size - height) / 2.0
    cx = size / 2.0
    apex = (cx, top)
    bottom = (cx, top + height)
    left = (cx - span / 2.0, top + height)
    right = (cx + span / 2.0, top + height)
    mid_left = (cx - span / 4.0, top + height / 2.0)
    mid_right = (cx + span / 4.0, top + height / 2.0)
    return (
        (apex, mid_left, mid_right),
        (mid_left, left, bottom),
        (mid_right, bottom, right),
    )


def icon(size):
    rows = [bytearray(bytes(ICON_BACKGROUND) * size) for _ in range(size)]
    shapes = triforce(size)
    # Low resolutions get a pure two colour mark with a hard threshold; larger
    # ones get supersampled edges for a clean silhouette.
    solid = size <= 24
    samples = 8 if solid else (4 if size <= 64 else 2)
    step = 1.0 / samples
    for y in range(size):
        for x in range(size):
            hits = 0
            for sy in range(samples):
                py = y + (sy + 0.5) * step
                for sx in range(samples):
                    px = x + (sx + 0.5) * step
                    for shape in shapes:
                        if in_triangle((px, py), *shape):
                            hits += 1
                            break
            coverage = hits / float(samples * samples)
            if solid:
                color = ICON_GOLD if coverage >= 0.5 else ICON_BACKGROUND
            else:
                color = blend(ICON_BACKGROUND, ICON_GOLD, coverage)
            put(rows, x, y, color)
    return rows


def build_icon():
    sizes = (256, 128, 64, 48, 32, 24, 16)
    payloads = []
    for size in sizes:
        payloads.append((size, png_bytes(size, size, icon(size))))
    header = struct.pack("<HHH", 0, 1, len(payloads))
    offset = 6 + 16 * len(payloads)
    entries = bytearray()
    blob = bytearray()
    for size, data in payloads:
        width = 0 if size == 256 else size
        entries += struct.pack("<BBBBHHII", width, width, 0, 0, 1, 32,
                               len(data), offset)
        blob += data
        offset += len(data)
    (ASSETS / "icon.ico").write_bytes(header + bytes(entries) + bytes(blob))
    (ASSETS / "icon.png").write_bytes(dict(payloads)[256])


def main():
    ASSETS.mkdir(parents=True, exist_ok=True)
    (ASSETS / "preview_none.png").write_bytes(
        png_bytes(W, H, [bytearray(bytes((235, 235, 235)) * W) for _ in range(H)]))
    build_icon()
    print("assets: empty preview and icon written")


if __name__ == "__main__":
    main()
