from __future__ import annotations

import os
import re
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from config import VALID_DATE_FORMATS
from metadata import get_shooting_datetime

IGNORED_DIR_NAMES: set[str] = {
    "system volume information",
    "$recycle.bin",
    ".trashes",
    ".spotlight-v100",
    ".fseventsd",
    "found.000",
}

RAW_EXTENSIONS: frozenset[str] = frozenset({
    ".cr2", ".cr3", ".nef", ".arw", ".dng", ".raf", ".orf", ".rw2", ".pef", ".srw", ".3fr"
})
JPG_EXTENSIONS: frozenset[str] = frozenset({".jpg", ".jpeg"})

_COPY_CHUNK_SIZE = 1024 * 1024  # 1 MB
_PROGRESS_REPORT_INTERVAL_SEC = 0.12
_SPEED_WINDOW_SEC = 3.0
_INVALID_FOLDER_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})


def validate_folder_name(name: str) -> tuple[str, str | None]:
    """Validate a single destination folder name (cross-platform Windows + macOS safe).

    Returns ``(cleaned_name, error_message)``. An empty string is valid and means
    "use the default shooting date folder name".
    """
    cleaned = (name or "").strip()
    if not cleaned:
        return "", None
    if cleaned in (".", "..") or _INVALID_FOLDER_CHARS_RE.search(cleaned):
        return "", '資料夾名稱不可包含 \\ / : * ? " < > | 或控制字元'
    if cleaned.endswith("."):
        return "", "資料夾名稱結尾不可為句點（.）"
    base_upper = cleaned.split(".", 1)[0].upper()
    if base_upper in _WINDOWS_RESERVED_NAMES:
        return "", f"資料夾名稱不可使用系統保留名稱（{base_upper}）"
    return cleaned, None


def apply_date_suffix(date_str: str, suffix: str) -> str:
    """Append ``suffix`` after ``date_str``, inserting ``_`` if no separator is given."""
    raw = (suffix or "").rstrip()
    if not raw.strip():
        return date_str
    if raw[0] in (" ", "_", "-", ".", "(", "（"):
        return f"{date_str}{raw}"
    return f"{date_str}_{raw}"


def format_date_str(iso_date: str, date_format: str = "YYYY-MM-DD") -> str:
    """Format an ISO ``YYYY-MM-DD`` date string into the configured folder format."""
    parts = (iso_date or "").split("-")
    if len(parts) != 3:
        return iso_date
    try:
        y, m, d = int(parts[0]), int(parts[1]), int(parts[2])
    except ValueError:
        return iso_date

    if date_format == "YYYY-MM-DD":
        return f"{y:04d}-{m:02d}-{d:02d}"
    if date_format == "YYYY.MM.DD":
        return f"{y:04d}.{m:02d}.{d:02d}"
    if date_format == "YYYY.M.D":
        return f"{y:04d}.{m}.{d}"
    if date_format == "YYYY-M-D":
        return f"{y:04d}-{m}-{d}"
    if date_format == "YYYYMMDD":
        return f"{y:04d}{m:02d}{d:02d}"
    if date_format == "YYYY_MM_DD":
        return f"{y:04d}_{m:02d}_{d:02d}"
    if date_format == "YYYY_M_D":
        return f"{y:04d}_{m}_{d}"
    return iso_date


def detect_date_format_from_input(
    raw_name: str,
    iso_date: str,
    current_format: str = "YYYY-MM-DD",
) -> str | None:
    """Detect a supported date format prefix typed by the user (e.g. ``2026.1.3(活動)``)."""
    text = (raw_name or "").strip()
    if not text:
        return None
    matches: list[tuple[int, str]] = []
    for fmt in VALID_DATE_FORMATS:
        prefix = format_date_str(iso_date, fmt)
        if text.startswith(prefix) and (len(text) == len(prefix) or not text[len(prefix)].isdigit()):
            matches.append((len(prefix), fmt))
    if not matches:
        return None
    max_len = max(length for length, _ in matches)
    best = [fmt for length, fmt in matches if length == max_len]
    if current_format in best:
        return current_format
    return best[0]


def resolve_folder_name(
    date_str: str,
    folder_name_map: dict[str, str] | None = None,
    date_format: str = "YYYY-MM-DD",
) -> str:
    """Return the effective folder name for ``date_str`` given optional overrides."""
    if folder_name_map:
        custom = (folder_name_map.get(date_str) or "").strip()
        if custom:
            return custom
    return format_date_str(date_str, date_format)


def classify_media_type(file_path: Path) -> str | None:
    """Classify a file as ``'RAW'``, ``'JPG'``, or ``None`` based on its extension."""
    suffix = file_path.suffix.lower()
    if suffix in RAW_EXTENSIONS:
        return "RAW"
    if suffix in JPG_EXTENSIONS:
        return "JPG"
    return None


def detect_type_folders(target_root: Path) -> dict[str, Path]:
    """Detect immediate child subdirectories named ``RAW`` and/or ``JPG`` (case-insensitive).

    Preserves the actual directory names on disk as values.
    """
    detected: dict[str, Path] = {}
    if not target_root:
        return detected
    try:
        if not target_root.exists() or not target_root.is_dir():
            return detected
        for entry in target_root.iterdir():
            if not entry.is_dir():
                continue
            upper_name = entry.name.upper()
            if upper_name in ("RAW", "JPG") and upper_name not in detected:
                detected[upper_name] = entry
    except OSError:
        return {}
    return detected


def resolve_target_folder(
    media: MediaFile,
    target_root: Path,
    type_folders: dict[str, Path] | None = None,
    folder_name_map: dict[str, str] | None = None,
    date_format: str = "YYYY-MM-DD",
) -> Path:
    """Return destination folder for ``media``.

    - If ``target_root`` contains a matching top-level ``RAW``/``JPG`` folder,
      routes to ``<RAW|JPG>/<folder_name>``.
    - Otherwise, for ``RAW``/``JPG`` files, routes to ``<folder_name>/raw`` or
      ``<folder_name>/jpg``.
    - Other formats (videos, PNG, HEIC, etc.) go directly into ``<folder_name>``.
    """
    folders = detect_type_folders(target_root) if type_folders is None else type_folders
    folder_name = resolve_folder_name(media.date_str, folder_name_map, date_format=date_format)
    media_type = classify_media_type(media.source_path)
    if media_type in ("RAW", "JPG"):
        if media_type in folders:
            return folders[media_type] / folder_name
        return target_root / folder_name / media_type.lower()
    return target_root / folder_name


def build_destination_preview_groups(
    files: list[MediaFile],
    target_root: Path | None,
    folder_name_map: dict[str, str] | None = None,
    date_format: str = "YYYY-MM-DD",
) -> tuple[list[tuple[str, int, int]], dict[str, Path]]:
    """Group ``files`` by their actual destination folder labels for UI preview.

    Returns ``(rows, type_folders)`` where each row is ``(folder_label, file_count, total_bytes)``.
    """
    type_folders = detect_type_folders(target_root) if target_root is not None else {}
    grouped_counts: dict[str, int] = defaultdict(int)
    grouped_bytes: dict[str, int] = defaultdict(int)
    grouped_sort_keys: dict[str, tuple[str, str, str]] = {}

    for media in files:
        folder_name = resolve_folder_name(media.date_str, folder_name_map, date_format=date_format)
        media_type = classify_media_type(media.source_path)
        type_prefix = ""
        if media_type in ("RAW", "JPG"):
            if media_type in type_folders:
                type_prefix = type_folders[media_type].name
                label = str(Path(type_prefix) / folder_name)
            else:
                label = str(Path(folder_name) / media_type.lower())
        else:
            label = folder_name
        grouped_counts[label] += 1
        grouped_bytes[label] += media.size
        candidate_key = (type_prefix, media.date_str, label)
        prev_key = grouped_sort_keys.get(label)
        if prev_key is None or candidate_key < prev_key:
            grouped_sort_keys[label] = candidate_key

    rows = [
        (label, grouped_counts[label], grouped_bytes[label])
        for label in sorted(grouped_counts.keys(), key=lambda lbl: grouped_sort_keys[lbl])
    ]
    return rows, type_folders


@dataclass
class MediaFile:
    source_path: Path
    size: int
    date_str: str      # "YYYY-MM-DD"
    date_source: str   # "exif" | "video" | "mtime"


@dataclass
class DateGroup:
    date_str: str
    files: list[MediaFile] = field(default_factory=list)
    total_bytes: int = 0


@dataclass
class ScanResult:
    root_path: Path
    files: list[MediaFile] = field(default_factory=list)
    groups: list[DateGroup] = field(default_factory=list)
    total_bytes: int = 0


@dataclass
class CopyProgress:
    current_index: int
    total_files: int
    current_file: str
    copied: int
    skipped: int
    failed: int
    bytes_copied: int
    total_bytes: int
    elapsed_seconds: float = 0.0
    speed_bps: float = 0.0
    eta_seconds: float | None = None


@dataclass
class CopyResult:
    copied: int = 0
    skipped: int = 0
    failed: int = 0
    cancelled: bool = False
    errors: list[str] = field(default_factory=list)
    created_folders: list[Path] = field(default_factory=list)
    bytes_copied: int = 0
    elapsed_seconds: float = 0.0


def format_bytes(num_bytes: int) -> str:
    """Format byte count into human-readable B / KB / MB / GB string."""
    size = float(max(0, num_bytes))
    if size < 1024:
        return f"{int(size)} B"
    for unit in ("KB", "MB", "GB", "TB"):
        size /= 1024.0
        if size < 1024.0 or unit == "TB":
            return f"{size:.1f} {unit}" if unit != "KB" else f"{size:.0f} KB"
    return f"{size:.1f} TB"


def format_speed(bytes_per_sec: float) -> str:
    """Format transfer speed in bytes/sec into human-readable string."""
    rate = max(0.0, float(bytes_per_sec))
    return f"{format_bytes(int(round(rate)))}/s"


def format_duration(seconds: float | None) -> str:
    """Format duration in seconds into Traditional Chinese text."""
    if seconds is None or seconds < 0:
        return "計算中..."
    if seconds == 0:
        return "0 秒"
    if seconds < 1.0:
        return "少於 1 秒"
    total_sec = int(round(seconds))
    if total_sec < 60:
        return f"{total_sec} 秒"
    if total_sec < 3600:
        mins, secs = divmod(total_sec, 60)
        return f"{mins} 分 {secs} 秒"
    hours, rem = divmod(total_sec, 3600)
    mins, secs = divmod(rem, 60)
    return f"{hours} 小時 {mins} 分 {secs} 秒"


def scan_source(
    root_path: Path,
    extensions: set[str],
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[int], None] | None = None,
) -> ScanResult:
    """Recursively scan ``root_path`` for media files matching ``extensions``.

    Prunes ignored/dot-prefixed directories and skips dot-prefixed files.
    Groups discovered files by flat ``YYYY-MM-DD`` shooting date.
    """
    norm_exts = {
        e.lower() if e.startswith(".") else f".{e.lower()}"
        for e in extensions
        if e and e.strip()
    }

    found_files: list[MediaFile] = []
    grouped: dict[str, list[MediaFile]] = defaultdict(list)
    total_bytes = 0
    scanned_count = 0

    for dirpath, dirnames, filenames in os.walk(root_path):
        if cancel_event and cancel_event.is_set():
            break

        # Prune ignored and hidden dot-prefixed directories in-place
        dirnames[:] = sorted(
            d for d in dirnames
            if not d.startswith(".") and d.lower() not in IGNORED_DIR_NAMES
        )

        for filename in sorted(filenames):
            if cancel_event and cancel_event.is_set():
                break
            if filename.startswith("."):
                continue

            suffix = os.path.splitext(filename)[1].lower()
            if suffix not in norm_exts:
                continue

            file_path = Path(dirpath) / filename
            try:
                stat = file_path.stat()
            except OSError:
                continue

            dt, source = get_shooting_datetime(file_path)
            date_str = dt.strftime("%Y-%m-%d")
            media = MediaFile(
                source_path=file_path,
                size=stat.st_size,
                date_str=date_str,
                date_source=source,
            )
            found_files.append(media)
            grouped[date_str].append(media)
            total_bytes += stat.st_size
            scanned_count += 1

            if on_progress is not None:
                on_progress(scanned_count)

    groups = [
        DateGroup(
            date_str=date_str,
            files=items,
            total_bytes=sum(m.size for m in items),
        )
        for date_str, items in sorted(grouped.items())
    ]

    return ScanResult(
        root_path=root_path,
        files=found_files,
        groups=groups,
        total_bytes=total_bytes,
    )


def _next_available_path(dest: Path) -> Path:
    """Return ``stem_1.ext``, ``stem_2.ext``, ... that does not yet exist."""
    stem = dest.stem
    suffix = dest.suffix
    parent = dest.parent
    counter = 1
    while True:
        candidate = parent / f"{stem}_{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def _resolve_destination(
    media: MediaFile,
    dest_folder: Path,
    duplicate_policy: str,
) -> Path | None:
    """Determine final destination path, or ``None`` if file should be skipped."""
    dest = dest_folder / media.source_path.name
    if not dest.exists():
        return dest

    if duplicate_policy == "skip_same_size":
        try:
            if dest.stat().st_size == media.size:
                return None
        except OSError:
            pass
        return _next_available_path(dest)

    if duplicate_policy == "rename":
        return _next_available_path(dest)

    if duplicate_policy == "overwrite":
        return dest

    # Safe fallback
    return _next_available_path(dest)


def copy_media_files(
    files: list[MediaFile],
    target_root: Path,
    duplicate_policy: str = "skip_same_size",
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[CopyProgress], None] | None = None,
    progress_interval: float = _PROGRESS_REPORT_INTERVAL_SEC,
    folder_name_map: dict[str, str] | None = None,
    date_format: str = "YYYY-MM-DD",
) -> CopyResult:
    """Copy ``files`` into ``<target_root>/YYYY-MM-DD/`` folders without modifying originals.

    Uses atomic temporary files (``.sdorg_tmp``) cleaned up immediately on cancel/error.
    """
    result = CopyResult()
    total_files = len(files)
    total_bytes = sum(m.size for m in files)
    start_time = time.monotonic()
    last_report_time = start_time - progress_interval
    bytes_done = 0
    bytes_written = 0
    speed_window: deque[tuple[float, int]] = deque([(start_time, 0)])
    seen_created: set[Path] = set()
    type_folders = detect_type_folders(target_root)

    def _emit_progress(current_index: int, current_file: str, force: bool = False) -> None:
        nonlocal last_report_time
        if on_progress is None:
            return
        now = time.monotonic()
        if not force and (now - last_report_time) < progress_interval:
            return

        elapsed = max(0.0, now - start_time)
        if bytes_written > speed_window[-1][1] or (now - speed_window[-1][0]) >= 0.1:
            speed_window.append((now, bytes_written))
        while len(speed_window) > 1 and (now - speed_window[0][0]) > _SPEED_WINDOW_SEC:
            speed_window.popleft()

        if bytes_written <= 0 or elapsed < 0.05:
            speed_bps = 0.0
        else:
            win_dt = now - speed_window[0][0]
            win_db = bytes_written - speed_window[0][1]
            if win_dt >= 0.05 and win_db > 0:
                speed_bps = win_db / win_dt
            else:
                speed_bps = bytes_written / elapsed

        remaining = max(0, total_bytes - bytes_done)
        if remaining == 0:
            eta_seconds: float | None = 0.0
        elif speed_bps > 0:
            eta_seconds = remaining / speed_bps
        else:
            eta_seconds = None

        on_progress(
            CopyProgress(
                current_index=current_index,
                total_files=total_files,
                current_file=current_file,
                copied=result.copied,
                skipped=result.skipped,
                failed=result.failed,
                bytes_copied=bytes_done,
                total_bytes=total_bytes,
                elapsed_seconds=elapsed,
                speed_bps=speed_bps,
                eta_seconds=eta_seconds,
            )
        )
        last_report_time = now

    for idx, media in enumerate(files, start=1):
        if cancel_event and cancel_event.is_set():
            result.cancelled = True
            break

        dest_folder = resolve_target_folder(
            media,
            target_root,
            type_folders,
            folder_name_map=folder_name_map,
            date_format=date_format,
        )
        tmp_path: Path | None = None

        _emit_progress(idx, media.source_path.name, force=True)

        try:
            existed_before = dest_folder.exists()
            dest_folder.mkdir(parents=True, exist_ok=True)
            if not existed_before and dest_folder not in seen_created:
                seen_created.add(dest_folder)
                result.created_folders.append(dest_folder)

            final_dest = _resolve_destination(media, dest_folder, duplicate_policy)
            if final_dest is None:
                result.skipped += 1
                bytes_done += media.size
                _emit_progress(idx, media.source_path.name, force=False)
                continue

            tmp_path = dest_folder / f".{final_dest.name}.sdorg_tmp"
            src_stat = media.source_path.stat()

            with media.source_path.open("rb") as src_fp, tmp_path.open("wb") as dst_fp:
                while True:
                    if cancel_event and cancel_event.is_set():
                        result.cancelled = True
                        break
                    chunk = src_fp.read(_COPY_CHUNK_SIZE)
                    if not chunk:
                        break
                    dst_fp.write(chunk)
                    chunk_len = len(chunk)
                    bytes_done += chunk_len
                    bytes_written += chunk_len
                    _emit_progress(idx, media.source_path.name, force=False)

            if result.cancelled:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                break

            os.utime(tmp_path, (src_stat.st_atime, src_stat.st_mtime))
            os.replace(tmp_path, final_dest)
            tmp_path = None
            result.copied += 1

        except OSError as exc:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            result.failed += 1
            result.errors.append(f"{media.source_path.name}: {exc}")

    result.bytes_copied = bytes_written
    result.elapsed_seconds = max(0.0, time.monotonic() - start_time)
    _emit_progress(total_files, "", force=True)

    return result
