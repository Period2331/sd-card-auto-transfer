from __future__ import annotations

import logging
import os
import queue
import sys
import tempfile
import threading
import time
import tkinter as tk
from logging.handlers import RotatingFileHandler
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from config import (
    APP_VERSION,
    AppConfig,
    create_start_menu_shortcut,
    get_app_dir,
    is_autostart_enabled,
    load_config,
    open_in_file_manager,
    set_autostart,
)
from detector import DriveInfo, DriveWatcher
from icon_gen import ensure_icon_file
from theme import apply_windows_titlebar_theme, is_system_dark_mode
from tray import TrayIcon
from ui import ImportDialog, MacControlPanel, SettingsDialog, UpdateDialog, configure_ttk_styles
from updater import ReleaseInfo, check_for_update, cleanup_old_update_files

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    MUTEX_NAME = r"Local\SDCardAutoOrganizerMutex"
    ERROR_ALREADY_EXISTS = 183

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    _kernel32.CreateMutexW.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
else:
    import fcntl


def _enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _setup_logging(log_path: Path) -> None:
    handler = RotatingFileHandler(
        log_path,
        maxBytes=1024 * 1024,
        backupCount=2,
        encoding="utf-8",
    )
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    root_logger.handlers.clear()
    root_logger.addHandler(handler)


def _acquire_single_instance_lock() -> tuple[object | None, bool]:
    """Return ``(handle, is_primary)`` using a Win32 mutex or POSIX flock."""
    if sys.platform == "win32":
        ctypes.set_last_error(0)
        handle = _kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if not handle:
            return None, True
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            return handle, False
        return handle, True

    lock_path = Path(tempfile.gettempdir()) / "sd_card_organizer.lock"
    try:
        fp = lock_path.open("a+", encoding="utf-8")
        fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fp, True
    except BlockingIOError:
        return None, False
    except OSError:
        return None, True


def _release_single_instance_lock(handle: object | None) -> None:
    if handle is None:
        return
    if sys.platform == "win32":
        _kernel32.CloseHandle(handle)
    else:
        try:
            handle.close()
        except Exception:
            pass


class SDOrganizerApp:
    def __init__(self, open_settings_on_start: bool = False) -> None:
        self.app_dir = get_app_dir()
        self.log_path = self.app_dir / "sd_organizer.log"
        _setup_logging(self.log_path)
        self.logger = logging.getLogger("SDOrganizerApp")

        self.config, self.is_first_run = load_config()
        if getattr(sys, "frozen", False):
            try:
                removed = cleanup_old_update_files()
                if removed:
                    self.logger.info("Cleaned up %d leftover old update file(s)", removed)
            except Exception:
                self.logger.exception("Failed cleaning up old update files")
            try:
                if is_autostart_enabled():
                    set_autostart(True)
            except Exception:
                self.logger.exception("Failed refreshing autostart path")
            if sys.platform == "win32":
                try:
                    create_start_menu_shortcut()
                except Exception:
                    self.logger.exception("Failed registering Start Menu shortcut")
        self.icon_path: Path | None = None
        if sys.platform == "win32":
            self.icon_path = ensure_icon_file(self.app_dir / "assets" / "sd_icon.ico")

        self.root = tk.Tk()
        self._is_dark = is_system_dark_mode()
        self._palette = configure_ttk_styles(self.root, self._is_dark)
        self.root.configure(background=self._palette.bg)
        self._control_panel: MacControlPanel | None = None

        if sys.platform == "win32":
            self.root.withdraw()
            if self.icon_path and self.icon_path.exists():
                try:
                    self.root.iconbitmap(default=str(self.icon_path))
                except tk.TclError:
                    pass
        else:
            self._build_macos_control_window()

        self.event_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self._open_import_dialogs: dict[str, ImportDialog] = {}
        self._settings_dialog: SettingsDialog | None = None
        self._update_dialog: UpdateDialog | None = None
        self._checking_update = False
        self._quitting = False

        self.watcher = DriveWatcher(
            on_insert=self._on_drive_inserted_bg,
            get_require_dcim=lambda: self.config.require_dcim,
            poll_interval=self.config.poll_interval_sec,
        )

        self.tray = TrayIcon(
            icon_path=self.icon_path,
            tooltip=self._tooltip_text(),
            event_queue=self.event_queue,
            is_paused_fn=self.watcher.is_paused,
        )

        self._open_settings_on_start = open_settings_on_start or self.is_first_run

    def _build_macos_control_window(self) -> None:
        self.root.title("SD 卡自動分類小工具")
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", self.quit)

        panel = MacControlPanel(
            self.root,
            version=APP_VERSION,
            target_dir=self.config.default_target_dir,
            paused=False,
            palette=self._palette,
            on_manual_scan=self._handle_manual_scan,
            on_open_last_target=self._handle_open_last_target,
            on_toggle_pause=self._handle_toggle_pause,
            on_open_settings=self._open_settings_dialog,
            on_check_update=lambda: self._start_update_check(manual=True),
            on_open_log=self._handle_open_log,
            on_quit=self.quit,
        )
        panel.pack(fill="both", expand=True)
        self._control_panel = panel
        self.root.configure(background=panel.cget("background"))

        panel.sync_layout()
        w = max(430, panel.winfo_reqwidth())
        h = panel.winfo_reqheight()
        sx = self.root.winfo_screenwidth()
        sy = self.root.winfo_screenheight()
        self.root.geometry(f"{w}x{h}+{max(0, (sx - w) // 2)}+{max(0, (sy - h) // 3)}")

    def _tooltip_text(self) -> str:
        state = "已暫停" if self.watcher.is_paused() else "監聽中"
        return f"SD 卡自動分類小工具 ({state})"

    def _on_drive_inserted_bg(self, drive_info: DriveInfo) -> None:
        self.logger.info(
            "Detected removable drive: %s (label=%r, dcim=%s)",
            drive_info.root_path,
            drive_info.label,
            drive_info.has_dcim,
        )
        self.event_queue.put(("sd_inserted", drive_info))

    def _normalize_key(self, path: Path) -> str:
        return os.path.normcase(os.path.normpath(str(path)))

    def _open_import_dialog(self, source_path: Path, source_label: str = "") -> None:
        key = self._normalize_key(source_path)
        existing = self._open_import_dialogs.get(key)
        if existing is not None and existing.winfo_exists():
            existing.deiconify()
            existing.lift()
            existing.focus_force()
            return

        def _on_closed(k: str = key) -> None:
            self._open_import_dialogs.pop(k, None)

        def _on_config_updated(new_cfg: AppConfig) -> None:
            self.config = new_cfg
            if self._control_panel is not None and self._control_panel.winfo_exists():
                self._control_panel.set_target_dir(new_cfg.default_target_dir)

        dlg = ImportDialog(
            master=self.root,
            source_path=source_path,
            source_label=source_label,
            config=self.config,
            icon_path=self.icon_path,
            palette=self._palette,
            on_config_updated=_on_config_updated,
            on_closed=_on_closed,
        )
        self._open_import_dialogs[key] = dlg

    def _open_settings_dialog(self) -> None:
        if self._settings_dialog is not None and self._settings_dialog.winfo_exists():
            self._settings_dialog.deiconify()
            self._settings_dialog.lift()
            self._settings_dialog.focus_force()
            return

        def _on_saved(new_cfg: AppConfig) -> None:
            self.config = new_cfg
            if self._control_panel is not None and self._control_panel.winfo_exists():
                self._control_panel.set_target_dir(new_cfg.default_target_dir)
            self.logger.info(
                "Configuration updated: default_target=%r, require_dcim=%s",
                new_cfg.default_target_dir,
                new_cfg.require_dcim,
            )

        def _on_closed() -> None:
            self._settings_dialog = None

        self._settings_dialog = SettingsDialog(
            master=self.root,
            config=self.config,
            icon_path=self.icon_path,
            palette=self._palette,
            on_saved=_on_saved,
            on_closed=_on_closed,
        )

    def _handle_manual_scan(self) -> None:
        chosen = filedialog.askdirectory(
            parent=self.root,
            title="選擇要掃描的 SD 卡或資料夾",
            mustexist=True,
        )
        if chosen:
            path = Path(chosen)
            self._open_import_dialog(path, source_label="手動選擇")

    def _handle_open_last_target(self) -> None:
        target = self.config.default_target_dir.strip()
        if not target:
            messagebox.showinfo(
                "尚未設定目標資料夾",
                "尚未設定預設目標資料夾，請先在「設定」中指定或匯入一次。",
                parent=self.root,
            )
            return
        path = Path(target)
        if not path.exists():
            messagebox.showwarning(
                "資料夾不存在",
                f"找不到目標資料夾：\n{path}",
                parent=self.root,
            )
            return
        try:
            open_in_file_manager(path)
        except OSError as exc:
            messagebox.showerror("開啟失敗", f"無法開啟資料夾：\n{exc}", parent=self.root)

    def _handle_toggle_pause(self) -> None:
        new_state = not self.watcher.is_paused()
        self.watcher.set_paused(new_state)
        self.tray.set_tooltip(self._tooltip_text())
        if self._control_panel is not None and self._control_panel.winfo_exists():
            self._control_panel.set_paused(new_state)
        if new_state:
            self.tray.notify("SD 卡自動分類小工具", "已暫停自動偵測 SD 卡。")
        else:
            self.tray.notify("SD 卡自動分類小工具", "已恢復自動偵測 SD 卡。")

    def _handle_open_log(self) -> None:
        if not self.log_path.exists():
            self.log_path.write_text("", encoding="utf-8")
        try:
            open_in_file_manager(self.log_path)
        except OSError as exc:
            messagebox.showerror("開啟失敗", f"無法開啟紀錄檔：\n{exc}", parent=self.root)

    def _start_update_check(self, manual: bool = True) -> None:
        if self._checking_update:
            return
        self._checking_update = True

        def _worker() -> None:
            release, err = check_for_update(current_version=APP_VERSION)
            self.event_queue.put(("update_check_result", (release, err, manual)))

        threading.Thread(target=_worker, name="SDUpdateChecker", daemon=True).start()

    def _handle_update_check_result(
        self,
        release: ReleaseInfo | None,
        error: str | None,
        manual: bool,
    ) -> None:
        self._checking_update = False
        if release is not None:
            if self._update_dialog is not None and self._update_dialog.winfo_exists():
                self._update_dialog.deiconify()
                self._update_dialog.lift()
                self._update_dialog.focus_force()
                return

            def _on_closed() -> None:
                self._update_dialog = None

            self._update_dialog = UpdateDialog(
                master=self.root,
                release=release,
                icon_path=self.icon_path,
                palette=self._palette,
                on_restart_requested=self.quit,
                on_closed=_on_closed,
            )
            return

        if not manual:
            return
        if error:
            messagebox.showwarning(
                "檢查更新失敗",
                f"無法連線至 GitHub 檢查更新：\n{error}",
                parent=self.root,
            )
        else:
            messagebox.showinfo(
                "已是最新版本",
                f"目前已經是最新版本（{APP_VERSION}）。",
                parent=self.root,
            )

    def _poll_events(self) -> None:
        if self._quitting:
            return
        while True:
            try:
                event_name, payload = self.event_queue.get_nowait()
            except queue.Empty:
                break

            if event_name == "sd_inserted" and isinstance(payload, DriveInfo):
                self._open_import_dialog(payload.root_path, source_label=payload.label)
            elif event_name == "manual_scan":
                self._handle_manual_scan()
            elif event_name == "open_last_target":
                self._handle_open_last_target()
            elif event_name == "toggle_pause":
                self._handle_toggle_pause()
            elif event_name == "open_settings":
                self._open_settings_dialog()
            elif event_name == "check_update":
                self._start_update_check(manual=True)
            elif event_name == "update_check_result" and isinstance(payload, tuple):
                release, err, manual = payload
                self._handle_update_check_result(release, err, bool(manual))
            elif event_name == "open_log":
                self._handle_open_log()
            elif event_name == "quit":
                self.quit()
                return

        self.root.after(150, self._poll_events)

    def _poll_theme(self) -> None:
        if self._quitting:
            return
        try:
            current_dark = is_system_dark_mode()
            if current_dark != self._is_dark:
                self._is_dark = current_dark
                self._palette = configure_ttk_styles(self.root, current_dark)
                if self._control_panel is not None and self._control_panel.winfo_exists():
                    self._control_panel.apply_theme(self._palette)
                    self.root.configure(background=self._control_panel.cget("background"))
                else:
                    self.root.configure(background=self._palette.bg)
                if sys.platform == "win32":
                    apply_windows_titlebar_theme(self.root, current_dark)
                for dlg in list(self._open_import_dialogs.values()):
                    if dlg.winfo_exists():
                        dlg.apply_theme(self._palette)
                if self._settings_dialog is not None and self._settings_dialog.winfo_exists():
                    self._settings_dialog.apply_theme(self._palette)
                if self._update_dialog is not None and self._update_dialog.winfo_exists():
                    self._update_dialog.apply_theme(self._palette)
        except Exception:
            self.logger.exception("Error while checking system theme")
        self.root.after(2000, self._poll_theme)

    def run(self) -> None:
        self.logger.info("Starting SD Card Auto-Organizer")
        self.tray.start()
        self.watcher.start()
        self.tray.notify(
            "SD 卡自動分類小工具",
            "已啟動並在背景監聽 SD 卡插入。對系統匣圖示按右鍵可開啟選單。",
        )

        if self._open_settings_on_start:
            self.root.after(200, self._open_settings_dialog)

        if self.config.auto_check_updates:
            self.root.after(4000, lambda: self._start_update_check(manual=False))

        self.root.after(150, self._poll_events)
        self.root.after(2000, self._poll_theme)
        try:
            self.root.mainloop()
        finally:
            self._shutdown()

    def quit(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        for dlg in list(self._open_import_dialogs.values()):
            try:
                if dlg.winfo_exists():
                    dlg.destroy()
            except tk.TclError:
                pass
        self._open_import_dialogs.clear()
        if self._settings_dialog is not None:
            try:
                if self._settings_dialog.winfo_exists():
                    self._settings_dialog.destroy()
            except tk.TclError:
                pass
        if self._update_dialog is not None:
            try:
                if self._update_dialog.winfo_exists():
                    self._update_dialog.destroy()
            except tk.TclError:
                pass
        self.root.quit()

    def _shutdown(self) -> None:
        self.logger.info("Shutting down SD Card Auto-Organizer")
        self.watcher.stop()
        self.tray.stop()
        try:
            self.root.destroy()
        except tk.TclError:
            pass


def main() -> int:
    _enable_dpi_awareness()
    restarted = "--restarted" in sys.argv[1:]
    lock_handle, is_primary = _acquire_single_instance_lock()
    if not is_primary and restarted:
        for _ in range(40):
            _release_single_instance_lock(lock_handle)
            time.sleep(0.25)
            lock_handle, is_primary = _acquire_single_instance_lock()
            if is_primary:
                break
    if not is_primary:
        temp_root = tk.Tk()
        temp_root.withdraw()
        messagebox.showinfo(
            "SD 卡自動分類小工具",
            "程式已經在背景執行中，請查看右下角系統匣圖示。",
        )
        temp_root.destroy()
        _release_single_instance_lock(lock_handle)
        return 0

    open_settings = "--settings" in sys.argv[1:]
    try:
        app = SDOrganizerApp(open_settings_on_start=open_settings)
        app.run()
    finally:
        _release_single_instance_lock(lock_handle)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
