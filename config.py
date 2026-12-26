from __future__ import annotations

import json
import os
import plistlib
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

if sys.platform == "win32":
    import winreg

DEFAULT_EXTENSIONS: list[str] = [
    # Photos
    ".jpg",
    ".jpeg",
    ".png",
    ".heic",
    ".heif",
    ".tif",
    ".tiff",
    ".webp",
    # RAW
    ".cr2",
    ".cr3",
    ".nef",
    ".arw",
    ".dng",
    ".raf",
    ".orf",
    ".rw2",
    ".pef",
    ".srw",
    ".3fr",
    # Videos
    ".mp4",
    ".mov",
    ".m4v",
    ".avi",
    ".mts",
    ".m2ts",
    ".mkv",
    ".3gp",
    ".insv",
]

VALID_DUPLICATE_POLICIES: tuple[str, ...] = ("skip_same_size", "rename", "overwrite")
VALID_DATE_FORMATS: tuple[str, ...] = (
    "YYYY-MM-DD",
    "YYYY.MM.DD",
    "YYYY.M.D",
    "YYYY-M-D",
    "YYYYMMDD",
    "YYYY_MM_DD",
    "YYYY_M_D",
)

APP_VERSION = "v1.4.0"
GITHUB_REPO = "Period2331/sd-card-auto-transfer"

STARTUP_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
STARTUP_VALUE_NAME = "SDCardOrganizer"
MAC_LAUNCH_AGENT_LABEL = "com.sdcardorganizer.app"


def _is_dir_writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".sdorg_write_probe"
        probe.write_text("", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def get_app_dir() -> Path:
    """Return the writable data/config directory for the app (PyInstaller-safe)."""
    if getattr(sys, "frozen", False):
        if sys.platform == "darwin":
            app_support = Path.home() / "Library" / "Application Support" / "SDCardOrganizer"
            app_support.mkdir(parents=True, exist_ok=True)
            return app_support
        exe_dir = Path(sys.executable).resolve().parent
        if _is_dir_writable(exe_dir):
            return exe_dir
        local_base = Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
        fallback = local_base / "SDCardOrganizer"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback
    return Path(__file__).resolve().parent


def open_in_file_manager(path: Path) -> None:
    """Open a file or directory using the OS default handler."""
    if sys.platform == "win32":
        os.startfile(str(path))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def normalize_extensions(exts: list[str]) -> list[str]:
    """Normalize a list of file extensions to lowercase with leading dots, preserving order."""
    seen: set[str] = set()
    result: list[str] = []
    for raw in exts:
        ext = raw.strip().lower()
        if not ext:
            continue
        if not ext.startswith("."):
            ext = "." + ext
        if ext not in seen:
            seen.add(ext)
            result.append(ext)
    return result


@dataclass
class AppConfig:
    default_target_dir: str = ""
    require_dcim: bool = True
    duplicate_policy: str = "skip_same_size"
    extensions: list[str] = field(default_factory=lambda: list(DEFAULT_EXTENSIONS))
    poll_interval_sec: float = 1.5
    remember_last_target: bool = True
    auto_check_updates: bool = True
    date_folder_format: str = "YYYY-MM-DD"

    def normalized_extensions_set(self) -> set[str]:
        return set(normalize_extensions(self.extensions))


def get_config_path(path: Path | None = None) -> Path:
    return path if path is not None else get_app_dir() / "config.json"


def load_config(path: Path | None = None) -> tuple[AppConfig, bool]:
    """Load configuration from JSON file.

    Returns ``(config, is_first_run)`` where ``is_first_run`` is True if the
    config file did not exist yet.
    """
    cfg_path = get_config_path(path)
    if not cfg_path.exists():
        return AppConfig(), True

    try:
        raw_data = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(raw_data, dict):
            raw_data = {}
    except (OSError, json.JSONDecodeError):
        return AppConfig(), False

    default_target_dir = str(raw_data.get("default_target_dir", "") or "")
    require_dcim = bool(raw_data.get("require_dcim", True))

    duplicate_policy = str(raw_data.get("duplicate_policy", "skip_same_size"))
    if duplicate_policy not in VALID_DUPLICATE_POLICIES:
        duplicate_policy = "skip_same_size"

    raw_exts = raw_data.get("extensions")
    if isinstance(raw_exts, list):
        extensions = normalize_extensions([str(item) for item in raw_exts])
        if not extensions:
            extensions = list(DEFAULT_EXTENSIONS)
    else:
        extensions = list(DEFAULT_EXTENSIONS)

    try:
        poll_interval_sec = float(raw_data.get("poll_interval_sec", 1.5))
        if poll_interval_sec < 0.3:
            poll_interval_sec = 0.3
    except (TypeError, ValueError):
        poll_interval_sec = 1.5

    remember_last_target = bool(raw_data.get("remember_last_target", True))
    auto_check_updates = bool(raw_data.get("auto_check_updates", True))
    date_folder_format = str(raw_data.get("date_folder_format", "YYYY-MM-DD"))
    if date_folder_format not in VALID_DATE_FORMATS:
        date_folder_format = "YYYY-MM-DD"

    cfg = AppConfig(
        default_target_dir=default_target_dir,
        require_dcim=require_dcim,
        duplicate_policy=duplicate_policy,
        extensions=extensions,
        poll_interval_sec=poll_interval_sec,
        remember_last_target=remember_last_target,
        auto_check_updates=auto_check_updates,
        date_folder_format=date_folder_format,
    )
    return cfg, False


def save_config(cfg: AppConfig, path: Path | None = None) -> None:
    """Persist configuration to JSON file."""
    cfg_path = get_config_path(path)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    payload = asdict(cfg)
    payload["extensions"] = normalize_extensions(cfg.extensions) or list(DEFAULT_EXTENSIONS)
    if payload["duplicate_policy"] not in VALID_DUPLICATE_POLICIES:
        payload["duplicate_policy"] = "skip_same_size"
    if payload.get("date_folder_format") not in VALID_DATE_FORMATS:
        payload["date_folder_format"] = "YYYY-MM-DD"
    tmp_path = cfg_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(cfg_path)


def get_pythonw_executable() -> Path:
    """Return pythonw.exe sibling next to current interpreter, falling back to sys.executable."""
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    return pythonw if pythonw.exists() else exe


def _mac_launch_agent_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{MAC_LAUNCH_AGENT_LABEL}.plist"


def is_autostart_enabled() -> bool:
    """Check whether OS login auto-start entry is currently registered."""
    if sys.platform == "win32":
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_REG_PATH, 0, winreg.KEY_READ) as key:
                value, _ = winreg.QueryValueEx(key, STARTUP_VALUE_NAME)
                return bool(value)
        except FileNotFoundError:
            return False
        except OSError:
            return False

    if sys.platform == "darwin":
        return _mac_launch_agent_path().exists()

    return False


def set_autostart(enabled: bool, main_script: Path | None = None) -> None:
    """Enable or disable automatic startup on Windows (HKCU Run) or macOS (LaunchAgents)."""
    script_path = (main_script or (Path(__file__).resolve().parent / "main.py")).resolve()

    if sys.platform == "win32":
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                if getattr(sys, "frozen", False):
                    cmd = f'"{Path(sys.executable).resolve()}"'
                else:
                    pythonw = get_pythonw_executable()
                    cmd = f'"{pythonw}" "{script_path}"'
                winreg.SetValueEx(key, STARTUP_VALUE_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, STARTUP_VALUE_NAME)
                except FileNotFoundError:
                    pass
        return

    if sys.platform == "darwin":
        plist_path = _mac_launch_agent_path()
        if enabled:
            plist_path.parent.mkdir(parents=True, exist_ok=True)
            if getattr(sys, "frozen", False):
                prog_args = [str(Path(sys.executable).resolve())]
            else:
                prog_args = [str(Path(sys.executable).resolve()), str(script_path)]
            plist_data = {
                "Label": MAC_LAUNCH_AGENT_LABEL,
                "ProgramArguments": prog_args,
                "RunAtLoad": True,
                "KeepAlive": False,
            }
            with plist_path.open("wb") as fp:
                plistlib.dump(plist_data, fp)
        else:
            try:
                plist_path.unlink(missing_ok=True)
            except OSError:
                pass
