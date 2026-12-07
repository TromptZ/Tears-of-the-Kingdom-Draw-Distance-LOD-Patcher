"""Turn the game screenshots into the 330x186 previews of the window.

The screenshots are 1366x768 PNG files taken in game. They are decoded here
with the standard library plus numpy (both ship with the portable runtime),
resampled with a Lanczos window and cropped in the centre, so the aspect ratio
of the game is kept and the previews land exactly on 330x186.

    python tools/make_previews.py [source folder]

The default source folder is the one used during development. When it is not
there, the previews already in assets/ are left alone.
"""

from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ASSETS = HERE.parent / "assets"
DEFAULT_SOURCE = Path(r"C:\Users\Gui\Desktop\Totk - Draw Distance and LOD patcher")
W, H = 330, 186

SOURCES = (
    ("Vanilla(Off).png", "preview_vanilla.png"),
    ("Subtle 1.20x.png", "preview_subtle.png"),
    ("Balanced 1.35x.png", "preview_balanced.png"),
    ("Extended 1.50x.png", "preview_extended.png"),
)


# --------------------------------------------------------------------------- #
# reading and writing PNG
# --------------------------------------------------------------------------- #
def read_png(path):
    """Decode a true colour PNG (8 bit, RGB or RGBA, not interlaced)."""
    data = Path(path).read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"{path} is not a PNG file")
    pos = 8
    header = None
    payload = bytearray()
    palette = None
    while pos < len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        tag = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        if tag == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif tag == b"IDAT":
            payload += body
        elif tag == b"PLTE":
            palette = body
        pos += 12 + length
    if header is None:
        raise ValueError(f"{path} has no image header")
    width, height, depth, color, _, _, interlace = header
    if depth != 8 or interlace != 0:
        raise ValueError(f"{path}: only 8 bit, non interlaced PNG is supported")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color)
    if channels is None:
        raise ValueError(f"{path}: unsupported colour type {color}")
    stride = width * channels
    raw = zlib.decompress(bytes(payload))
    if len(raw) != height * (stride + 1):
        raise ValueError(f"{path}: the pixel data has an unexpected size")

    out = np.zeros((height, width, channels), np.uint8)
    previous = np.zeros((width, channels), np.uint8)
    for y in range(height):
        base = y * (stride + 1)
        kind = raw[base]
        line = np.frombuffer(raw, dtype=np.uint8, count=stride, offset=base + 1)
        row = line.reshape(width, channels)
        if kind == 0:
            decoded = row.astype(np.uint8).copy()
        elif kind == 1:
            decoded = np.cumsum(row, axis=0, dtype=np.uint16).astype(np.uint8)
        elif kind == 2:
            decoded = (row.astype(np.uint16) + previous).astype(np.uint8)
        elif kind in (3, 4):
            decoded = np.zeros((width, channels), np.uint8)
            for c in range(channels):
                prev_c = previous[:, c]
                cur_c = row[:, c]
                for x in range(width):
                    left = decoded[x - 1, c] if x else 0
                    up = prev_c[x]
                    corner = prev_c[x - 1] if x else 0
                    if kind == 3:
                        guess = (int(left) + int(up)) >> 1
                    else:
                        p = int(left) + int(up) - int(corner)
                        pa = abs(p - int(left))
                        pb = abs(p - int(up))
                        pc = abs(p - int(corner))
                        if pa <= pb and pa <= pc:
                            guess = int(left)
                        elif pb <= pc:
                            guess = int(up)
                        else:
                            guess = int(corner)
                    decoded[x, c] = (int(cur_c[x]) + guess) & 0xFF
        else:
            raise ValueError(f"{path}: unsupported filter {kind}")
        out[y] = decoded
        previous = decoded

    if color == 3:
        if palette is None:
            raise ValueError(f"{path}: indexed image without a palette")
        table = np.frombuffer(palette, dtype=np.uint8).reshape(-1, 3)
        out = table[out[:, :, 0] % len(table)]
    elif color == 0:
        out = np.repeat(out, 3, axis=2)
    elif color == 4:
        out = np.repeat(out[:, :, :1], 3, axis=2)
    if out.shape[2] == 3:
        alpha = np.full((height, width, 1), 255, np.uint8)
        out = np.concatenate((out, alpha), axis=2)
    return out


def write_png(path, pixels):
    """Write an RGB PNG from a HxWx3 uint8 array."""
    height, width, _ = pixels.shape
    rows = pixels.reshape(height, width * 3)
    raw = b"".join(b"\x00" + row.tobytes() for row in rows)

    def chunk(tag, body):
        data = tag + body
        return (struct.pack(">I", len(body)) + data
                + struct.pack(">I", zlib.crc32(data) & 0xFFFFFFFF))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
                           + chunk(b"IDAT", zlib.compress(raw, 9))
                           + chunk(b"IEND", b""))


# --------------------------------------------------------------------------- #
# Lanczos resampling
# --------------------------------------------------------------------------- #
def lanczos(x, radius=3.0):
    x = np.asarray(x, dtype=np.float64)
    out = np.zeros_like(x)
    inner = np.abs(x) < radius
    values = x[inner]
    out[inner] = np.sinc(values) * np.sinc(values / radius)
    return out


def weights(src_len, dst_len, scale, crop):
    """A dst_len x src_len matrix of normalised Lanczos weights."""
    centers = (np.arange(dst_len) + 0.5 - crop) / scale - 0.5
    support = 3.0 / scale
    matrix = np.zeros((dst_len, src_len), np.float32)
    for j, center in enumerate(centers):
        low = max(0, int(np.floor(center - support)))
        high = min(src_len, int(np.ceil(center + support)) + 1)
        index = np.arange(low, high)
        values = lanczos((index - center) * scale)
        total = values.sum()
        if total:
            matrix[j, low:high] = values / total
    return matrix


def resize(pixels, width, height):
    """Cover the 330x186 frame, crop the extra border, keep the aspect."""
    src_h, src_w, _ = pixels.shape
    scale = max(width / src_w, height / src_h)
    crop_x = (src_w * scale - width) / 2.0
    crop_y = (src_h * scale - height) / 2.0
    wx = weights(src_w, width, scale, crop_x)
    wy = weights(src_h, height, scale, crop_y)
    image = pixels.astype(np.float32)
    alpha = image[:, :, 3:4] / 255.0
    rgb = image[:, :, :3] * alpha + 12.0 * (1.0 - alpha)
    out = np.empty((height, width, 3), np.float32)
    for c in range(3):
        out[:, :, c] = wy @ rgb[:, :, c] @ wx.T
    return np.clip(np.rint(out), 0, 255).astype(np.uint8)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    source = Path(argv[0]) if argv else DEFAULT_SOURCE
    if not source.is_dir():
        print(f"previews: {source} not found, nothing to do")
        return 0
    ASSETS.mkdir(parents=True, exist_ok=True)
    for name, target in SOURCES:
        path = source / name
        if not path.is_file():
            print(f"previews: missing {path}")
            continue
        pixels = read_png(path)
        frame = resize(pixels, W, H)
        write_png(ASSETS / target, frame)
        print(f"previews: {target} {frame.shape[1]}x{frame.shape[0]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
