from __future__ import annotations

import struct
from pathlib import Path


def _is_inside_sd_card(x: int, y: int) -> bool:
    """Return True if pixel (x, y) on a 32x32 grid lies inside the SD card silhouette."""
    # Main card body: x in [5, 26], y in [2, 29]
    if x < 5 or x > 26 or y < 2 or y > 29:
        return False
    # Classic top-right notched corner
    if x - y > 18:
        return False
    # Slight bottom corner rounding
    if y == 29 and (x == 5 or x == 26):
        return False
    if y == 2 and x == 5:
        return False
    return True


def _build_sd_icon_ico_bytes(size: int = 32) -> bytes:
    """Generate a valid 32x32 32-bpp BGRA Windows .ico file in pure Python."""
    # Pixels stored top-to-bottom first, then flipped bottom-up for BMP DIB
    top_down: list[list[tuple[int, int, int, int]]] = [
        [(0, 0, 0, 0) for _ in range(size)] for _ in range(size)
    ]

    for y in range(size):
        for x in range(size):
            if not _is_inside_sd_card(x, y):
                continue

            # Subtle vertical blue/teal gradient for card body
            t = (y - 2) / 27.0
            r = int(28 - 10 * t)
            g = int(130 - 38 * t)
            b = int(222 - 42 * t)
            a = 255

            # Border highlight / shading
            on_left_or_top = x == 5 or y == 2
            on_right_or_bottom = x == 26 or y == 29 or (x - y == 18)
            if on_left_or_top:
                r, g, b = min(255, r + 32), min(255, g + 32), min(255, b + 28)
            elif on_right_or_bottom:
                r, g, b = max(0, r - 18), max(0, g - 28), max(0, b - 35)

            # Gold contact pins near top
            if 5 <= y <= 10 and x in (8, 9, 11, 12, 14, 15, 17, 18):
                if y == 5:
                    r, g, b = 255, 228, 122
                else:
                    r, g, b = 240, 192, 52

            # White inner label area
            if 14 <= y <= 26 and 8 <= x <= 23:
                r, g, b = 242, 247, 252
                # Small downward arrow accent inside label (meaning "import/copy")
                if (
                    (x in (15, 16) and 16 <= y <= 21)
                    or (y == 21 and 12 <= x <= 19)
                    or (y == 22 and 13 <= x <= 18)
                    or (y == 23 and 14 <= x <= 17)
                    or (y == 24 and x in (15, 16))
                ):
                    r, g, b = 24, 118, 210

            top_down[y][x] = (b, g, r, a)

    xor_bytes = bytearray()
    for y in range(size - 1, -1, -1):  # bottom-up DIB order
        for x in range(size):
            xor_bytes.extend(top_down[y][x])

    # 1-bit AND mask, rows padded to 4-byte boundary (32 px = 4 bytes/row)
    and_bytes = bytearray()
    for y in range(size - 1, -1, -1):
        row_bits = 0
        for x in range(size):
            alpha = top_down[y][x][3]
            if alpha == 0:
                row_bits |= 1 << (31 - x)
        and_bytes.extend(struct.pack(">I", row_bits))

    # BITMAPINFOHEADER (40 bytes); biHeight is 2 * size for ICO XOR + AND masks
    bmp_header = struct.pack(
        "<IIIHHIIIIII",
        40,              # biSize
        size,            # biWidth
        size * 2,        # biHeight
        1,               # biPlanes
        32,              # biBitCount
        0,               # biCompression (BI_RGB)
        len(xor_bytes),  # biSizeImage
        0,               # biXPelsPerMeter
        0,               # biYPelsPerMeter
        0,               # biClrUsed
        0,               # biClrImportant
    )

    image_data = bmp_header + bytes(xor_bytes) + bytes(and_bytes)
    icon_dir = struct.pack("<HHH", 0, 1, 1)  # reserved=0, type=1 (ICO), count=1
    icon_entry = struct.pack(
        "<BBBBHHII",
        size,
        size,
        0,                # color count
        0,                # reserved
        1,                # planes
        32,               # bit count
        len(image_data),  # bytes in res
        6 + 16,           # offset to image data
    )
    return icon_dir + icon_entry + image_data


def ensure_icon_file(path: Path) -> Path:
    """Create the SD card .ico file if it does not already exist, and return its path."""
    if not path.exists() or path.stat().st_size == 0:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_build_sd_icon_ico_bytes(32))
    return path
