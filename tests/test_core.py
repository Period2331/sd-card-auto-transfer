from __future__ import annotations

import ctypes
import os
import queue
import struct
import sys
import tempfile
import threading
import time
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from config import AppConfig, DEFAULT_EXTENSIONS, load_config, save_config
from detector import DriveInfo, DriveWatcher, enumerate_removable_drives
from icon_gen import ensure_icon_file
from metadata import get_shooting_date, get_shooting_datetime
from organizer import (
    build_destination_preview_groups,
    copy_media_files,
    format_bytes,
    scan_source,
)


def _build_tiff_with_exif(
    datetime_original: str | None = None,
    ifd0_datetime: str | None = None,
    endian: str = "<",
) -> bytes:
    """Construct a minimal valid TIFF byte payload with optional ExifIFD DateTimeOriginal."""
    header_magic = b"II" if endian == "<" else b"MM"
    ifd0_offset = 8

    ifd0_entries: list[tuple[int, int, int, bytes]] = []
    extra_data = bytearray()

    # Reserve space for IFD0 after header; calculate offsets once entry count is known
    entry_count = (1 if ifd0_datetime else 0) + (1 if datetime_original else 0)
    ifd0_size = 2 + entry_count * 12 + 4
    exif_ifd_offset = ifd0_offset + ifd0_size

    exif_entries_data = bytearray()
    if datetime_original:
        exif_count = 1
        exif_ifd_size = 2 + exif_count * 12 + 4
        dt_bytes = datetime_original.encode("ascii") + b"\x00"
        dt_offset = exif_ifd_offset + exif_ifd_size
        exif_entries_data.extend(struct.pack(f"{endian}H", exif_count))
        exif_entries_data.extend(
            struct.pack(f"{endian}HHII", 0x9003, 2, len(dt_bytes), dt_offset)
        )
        exif_entries_data.extend(struct.pack(f"{endian}I", 0))  # next IFD
        exif_entries_data.extend(dt_bytes)

    extra_start = exif_ifd_offset + len(exif_entries_data)

    if ifd0_datetime:
        dt_bytes = ifd0_datetime.encode("ascii") + b"\x00"
        dt_offset = extra_start + len(extra_data)
        extra_data.extend(dt_bytes)
        ifd0_entries.append((0x0132, 2, len(dt_bytes), struct.pack(f"{endian}I", dt_offset)))

    if datetime_original:
        ifd0_entries.append((0x8769, 4, 1, struct.pack(f"{endian}I", exif_ifd_offset)))

    ifd0_entries.sort(key=lambda e: e[0])

    out = bytearray()
    out.extend(header_magic)
    out.extend(struct.pack(f"{endian}HI", 0x002A, ifd0_offset))
    out.extend(struct.pack(f"{endian}H", len(ifd0_entries)))
    for tag, type_id, count, val_bytes in ifd0_entries:
        out.extend(struct.pack(f"{endian}HHI", tag, type_id, count))
        out.extend(val_bytes)
    out.extend(struct.pack(f"{endian}I", 0))  # next IFD
    out.extend(exif_entries_data)
    out.extend(extra_data)
    return bytes(out)


def _build_jpeg_with_exif(tiff_payload: bytes) -> bytes:
    """Wrap a TIFF payload into a minimal JPEG with APP1 Exif segment."""
    app1_payload = b"Exif\x00\x00" + tiff_payload
    app1 = b"\xff\xe1" + struct.pack(">H", len(app1_payload) + 2) + app1_payload
    return b"\xff\xd8" + app1 + b"\xff\xda\x00\x02\x00\xff\xd9"


def _make_box(box_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), box_type) + payload


def _build_mp4_with_mvhd(creation_dt_utc: datetime) -> bytes:
    mac_epoch = datetime(1904, 1, 1, tzinfo=timezone.utc)
    mac_seconds = int((creation_dt_utc - mac_epoch).total_seconds())
    # version=0, flags=0, creation_time (4), modification_time (4), timescale (4), duration (4)
    mvhd_payload = struct.pack(">IIII", 0, mac_seconds, mac_seconds, 1000) + struct.pack(">I", 5000)
    ftyp = _make_box(b"ftyp", b"isom\x00\x00\x02\x00isommp41")
    moov = _make_box(b"moov", _make_box(b"mvhd", mvhd_payload))
    return ftyp + moov


def _build_mov_with_udta_day(day_iso: str, fallback_mvhd_utc: datetime | None = None) -> bytes:
    day_bytes = day_iso.encode("utf-8")
    day_payload = struct.pack(">HH", len(day_bytes), 0) + day_bytes
    udta = _make_box(b"udta", _make_box(b"\xa9day", day_payload))
    moov_children = udta
    if fallback_mvhd_utc is not None:
        mac_epoch = datetime(1904, 1, 1, tzinfo=timezone.utc)
        mac_seconds = int((fallback_mvhd_utc - mac_epoch).total_seconds())
        mvhd_payload = struct.pack(">IIIII", 0, mac_seconds, mac_seconds, 1000, 5000)
        moov_children = _make_box(b"mvhd", mvhd_payload) + udta
    ftyp = _make_box(b"ftyp", b"qt  \x00\x00\x00\x00qt  ")
    return ftyp + _make_box(b"moov", moov_children)


class TestMetadata(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_jpeg_exif_datetime_original(self) -> None:
        p = self.tmp_dir / "IMG_0001.JPG"
        tiff = _build_tiff_with_exif(
            datetime_original="2025:08:15 14:22:10",
            ifd0_datetime="2025:08:16 09:00:00",
            endian="<",
        )
        p.write_bytes(_build_jpeg_with_exif(tiff))
        dt, source = get_shooting_datetime(p)
        self.assertEqual(source, "exif")
        self.assertEqual(dt.date(), date(2025, 8, 15))
        self.assertEqual((dt.hour, dt.minute, dt.second), (14, 22, 10))

    def test_tiff_raw_little_and_big_endian(self) -> None:
        cr2 = self.tmp_dir / "IMG_0002.CR2"
        cr2.write_bytes(_build_tiff_with_exif(datetime_original="2024:11:03 08:15:00", endian="<"))
        dt_cr2, src_cr2 = get_shooting_datetime(cr2)
        self.assertEqual((dt_cr2.date(), src_cr2), (date(2024, 11, 3), "exif"))

        nef = self.tmp_dir / "DSC_0003.NEF"
        nef.write_bytes(_build_tiff_with_exif(datetime_original="2023:05:21 19:45:30", endian=">"))
        dt_nef, src_nef = get_shooting_datetime(nef)
        self.assertEqual((dt_nef.date(), src_nef), (date(2023, 5, 21), "exif"))

    def test_jpeg_invalid_exif_falls_back_to_mtime(self) -> None:
        p = self.tmp_dir / "BAD_EXIF.JPG"
        tiff = _build_tiff_with_exif(datetime_original="0000:00:00 00:00:00", endian="<")
        p.write_bytes(_build_jpeg_with_exif(tiff))
        expected = datetime(2022, 4, 10, 12, 0, 0)
        os.utime(p, (expected.timestamp(), expected.timestamp()))
        dt, source = get_shooting_datetime(p)
        self.assertEqual(source, "mtime")
        self.assertEqual(dt.date(), date(2022, 4, 10))

    def test_mp4_mvhd_creation_date(self) -> None:
        p = self.tmp_dir / "CLIP001.MP4"
        utc_dt = datetime(2026, 6, 15, 10, 30, 0, tzinfo=timezone.utc)
        p.write_bytes(_build_mp4_with_mvhd(utc_dt))
        dt, source = get_shooting_datetime(p)
        self.assertEqual(source, "video")
        self.assertEqual(dt.date(), utc_dt.astimezone().date())

    def test_mov_udta_day_preserves_local_date_without_utc_shift(self) -> None:
        p = self.tmp_dir / "IMG_9999.MOV"
        # 2026-03-09T00:30:00+0800 is 2026-03-08T16:30:00Z in UTC; ©day must keep 2026-03-09
        p.write_bytes(
            _build_mov_with_udta_day(
                "2026-03-09T00:30:00+0800",
                fallback_mvhd_utc=datetime(2026, 3, 8, 16, 30, 0, tzinfo=timezone.utc),
            )
        )
        dt, source = get_shooting_datetime(p)
        self.assertEqual(source, "video")
        self.assertEqual(dt.date(), date(2026, 3, 9))

    def test_plain_file_uses_mtime(self) -> None:
        p = self.tmp_dir / "PHOTO.PNG"
        p.write_bytes(b"not a real png header")
        expected = datetime(2021, 12, 25, 15, 30, 0)
        os.utime(p, (expected.timestamp(), expected.timestamp()))
        self.assertEqual(get_shooting_date(p), date(2021, 12, 25))
        _, source = get_shooting_datetime(p)
        self.assertEqual(source, "mtime")


class TestOrganizer(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.sd_root = self.root / "MOCK_SD"
        self.dest_root = self.root / "PHOTOS_DEST"

        # Build mock SD card structure
        (self.sd_root / "DCIM" / "100CANON").mkdir(parents=True)
        (self.sd_root / "PRIVATE" / "M4ROOT" / "CLIP").mkdir(parents=True)
        (self.sd_root / "System Volume Information").mkdir(parents=True)

        # Valid JPEG with EXIF 2025-08-15
        self.jpg1 = self.sd_root / "DCIM" / "100CANON" / "IMG_0001.JPG"
        self.jpg1.write_bytes(
            _build_jpeg_with_exif(_build_tiff_with_exif(datetime_original="2025:08:15 10:00:00"))
        )
        self.jpg1_mtime = datetime(2025, 8, 15, 10, 0, 0).timestamp()
        os.utime(self.jpg1, (self.jpg1_mtime, self.jpg1_mtime))

        # Valid JPEG with EXIF 2026-12-22
        self.jpg2 = self.sd_root / "DCIM" / "100CANON" / "IMG_0002.JPG"
        self.jpg2.write_bytes(
            _build_jpeg_with_exif(_build_tiff_with_exif(datetime_original="2026:12:22 14:30:00"))
        )

        # Valid MP4 under PRIVATE/M4ROOT/CLIP
        self.mp4 = self.sd_root / "PRIVATE" / "M4ROOT" / "CLIP" / "C0001.MP4"
        self.mp4.write_bytes(_build_mov_with_udta_day("2026-12-22T15:00:00+0800"))

        # Files that MUST be ignored
        (self.sd_root / "DCIM" / "100CANON" / "._IMG_0001.JPG").write_bytes(b"appledouble")
        (self.sd_root / "DCIM" / "100CANON" / "NOTES.TXT").write_text("ignore me", encoding="utf-8")
        (self.sd_root / "PRIVATE" / "M4ROOT" / "CLIP" / "C0001.THM").write_bytes(b"thumb")
        (self.sd_root / "System Volume Information" / "IGNORED.JPG").write_bytes(b"sys")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_scan_and_copy_workflow(self) -> None:
        exts = set(DEFAULT_EXTENSIONS)
        scan = scan_source(self.sd_root, extensions=exts)

        self.assertEqual(len(scan.files), 3)
        self.assertEqual([g.date_str for g in scan.groups], ["2025-08-15", "2026-12-22"])
        self.assertEqual(len(scan.groups[0].files), 1)
        self.assertEqual(len(scan.groups[1].files), 2)

        # First copy
        res1 = copy_media_files(scan.files, self.dest_root, duplicate_policy="skip_same_size")
        self.assertEqual((res1.copied, res1.skipped, res1.failed, res1.cancelled), (3, 0, 0, False))
        self.assertTrue((self.dest_root / "2025-08-15" / "IMG_0001.JPG").exists())
        self.assertTrue((self.dest_root / "2026-12-22" / "IMG_0002.JPG").exists())
        self.assertTrue((self.dest_root / "2026-12-22" / "C0001.MP4").exists())
        # Originals must stay intact
        self.assertTrue(self.jpg1.exists())
        self.assertTrue(self.jpg2.exists())
        self.assertTrue(self.mp4.exists())
        # mtime preserved
        copied_mtime = (self.dest_root / "2025-08-15" / "IMG_0001.JPG").stat().st_mtime
        self.assertAlmostEqual(copied_mtime, self.jpg1_mtime, delta=2.0)

        # Second copy with skip_same_size skips all 3
        res2 = copy_media_files(scan.files, self.dest_root, duplicate_policy="skip_same_size")
        self.assertEqual((res2.copied, res2.skipped, res2.failed), (0, 3, 0))

        # Modify destination file size -> skip_same_size renames to _1
        dest_jpg1 = self.dest_root / "2025-08-15" / "IMG_0001.JPG"
        dest_jpg1.write_bytes(b"different content size")
        res3 = copy_media_files([scan.files[0]], self.dest_root, duplicate_policy="skip_same_size")
        self.assertEqual((res3.copied, res3.skipped, res3.failed), (1, 0, 0))
        self.assertTrue((self.dest_root / "2025-08-15" / "IMG_0001_1.JPG").exists())

        # Rename policy always creates _2
        res4 = copy_media_files([scan.files[0]], self.dest_root, duplicate_policy="rename")
        self.assertEqual((res4.copied, res4.skipped, res4.failed), (1, 0, 0))
        self.assertTrue((self.dest_root / "2025-08-15" / "IMG_0001_2.JPG").exists())

        # Overwrite policy replaces original destination file
        res5 = copy_media_files([scan.files[0]], self.dest_root, duplicate_policy="overwrite")
        self.assertEqual((res5.copied, res5.skipped, res5.failed), (1, 0, 0))
        self.assertEqual(dest_jpg1.read_bytes(), self.jpg1.read_bytes())

    def test_cancel_cleans_up_temp_file(self) -> None:
        big_src = self.sd_root / "DCIM" / "100CANON" / "BIG.MP4"
        big_src.write_bytes(b"\x00" * (2 * 1024 * 1024))
        scan = scan_source(self.sd_root, extensions={".mp4"})
        cancel = threading.Event()
        cancel.set()
        res = copy_media_files(scan.files, self.dest_root, cancel_event=cancel)
        self.assertTrue(res.cancelled)
        self.assertEqual(res.copied, 0)
        tmp_files = list(self.dest_root.rglob("*.sdorg_tmp"))
        self.assertEqual(tmp_files, [])

    def test_format_bytes(self) -> None:
        self.assertEqual(format_bytes(0), "0 B")
        self.assertEqual(format_bytes(1024), "1 KB")
        self.assertEqual(format_bytes(5 * 1024 * 1024), "5.0 MB")

    def test_raw_and_jpg_subfolders_auto_routing(self) -> None:
        cr2 = self.sd_root / "DCIM" / "100CANON" / "IMG_0002.CR2"
        cr2.write_bytes(_build_tiff_with_exif(datetime_original="2026:12:22 14:30:00"))
        (self.dest_root / "RAW").mkdir(parents=True)
        (self.dest_root / "JPG").mkdir(parents=True)

        scan = scan_source(self.sd_root, extensions=set(DEFAULT_EXTENSIONS))
        rows, detected = build_destination_preview_groups(scan.files, self.dest_root)
        self.assertEqual(set(detected.keys()), {"RAW", "JPG"})
        labels = [r[0] for r in rows]
        self.assertIn(str(Path("JPG") / "2025-08-15"), labels)
        self.assertIn(str(Path("JPG") / "2026-12-22"), labels)
        self.assertIn(str(Path("RAW") / "2026-12-22"), labels)
        self.assertIn("2026-12-22", labels)  # MP4 stays directly under target_root

        res = copy_media_files(scan.files, self.dest_root, duplicate_policy="skip_same_size")
        self.assertEqual((res.copied, res.skipped, res.failed), (4, 0, 0))
        self.assertTrue((self.dest_root / "JPG" / "2025-08-15" / "IMG_0001.JPG").exists())
        self.assertTrue((self.dest_root / "JPG" / "2026-12-22" / "IMG_0002.JPG").exists())
        self.assertTrue((self.dest_root / "RAW" / "2026-12-22" / "IMG_0002.CR2").exists())
        self.assertTrue((self.dest_root / "2026-12-22" / "C0001.MP4").exists())

        # Re-run skips all 4 duplicates cleanly
        res2 = copy_media_files(scan.files, self.dest_root, duplicate_policy="skip_same_size")
        self.assertEqual((res2.copied, res2.skipped, res2.failed), (0, 4, 0))

    def test_case_insensitive_and_partial_type_folders(self) -> None:
        cr2 = self.sd_root / "DCIM" / "100CANON" / "IMG_0002.CR2"
        cr2.write_bytes(_build_tiff_with_exif(datetime_original="2026:12:22 14:30:00"))
        # Only lowercase "raw" exists (no JPG folder)
        (self.dest_root / "raw").mkdir(parents=True)

        scan = scan_source(self.sd_root, extensions=set(DEFAULT_EXTENSIONS))
        rows, detected = build_destination_preview_groups(scan.files, self.dest_root)
        self.assertEqual(list(detected.keys()), ["RAW"])
        self.assertEqual(detected["RAW"].name, "raw")
        labels = [r[0] for r in rows]
        self.assertIn(str(Path("raw") / "2026-12-22"), labels)
        self.assertIn("2026-12-22", labels)  # JPG + MP4 both stay directly under target_root

        res = copy_media_files(scan.files, self.dest_root, duplicate_policy="skip_same_size")
        self.assertEqual((res.copied, res.skipped, res.failed), (4, 0, 0))
        self.assertTrue((self.dest_root / "raw" / "2026-12-22" / "IMG_0002.CR2").exists())
        self.assertTrue((self.dest_root / "2026-12-22" / "IMG_0002.JPG").exists())
        self.assertTrue((self.dest_root / "2026-12-22" / "C0001.MP4").exists())


class TestDetector(unittest.TestCase):
    def test_drive_watcher_lifecycle(self) -> None:
        state: dict[str, DriveInfo] = {
            "E": DriveInfo("E", Path("E:\\"), "OLD_USB", 1111, has_dcim=True),
        }
        inserted: list[DriveInfo] = []
        require_dcim = [True]

        watcher = DriveWatcher(
            on_insert=inserted.append,
            get_require_dcim=lambda: require_dcim[0],
            poll_interval=0.2,
            enumerator=lambda: dict(state),
            settle_delay=0.0,
        )

        # Initial snapshot must not trigger existing drives
        watcher.initialize()
        self.assertEqual(watcher.poll_once(), [])
        self.assertEqual(inserted, [])

        # Insert non-DCIM drive while require_dcim=True -> ignored
        state["F"] = DriveInfo("F", Path("F:\\"), "USB_FLASH", 2222, has_dcim=False)
        self.assertEqual(watcher.poll_once(), [])
        self.assertEqual(inserted, [])

        # Remove F, switch require_dcim=False, re-insert F -> triggers
        del state["F"]
        watcher.poll_once()
        require_dcim[0] = False
        state["F"] = DriveInfo("F", Path("F:\\"), "USB_FLASH", 2222, has_dcim=False)
        self.assertEqual(len(watcher.poll_once()), 1)
        self.assertEqual(inserted[-1].drive_letter, "F")

        # Staying inserted does not re-trigger
        self.assertEqual(watcher.poll_once(), [])

        # Pause suppresses new insertion
        watcher.set_paused(True)
        state["G"] = DriveInfo("G", Path("G:\\"), "EOS_DIGITAL", 3333, has_dcim=True)
        self.assertEqual(watcher.poll_once(), [])

        # Resume and eject/re-insert triggers again
        watcher.set_paused(False)
        del state["G"]
        watcher.poll_once()
        state["G"] = DriveInfo("G", Path("G:\\"), "EOS_DIGITAL", 3333, has_dcim=True)
        triggered = watcher.poll_once()
        self.assertEqual(len(triggered), 1)
        self.assertEqual(triggered[0].drive_letter, "G")


class TestConfigIconAndWin32(unittest.TestCase):
    def test_config_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg, is_first = load_config(cfg_path)
            self.assertTrue(is_first)
            self.assertTrue(cfg.require_dcim)

            cfg.default_target_dir = r"D:\MyPhotos"
            cfg.require_dcim = False
            cfg.duplicate_policy = "rename"
            cfg.extensions = [".JPG", "cr3", ".mp4"]
            save_config(cfg, cfg_path)

            loaded, is_first2 = load_config(cfg_path)
            self.assertFalse(is_first2)
            self.assertEqual(loaded.default_target_dir, r"D:\MyPhotos")
            self.assertFalse(loaded.require_dcim)
            self.assertEqual(loaded.duplicate_policy, "rename")
            self.assertEqual(loaded.extensions, [".jpg", ".cr3", ".mp4"])

    def test_icon_gen_valid_ico(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ico_path = Path(tmp) / "assets" / "sd_icon.ico"
            out = ensure_icon_file(ico_path)
            self.assertTrue(out.exists())
            data = out.read_bytes()
            self.assertTrue(data.startswith(b"\x00\x00\x01\x00"))
            self.assertGreater(len(data), 4000)

    def test_imports_and_win32_structs(self) -> None:
        import main  # noqa: F401
        import tray
        import ui  # noqa: F401

        if sys.platform == "win32":
            self.assertGreater(ctypes.sizeof(tray.NOTIFYICONDATAW), 900)
        # Ensure live enumeration executes cleanly without modal dialogs or exceptions
        drives = enumerate_removable_drives()
        self.assertIsInstance(drives, dict)

        # Quick TrayIcon lifecycle smoke test
        ev_q: queue.Queue[tuple[str, object]] = queue.Queue()
        with tempfile.TemporaryDirectory() as tmp:
            ico = ensure_icon_file(Path(tmp) / "sd_icon.ico")
            t = tray.TrayIcon(ico, "SD Test", ev_q, lambda: False)
            t.start(wait_timeout=2.0)
            time.sleep(0.2)
            t.set_tooltip("SD Test 2")
            t.stop(timeout=2.0)


class TestThemeAndPackaging(unittest.TestCase):
    def test_system_dark_mode_returns_bool(self) -> None:
        from theme import is_system_dark_mode

        self.assertIsInstance(is_system_dark_mode(), bool)

    def test_apply_ttk_theme_and_dialog_switching(self) -> None:
        import tkinter as tk

        import ui
        from theme import DARK_PALETTE, LIGHT_PALETTE, apply_ttk_theme

        root = tk.Tk()
        root.withdraw()
        try:
            p_dark = apply_ttk_theme(root, True)
            self.assertEqual(p_dark, DARK_PALETTE)
            p_light = apply_ttk_theme(root, False)
            self.assertEqual(p_light, LIGHT_PALETTE)

            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                cfg = AppConfig(default_target_dir=str(base))
                sd = ui.SettingsDialog(root, cfg, palette=p_dark)
                self.assertEqual(sd.scroll_frame.canvas.cget("background"), DARK_PALETTE.bg)
                sd.apply_theme(p_light)
                self.assertEqual(sd.scroll_frame.canvas.cget("background"), LIGHT_PALETTE.bg)
                sd._close()

                imp = ui.ImportDialog(root, base, "TEST_SD", cfg, palette=p_dark)
                self.assertEqual(imp.scroll_frame.canvas.cget("background"), DARK_PALETTE.bg)
                imp.apply_theme(p_light)
                self.assertEqual(imp.scroll_frame.canvas.cget("background"), LIGHT_PALETTE.bg)
                imp._on_close_requested()
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
