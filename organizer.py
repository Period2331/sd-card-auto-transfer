from __future__ import annotations

import os
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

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
) -> Path:
    """Return destination folder for ``media``.

    - If ``target_root`` contains a matching top-level ``RAW``/``JPG`` folder,
      routes to ``<RAW|JPG>/YYYY-MM-DD``.
    - Otherwise, for ``RAW``/``JPG`` files, routes to ``YYYY-MM-DD/raw`` or
      ``YYYY-MM-DD/jpg``.
    - Other formats (videos, PNG, HEIC, etc.) go directly into ``YYYY-MM-DD``.
    """
    folders = detect_type_folders(target_root) if type_folders is None else type_folders
    media_type = classify_media_type(media.source_path)
    if media_type in ("RAW", "JPG"):
        if media_type in folders:
            return folders[media_type] / media.date_str
        return target_root / media.date_str / media_type.lower()
    return target_root / media.date_str


def build_destination_preview_groups(
    files: list[MediaFile],
    target_root: Path | None,
) -> tuple[list[tuple[str, int, int]], dict[str, Path]]:
    """Group ``files`` by their actual destination folder labels for UI preview.

    Returns ``(rows, type_folders)`` where each row is ``(folder_label, file_count, total_bytes)``.
    """
    type_folders = detect_type_folders(target_root) if target_root is not None else {}
    grouped_counts: dict[str, int] = defaultdict(int)
    grouped_bytes: dict[str, int] = defaultdict(int)

    for media in files:
        media_type = classify_media_type(media.source_path)
        if media_type in ("RAW", "JPG"):
            if media_type in type_folders:
                label = str(Path(type_folders[media_type].name) / media.date_str)
            else:
                label = str(Path(media.date_str) / media_type.lower())
        else:
            label = media.date_str
        grouped_counts[label] += 1
        grouped_bytes[label] += media.size

    rows = [
        (label, grouped_counts[label], grouped_bytes[label])
        for label in sorted(grouped_counts.keys())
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


@dataclass
class CopyResult:
    copied: int = 0
    skipped: int = 0
    failed: int = 0
    cancelled: bool = False
    errors: list[str] = field(default_factory=list)
    created_folders: list[Path] = field(default_factory=list)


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
) -> CopyResult:
    """Copy ``files`` into ``<target_root>/YYYY-MM-DD/`` folders without modifying originals.

    Uses atomic temporary files (``.sdorg_tmp``) cleaned up immediately on cancel/error.
    """
    result = CopyResult()
    total_files = len(files)
    total_bytes = sum(m.size for m in files)
    bytes_done = 0
    seen_created: set[Path] = set()
    type_folders = detect_type_folders(target_root)

    for idx, media in enumerate(files, start=1):
        if cancel_event and cancel_event.is_set():
            result.cancelled = True
            break

        dest_folder = resolve_target_folder(media, target_root, type_folders)
        tmp_path: Path | None = None

        if on_progress is not None:
            on_progress(
                CopyProgress(
                    current_index=idx,
                    total_files=total_files,
                    current_file=media.source_path.name,
                    copied=result.copied,
                    skipped=result.skipped,
                    failed=result.failed,
                    bytes_copied=bytes_done,
                    total_bytes=total_bytes,
                )
            )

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
                    bytes_done += len(chunk)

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

    if on_progress is not None:
        on_progress(
            CopyProgress(
                current_index=total_files,
                total_files=total_files,
                current_file="",
                copied=result.copied,
                skipped=result.skipped,
                failed=result.failed,
                bytes_copied=bytes_done,
                total_bytes=total_bytes,
            )
        )

    return result
