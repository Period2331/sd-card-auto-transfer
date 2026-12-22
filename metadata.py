from __future__ import annotations

import re
import struct
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import BinaryIO

_MIN_YEAR = 1970
_MAX_YEAR = 2100
_MAC_EPOCH_DELTA = 2082844800  # Seconds between 1904-01-01 and 1970-01-01 UTC
_CR3_UUID = bytes.fromhex("85c0b687820f11e08111f4ce462b6a48")

_TIFF_TYPE_SIZES: dict[int, int] = {
    1: 1,   # BYTE
    2: 1,   # ASCII
    3: 2,   # SHORT
    4: 4,   # LONG
    5: 8,   # RATIONAL
    6: 1,   # SBYTE
    7: 1,   # UNDEFINED
    8: 2,   # SSHORT
    9: 4,   # SLONG
    10: 8,  # SRATIONAL
    11: 4,  # FLOAT
    12: 8,  # DOUBLE
}

_TIFF_EXTENSIONS = {
    ".cr2", ".nef", ".arw", ".dng", ".orf", ".pef", ".srw", ".rw2", ".tif", ".tiff", ".3fr"
}
_JPEG_EXTENSIONS = {".jpg", ".jpeg"}
_ISOBMFF_EXTENSIONS = {".cr3", ".heic", ".heif", ".mp4", ".mov", ".m4v", ".3gp", ".insv"}

_EXIF_DT_RE = re.compile(
    r"^\s*(\d{4})[:\-](\d{2})[:\-](\d{2})[ T](\d{2}):(\d{2}):(\d{2})"
)
_ISO_DT_RE = re.compile(
    r"(\d{4})[:\-](\d{2})[:\-](\d{2})[T ](\d{2}):(\d{2}):(\d{2})"
)


def _is_valid_datetime(dt: datetime | None) -> bool:
    return dt is not None and _MIN_YEAR <= dt.year <= _MAX_YEAR


def _parse_exif_datetime(raw: str) -> datetime | None:
    """Parse EXIF datetime string like '2026:12:22 14:30:00' or '2026-12-22 14:30:00'."""
    if not raw:
        return None
    cleaned = raw.strip("\x00 \t\r\n")
    m = _EXIF_DT_RE.match(cleaned)
    if not m:
        return None
    year, month, day, hour, minute, second = (int(g) for g in m.groups())
    if not (_MIN_YEAR <= year <= _MAX_YEAR):
        return None
    try:
        return datetime(year, month, day, hour, minute, second)
    except ValueError:
        return None


def _parse_iso_datetime_local(raw: str) -> datetime | None:
    """Extract local wall-clock datetime from an ISO-8601 string without UTC shifting."""
    if not raw:
        return None
    m = _ISO_DT_RE.search(raw)
    if not m:
        return None
    year, month, day, hour, minute, second = (int(g) for g in m.groups())
    if not (_MIN_YEAR <= year <= _MAX_YEAR):
        return None
    try:
        return datetime(year, month, day, hour, minute, second)
    except ValueError:
        return None


def _read_ifd_entries(
    data: bytes,
    tiff_start: int,
    ifd_offset: int,
    endian: str,
) -> dict[int, tuple[int, int, bytes]]:
    """Parse a single TIFF IFD into ``tag -> (type_id, count, raw_value_or_offset_bytes)``."""
    entries: dict[int, tuple[int, int, bytes]] = {}
    pos = tiff_start + ifd_offset
    if pos < tiff_start or pos + 2 > len(data):
        return entries

    count = struct.unpack_from(f"{endian}H", data, pos)[0]
    pos += 2
    # Guard against corrupt huge entry counts
    max_entries = min(count, 2048)
    for _ in range(max_entries):
        if pos + 12 > len(data):
            break
        tag, type_id, val_count = struct.unpack_from(f"{endian}HHI", data, pos)
        val_field = data[pos + 8 : pos + 12]
        entries[tag] = (type_id, val_count, val_field)
        pos += 12
    return entries


def _read_ascii_from_entry(
    data: bytes,
    tiff_start: int,
    entry: tuple[int, int, bytes],
    endian: str,
) -> str | None:
    type_id, val_count, val_field = entry
    if type_id != 2 or val_count <= 0:
        return None
    total_bytes = val_count * _TIFF_TYPE_SIZES[type_id]
    if total_bytes <= 4:
        raw = val_field[:total_bytes]
    else:
        offset = struct.unpack(f"{endian}I", val_field)[0]
        abs_pos = tiff_start + offset
        if abs_pos < tiff_start or abs_pos + total_bytes > len(data):
            return None
        raw = data[abs_pos : abs_pos + total_bytes]
    return raw.decode("ascii", errors="ignore")


def _read_uint_from_entry(entry: tuple[int, int, bytes], endian: str) -> int | None:
    type_id, val_count, val_field = entry
    if val_count < 1:
        return None
    if type_id == 4:  # LONG
        return struct.unpack(f"{endian}I", val_field)[0]
    if type_id == 3:  # SHORT
        return struct.unpack(f"{endian}H", val_field[:2])[0]
    return None


def _read_tiff_exif_date(data: bytes, base_offset: int = 0) -> datetime | None:
    """Extract DateTimeOriginal / DateTimeDigitized / DateTime from a TIFF byte buffer."""
    if base_offset + 8 > len(data):
        return None
    byte_order = data[base_offset : base_offset + 2]
    if byte_order == b"II":
        endian = "<"
    elif byte_order == b"MM":
        endian = ">"
    else:
        return None

    magic = struct.unpack_from(f"{endian}H", data, base_offset + 2)[0]
    # Standard TIFF (0x002A), Olympus ORF (0x4F52), Panasonic RW2 (0x0055)
    if magic not in (0x002A, 0x4F52, 0x0055):
        return None

    ifd0_offset = struct.unpack_from(f"{endian}I", data, base_offset + 4)[0]
    if ifd0_offset == 0:
        return None

    ifd0 = _read_ifd_entries(data, base_offset, ifd0_offset, endian)
    if not ifd0:
        return None

    # First check Exif SubIFD (0x8769)
    exif_ifd_entry = ifd0.get(0x8769)
    if exif_ifd_entry is not None:
        exif_offset = _read_uint_from_entry(exif_ifd_entry, endian)
        if exif_offset:
            exif_ifd = _read_ifd_entries(data, base_offset, exif_offset, endian)
            for tag in (0x9003, 0x9004):  # DateTimeOriginal, DateTimeDigitized
                entry = exif_ifd.get(tag)
                if entry is not None:
                    raw = _read_ascii_from_entry(data, base_offset, entry, endian)
                    dt = _parse_exif_datetime(raw or "")
                    if _is_valid_datetime(dt):
                        return dt

    # Fallback to IFD0 DateTime (0x0132)
    dt_entry = ifd0.get(0x0132)
    if dt_entry is not None:
        raw = _read_ascii_from_entry(data, base_offset, dt_entry, endian)
        dt = _parse_exif_datetime(raw or "")
        if _is_valid_datetime(dt):
            return dt

    return None


def _read_tiff_exif_date_from_file(fp: BinaryIO, start_offset: int = 0, max_bytes: int = 512 * 1024) -> datetime | None:
    """Read header/metadata region of a TIFF-based RAW/TIFF file and parse EXIF date.

    If the IFD or ExifIFD points beyond the initial chunk (some RAW files store Exif
    or IFD0 further in), expands the read buffer up to a safe cap.
    """
    fp.seek(0, 2)
    file_size = fp.tell()
    if start_offset >= file_size:
        return None

    for limit in (max_bytes, 4 * 1024 * 1024):
        read_len = min(limit, file_size - start_offset)
        fp.seek(start_offset)
        buf = fp.read(read_len)
        dt = _read_tiff_exif_date(buf, 0)
        if dt is not None:
            return dt
        if read_len >= file_size - start_offset:
            break
    return None


def _read_jpeg_exif_date(fp: BinaryIO) -> datetime | None:
    """Scan JPEG APP1 Exif segments and extract EXIF date."""
    header = fp.read(2)
    if header != b"\xff\xd8":
        return None

    while True:
        marker_prefix = fp.read(1)
        if not marker_prefix:
            return None
        if marker_prefix != b"\xff":
            continue

        # Skip any fill 0xFF bytes
        marker_byte = fp.read(1)
        while marker_byte == b"\xff":
            marker_byte = fp.read(1)
        if not marker_byte:
            return None

        marker = marker_byte[0]
        # SOS (Start of Scan) or EOI (End of Image)
        if marker in (0xDA, 0xD9):
            return None
        # Standalone markers without length
        if marker == 0x01 or (0xD0 <= marker <= 0xD7):
            continue

        length_bytes = fp.read(2)
        if len(length_bytes) != 2:
            return None
        seg_len = struct.unpack(">H", length_bytes)[0]
        if seg_len < 2:
            return None
        payload_len = seg_len - 2

        if marker == 0xE1 and payload_len >= 14:
            payload = fp.read(payload_len)
            if len(payload) == payload_len and payload.startswith(b"Exif\x00\x00"):
                dt = _read_tiff_exif_date(payload, 6)
                if dt is not None:
                    return dt
        else:
            fp.seek(payload_len, 1)


def _read_raf_exif_date(fp: BinaryIO) -> datetime | None:
    """Extract EXIF date from embedded JPEG inside a Fujifilm RAF file."""
    header = fp.read(96)
    if len(header) < 88 or not header.startswith(b"FUJIFILMCCD-RAW"):
        return None
    jpeg_offset = struct.unpack_from(">I", header, 84)[0]
    if jpeg_offset <= 0:
        return None
    fp.seek(jpeg_offset)
    return _read_jpeg_exif_date(fp)


def _iter_isobmff_boxes(
    fp: BinaryIO,
    start: int,
    end: int,
):
    """Yield ``(box_type, payload_start, box_end)`` tuples within ``[start, end)``."""
    pos = start
    while pos + 8 <= end:
        fp.seek(pos)
        header = fp.read(8)
        if len(header) < 8:
            break
        size, box_type = struct.unpack(">I4s", header)
        header_len = 8
        if size == 1:
            ext = fp.read(8)
            if len(ext) < 8:
                break
            size = struct.unpack(">Q", ext)[0]
            header_len = 16
        elif size == 0:
            size = end - pos

        if size < header_len or pos + size > end:
            break

        payload_start = pos + header_len
        box_end = pos + size
        yield box_type, payload_start, box_end
        pos = box_end


def _parse_cr3_uuid_exif(fp: BinaryIO, start: int, end: int) -> datetime | None:
    """Parse Canon CR3 ``uuid`` metadata box (85c0b687...) searching CMT2/CMT1."""
    if end - start < 16:
        return None
    fp.seek(start)
    uuid_bytes = fp.read(16)
    if uuid_bytes != _CR3_UUID:
        return None

    cmt1_date: datetime | None = None
    for box_type, p_start, b_end in _iter_isobmff_boxes(fp, start + 16, end):
        if box_type == b"CMT2":
            size = b_end - p_start
            if 0 < size <= 2 * 1024 * 1024:
                fp.seek(p_start)
                dt = _read_tiff_exif_date(fp.read(size), 0)
                if dt is not None:
                    return dt
        elif box_type == b"CMT1" and cmt1_date is None:
            size = b_end - p_start
            if 0 < size <= 2 * 1024 * 1024:
                fp.seek(p_start)
                cmt1_date = _read_tiff_exif_date(fp.read(size), 0)
    return cmt1_date


def _parse_qt_day_text(fp: BinaryIO, start: int, end: int) -> datetime | None:
    """Extract date string from QuickTime ``©day`` atom or Apple metadata ``data`` box."""
    size = end - start
    if size <= 0 or size > 4096:
        return None
    fp.seek(start)
    raw = fp.read(size)
    # Try plain UTF-8 / latin-1 text scan for ISO date
    text = raw.decode("utf-8", errors="ignore")
    dt = _parse_iso_datetime_local(text)
    if _is_valid_datetime(dt):
        return dt
    return None


def _parse_udta_or_meta_date(fp: BinaryIO, start: int, end: int, is_meta: bool = False) -> datetime | None:
    """Recursively inspect ``udta`` / ``meta`` / ``ilst`` boxes for creation date strings."""
    scan_start = start
    if is_meta:
        # FullBox 'meta' usually has 4-byte version/flags; some QuickTime files omit it.
        if end - start < 8:
            return None
        fp.seek(start + 4)
        peek_type = fp.read(4)
        if peek_type not in (b"hdlr", b"ilst", b"keys"):
            # Possibly has 4-byte version/flags
            scan_start = start + 4
        else:
            scan_start = start

    for box_type, p_start, b_end in _iter_isobmff_boxes(fp, scan_start, end):
        if box_type == b"\xa9day":
            dt = _parse_qt_day_text(fp, p_start, b_end)
            if dt is not None:
                return dt
        elif box_type == b"meta":
            dt = _parse_udta_or_meta_date(fp, p_start, b_end, is_meta=True)
            if dt is not None:
                return dt
        elif box_type == b"ilst":
            dt = _parse_udta_or_meta_date(fp, p_start, b_end, is_meta=False)
            if dt is not None:
                return dt
        elif box_type == b"com.apple.quicktime.creationdate":
            dt = _parse_qt_day_text(fp, p_start, b_end)
            if dt is not None:
                return dt
    return None


def _parse_mvhd_date(fp: BinaryIO, start: int, end: int) -> datetime | None:
    """Parse ``mvhd`` creation_time (seconds since 1904-01-01 UTC) and convert to local time."""
    length = end - start
    if length < 12:
        return None
    fp.seek(start)
    version_flags = fp.read(4)
    if len(version_flags) < 4:
        return None
    version = version_flags[0]
    if version == 0:
        raw = fp.read(4)
        if len(raw) < 4:
            return None
        mac_time = struct.unpack(">I", raw)[0]
    elif version == 1:
        raw = fp.read(8)
        if len(raw) < 8:
            return None
        mac_time = struct.unpack(">Q", raw)[0]
    else:
        return None

    if mac_time == 0:
        return None
    unix_ts = mac_time - _MAC_EPOCH_DELTA
    try:
        dt_utc = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=unix_ts)
        dt_local = dt_utc.astimezone().replace(tzinfo=None)
    except (OverflowError, OSError, ValueError):
        return None

    return dt_local if _is_valid_datetime(dt_local) else None


def _read_isobmff_date(fp: BinaryIO) -> tuple[datetime, str] | None:
    """Parse ISO BMFF / QuickTime container (MP4, MOV, M4V, 3GP, CR3, HEIC, HEIF).

    Priority: CR3 EXIF (``exif``) > QuickTime ``©day``/ISO string (``video``) > ``mvhd`` (``video``).
    """
    fp.seek(0, 2)
    file_size = fp.tell()
    if file_size < 16:
        return None

    exif_dt: datetime | None = None
    day_dt: datetime | None = None
    mvhd_dt: datetime | None = None

    for box_type, p_start, b_end in _iter_isobmff_boxes(fp, 0, file_size):
        if box_type != b"moov":
            continue
        for sub_type, sub_start, sub_end in _iter_isobmff_boxes(fp, p_start, b_end):
            if sub_type == b"uuid" and exif_dt is None:
                exif_dt = _parse_cr3_uuid_exif(fp, sub_start, sub_end)
            elif sub_type == b"udta" and day_dt is None:
                day_dt = _parse_udta_or_meta_date(fp, sub_start, sub_end, is_meta=False)
            elif sub_type == b"meta" and day_dt is None:
                day_dt = _parse_udta_or_meta_date(fp, sub_start, sub_end, is_meta=True)
            elif sub_type == b"mvhd" and mvhd_dt is None:
                mvhd_dt = _parse_mvhd_date(fp, sub_start, sub_end)

    if exif_dt is not None:
        return exif_dt, "exif"
    if day_dt is not None:
        return day_dt, "video"
    if mvhd_dt is not None:
        return mvhd_dt, "video"
    return None


def get_shooting_datetime(file_path: Path) -> tuple[datetime, str]:
    """Return ``(datetime, source)`` for a media file.

    ``source`` is one of ``"exif"``, ``"video"``, or ``"mtime"``.
    Always falls back cleanly to file modification time on missing/corrupt metadata.
    """
    ext = file_path.suffix.lower()
    try:
        with file_path.open("rb") as fp:
            if ext in _JPEG_EXTENSIONS:
                dt = _read_jpeg_exif_date(fp)
                if dt is not None:
                    return dt, "exif"
            elif ext == ".raf":
                dt = _read_raf_exif_date(fp)
                if dt is not None:
                    return dt, "exif"
            elif ext in _TIFF_EXTENSIONS:
                dt = _read_tiff_exif_date_from_file(fp)
                if dt is not None:
                    return dt, "exif"
            elif ext in _ISOBMFF_EXTENSIONS:
                result = _read_isobmff_date(fp)
                if result is not None:
                    return result
    except OSError:
        pass
    except Exception:
        pass

    mtime = file_path.stat().st_mtime
    return datetime.fromtimestamp(mtime), "mtime"


def get_shooting_date(file_path: Path) -> date:
    """Return the shooting date (local calendar date) of a media file."""
    dt, _ = get_shooting_datetime(file_path)
    return dt.date()
