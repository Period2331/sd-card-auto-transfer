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
    CopyProgress,
    MediaFile,
    apply_date_suffix,
    build_destination_preview_groups,
    copy_media_files,
    detect_date_format_from_input,
    format_bytes,
    format_date_str,
    format_duration,
    format_speed,
    scan_source,
    validate_folder_name,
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
        cr2 = self.sd_root / "DCIM" / "100CANON" / "IMG_0002.CR2"
        cr2.write_bytes(_build_tiff_with_exif(datetime_original="2026:12:22 14:30:00"))

        exts = set(DEFAULT_EXTENSIONS)
        scan = scan_source(self.sd_root, extensions=exts)

        self.assertEqual(len(scan.files), 4)
        self.assertEqual([g.date_str for g in scan.groups], ["2025-08-15", "2026-12-22"])
        self.assertEqual(len(scan.groups[0].files), 1)
        self.assertEqual(len(scan.groups[1].files), 3)

        # Without top-level RAW/JPG folders, JPG/RAW go into YYYY-MM-DD/jpg and YYYY-MM-DD/raw
        res1 = copy_media_files(scan.files, self.dest_root, duplicate_policy="skip_same_size")
        self.assertEqual((res1.copied, res1.skipped, res1.failed, res1.cancelled), (4, 0, 0, False))
        self.assertTrue((self.dest_root / "2025-08-15" / "jpg" / "IMG_0001.JPG").exists())
        self.assertTrue((self.dest_root / "2026-12-22" / "jpg" / "IMG_0002.JPG").exists())
        self.assertTrue((self.dest_root / "2026-12-22" / "raw" / "IMG_0002.CR2").exists())
        self.assertTrue((self.dest_root / "2026-12-22" / "C0001.MP4").exists())
        # Originals must stay intact
        self.assertTrue(self.jpg1.exists())
        self.assertTrue(self.jpg2.exists())
        self.assertTrue(cr2.exists())
        self.assertTrue(self.mp4.exists())
        # mtime preserved
        copied_mtime = (self.dest_root / "2025-08-15" / "jpg" / "IMG_0001.JPG").stat().st_mtime
        self.assertAlmostEqual(copied_mtime, self.jpg1_mtime, delta=2.0)

        # Second copy with skip_same_size skips all 4
        res2 = copy_media_files(scan.files, self.dest_root, duplicate_policy="skip_same_size")
        self.assertEqual((res2.copied, res2.skipped, res2.failed), (0, 4, 0))

        # Modify destination file size -> skip_same_size renames to _1
        dest_jpg1 = self.dest_root / "2025-08-15" / "jpg" / "IMG_0001.JPG"
        dest_jpg1.write_bytes(b"different content size")
        res3 = copy_media_files([scan.files[0]], self.dest_root, duplicate_policy="skip_same_size")
        self.assertEqual((res3.copied, res3.skipped, res3.failed), (1, 0, 0))
        self.assertTrue((self.dest_root / "2025-08-15" / "jpg" / "IMG_0001_1.JPG").exists())

        # Rename policy always creates _2
        res4 = copy_media_files([scan.files[0]], self.dest_root, duplicate_policy="rename")
        self.assertEqual((res4.copied, res4.skipped, res4.failed), (1, 0, 0))
        self.assertTrue((self.dest_root / "2025-08-15" / "jpg" / "IMG_0001_2.JPG").exists())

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

    def test_format_speed_and_duration(self) -> None:
        self.assertEqual(format_speed(0), "0 B/s")
        self.assertEqual(format_speed(1024), "1 KB/s")
        self.assertEqual(format_speed(5 * 1024 * 1024), "5.0 MB/s")

        self.assertEqual(format_duration(None), "計算中...")
        self.assertEqual(format_duration(0), "0 秒")
        self.assertEqual(format_duration(0.4), "少於 1 秒")
        self.assertEqual(format_duration(45), "45 秒")
        self.assertEqual(format_duration(125), "2 分 5 秒")
        self.assertEqual(format_duration(3665), "1 小時 1 分 5 秒")

    def test_copy_progress_reports_chunks_bytes_speed_and_eta(self) -> None:
        big_src = self.sd_root / "DCIM" / "100CANON" / "BIG_CLIP.MP4"
        expected_size = 3 * 1024 * 1024
        big_src.write_bytes(b"\x01" * expected_size)

        scan = scan_source(self.sd_root, extensions={".mp4"})
        target_files = [f for f in scan.files if f.source_path.name == "BIG_CLIP.MP4"]
        self.assertEqual(len(target_files), 1)

        events: list[CopyProgress] = []
        res = copy_media_files(
            target_files,
            self.dest_root,
            duplicate_policy="skip_same_size",
            on_progress=events.append,
            progress_interval=0.0,
        )
        self.assertEqual((res.copied, res.skipped, res.failed), (1, 0, 0))
        self.assertEqual(res.bytes_copied, expected_size)
        self.assertGreaterEqual(res.elapsed_seconds, 0.0)

        # Must emit intermediate chunk updates within a single 3 MB file
        mid_events = [e for e in events if 0 < e.bytes_copied < e.total_bytes]
        self.assertTrue(mid_events, f"Expected mid-file progress events, got: {events}")

        # Monotonically non-decreasing bytes_copied
        bytes_seq = [e.bytes_copied for e in events]
        self.assertEqual(bytes_seq, sorted(bytes_seq))
        self.assertEqual(events[-1].bytes_copied, events[-1].total_bytes)
        self.assertEqual(events[-1].current_file, "")

        # Re-run skips duplicate: bytes_copied in result is 0, final progress still reaches total_bytes
        events2: list[CopyProgress] = []
        res2 = copy_media_files(
            target_files,
            self.dest_root,
            duplicate_policy="skip_same_size",
            on_progress=events2.append,
            progress_interval=0.0,
        )
        self.assertEqual((res2.copied, res2.skipped, res2.failed), (0, 1, 0))
        self.assertEqual(res2.bytes_copied, 0)
        self.assertEqual(events2[-1].bytes_copied, events2[-1].total_bytes)
        self.assertEqual(events2[-1].current_file, "")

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
        self.assertIn(str(Path("2026-12-22") / "jpg"), labels)  # No top-level JPG -> YYYY-MM-DD/jpg
        self.assertIn("2026-12-22", labels)  # MP4 stays directly under target_root

        res = copy_media_files(scan.files, self.dest_root, duplicate_policy="skip_same_size")
        self.assertEqual((res.copied, res.skipped, res.failed), (4, 0, 0))
        self.assertTrue((self.dest_root / "raw" / "2026-12-22" / "IMG_0002.CR2").exists())
        self.assertTrue((self.dest_root / "2026-12-22" / "jpg" / "IMG_0002.JPG").exists())
        self.assertTrue((self.dest_root / "2026-12-22" / "C0001.MP4").exists())

    def test_validate_folder_name_and_suffix(self) -> None:
        self.assertEqual(validate_folder_name(""), ("", None))
        self.assertEqual(validate_folder_name("  2026-12-26  "), ("2026-12-26", None))
        self.assertEqual(validate_folder_name("2026-12-26_東京旅遊"), ("2026-12-26_東京旅遊", None))
        self.assertEqual(validate_folder_name("東京 2026"), ("東京 2026", None))

        for bad in ("a/b", "a\\b", "a:b", "a*b", "a?b", 'a"b', "a<b>b", "a|b", ".", "..", "CON", "nul.txt", "bad."):
            _, err = validate_folder_name(bad)
            self.assertIsNotNone(err, f"Expected error for invalid name: {bad!r}")

        self.assertEqual(apply_date_suffix("2026-12-26", ""), "2026-12-26")
        self.assertEqual(apply_date_suffix("2026-12-26", "東京"), "2026-12-26_東京")
        self.assertEqual(apply_date_suffix("2026-12-26", "_東京"), "2026-12-26_東京")
        self.assertEqual(apply_date_suffix("2026-12-26", " 東京"), "2026-12-26 東京")
        self.assertEqual(apply_date_suffix("2026-12-26", "-東京"), "2026-12-26-東京")

    def test_custom_folder_names_copy_and_routing(self) -> None:
        cr2 = self.sd_root / "DCIM" / "100CANON" / "IMG_0002.CR2"
        cr2.write_bytes(_build_tiff_with_exif(datetime_original="2026:12:22 14:30:00"))
        scan = scan_source(self.sd_root, extensions=set(DEFAULT_EXTENSIONS))
        name_map = {"2025-08-15": "2025-08-15_活動A", "2026-12-22": "客戶專案"}

        # Case 1: no top-level RAW/JPG -> <custom>/jpg and <custom>/raw
        rows1, _ = build_destination_preview_groups(scan.files, self.dest_root, folder_name_map=name_map)
        labels1 = [r[0] for r in rows1]
        self.assertIn(str(Path("2025-08-15_活動A") / "jpg"), labels1)
        self.assertIn(str(Path("客戶專案") / "jpg"), labels1)
        self.assertIn(str(Path("客戶專案") / "raw"), labels1)
        self.assertIn("客戶專案", labels1)

        res1 = copy_media_files(
            scan.files,
            self.dest_root,
            duplicate_policy="skip_same_size",
            folder_name_map=name_map,
        )
        self.assertEqual((res1.copied, res1.skipped, res1.failed), (4, 0, 0))
        self.assertTrue((self.dest_root / "2025-08-15_活動A" / "jpg" / "IMG_0001.JPG").exists())
        self.assertTrue((self.dest_root / "客戶專案" / "jpg" / "IMG_0002.JPG").exists())
        self.assertTrue((self.dest_root / "客戶專案" / "raw" / "IMG_0002.CR2").exists())
        self.assertTrue((self.dest_root / "客戶專案" / "C0001.MP4").exists())

        # Case 2: with top-level RAW/JPG -> <RAW|JPG>/<custom>
        dest2 = self.root / "PHOTOS_DEST_TYPED"
        (dest2 / "RAW").mkdir(parents=True)
        (dest2 / "JPG").mkdir(parents=True)
        rows2, _ = build_destination_preview_groups(scan.files, dest2, folder_name_map=name_map)
        labels2 = [r[0] for r in rows2]
        self.assertIn(str(Path("JPG") / "2025-08-15_活動A"), labels2)
        self.assertIn(str(Path("RAW") / "客戶專案"), labels2)
        self.assertIn("客戶專案", labels2)

        res2 = copy_media_files(
            scan.files,
            dest2,
            duplicate_policy="skip_same_size",
            folder_name_map=name_map,
        )
        self.assertEqual((res2.copied, res2.skipped, res2.failed), (4, 0, 0))
        self.assertTrue((dest2 / "JPG" / "2025-08-15_活動A" / "IMG_0001.JPG").exists())
        self.assertTrue((dest2 / "JPG" / "客戶專案" / "IMG_0002.JPG").exists())
        self.assertTrue((dest2 / "RAW" / "客戶專案" / "IMG_0002.CR2").exists())
        self.assertTrue((dest2 / "客戶專案" / "C0001.MP4").exists())

    def test_date_folder_formats_detection_and_copy(self) -> None:
        self.assertEqual(format_date_str("2026-01-03", "YYYY-MM-DD"), "2026-01-03")
        self.assertEqual(format_date_str("2026-01-03", "YYYY.MM.DD"), "2026.01.03")
        self.assertEqual(format_date_str("2026-01-03", "YYYY.M.D"), "2026.1.3")
        self.assertEqual(format_date_str("2026-01-03", "YYYY-M-D"), "2026-1-3")
        self.assertEqual(format_date_str("2026-01-03", "YYYYMMDD"), "20260103")
        self.assertEqual(format_date_str("2026-01-03", "YYYY_MM_DD"), "2026_01_03")
        self.assertEqual(format_date_str("2026-01-03", "YYYY_M_D"), "2026_1_3")

        self.assertEqual(detect_date_format_from_input("2026.1.3(活動)", "2026-01-03"), "YYYY.M.D")
        self.assertEqual(detect_date_format_from_input("2026.01.03", "2026-01-03"), "YYYY.MM.DD")
        self.assertEqual(detect_date_format_from_input("20260103_trip", "2026-01-03"), "YYYYMMDD")
        self.assertIsNone(detect_date_format_from_input("婚禮紀錄", "2026-01-03"))

        # Verify copy_media_files uses date_format cleanly
        scan = scan_source(self.sd_root, extensions={".jpg"})
        res = copy_media_files(
            scan.files,
            self.dest_root,
            duplicate_policy="skip_same_size",
            date_format="YYYY.M.D",
        )
        self.assertEqual((res.copied, res.skipped, res.failed), (2, 0, 0))
        self.assertTrue((self.dest_root / "2025.8.15" / "jpg" / "IMG_0001.JPG").exists())
        self.assertTrue((self.dest_root / "2026.12.22" / "jpg" / "IMG_0002.JPG").exists())

        # Verify chronological sorting for unpadded YYYY.M.D (2026.1.3 before 2026.1.12)
        f_jan12 = MediaFile(self.jpg1, 100, "2026-01-12", "exif")
        f_jan3 = MediaFile(self.jpg2, 100, "2026-01-03", "exif")
        rows, _ = build_destination_preview_groups([f_jan12, f_jan3], self.dest_root, date_format="YYYY.M.D")
        self.assertEqual(
            [r[0] for r in rows],
            [str(Path("2026.1.3") / "jpg"), str(Path("2026.1.12") / "jpg")],
        )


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
            cfg.date_folder_format = "YYYY.M.D"
            cfg.extensions = [".JPG", "cr3", ".mp4"]
            save_config(cfg, cfg_path)

            loaded, is_first2 = load_config(cfg_path)
            self.assertFalse(is_first2)
            self.assertEqual(loaded.default_target_dir, r"D:\MyPhotos")
            self.assertFalse(loaded.require_dcim)
            self.assertEqual(loaded.duplicate_policy, "rename")
            self.assertEqual(loaded.date_folder_format, "YYYY.M.D")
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

    def test_mac_control_panel_states_and_theme_switching(self) -> None:
        import tkinter as tk

        import ui
        from theme import DARK_PALETTE, LIGHT_PALETTE

        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("Tk display unavailable")
        root.withdraw()
        try:
            noop = lambda: None
            panel = ui.MacControlPanel(
                root,
                version="v1.2.0",
                target_dir="",
                paused=False,
                palette=DARK_PALETTE,
                on_manual_scan=noop,
                on_open_last_target=noop,
                on_toggle_pause=noop,
                on_open_settings=noop,
                on_check_update=noop,
                on_open_log=noop,
                on_quit=noop,
            )
            panel.pack()
            panel.update_idletasks()
            self.assertEqual(panel.cget("background"), "#1C1C1E")

            panel.set_paused(True)
            panel.set_target_dir("/Users/demo/Pictures/Photos")
            panel.update_idletasks()
            self.assertIn("已暫停", panel._status_pill._text)
            self.assertIn("/Users/demo/Pictures/Photos", panel._target_value_lbl.cget("text"))

            panel.set_paused(False)
            panel.apply_theme(LIGHT_PALETTE)
            panel.update_idletasks()
            self.assertEqual(panel.cget("background"), "#F5F5F7")
            self.assertIn("監聽中", panel._status_pill._text)

            panel.apply_theme(DARK_PALETTE)
            panel.update_idletasks()
            self.assertEqual(panel.cget("background"), "#1C1C1E")
        finally:
            root.destroy()


class TestUpdater(unittest.TestCase):
    def test_version_parsing_and_comparison(self) -> None:
        from updater import is_newer_version, parse_version

        self.assertEqual(parse_version("v1.0.0"), (1, 0, 0))
        self.assertEqual(parse_version("2.1"), (2, 1))
        self.assertEqual(parse_version("v1.2.3-beta"), (1, 2, 3))
        self.assertTrue(is_newer_version("v1.1.0", "v1.0.0"))
        self.assertTrue(is_newer_version("v1.0.1", "v1.0"))
        self.assertFalse(is_newer_version("v1.0.0", "v1.0.0"))
        self.assertFalse(is_newer_version("v0.9.9", "v1.0.0"))

    def test_select_platform_asset(self) -> None:
        from updater import select_platform_asset

        assets = [
            {"name": "app-v1.2.0-macos.zip", "browser_download_url": "https://example.com/mac.zip"},
            {"name": "app-v1.2.0-windows-x64.exe", "browser_download_url": "https://example.com/win.exe"},
        ]
        win = select_platform_asset(assets, platform="win32")
        mac = select_platform_asset(assets, platform="darwin")
        linux = select_platform_asset(assets, platform="linux")
        self.assertIsNotNone(win)
        self.assertEqual(win["name"], "app-v1.2.0-windows-x64.exe")
        self.assertIsNotNone(mac)
        self.assertEqual(mac["name"], "app-v1.2.0-macos.zip")
        self.assertIsNone(linux)

    def test_check_for_update_mocked(self) -> None:
        import json

        from updater import check_for_update

        payload = {
            "tag_name": "v2.0.0",
            "name": "Release v2.0.0",
            "body": "Bug fixes",
            "html_url": "https://github.com/example/repo/releases/tag/v2.0.0",
            "assets": [
                {
                    "name": "SDCardOrganizer-v2.0.0-windows-x64.exe",
                    "browser_download_url": "https://example.com/win.exe",
                    "size": 100,
                },
                {
                    "name": "SDCardOrganizer-v2.0.0-macos.zip",
                    "browser_download_url": "https://example.com/mac.zip",
                    "size": 200,
                },
            ],
        }
        raw = json.dumps(payload).encode("utf-8")

        rel, err = check_for_update(current_version="v1.1.0", fetcher=lambda _u, _t: raw)
        self.assertIsNone(err)
        self.assertIsNotNone(rel)
        self.assertEqual(rel.tag_name, "v2.0.0")
        self.assertTrue(rel.asset_url.startswith("https://example.com/"))

        rel2, err2 = check_for_update(current_version="v2.0.0", fetcher=lambda _u, _t: raw)
        self.assertIsNone(rel2)
        self.assertIsNone(err2)

        def _boom(_u: str, _t: float) -> bytes:
            raise OSError("offline")

        rel3, err3 = check_for_update(current_version="v1.0.0", fetcher=_boom)
        self.assertIsNone(rel3)
        self.assertIn("offline", err3 or "")

    def test_ssl_context_has_trusted_cas_and_used_by_urllib(self) -> None:
        import ssl
        import urllib.request
        from unittest import mock

        from updater import _create_ssl_context, _default_fetcher, _default_opener

        ctx = _create_ssl_context()
        self.assertIsInstance(ctx, ssl.SSLContext)
        self.assertGreater(ctx.cert_store_stats().get("x509_ca", 0), 0)

        fake_resp = mock.MagicMock()
        fake_resp.__enter__.return_value.read.return_value = b"{}"
        with mock.patch.object(urllib.request, "urlopen", return_value=fake_resp) as m_open:
            _default_fetcher("https://api.github.com/repos/example/repo/releases/latest", 5.0)
            self.assertIsInstance(m_open.call_args.kwargs.get("context"), ssl.SSLContext)

        with mock.patch.object(urllib.request, "urlopen", return_value=fake_resp) as m_open:
            _default_opener("https://github.com/example/repo/releases/download/v1.0.0/app.zip", 5.0)
            self.assertIsInstance(m_open.call_args.kwargs.get("context"), ssl.SSLContext)

    def test_download_update_asset_validation(self) -> None:
        import io

        from updater import ReleaseInfo, download_update_asset

        class _FakeResp(io.BytesIO):
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.close()

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            valid_exe = b"MZ" + b"\x00" * 126
            rel_ok = ReleaseInfo(
                tag_name="v2.0.0",
                title="v2.0.0",
                notes="",
                html_url="https://example.com",
                asset_name="test.exe",
                asset_url="https://example.com/test.exe",
                asset_size=len(valid_exe),
            )
            out = download_update_asset(
                rel_ok,
                dest_dir=dest,
                opener=lambda _u, _t: _FakeResp(valid_exe),
            )
            self.assertTrue(out.exists())
            self.assertEqual(out.read_bytes(), valid_exe)

            # Corrupt HTML pretending to be .exe must be rejected and removed
            bad_bytes = b"<html>error</html>"
            rel_bad = ReleaseInfo(
                tag_name="v2.0.0",
                title="v2.0.0",
                notes="",
                html_url="https://example.com",
                asset_name="bad.exe",
                asset_url="https://example.com/bad.exe",
                asset_size=len(bad_bytes),
            )
            with self.assertRaises(ValueError):
                download_update_asset(
                    rel_bad,
                    dest_dir=dest,
                    opener=lambda _u, _t: _FakeResp(bad_bytes),
                )
            self.assertFalse((dest / "bad.exe").exists())

            # Cancelled download must raise InterruptedError and remove partial file
            cancel = threading.Event()
            cancel.set()
            with self.assertRaises(InterruptedError):
                download_update_asset(
                    rel_ok,
                    dest_dir=dest,
                    cancel_event=cancel,
                    opener=lambda _u, _t: _FakeResp(valid_exe),
                )
            self.assertFalse((dest / "bad.exe").exists())

    def test_updater_script_generation(self) -> None:
        from unittest import mock

        from updater import (
            _clean_subprocess_env,
            build_macos_updater_script,
            build_windows_updater_script,
            find_macos_app_bundle,
            resolve_windows_final_exe,
        )

        with mock.patch.dict(
            os.environ,
            {
                "_PYI_ARCHIVE_FILE": "x",
                "_PYI_PARENT_PROCESS_LEVEL": "1",
                "_MEIPASS2": "C:\\tmp",
                "TCL_LIBRARY": "C:\\tcl",
                "TK_LIBRARY": "C:\\tk",
                "SAFE_KEEP": "yes",
            },
            clear=False,
        ):
            cleaned = _clean_subprocess_env()
            for k in ("_PYI_ARCHIVE_FILE", "_PYI_PARENT_PROCESS_LEVEL", "_MEIPASS2", "TCL_LIBRARY", "TK_LIBRARY"):
                self.assertNotIn(k, cleaned)
            self.assertEqual(cleaned.get("SAFE_KEEP"), "yes")

        self.assertEqual(
            resolve_windows_final_exe(
                Path(r"C:\Users\demo\Downloads\SDCardOrganizer-v1.4.0-windows-x64.exe"),
                install_dir=Path(r"C:\Users\demo\AppData\Local\SDCardOrganizer"),
            ),
            Path(r"C:\Users\demo\AppData\Local\SDCardOrganizer\SDCardOrganizer.exe"),
        )

        win_script = build_windows_updater_script(
            pid=1234,
            downloaded_exe=Path(r"C:\Temp\new.exe"),
            target_exe=Path(r"C:\Apps\SDCardOrganizer-v1.3.0-windows-x64.exe"),
            temp_dir=Path(r"C:\Temp\sdorg"),
            final_exe=Path(r"C:\Users\demo\AppData\Local\SDCardOrganizer\SDCardOrganizer.exe"),
            parent_pid=999,
            create_shortcut=True,
            auto_relaunch=True,
        )
        self.assertIn("1234", win_script)
        self.assertIn("PPID=999", win_script)
        self.assertIn("tasklist", win_script)
        self.assertIn("ping -n 2 127.0.0.1 >nul", win_script)
        self.assertNotIn("timeout /t", win_script)
        self.assertIn('copy /y "%SRC%" "%FINAL_EXE%"', win_script)
        self.assertIn(".old", win_script)
        self.assertIn(":del_loop", win_script)
        self.assertIn("WScript.Shell", win_script)
        self.assertIn("GetFolderPath('Programs')", win_script)
        self.assertIn("GetFolderPath('Desktop')", win_script)
        self.assertIn("SDCardOrganizer.exe", win_script)
        self.assertIn('start "" /D "%FINAL_DIR%" "%FINAL_EXE%" --restarted', win_script)

        win_no_sc = build_windows_updater_script(
            pid=1234,
            downloaded_exe=Path(r"C:\Temp\new.exe"),
            target_exe=Path(r"C:\Apps\SDCardOrganizer.exe"),
            temp_dir=Path(r"C:\Temp\sdorg"),
            final_exe=Path(r"C:\Users\demo\AppData\Local\SDCardOrganizer\SDCardOrganizer.exe"),
            create_shortcut=False,
            auto_relaunch=False,
        )
        # Start Menu shortcut is always registered; Desktop shortcut is omitted when create_shortcut=False
        self.assertIn("GetFolderPath('Programs')", win_no_sc)
        self.assertNotIn("GetFolderPath('Desktop')", win_no_sc)
        self.assertNotIn('start ""', win_no_sc)

        mac_script = build_macos_updater_script(
            pid=5678,
            downloaded_zip=Path("/tmp/sdorg/new.zip"),
            app_bundle=Path("/Applications/SDCardOrganizer.app"),
            temp_dir=Path("/tmp/sdorg"),
            create_shortcut=True,
            auto_relaunch=True,
        )
        self.assertIn("PID=5678", mac_script)
        self.assertIn("ditto -x -k", mac_script)
        self.assertIn(".bak", mac_script)
        self.assertIn('rm -rf "$BAK_BUNDLE"', mac_script)
        self.assertIn('ln -sfn "$APP_BUNDLE" "$DESKTOP_LINK"', mac_script)
        self.assertIn('open -n "$APP_BUNDLE" --args --restarted', mac_script)
        self.assertIn("xattr -cr", mac_script)

        mac_no_sc = build_macos_updater_script(
            pid=5678,
            downloaded_zip=Path("/tmp/sdorg/new.zip"),
            app_bundle=Path("/Applications/SDCardOrganizer.app"),
            temp_dir=Path("/tmp/sdorg"),
            create_shortcut=False,
            auto_relaunch=False,
        )
        self.assertNotIn("DESKTOP_LINK", mac_no_sc)
        self.assertNotIn("open -n", mac_no_sc)

        found = find_macos_app_bundle(Path("/Applications/SDCardOrganizer.app/Contents/MacOS/SDCardOrganizer"))
        self.assertIsNotNone(found)
        self.assertEqual(found.name, "SDCardOrganizer.app")

    def test_cleanup_old_update_files_and_desktop_shortcut(self) -> None:
        from config import create_desktop_shortcut, create_start_menu_shortcut, get_desktop_dir
        from updater import cleanup_old_update_files, migrate_windows_config_if_needed

        self.assertIsInstance(get_desktop_dir(), Path)

        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp) / "app"
            install_dir = Path(tmp) / "install"
            desk_dir = Path(tmp) / "desk"
            prog_dir = Path(tmp) / "programs"
            app_dir.mkdir()
            desk_dir.mkdir()
            prog_dir.mkdir()

            cur_exe = app_dir / "SDCardOrganizer.exe"
            cur_exe.write_bytes(b"MZcurrent")
            old1 = app_dir / "SDCardOrganizer.exe.old"
            old1.write_bytes(b"MZold1")
            old2 = app_dir / "SDCardOrganizer-v1.3.0-windows-x64.exe.old"
            old2.write_bytes(b"MZold2")
            cfg_file = app_dir / "config.json"
            cfg_file.write_text('{"date_folder_format": "YYYY.M.D"}', encoding="utf-8")

            final_exe = install_dir / "SDCardOrganizer.exe"
            self.assertTrue(migrate_windows_config_if_needed(cur_exe, final_exe))
            self.assertTrue((install_dir / "config.json").exists())
            self.assertIn("YYYY.M.D", (install_dir / "config.json").read_text(encoding="utf-8"))

            removed = cleanup_old_update_files(executable_path=cur_exe)
            self.assertEqual(removed, 2)
            self.assertFalse(old1.exists())
            self.assertFalse(old2.exists())
            self.assertTrue(cur_exe.exists())
            self.assertTrue(cfg_file.exists())

            if sys.platform == "win32":
                lnk = create_desktop_shortcut(target=cur_exe, desktop_dir=desk_dir)
                self.assertEqual(lnk.name, "SD 卡自動分類小工具.lnk")
                self.assertTrue(lnk.exists())
                self.assertGreater(lnk.stat().st_size, 0)

                start_lnk = create_start_menu_shortcut(target=cur_exe, programs_dir=prog_dir)
                self.assertEqual(start_lnk.name, "SD 卡自動分類小工具.lnk")
                self.assertTrue(start_lnk.exists())
                self.assertGreater(start_lnk.stat().st_size, 0)

    def test_update_dialog_theme_switching(self) -> None:
        import tkinter as tk

        import ui
        from theme import DARK_PALETTE, LIGHT_PALETTE, apply_ttk_theme
        from updater import ReleaseInfo

        root = tk.Tk()
        root.withdraw()
        try:
            p_dark = apply_ttk_theme(root, True)
            p_light = apply_ttk_theme(root, False)
            rel = ReleaseInfo(
                tag_name="v2.0.0",
                title="v2.0.0",
                notes="New feature list",
                html_url="https://example.com",
                asset_name="app.exe",
                asset_url="https://example.com/app.exe",
                asset_size=1024,
            )
            dlg = ui.UpdateDialog(root, rel, palette=p_dark)
            self.assertEqual(dlg.scroll_frame.canvas.cget("background"), DARK_PALETTE.bg)
            dlg.apply_theme(p_light)
            self.assertEqual(dlg.scroll_frame.canvas.cget("background"), LIGHT_PALETTE.bg)
            dlg._on_close_requested()
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
