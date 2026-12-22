from __future__ import annotations

import logging
import os
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    DRIVE_REMOVABLE = 2
    SEM_FAILCRITICALERRORS = 0x0001
    SEM_NOOPENFILEERRORBOX = 0x8000

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _kernel32.SetErrorMode.argtypes = [wintypes.UINT]
    _kernel32.SetErrorMode.restype = wintypes.UINT

    _kernel32.GetLogicalDrives.argtypes = []
    _kernel32.GetLogicalDrives.restype = wintypes.DWORD

    _kernel32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    _kernel32.GetDriveTypeW.restype = wintypes.UINT

    _kernel32.GetVolumeInformationW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPWSTR,
        wintypes.DWORD,
    ]
    _kernel32.GetVolumeInformationW.restype = wintypes.BOOL


@dataclass(frozen=True)
class DriveInfo:
    drive_letter: str
    root_path: Path
    label: str
    serial_number: int
    has_dcim: bool

    @property
    def volume_key(self) -> tuple[str, int]:
        return (self.drive_letter.upper(), self.serial_number)


def enumerate_removable_drives() -> dict[str, DriveInfo]:
    """Enumerate currently mounted removable drives with media present."""
    if sys.platform == "win32":
        # Prevent Windows "Insert Disk" modal dialogs on empty built-in SD card readers
        _kernel32.SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOOPENFILEERRORBOX)

        drives: dict[str, DriveInfo] = {}
        bitmask = _kernel32.GetLogicalDrives()
        if bitmask == 0:
            return drives

        for i in range(26):
            if not (bitmask & (1 << i)):
                continue
            letter = chr(ord("A") + i)
            root_str = f"{letter}:\\"
            if _kernel32.GetDriveTypeW(root_str) != DRIVE_REMOVABLE:
                continue

            vol_name_buf = ctypes.create_unicode_buffer(261)
            fs_name_buf = ctypes.create_unicode_buffer(261)
            serial_num = wintypes.DWORD(0)
            max_comp_len = wintypes.DWORD(0)
            fs_flags = wintypes.DWORD(0)

            ok = _kernel32.GetVolumeInformationW(
                root_str,
                vol_name_buf,
                len(vol_name_buf),
                ctypes.byref(serial_num),
                ctypes.byref(max_comp_len),
                ctypes.byref(fs_flags),
                fs_name_buf,
                len(fs_name_buf),
            )
            if not ok:
                # Card slot is empty or media not ready
                continue

            root_path = Path(root_str)
            try:
                has_dcim = (root_path / "DCIM").is_dir()
            except OSError:
                has_dcim = False

            drives[letter] = DriveInfo(
                drive_letter=letter,
                root_path=root_path,
                label=vol_name_buf.value.strip(),
                serial_number=int(serial_num.value),
                has_dcim=has_dcim,
            )

        return drives

    if sys.platform == "darwin":
        drives = {}
        volumes_root = Path("/Volumes")
        if not volumes_root.exists():
            return drives
        try:
            for vol in volumes_root.iterdir():
                if vol.name.startswith(".") or not vol.is_dir():
                    continue
                try:
                    if vol.resolve() == Path("/"):
                        continue
                    stat_info = os.stat(vol)
                    has_dcim = (vol / "DCIM").is_dir()
                except OSError:
                    continue
                drives[vol.name] = DriveInfo(
                    drive_letter=vol.name,
                    root_path=vol,
                    label=vol.name,
                    serial_number=int(stat_info.st_dev),
                    has_dcim=has_dcim,
                )
        except OSError:
            return drives
        return drives

    return {}


class DriveWatcher:
    """Polls removable drives and fires ``on_insert`` when a new SD card appears."""

    def __init__(
        self,
        on_insert: Callable[[DriveInfo], None],
        get_require_dcim: Callable[[], bool],
        poll_interval: float = 1.5,
        enumerator: Callable[[], dict[str, DriveInfo]] = enumerate_removable_drives,
        settle_delay: float = 0.6,
    ) -> None:
        self._on_insert = on_insert
        self._get_require_dcim = get_require_dcim
        self._poll_interval = max(0.2, poll_interval)
        self._enumerator = enumerator
        self._settle_delay = max(0.0, settle_delay)

        self._lock = threading.Lock()
        self._paused = False
        self._initialized = False
        self._known_volumes: set[tuple[str, int]] = set()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def initialize(self) -> None:
        """Snapshot already-mounted removable drives without triggering callbacks."""
        try:
            current = self._enumerator()
        except Exception:
            logger.exception("Failed to initialize removable drive list")
            current = {}
        with self._lock:
            self._known_volumes = {info.volume_key for info in current.values()}
            self._initialized = True

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            self._paused = paused

    def is_paused(self) -> bool:
        with self._lock:
            return self._paused

    def poll_once(self) -> list[DriveInfo]:
        """Run a single detection pass and return newly triggered drives."""
        if not self._initialized:
            self.initialize()
            return []

        try:
            current = self._enumerator()
        except Exception:
            logger.exception("Error while enumerating removable drives")
            return []

        current_keys = {info.volume_key for info in current.values()}
        triggered: list[DriveInfo] = []

        with self._lock:
            # Forget ejected volumes so re-inserting the same card triggers again
            self._known_volumes &= current_keys
            paused = self._paused
            new_infos = [
                info for info in current.values()
                if info.volume_key not in self._known_volumes
            ]
            for info in new_infos:
                self._known_volumes.add(info.volume_key)

        if not new_infos or paused:
            return []

        require_dcim = bool(self._get_require_dcim())
        for info in new_infos:
            candidate = info
            if require_dcim and not candidate.has_dcim and self._settle_delay > 0:
                # Allow slow cards a brief moment to finish mounting DCIM
                if self._stop_event.wait(self._settle_delay):
                    break
                try:
                    refreshed = self._enumerator()
                    candidate = refreshed.get(info.drive_letter, info)
                except Exception:
                    candidate = info

            if require_dcim and not candidate.has_dcim:
                logger.info("Ignoring removable drive %s (no DCIM folder)", candidate.root_path)
                continue

            triggered.append(candidate)
            try:
                self._on_insert(candidate)
            except Exception:
                logger.exception("Error in on_insert callback for %s", candidate.root_path)

        return triggered

    def _run_loop(self) -> None:
        self.initialize()
        while not self._stop_event.wait(self._poll_interval):
            self.poll_once()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="SDDriveWatcher", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        self._thread = None
