from __future__ import annotations

import logging
import os
import sys
import tempfile
import threading
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable

from config import (
    APP_VERSION,
    DEFAULT_EXTENSIONS,
    VALID_DATE_FORMATS,
    AppConfig,
    create_desktop_shortcut,
    create_start_menu_shortcut,
    is_autostart_enabled,
    normalize_extensions,
    open_in_file_manager,
    save_config,
    set_autostart,
)
from organizer import (
    CopyProgress,
    CopyResult,
    ScanResult,
    apply_date_suffix,
    build_destination_preview_groups,
    classify_media_type,
    copy_media_files,
    detect_date_format_from_input,
    format_bytes,
    format_date_str,
    format_duration,
    format_speed,
    resolve_folder_name,
    resolve_target_folder,
    scan_source,
    validate_folder_name,
)
from updater import (
    ReleaseInfo,
    can_self_update,
    download_update_asset,
    launch_in_place_update,
)
from theme import (
    ThemePalette,
    apply_ttk_theme,
    apply_windows_titlebar_theme,
    get_ui_fonts,
    is_system_dark_mode,
)

logger = logging.getLogger(__name__)

APP_FONT, APP_FONT_BOLD, APP_FONT_TITLE, APP_FONT_SMALL = get_ui_fonts()

DUPLICATE_POLICY_LABELS: dict[str, str] = {
    "skip_same_size": "略過相同大小的重複檔案（推薦）",
    "rename": "一律自動重新命名",
    "overwrite": "覆蓋既有檔案",
}
LABEL_TO_POLICY: dict[str, str] = {v: k for k, v in DUPLICATE_POLICY_LABELS.items()}

DATE_FORMAT_LABELS: dict[str, str] = {
    "YYYY-MM-DD": "YYYY-MM-DD（例：2026-01-03）",
    "YYYY.MM.DD": "YYYY.MM.DD（例：2026.01.03）",
    "YYYY.M.D": "YYYY.M.D（例：2026.1.3）",
    "YYYY-M-D": "YYYY-M-D（例：2026-1-3）",
    "YYYYMMDD": "YYYYMMDD（例：20260103）",
    "YYYY_MM_DD": "YYYY_MM_DD（例：2026_01_03）",
    "YYYY_M_D": "YYYY_M_D（例：2026_1_3）",
}
LABEL_TO_DATE_FORMAT: dict[str, str] = {v: k for k, v in DATE_FORMAT_LABELS.items()}


def configure_ttk_styles(root: tk.Misc, dark: bool | None = None) -> ThemePalette:
    """Apply light/dark ttk theme matching the OS (unless ``dark`` is explicitly given)."""
    use_dark = is_system_dark_mode() if dark is None else dark
    return apply_ttk_theme(root, use_dark)


def _center_window(win: tk.Toplevel, width: int, height: int) -> None:
    win.update_idletasks()
    screen_w = win.winfo_screenwidth()
    screen_h = win.winfo_screenheight()
    x = max(0, (screen_w - width) // 2)
    y = max(0, (screen_h - height) // 3)
    win.geometry(f"{width}x{height}+{x}+{y}")


def _fit_and_center_window(
    win: tk.Toplevel,
    content_frame: tk.Misc,
    min_w: int,
    min_h: int,
    max_ratio: float = 0.85,
) -> None:
    win.update_idletasks()
    req_w = content_frame.winfo_reqwidth() + 36
    req_h = content_frame.winfo_reqheight() + 24
    screen_w = win.winfo_screenwidth()
    screen_h = win.winfo_screenheight()
    max_w = max(min_w, int(screen_w * max_ratio))
    max_h = max(min_h, int(screen_h * max_ratio))
    width = min(max(req_w, min_w), max_w)
    height = min(max(req_h, min_h), max_h)
    _center_window(win, width, height)


class ScrollableFrame(ttk.Frame):
    """Vertically scrollable container backed by a Canvas + ttk.Scrollbar."""

    def __init__(self, master: tk.Misc, padding: int = 0) -> None:
        super().__init__(master)
        bg = ttk.Style(self).lookup("TFrame", "background") or "SystemButtonFace"

        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0, background=bg)
        self.vscrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.vscrollbar.set)

        self.vscrollbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)

        self.content = ttk.Frame(self.canvas, padding=padding)
        self._window_id = self.canvas.create_window((0, 0), window=self.content, anchor="nw")

        self.content.bind("<Configure>", self._on_content_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)

    def _on_content_configure(self, _event: tk.Event) -> None:
        bbox = self.canvas.bbox("all")
        if bbox is not None:
            self.canvas.configure(scrollregion=bbox)

    def _on_canvas_configure(self, event: tk.Event) -> None:
        self.canvas.itemconfigure(self._window_id, width=event.width)

    def apply_theme(self, palette: ThemePalette) -> None:
        self.canvas.configure(background=palette.bg)

    def bind_mousewheel(self, toplevel: tk.Toplevel) -> None:
        def _on_mousewheel(event: tk.Event) -> None:
            if not self.canvas.winfo_exists():
                return
            widget = event.widget
            if isinstance(widget, (ttk.Treeview, tk.Text)):
                try:
                    yview = widget.yview()
                    if yview != (0.0, 1.0):
                        return
                except tk.TclError:
                    pass
            try:
                if self.canvas.yview() == (0.0, 1.0):
                    return
            except tk.TclError:
                return
            if sys.platform == "darwin":
                step = -int(event.delta) if event.delta else 0
            else:
                step = -int(event.delta / 120) if event.delta else 0
                if step == 0 and event.delta:
                    step = -1 if event.delta > 0 else 1
            if step:
                self.canvas.yview_scroll(step, "units")

        toplevel.bind("<MouseWheel>", _on_mousewheel, add="+")


def _bring_to_front(win: tk.Toplevel) -> None:
    win.deiconify()
    win.lift()
    win.attributes("-topmost", True)
    win.after(250, lambda: win.winfo_exists() and win.attributes("-topmost", False))
    win.focus_force()


def _is_subpath(child: Path, parent: Path) -> bool:
    try:
        child_res = child.resolve()
        parent_res = parent.resolve()
        child_res.relative_to(parent_res)
        return True
    except (ValueError, OSError):
        return False


class _RenameFolderDialog(tk.Toplevel):
    """Compact modal dialog allowing the user to rename a single date folder."""

    def __init__(
        self,
        master: tk.Misc,
        date_str: str,
        current_name: str,
        palette: ThemePalette,
        icon_path: Path | None = None,
    ) -> None:
        super().__init__(master)
        self.date_str = date_str
        self.result: str | None = None

        self.title("更改資料夾名稱")
        self.resizable(False, False)
        self.transient(master)
        self.grab_set()
        if icon_path and icon_path.exists() and sys.platform == "win32":
            try:
                self.iconbitmap(default=str(icon_path))
            except tk.TclError:
                pass

        self.configure(background=palette.bg)
        self._name_var = tk.StringVar(value=current_name)
        self._err_var = tk.StringVar(value="")

        frame = ttk.Frame(self, padding=16)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text=f"原拍攝日期：{date_str}", style="Bold.TLabel").pack(anchor="w")
        ttk.Label(
            frame,
            text="可直接改名，或在日期後面加上活動名稱／備註：",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(2, 8))

        self._entry = ttk.Entry(frame, textvariable=self._name_var, width=38)
        self._entry.pack(fill="x")
        self._entry.focus_set()
        self._entry.icursor("end")

        self._err_label = ttk.Label(frame, textvariable=self._err_var, style="Warn.TLabel")
        self._err_label.pack(anchor="w", pady=(6, 0))

        btn_row = ttk.Frame(frame)
        btn_row.pack(fill="x", pady=(12, 0))
        ttk.Button(btn_row, text="恢復預設", command=self._on_reset).pack(side="left")
        ttk.Button(btn_row, text="取消", width=9, command=self._on_cancel).pack(side="right")
        ttk.Button(btn_row, text="確定", width=9, command=self._on_ok).pack(side="right", padx=(0, 8))

        self.bind("<Return>", lambda _e: self._on_ok())
        self.bind("<Escape>", lambda _e: self._on_cancel())
        self.protocol("WM_DELETE_WINDOW", self._on_cancel)
        apply_windows_titlebar_theme(self, palette.is_dark)

        self.update_idletasks()
        w = max(360, frame.winfo_reqwidth())
        h = frame.winfo_reqheight()
        px = master.winfo_rootx() + max(0, (master.winfo_width() - w) // 2)
        py = master.winfo_rooty() + max(0, (master.winfo_height() - h) // 2)
        self.geometry(f"{w}x{h}+{px}+{py}")

    def _on_reset(self) -> None:
        self.result = ""
        self.destroy()

    def _on_cancel(self) -> None:
        self.result = None
        self.destroy()

    def _on_ok(self) -> None:
        cleaned, err = validate_folder_name(self._name_var.get())
        if err:
            self._err_var.set(err)
            return
        self.result = cleaned
        self.destroy()


class ImportDialog(tk.Toplevel):
    """Confirmation, destination picker, and progress dialog for importing an SD card."""

    def __init__(
        self,
        master: tk.Misc,
        source_path: Path,
        source_label: str,
        config: AppConfig,
        icon_path: Path | None = None,
        palette: ThemePalette | None = None,
        on_config_updated: Callable[[AppConfig], None] | None = None,
        on_closed: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(master)
        self.source_path = source_path
        self.source_label = source_label
        self.config_obj = config
        self._palette = palette or configure_ttk_styles(master)
        self._on_config_updated = on_config_updated
        self._on_closed = on_closed

        self._phase = "scanning"  # scanning | confirm | copying | done
        self._scan_result: ScanResult | None = None
        self._target_root: Path | None = None
        self._cancel_event = threading.Event()
        self._worker: threading.Thread | None = None
        self._destroyed = False
        self._progress_lock = threading.Lock()
        self._pending_progress: CopyProgress | None = None
        self._progress_scheduled = False
        self._custom_date_names: dict[str, str] = {}
        self._tree_item_dates: dict[str, list[str]] = {}
        self._suppress_name_trace = False
        self._folder_name_error: str | None = None

        display_name = f"{source_path} ({source_label})" if source_label else str(source_path)
        self.title(f"SD 卡檔案分類匯入 - {display_name}")
        self.minsize(420, 320)
        if icon_path and icon_path.exists() and sys.platform == "win32":
            try:
                self.iconbitmap(default=str(icon_path))
            except tk.TclError:
                pass

        self.target_var = tk.StringVar(value=config.default_target_dir)
        self.remember_var = tk.BooleanVar(value=config.remember_last_target)
        self.status_var = tk.StringVar(value="正在掃描檔案與拍攝日期...")
        self.transfer_detail_var = tk.StringVar(value="")
        self.summary_var = tk.StringVar(value="")
        self.preview_var = tk.StringVar(value="")
        self._active_date_format = (
            config.date_folder_format
            if config.date_folder_format in VALID_DATE_FORMATS
            else "YYYY-MM-DD"
        )
        self.folder_name_var = tk.StringVar(value="")
        self.date_format_var = tk.StringVar(value=DATE_FORMAT_LABELS[self._active_date_format])
        self.save_date_format_var = tk.BooleanVar(value=False)
        self.multi_name_mode_var = tk.StringVar(value="各日期後方加上")
        self.folder_hint_var = tk.StringVar(
            value="預設為拍攝日期，可直接修改名稱或在後方加上備註"
        )

        self._build_ui(display_name)
        self.apply_theme(self._palette)
        self.scroll_frame.bind_mousewheel(self)
        self.target_var.trace_add("write", lambda *_: self._refresh_confirm_state())
        self.date_format_var.trace_add("write", lambda *_: self._on_date_format_changed())
        self.folder_name_var.trace_add("write", lambda *_: self._on_folder_name_changed())
        self.multi_name_mode_var.trace_add("write", lambda *_: self._on_folder_name_changed())
        self.protocol("WM_DELETE_WINDOW", self._on_close_requested)

        _fit_and_center_window(self, self.scroll_frame.content, min_w=640, min_h=600)
        _bring_to_front(self)
        self._start_scan()

    def apply_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self.configure(background=palette.bg)
        self.scroll_frame.apply_theme(palette)
        self.error_text.configure(
            background=palette.surface,
            foreground=palette.fg,
            insertbackground=palette.fg,
            selectbackground=palette.select_bg,
            selectforeground=palette.select_fg,
        )
        apply_windows_titlebar_theme(self, palette.is_dark)

    def _build_ui(self, display_name: str) -> None:
        self.scroll_frame = ScrollableFrame(self, padding=16)
        self.scroll_frame.pack(fill="both", expand=True)
        container = self.scroll_frame.content

        # Header
        header_frame = ttk.Frame(container)
        header_frame.pack(fill="x", pady=(0, 10))
        ttk.Label(header_frame, text=f"偵測到來源：{display_name}", style="Title.TLabel").pack(anchor="w")
        policy_label = DUPLICATE_POLICY_LABELS.get(
            self.config_obj.duplicate_policy, DUPLICATE_POLICY_LABELS["skip_same_size"]
        )
        self.mode_label = ttk.Label(
            header_frame,
            text=f"模式：複製檔案（保留 SD 卡原檔）｜重複檔案：{policy_label}",
            style="Muted.TLabel",
            justify="left",
        )
        self.mode_label.pack(anchor="w", pady=(2, 0))

        # Status + Progress
        status_frame = ttk.Frame(container)
        status_frame.pack(fill="x", pady=(0, 8))
        self.status_label = ttk.Label(
            status_frame, textvariable=self.status_var, style="Bold.TLabel", justify="left"
        )
        self.status_label.pack(anchor="w")
        self.progress = ttk.Progressbar(status_frame, mode="indeterminate")
        self.progress.pack(fill="x", pady=(6, 0))
        self.transfer_detail_label = ttk.Label(
            status_frame,
            textvariable=self.transfer_detail_var,
            style="Muted.TLabel",
            justify="left",
        )

        # Preview table
        table_group = ttk.LabelFrame(container, text="將建立的日期資料夾預覽（年-月-日）", padding=8)
        table_group.pack(fill="both", expand=True, pady=(4, 10))

        self.summary_label = ttk.Label(table_group, textvariable=self.summary_var, justify="left")
        self.summary_label.pack(anchor="w", pady=(0, 6))

        tree_frame = ttk.Frame(table_group)
        tree_frame.pack(fill="both", expand=True)
        columns = ("date", "count", "size")
        self.tree = ttk.Treeview(tree_frame, columns=columns, show="headings", height=6)
        self.tree.heading("date", text="建立資料夾 (年-月-日)")
        self.tree.heading("count", text="檔案數量")
        self.tree.heading("size", text="總大小")
        self.tree.column("date", width=220, anchor="w")
        self.tree.column("count", width=110, anchor="center")
        self.tree.column("size", width=130, anchor="e")

        scrollbar = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", self._on_tree_double_click)

        # Custom folder naming (optional; defaults to shooting date YYYY-MM-DD)
        name_group = ttk.LabelFrame(container, text="自訂資料夾名稱（預設為拍攝日期）", padding=8)
        name_group.pack(fill="x", pady=(0, 10))

        fmt_row = ttk.Frame(name_group)
        fmt_row.pack(fill="x", pady=(0, 6))
        ttk.Label(fmt_row, text="日期格式：").pack(side="left", padx=(0, 6))
        self.date_format_combo = ttk.Combobox(
            fmt_row,
            textvariable=self.date_format_var,
            values=list(DATE_FORMAT_LABELS.values()),
            state="readonly",
            width=26,
        )
        self.date_format_combo.pack(side="left", padx=(0, 10))
        self.save_date_format_chk = ttk.Checkbutton(
            fmt_row,
            text="將此格式設為下次預設",
            variable=self.save_date_format_var,
        )
        self.save_date_format_chk.pack(side="left")

        self._name_row = ttk.Frame(name_group)
        self._name_row.pack(fill="x")
        self.multi_name_mode_combo = ttk.Combobox(
            self._name_row,
            textvariable=self.multi_name_mode_var,
            values=["各日期後方加上", "合併為單一資料夾"],
            state="readonly",
            width=16,
        )
        self.folder_name_entry = ttk.Entry(self._name_row, textvariable=self.folder_name_var)
        self.folder_name_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.reset_folder_name_btn = ttk.Button(
            self._name_row, text="恢復預設", width=10, command=self._reset_folder_names
        )
        self.reset_folder_name_btn.pack(side="right")

        self.folder_hint_label = ttk.Label(
            name_group,
            textvariable=self.folder_hint_var,
            style="Muted.TLabel",
            justify="left",
        )
        self.folder_hint_label.pack(anchor="w", pady=(4, 0))

        # Destination picker
        dest_group = ttk.LabelFrame(container, text="新建日期資料夾要放到哪裡：", padding=10)
        dest_group.pack(fill="x", pady=(0, 10))

        path_row = ttk.Frame(dest_group)
        path_row.pack(fill="x")
        self.target_entry = ttk.Entry(path_row, textvariable=self.target_var)
        self.target_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.browse_btn = ttk.Button(path_row, text="瀏覽...", width=10, command=self._browse_target)
        self.browse_btn.pack(side="right")

        self.preview_label = ttk.Label(
            dest_group, textvariable=self.preview_var, style="Preview.TLabel", justify="left"
        )
        self.preview_label.pack(anchor="w", pady=(6, 4))

        self.remember_chk = ttk.Checkbutton(
            dest_group,
            text="記住此位置作為下次預設目標資料夾",
            variable=self.remember_var,
        )
        self.remember_chk.pack(anchor="w")

        # Error box (hidden unless copy errors happen)
        self.error_frame = ttk.LabelFrame(container, text="失敗明細", padding=6)
        self.error_text = tk.Text(self.error_frame, height=4, font=APP_FONT_SMALL, wrap="word")
        self.error_text.pack(fill="both", expand=True)

        # Action buttons
        btn_frame = ttk.Frame(container)
        btn_frame.pack(fill="x", pady=(4, 0))
        self.open_btn = ttk.Button(btn_frame, text="開啟目標資料夾", command=self._open_target)
        self.primary_btn = ttk.Button(
            btn_frame, text="開始匯入", width=14, command=self._start_import, state="disabled"
        )
        self.secondary_btn = ttk.Button(btn_frame, text="取消", width=12, command=self._on_close_requested)

        self.secondary_btn.pack(side="right")
        self.primary_btn.pack(side="right", padx=(0, 8))

        def _update_wraplength(event: tk.Event) -> None:
            wrap = max(240, event.width - 40)
            for lbl in (
                self.mode_label,
                self.status_label,
                self.transfer_detail_label,
                self.summary_label,
                self.folder_hint_label,
                self.preview_label,
            ):
                lbl.configure(wraplength=wrap)

        container.bind("<Configure>", _update_wraplength, add="+")

    def _safe_after(self, callback: Callable[[], None]) -> None:
        if not self._destroyed:
            try:
                self.after(0, callback)
            except tk.TclError:
                pass

    def _start_scan(self) -> None:
        self._phase = "scanning"
        self.progress.configure(mode="indeterminate")
        self.progress.start(12)
        self._cancel_event.clear()

        exts = self.config_obj.normalized_extensions_set()

        def _on_progress(count: int) -> None:
            if count == 1 or count % 15 == 0:
                self._safe_after(
                    lambda c=count: self._phase == "scanning"
                    and self.status_var.set(f"正在掃描檔案與拍攝日期... (已掃描 {c} 個)")
                )

        def _worker() -> None:
            try:
                result = scan_source(
                    self.source_path,
                    extensions=exts,
                    cancel_event=self._cancel_event,
                    on_progress=_on_progress,
                )
                self._safe_after(lambda r=result: self._on_scan_finished(r))
            except Exception as exc:
                logger.exception("Scan failed for %s", self.source_path)
                self._safe_after(lambda e=exc: self._on_scan_error(str(e)))

        self._worker = threading.Thread(target=_worker, name="SDScanWorker", daemon=True)
        self._worker.start()

    def _on_scan_error(self, message: str) -> None:
        if self._destroyed:
            return
        self.progress.stop()
        self._phase = "done"
        self.status_var.set(f"掃描失敗：{message}")
        self.status_label.configure(style="Warn.TLabel")
        self.primary_btn.configure(state="disabled")
        self.secondary_btn.configure(text="關閉")

    def _on_scan_finished(self, result: ScanResult) -> None:
        if self._destroyed or self._cancel_event.is_set():
            return
        self.progress.stop()
        self.progress.configure(mode="determinate", value=0, maximum=100)
        self._scan_result = result
        self._phase = "confirm"

        if not result.files:
            for item in self.tree.get_children():
                self.tree.delete(item)
            self.status_var.set("此裝置中未找到符合設定副檔名的照片或影片。")
            self.summary_var.set("共找到 0 個媒體檔案")
            self.primary_btn.configure(state="disabled")
            self.secondary_btn.configure(text="關閉")
            self._refresh_confirm_state()
            return

        self.status_var.set("掃描完成，請確認日期資料夾並選擇存放位置。")
        self._custom_date_names.clear()
        self._suppress_name_trace = True
        try:
            if len(result.groups) == 1:
                if self.multi_name_mode_combo.winfo_manager():
                    self.multi_name_mode_combo.pack_forget()
                self.folder_name_var.set(
                    format_date_str(result.groups[0].date_str, self._active_date_format)
                )
            else:
                if not self.multi_name_mode_combo.winfo_manager():
                    self.multi_name_mode_combo.pack(
                        side="left", padx=(0, 8), before=self.folder_name_entry
                    )
                self.multi_name_mode_var.set("各日期後方加上")
                self.folder_name_var.set("")
        finally:
            self._suppress_name_trace = False
        self._refresh_confirm_state()

    def _on_date_format_changed(self) -> None:
        if self._suppress_name_trace or self._phase != "confirm":
            return
        old_fmt = self._active_date_format
        new_fmt = LABEL_TO_DATE_FORMAT.get(self.date_format_var.get(), "YYYY-MM-DD")
        if new_fmt == old_fmt:
            return
        self._active_date_format = new_fmt

        if self._scan_result and len(self._scan_result.groups) == 1:
            iso = self._scan_result.groups[0].date_str
            old_prefix = format_date_str(iso, old_fmt)
            new_prefix = format_date_str(iso, new_fmt)
            cur = self.folder_name_var.get()
            if cur.startswith(old_prefix) and (
                len(cur) == len(old_prefix) or not cur[len(old_prefix)].isdigit()
            ):
                self._suppress_name_trace = True
                try:
                    self.folder_name_var.set(new_prefix + cur[len(old_prefix):])
                finally:
                    self._suppress_name_trace = False
        self._refresh_confirm_state()

    def _on_folder_name_changed(self) -> None:
        if self._suppress_name_trace or self._phase != "confirm":
            return
        if self._scan_result and len(self._scan_result.groups) == 1:
            detected = detect_date_format_from_input(
                self.folder_name_var.get(),
                self._scan_result.groups[0].date_str,
                current_format=self._active_date_format,
            )
            if detected and detected != self._active_date_format:
                self._suppress_name_trace = True
                try:
                    self._active_date_format = detected
                    self.date_format_var.set(DATE_FORMAT_LABELS[detected])
                finally:
                    self._suppress_name_trace = False
        self._refresh_confirm_state()

    def _reset_folder_names(self) -> None:
        if self._phase != "confirm" or not self._scan_result:
            return
        self._custom_date_names.clear()
        self._suppress_name_trace = True
        try:
            if len(self._scan_result.groups) == 1:
                self.folder_name_var.set(
                    format_date_str(self._scan_result.groups[0].date_str, self._active_date_format)
                )
            else:
                self.multi_name_mode_var.set("各日期後方加上")
                self.folder_name_var.set("")
        finally:
            self._suppress_name_trace = False
        self._refresh_confirm_state()

    def _build_folder_name_map(self) -> tuple[dict[str, str], str | None]:
        """Compute ``{date_str: custom_folder_name}`` from current UI inputs."""
        if not self._scan_result or not self._scan_result.groups:
            return {}, None

        groups = self._scan_result.groups
        fmt = self._active_date_format
        if len(groups) == 1:
            date_str = groups[0].date_str
            default_name = format_date_str(date_str, fmt)
            raw = self.folder_name_var.get()
            if not raw.strip():
                return {}, None
            cleaned, err = validate_folder_name(raw)
            if err:
                return {}, err
            return ({date_str: cleaned} if cleaned != default_name else {}), None

        mapping: dict[str, str] = {}
        mode = self.multi_name_mode_var.get()
        raw = self.folder_name_var.get()
        if mode == "合併為單一資料夾" and raw.strip():
            cleaned, err = validate_folder_name(raw)
            if err:
                return {}, err
            for g in groups:
                mapping[g.date_str] = cleaned
        elif raw.strip():
            for g in groups:
                base = format_date_str(g.date_str, fmt)
                candidate = apply_date_suffix(base, raw)
                cleaned, err = validate_folder_name(candidate)
                if err:
                    return {}, err
                mapping[g.date_str] = cleaned

        for date_str, override in self._custom_date_names.items():
            cleaned, err = validate_folder_name(override)
            if err:
                return {}, err
            if cleaned and cleaned != format_date_str(date_str, fmt):
                mapping[date_str] = cleaned

        return mapping, None

    def _on_tree_double_click(self, event: tk.Event) -> None:
        if self._phase != "confirm" or not self._scan_result or not self._scan_result.groups:
            return
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        dates = self._tree_item_dates.get(iid) or []
        if len(dates) != 1:
            return
        date_str = dates[0]
        fmt = self._active_date_format
        default_name = format_date_str(date_str, fmt)
        current_map, _ = self._build_folder_name_map()
        current_name = resolve_folder_name(date_str, current_map, date_format=fmt)

        dlg = _RenameFolderDialog(
            self,
            date_str=default_name,
            current_name=current_name,
            palette=self._palette,
        )
        self.wait_window(dlg)
        if dlg.result is None:
            return

        if len(self._scan_result.groups) == 1:
            self._suppress_name_trace = True
            try:
                self.folder_name_var.set(dlg.result or default_name)
            finally:
                self._suppress_name_trace = False
        else:
            if not dlg.result or dlg.result == default_name:
                self._custom_date_names.pop(date_str, None)
            else:
                self._custom_date_names[date_str] = dlg.result
        self._refresh_confirm_state()

    def _browse_target(self) -> None:
        initial = self.target_var.get().strip()
        if not initial or not Path(initial).exists():
            initial = str(Path.home() / "Pictures")
        chosen = filedialog.askdirectory(
            parent=self,
            title="選擇新建日期資料夾要放置的位置",
            initialdir=initial,
        )
        if chosen:
            self.target_var.set(os.path.normpath(chosen))

    def _refresh_confirm_state(self) -> None:
        if self._phase != "confirm":
            return
        target_str = self.target_var.get().strip()
        target_path = Path(target_str) if target_str else None
        has_files = self._scan_result is not None and len(self._scan_result.files) > 0

        folder_map, name_err = self._build_folder_name_map()
        self._folder_name_error = name_err
        sample_fmt = format_date_str("2026-01-03", self._active_date_format)

        if name_err:
            self.folder_hint_var.set(f"名稱無效：{name_err}")
            self.folder_hint_label.configure(style="Warn.TLabel")
        elif self._scan_result and len(self._scan_result.groups) > 1:
            if self.multi_name_mode_var.get() == "合併為單一資料夾":
                self.folder_hint_var.set(
                    "輸入名稱將所有檔案合併至同一資料夾；也可雙擊上方清單單獨改名"
                )
            else:
                self.folder_hint_var.set(
                    f"輸入後會加在每個日期後方（例如「(活動)」→ {sample_fmt}(活動)、「東京」→ {sample_fmt}_東京）；也可雙擊上方清單單獨改名"
                )
            self.folder_hint_label.configure(style="Muted.TLabel")
        else:
            self.folder_hint_var.set(
                "可直接改名或在日期後方加上備註；清空則保留目前格式的拍攝日期"
            )
            self.folder_hint_label.configure(style="Muted.TLabel")

        self._tree_item_dates.clear()
        if has_files and self._scan_result is not None:
            preview_rows, type_folders = build_destination_preview_groups(
                self._scan_result.files,
                target_path,
                folder_name_map=folder_map,
                date_format=self._active_date_format,
            )
            label_to_dates: dict[str, set[str]] = {}
            for media in self._scan_result.files:
                fname = resolve_folder_name(
                    media.date_str, folder_map, date_format=self._active_date_format
                )
                mtype = classify_media_type(media.source_path)
                if mtype in ("RAW", "JPG"):
                    if mtype in type_folders:
                        lbl = str(Path(type_folders[mtype].name) / fname)
                    else:
                        lbl = str(Path(fname) / mtype.lower())
                else:
                    lbl = fname
                label_to_dates.setdefault(lbl, set()).add(media.date_str)

            for item in self.tree.get_children():
                self.tree.delete(item)
            for folder_label, count, group_bytes in preview_rows:
                iid = self.tree.insert(
                    "",
                    "end",
                    values=(folder_label, f"{count} 個", format_bytes(group_bytes)),
                )
                self._tree_item_dates[iid] = sorted(label_to_dates.get(folder_label, set()))

            total_size_str = format_bytes(self._scan_result.total_bytes)
            summary = (
                f"共找到 {len(self._scan_result.files)} 個媒體檔案（{total_size_str}），"
                f"將建立 {len(preview_rows)} 個目標資料夾"
            )
            if type_folders:
                names = " / ".join(type_folders[k].name for k in sorted(type_folders.keys()))
                summary += f"（已偵測到 {names} 資料夾，將依類型歸入對應資料夾）"
            else:
                summary += "（將於日期資料夾下依類型建立 jpg / raw 子資料夾）"
            self.summary_var.set(summary)

            if target_path is not None and self._scan_result.files:
                sample_file = self._scan_result.files[0]
                sample_dest = (
                    resolve_target_folder(
                        sample_file,
                        target_path,
                        type_folders,
                        folder_name_map=folder_map,
                        date_format=self._active_date_format,
                    )
                    / sample_file.source_path.name
                )
                self.preview_var.set(f"範例路徑：{sample_dest}")
            else:
                self.preview_var.set("請先選擇或輸入目標資料夾路徑")
        elif target_path is not None:
            self.preview_var.set(f"將建立於：{target_path / self._active_date_format}")
        else:
            self.preview_var.set("請先選擇或輸入目標資料夾路徑")

        if has_files and target_str and not name_err:
            self.primary_btn.configure(state="normal")
        else:
            self.primary_btn.configure(state="disabled")

    def _start_import(self) -> None:
        if self._phase != "confirm" or not self._scan_result or not self._scan_result.files:
            return

        target_str = self.target_var.get().strip()
        if not target_str:
            messagebox.showwarning("請選擇位置", "請先選擇新建日期資料夾要放置的目標位置。", parent=self)
            return

        target_root = Path(target_str)
        if _is_subpath(target_root, self.source_path):
            messagebox.showerror(
                "無效的目標位置",
                "目標資料夾不能位於來源 SD 卡內部，請選擇電腦上的其他位置。",
                parent=self,
            )
            return

        if not target_root.exists():
            create_ok = messagebox.askyesno(
                "建立目標資料夾",
                f"目標資料夾不存在：\n{target_root}\n\n是否要立即建立？",
                parent=self,
            )
            if not create_ok:
                return
            try:
                target_root.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                messagebox.showerror("建立失敗", f"無法建立目標資料夾：\n{exc}", parent=self)
                return

        if not target_root.is_dir():
            messagebox.showerror("無效的目標位置", "選擇的路徑不是資料夾。", parent=self)
            return

        folder_map, name_err = self._build_folder_name_map()
        if name_err:
            messagebox.showwarning("資料夾名稱無效", name_err, parent=self)
            return

        # Save remembered target location & default date folder format
        self.config_obj.remember_last_target = bool(self.remember_var.get())
        if self.config_obj.remember_last_target:
            self.config_obj.default_target_dir = str(target_root)
        if bool(self.save_date_format_var.get()):
            self.config_obj.date_folder_format = self._active_date_format
        try:
            save_config(self.config_obj)
            if self._on_config_updated:
                self._on_config_updated(self.config_obj)
        except OSError:
            logger.exception("Failed to save config")

        self._target_root = target_root
        self._phase = "copying"
        self._cancel_event.clear()

        self.date_format_combo.configure(state="disabled")
        self.save_date_format_chk.configure(state="disabled")
        self.folder_name_entry.configure(state="disabled")
        self.reset_folder_name_btn.configure(state="disabled")
        self.multi_name_mode_combo.configure(state="disabled")
        self.target_entry.configure(state="disabled")
        self.browse_btn.configure(state="disabled")
        self.remember_chk.configure(state="disabled")
        self.primary_btn.configure(state="disabled")
        self.secondary_btn.configure(text="取消匯入")

        total_files = len(self._scan_result.files)
        total_bytes = self._scan_result.total_bytes
        self.progress.configure(mode="determinate", maximum=1000.0, value=0.0)
        if not self.transfer_detail_label.winfo_manager():
            self.transfer_detail_label.pack(anchor="w", pady=(4, 0))
        self.status_var.set(f"正在準備複製 {total_files} 個檔案...")
        self.transfer_detail_var.set(
            f"進度：0.0% ｜ 0 B / {format_bytes(total_bytes)} ｜ 速度：計算中... ｜ 剩餘時間計算中..."
        )

        files_to_copy = list(self._scan_result.files)
        policy = self.config_obj.duplicate_policy

        def _on_progress(prog: CopyProgress) -> None:
            should_schedule = False
            with self._progress_lock:
                self._pending_progress = prog
                if not self._progress_scheduled:
                    self._progress_scheduled = True
                    should_schedule = True
            if should_schedule:
                self._safe_after(self._flush_progress)

        def _worker() -> None:
            result = copy_media_files(
                files=files_to_copy,
                target_root=target_root,
                duplicate_policy=policy,
                cancel_event=self._cancel_event,
                on_progress=_on_progress,
                folder_name_map=folder_map,
                date_format=self._active_date_format,
            )
            self._safe_after(lambda r=result: self._on_copy_finished(r))

        self._worker = threading.Thread(target=_worker, name="SDCopyWorker", daemon=True)
        self._worker.start()

    def _flush_progress(self) -> None:
        with self._progress_lock:
            prog = self._pending_progress
            self._pending_progress = None
            self._progress_scheduled = False
        if prog is None or self._destroyed or self._phase != "copying":
            return

        if prog.total_bytes > 0:
            ratio = min(1.0, max(0.0, prog.bytes_copied / prog.total_bytes))
        else:
            ratio = min(
                1.0,
                max(0.0, (prog.copied + prog.skipped + prog.failed) / max(1, prog.total_files)),
            )

        self.progress.configure(value=ratio * 1000.0)
        if prog.current_file:
            self.status_var.set(
                f"正在複製 ({prog.current_index}/{prog.total_files})：{prog.current_file}"
            )

        pct_str = f"{ratio * 100.0:.1f}%"
        shown_bytes = min(prog.bytes_copied, prog.total_bytes) if prog.total_bytes > 0 else prog.bytes_copied
        bytes_str = f"{format_bytes(shown_bytes)} / {format_bytes(prog.total_bytes)}"
        speed_str = format_speed(prog.speed_bps) if prog.speed_bps > 0 else "計算中..."
        eta_str = (
            f"剩餘約 {format_duration(prog.eta_seconds)}"
            if prog.eta_seconds is not None
            else "剩餘時間計算中..."
        )
        self.transfer_detail_var.set(
            f"進度：{pct_str} ｜ {bytes_str} ｜ 速度：{speed_str} ｜ {eta_str}"
        )

    def _on_copy_finished(self, result: CopyResult) -> None:
        if self._destroyed:
            return
        self._phase = "done"
        if not result.cancelled:
            self.progress.configure(value=1000.0)

        if result.cancelled:
            self.status_var.set(
                f"已取消匯入。已完成複製 {result.copied} 個、略過 {result.skipped} 個、失敗 {result.failed} 個。"
            )
            self.transfer_detail_var.set(
                f"已傳輸：{format_bytes(result.bytes_copied)} ｜ 耗時：{format_duration(result.elapsed_seconds)}"
            )
            self.status_label.configure(style="Warn.TLabel")
        elif result.failed > 0:
            self.status_var.set(
                f"匯入完成（部分失敗）：已複製 {result.copied} 個、略過重複 {result.skipped} 個、失敗 {result.failed} 個。"
            )
            if result.copied > 0:
                avg_speed = result.bytes_copied / result.elapsed_seconds if result.elapsed_seconds > 0 else 0.0
                self.transfer_detail_var.set(
                    f"完成 100% ｜ 傳輸：{format_bytes(result.bytes_copied)} ｜ "
                    f"耗時：{format_duration(result.elapsed_seconds)} ｜ 平均：{format_speed(avg_speed)}"
                )
            else:
                self.transfer_detail_var.set(
                    f"完成 100% ｜ 耗時：{format_duration(result.elapsed_seconds)}（無需複製新檔案）"
                )
            self.status_label.configure(style="Warn.TLabel")
        else:
            self.status_var.set(
                f"匯入完成！已複製 {result.copied} 個、略過重複 {result.skipped} 個、失敗 0 個。"
            )
            if result.copied > 0:
                avg_speed = result.bytes_copied / result.elapsed_seconds if result.elapsed_seconds > 0 else 0.0
                self.transfer_detail_var.set(
                    f"完成 100% ｜ 傳輸：{format_bytes(result.bytes_copied)} ｜ "
                    f"耗時：{format_duration(result.elapsed_seconds)} ｜ 平均：{format_speed(avg_speed)}"
                )
            else:
                self.transfer_detail_var.set(
                    f"完成 100% ｜ 耗時：{format_duration(result.elapsed_seconds)}（無需複製新檔案）"
                )
            self.status_label.configure(style="Success.TLabel")

        if result.errors:
            self.error_text.delete("1.0", "end")
            self.error_text.insert("1.0", "\n".join(result.errors))
            self.error_text.configure(state="disabled")
            self.error_frame.pack(fill="x", pady=(0, 8), before=self.secondary_btn.master)

        self.secondary_btn.configure(text="關閉")
        if self._target_root and self._target_root.exists():
            self.open_btn.pack(side="left")

    def _open_target(self) -> None:
        if self._target_root and self._target_root.exists():
            try:
                open_in_file_manager(self._target_root)
            except OSError as exc:
                messagebox.showerror("開啟失敗", f"無法開啟資料夾：\n{exc}", parent=self)

    def _on_close_requested(self) -> None:
        if self._phase == "copying":
            if messagebox.askyesno("取消匯入", "正在複製檔案中，確定要取消並停止嗎？", parent=self):
                self._cancel_event.set()
                self.status_var.set("正在安全取消匯入，請稍候...")
                self.secondary_btn.configure(state="disabled")
                self._wait_worker_then_destroy()
            return

        self._cancel_event.set()
        self._destroy_cleanly()

    def _wait_worker_then_destroy(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            self.after(100, self._wait_worker_then_destroy)
        else:
            self._destroy_cleanly()

    def _destroy_cleanly(self) -> None:
        if self._destroyed:
            return
        self._destroyed = True
        if self._on_closed:
            try:
                self._on_closed()
            except Exception:
                pass
        self.destroy()


class SettingsDialog(tk.Toplevel):
    """Settings window for default destination, DCIM filter, auto-start, duplicates, extensions."""

    def __init__(
        self,
        master: tk.Misc,
        config: AppConfig,
        icon_path: Path | None = None,
        palette: ThemePalette | None = None,
        on_saved: Callable[[AppConfig], None] | None = None,
        on_closed: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(master)
        self.config_obj = config
        self._palette = palette or configure_ttk_styles(master)
        self._on_saved = on_saved
        self._on_closed = on_closed

        self.title("SD 卡自動分類小工具 - 設定")
        self.resizable(True, True)
        self.minsize(420, 300)
        if icon_path and icon_path.exists() and sys.platform == "win32":
            try:
                self.iconbitmap(default=str(icon_path))
            except tk.TclError:
                pass

        self.target_var = tk.StringVar(value=config.default_target_dir)
        self.require_dcim_var = tk.BooleanVar(value=config.require_dcim)
        self.autostart_var = tk.BooleanVar(value=is_autostart_enabled())
        self.auto_update_var = tk.BooleanVar(value=config.auto_check_updates)
        policy_label = DUPLICATE_POLICY_LABELS.get(
            config.duplicate_policy, DUPLICATE_POLICY_LABELS["skip_same_size"]
        )
        self.policy_var = tk.StringVar(value=policy_label)
        date_fmt_label = DATE_FORMAT_LABELS.get(
            config.date_folder_format, DATE_FORMAT_LABELS["YYYY-MM-DD"]
        )
        self.date_format_var = tk.StringVar(value=date_fmt_label)
        self.exts_var = tk.StringVar(value=", ".join(config.extensions))

        self._build_ui()
        self.apply_theme(self._palette)
        self.scroll_frame.bind_mousewheel(self)
        self.protocol("WM_DELETE_WINDOW", self._close)

        _fit_and_center_window(self, self.scroll_frame.content, min_w=560, min_h=420)
        _bring_to_front(self)

    def apply_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self.configure(background=palette.bg)
        self.scroll_frame.apply_theme(palette)
        apply_windows_titlebar_theme(self, palette.is_dark)

    def _build_ui(self) -> None:
        self.scroll_frame = ScrollableFrame(self, padding=18)
        self.scroll_frame.pack(fill="both", expand=True)
        container = self.scroll_frame.content

        ttk.Label(container, text="預設目標資料夾（每次確認視窗會預填此位置）：", style="Bold.TLabel").pack(
            anchor="w"
        )
        dir_row = ttk.Frame(container)
        dir_row.pack(fill="x", pady=(6, 14))
        ttk.Entry(dir_row, textvariable=self.target_var).pack(side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Button(dir_row, text="瀏覽...", width=10, command=self._browse_dir).pack(side="right")

        ttk.Checkbutton(
            container,
            text="僅自動偵測含有 DCIM 資料夾的卸除式裝置（避免一般隨身碟誤觸）",
            variable=self.require_dcim_var,
        ).pack(anchor="w", pady=(0, 8))

        ttk.Checkbutton(
            container,
            text="開機時自動啟動",
            variable=self.autostart_var,
        ).pack(anchor="w", pady=(0, 8))

        ttk.Checkbutton(
            container,
            text="啟動時自動檢查更新",
            variable=self.auto_update_var,
        ).pack(anchor="w", pady=(0, 14))

        ttk.Label(container, text="預設日期資料夾格式：", style="Bold.TLabel").pack(anchor="w")
        date_fmt_combo = ttk.Combobox(
            container,
            textvariable=self.date_format_var,
            values=list(DATE_FORMAT_LABELS.values()),
            state="readonly",
        )
        date_fmt_combo.pack(fill="x", pady=(6, 14))

        ttk.Label(container, text="重複檔案處理方式：", style="Bold.TLabel").pack(anchor="w")
        combo = ttk.Combobox(
            container,
            textvariable=self.policy_var,
            values=list(DUPLICATE_POLICY_LABELS.values()),
            state="readonly",
        )
        combo.pack(fill="x", pady=(6, 14))

        ext_header = ttk.Frame(container)
        ext_header.pack(fill="x")
        ttk.Label(ext_header, text="支援的副檔名（以逗號分隔）：", style="Bold.TLabel").pack(side="left")
        ttk.Button(ext_header, text="恢復預設", command=self._reset_extensions).pack(side="right")
        ttk.Entry(container, textvariable=self.exts_var).pack(fill="x", pady=(6, 18))

        self.hint_label = ttk.Label(
            container,
            text="提示：插入 SD 卡後會先跳出確認視窗，讓您決定新建的 YYYY-MM-DD 資料夾要放在哪裡。",
            style="Muted.TLabel",
            justify="left",
        )
        self.hint_label.pack(anchor="w", pady=(0, 14))

        btn_row = ttk.Frame(container)
        btn_row.pack(fill="x")
        ttk.Label(btn_row, text=f"目前版本：{APP_VERSION}", style="Muted.TLabel").pack(side="left")
        ttk.Button(btn_row, text="建立桌面捷徑", command=self._create_shortcut).pack(
            side="left", padx=(10, 0)
        )
        ttk.Button(btn_row, text="取消", width=10, command=self._close).pack(side="right")
        ttk.Button(btn_row, text="儲存", width=12, command=self._save).pack(side="right", padx=(0, 8))

        def _update_wraplength(event: tk.Event) -> None:
            self.hint_label.configure(wraplength=max(240, event.width - 40))

        container.bind("<Configure>", _update_wraplength, add="+")

    def _create_shortcut(self) -> None:
        try:
            shortcut_path = create_desktop_shortcut()
            extra = ""
            if sys.platform == "win32":
                try:
                    create_start_menu_shortcut()
                    extra = "\n（也已同步更新 Windows 開始功能表捷徑）"
                except Exception:
                    pass
            messagebox.showinfo(
                "已建立桌面捷徑",
                f"已在桌面建立捷徑：\n{shortcut_path}{extra}",
                parent=self,
            )
        except Exception as exc:
            messagebox.showerror("建立失敗", f"無法建立桌面捷徑：\n{exc}", parent=self)

    def _browse_dir(self) -> None:
        initial = self.target_var.get().strip()
        if not initial or not Path(initial).exists():
            initial = str(Path.home() / "Pictures")
        chosen = filedialog.askdirectory(parent=self, title="選擇預設目標資料夾", initialdir=initial)
        if chosen:
            self.target_var.set(os.path.normpath(chosen))

    def _reset_extensions(self) -> None:
        self.exts_var.set(", ".join(DEFAULT_EXTENSIONS))

    def _save(self) -> None:
        raw_parts = [p.strip() for p in self.exts_var.get().replace(";", ",").split(",")]
        exts = normalize_extensions(raw_parts)
        if not exts:
            messagebox.showwarning("副檔名不可為空", "請至少輸入一個副檔名（例如 .jpg）。", parent=self)
            return

        self.config_obj.default_target_dir = self.target_var.get().strip()
        self.config_obj.require_dcim = bool(self.require_dcim_var.get())
        self.config_obj.auto_check_updates = bool(self.auto_update_var.get())
        self.config_obj.duplicate_policy = LABEL_TO_POLICY.get(
            self.policy_var.get(), "skip_same_size"
        )
        self.config_obj.date_folder_format = LABEL_TO_DATE_FORMAT.get(
            self.date_format_var.get(), "YYYY-MM-DD"
        )
        self.config_obj.extensions = exts

        try:
            save_config(self.config_obj)
        except OSError as exc:
            messagebox.showerror("儲存失敗", f"無法儲存設定檔：\n{exc}", parent=self)
            return

        try:
            set_autostart(bool(self.autostart_var.get()))
        except OSError as exc:
            messagebox.showwarning("開機自動啟動設定失敗", f"設定已儲存，但無法更新開機啟動機碼：\n{exc}", parent=self)

        if self._on_saved:
            self._on_saved(self.config_obj)
        self._close()

    def _close(self) -> None:
        if self._on_closed:
            try:
                self._on_closed()
            except Exception:
                pass
        self.destroy()


class UpdateDialog(tk.Toplevel):
    """Dialog showing an available update with one-click in-place replacement."""

    def __init__(
        self,
        master: tk.Misc,
        release: ReleaseInfo,
        icon_path: Path | None = None,
        palette: ThemePalette | None = None,
        on_restart_requested: Callable[[], None] | None = None,
        on_closed: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(master)
        self.release = release
        self._palette = palette or configure_ttk_styles(master)
        self._on_restart_requested = on_restart_requested
        self._on_closed = on_closed

        self._downloading = False
        self._cancel_event = threading.Event()
        self._destroyed = False

        self.title(f"發現新版本 {release.tag_name}")
        self.resizable(True, True)
        self.minsize(420, 320)
        if icon_path and icon_path.exists() and sys.platform == "win32":
            try:
                self.iconbitmap(default=str(icon_path))
            except tk.TclError:
                pass

        self.status_var = tk.StringVar(value="")
        self.create_shortcut_var = tk.BooleanVar(value=(sys.platform == "win32"))
        self.auto_relaunch_var = tk.BooleanVar(value=True)
        self._build_ui()
        self.apply_theme(self._palette)
        self.scroll_frame.bind_mousewheel(self)
        self.protocol("WM_DELETE_WINDOW", self._on_close_requested)

        _fit_and_center_window(self, self.scroll_frame.content, min_w=540, min_h=380)
        _bring_to_front(self)

    def apply_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self.configure(background=palette.bg)
        self.scroll_frame.apply_theme(palette)
        self.notes_text.configure(
            background=palette.surface,
            foreground=palette.fg,
            insertbackground=palette.fg,
            selectbackground=palette.select_bg,
            selectforeground=palette.select_fg,
        )
        apply_windows_titlebar_theme(self, palette.is_dark)

    def _build_ui(self) -> None:
        self.scroll_frame = ScrollableFrame(self, padding=18)
        self.scroll_frame.pack(fill="both", expand=True)
        container = self.scroll_frame.content

        ttk.Label(
            container,
            text=f"發現新版本：{self.release.tag_name}（目前版本：{APP_VERSION}）",
            style="Title.TLabel",
        ).pack(anchor="w")

        self.hint_label = ttk.Label(
            container,
            text="更新過程會完整保留您的設定與目標路徑，無需刪除重新安裝。",
            style="Muted.TLabel",
            justify="left",
        )
        self.hint_label.pack(anchor="w", pady=(4, 12))

        notes_frame = ttk.LabelFrame(container, text="更新說明", padding=8)
        notes_frame.pack(fill="both", expand=True, pady=(0, 12))

        text_wrap = ttk.Frame(notes_frame)
        text_wrap.pack(fill="both", expand=True)
        self.notes_text = tk.Text(text_wrap, height=7, font=APP_FONT, wrap="word")
        notes_scroll = ttk.Scrollbar(text_wrap, orient="vertical", command=self.notes_text.yview)
        self.notes_text.configure(yscrollcommand=notes_scroll.set)
        self.notes_text.insert("1.0", self.release.notes or self.release.title or "（無更新說明）")
        self.notes_text.configure(state="disabled")
        self.notes_text.pack(side="left", fill="both", expand=True)
        notes_scroll.pack(side="right", fill="y")

        self.status_label = ttk.Label(container, textvariable=self.status_var, style="Preview.TLabel")
        self.status_label.pack(anchor="w", pady=(0, 6))
        self.progress = ttk.Progressbar(container, mode="determinate", maximum=100, value=0)
        self.progress.pack(fill="x", pady=(0, 10))

        shortcut_text = (
            "更新完成後在桌面建立捷徑（同時加入開始功能表並刪除舊版）"
            if sys.platform == "win32"
            else "更新完成後在桌面建立捷徑"
        )
        self.shortcut_chk = ttk.Checkbutton(
            container,
            text=shortcut_text,
            variable=self.create_shortcut_var,
        )
        self.relaunch_chk = ttk.Checkbutton(
            container,
            text="更新完成後自動重新啟動",
            variable=self.auto_relaunch_var,
        )
        if can_self_update() and self.release.asset_url:
            self.shortcut_chk.pack(anchor="w", pady=(0, 4))
            self.relaunch_chk.pack(anchor="w", pady=(0, 10))

        btn_row = ttk.Frame(container)
        btn_row.pack(fill="x")

        self.github_btn = ttk.Button(
            btn_row,
            text="開啟 GitHub 頁面",
            command=lambda: webbrowser.open(self.release.html_url),
        )
        self.github_btn.pack(side="left")

        self.later_btn = ttk.Button(btn_row, text="稍後再說", width=12, command=self._on_close_requested)
        self.later_btn.pack(side="right")

        self.update_btn = ttk.Button(
            btn_row,
            text="立即原地更新",
            width=14,
            command=self._start_download,
        )
        if can_self_update() and self.release.asset_url:
            self.update_btn.pack(side="right", padx=(0, 8))
        elif not self.release.asset_url:
            self.status_var.set("此版本尚未提供本平台執行檔，請開啟 GitHub 頁面確認。")
        else:
            self.status_var.set("目前以原始碼執行，請使用 Git 更新或點擊左側開啟 GitHub 頁面。")

        def _update_wraplength(event: tk.Event) -> None:
            wrap = max(240, event.width - 40)
            self.hint_label.configure(wraplength=wrap)
            self.status_label.configure(wraplength=wrap)

        container.bind("<Configure>", _update_wraplength, add="+")

    def _safe_after(self, callback: Callable[[], None]) -> None:
        if not self._destroyed:
            try:
                self.after(0, callback)
            except tk.TclError:
                pass

    def _start_download(self) -> None:
        if self._downloading:
            return
        self._downloading = True
        self._cancel_event.clear()
        self.update_btn.configure(state="disabled")
        self.shortcut_chk.configure(state="disabled")
        self.relaunch_chk.configure(state="disabled")
        self.later_btn.configure(text="取消")
        self.status_var.set("正在連線下載新版執行檔...")
        self.progress.configure(value=0, maximum=100)

        def _on_progress(downloaded: int, total: int) -> None:
            def _update() -> None:
                if self._destroyed:
                    return
                if total > 0:
                    pct = min(100.0, downloaded * 100.0 / total)
                    self.progress.configure(value=pct)
                    self.status_var.set(
                        f"正在下載更新：{format_bytes(downloaded)} / {format_bytes(total)}（{pct:.0f}%）"
                    )
                else:
                    self.status_var.set(f"正在下載更新：{format_bytes(downloaded)}")

            self._safe_after(_update)

        def _worker() -> None:
            temp_dir = Path(tempfile.mkdtemp(prefix="sdorg_update_"))
            try:
                downloaded_path = download_update_asset(
                    self.release,
                    dest_dir=temp_dir,
                    cancel_event=self._cancel_event,
                    on_progress=_on_progress,
                )
                self._safe_after(lambda p=downloaded_path: self._on_download_ready(p))
            except InterruptedError:
                self._safe_after(self._on_download_cancelled)
            except Exception as exc:
                logger.exception("Update download failed")
                self._safe_after(lambda e=exc: self._on_download_error(str(e)))

        threading.Thread(target=_worker, name="SDUpdateDownloader", daemon=True).start()

    def _on_download_ready(self, downloaded_path: Path) -> None:
        if self._destroyed:
            return
        self._downloading = False
        self.progress.configure(value=100)
        auto_relaunch = bool(self.auto_relaunch_var.get())
        self.status_var.set(
            "下載完成，正在套用更新並重新啟動..."
            if auto_relaunch
            else "下載完成，正在套用更新並關閉程式..."
        )
        try:
            launch_in_place_update(
                downloaded_path,
                create_shortcut=bool(self.create_shortcut_var.get()),
                auto_relaunch=auto_relaunch,
            )
        except Exception as exc:
            logger.exception("Failed launching in-place updater")
            self._on_download_error(f"無法啟動更新程序：{exc}")
            return

        if self._on_restart_requested:
            self._on_restart_requested()
        else:
            self._destroy_cleanly()

    def _on_download_cancelled(self) -> None:
        if self._destroyed:
            return
        self._downloading = False
        self.status_var.set("已取消下載更新。")
        self.progress.configure(value=0)
        self.update_btn.configure(state="normal")
        self.shortcut_chk.configure(state="normal")
        self.relaunch_chk.configure(state="normal")
        self.later_btn.configure(text="稍後再說")

    def _on_download_error(self, message: str) -> None:
        if self._destroyed:
            return
        self._downloading = False
        self.status_var.set(f"更新失敗：{message}")
        self.status_label.configure(style="Warn.TLabel")
        self.update_btn.configure(state="normal")
        self.shortcut_chk.configure(state="normal")
        self.relaunch_chk.configure(state="normal")
        self.later_btn.configure(text="關閉")

    def _on_close_requested(self) -> None:
        if self._downloading:
            self._cancel_event.set()
            return
        self._destroy_cleanly()

    def _destroy_cleanly(self) -> None:
        if self._destroyed:
            return
        self._destroyed = True
        if self._on_closed:
            try:
                self._on_closed()
            except Exception:
                pass
        self.destroy()


def _draw_rounded_rect(
    canvas: tk.Canvas,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    r: float,
    **kwargs,
) -> int:
    """Draw a crisp rounded rectangle with true circular-arc corners."""
    import math

    r = max(0.0, min(r, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    if r <= 0.5:
        return canvas.create_rectangle(x1, y1, x2, y2, **kwargs)
    steps = 6
    pts: list[float] = []
    # Corners: (cx, cy, start_deg) clockwise from top-right
    corners = [
        (x2 - r, y1 + r, -90),
        (x2 - r, y2 - r, 0),
        (x1 + r, y2 - r, 90),
        (x1 + r, y1 + r, 180),
    ]
    for cx, cy, start_deg in corners:
        for i in range(steps + 1):
            ang = math.radians(start_deg + (90.0 * i / steps))
            pts.append(cx + r * math.cos(ang))
            pts.append(cy + r * math.sin(ang))
    return canvas.create_polygon(pts, smooth=False, **kwargs)


def _draw_vector_icon(canvas: tk.Canvas, icon: str, cx: float, cy: float, color: str) -> None:
    """Draw a minimal crisp vector icon centered at (cx, cy) (~14x14 px)."""
    if icon == "scan":
        # Magnifying glass
        canvas.create_oval(cx - 5.5, cy - 5.5, cx + 2.5, cy + 2.5, outline=color, width=1.8)
        canvas.create_line(cx + 1.5, cy + 1.5, cx + 6, cy + 6, fill=color, width=2.0, capstyle="round")
    elif icon == "folder":
        # Minimal folder outline
        pts = [
            cx - 6.5, cy - 3.5,
            cx - 6.5, cy + 4.5,
            cx + 6.5, cy + 4.5,
            cx + 6.5, cy - 2.5,
            cx + 0.5, cy - 2.5,
            cx - 1.2, cy - 4.8,
            cx - 6.5, cy - 4.8,
        ]
        canvas.create_polygon(pts, outline=color, fill="", width=1.5, joinstyle="round")
    elif icon == "pause":
        canvas.create_line(cx - 2.5, cy - 4.5, cx - 2.5, cy + 4.5, fill=color, width=2.4, capstyle="round")
        canvas.create_line(cx + 2.5, cy - 4.5, cx + 2.5, cy + 4.5, fill=color, width=2.4, capstyle="round")
    elif icon == "play":
        canvas.create_polygon(
            cx - 3.5, cy - 5.0,
            cx - 3.5, cy + 5.0,
            cx + 5.0, cy,
            fill=color,
            outline=color,
            joinstyle="round",
        )
    elif icon == "settings":
        # Clean sliders icon (macOS Control Center / Preferences style)
        canvas.create_line(cx - 6, cy - 3.5, cx + 6, cy - 3.5, fill=color, width=1.5, capstyle="round")
        canvas.create_oval(cx - 4.2, cy - 5.8, cx - 0.2, cy - 1.2, fill=color, outline=color)
        canvas.create_line(cx - 6, cy + 3.5, cx + 6, cy + 3.5, fill=color, width=1.5, capstyle="round")
        canvas.create_oval(cx + 0.8, cy + 1.2, cx + 4.8, cy + 5.8, fill=color, outline=color)
    elif icon == "update":
        # Circular refresh arrow
        canvas.create_arc(
            cx - 5.2, cy - 5.2, cx + 5.2, cy + 5.2,
            start=40, extent=280, style="arc", outline=color, width=1.7,
        )
        canvas.create_polygon(
            cx + 2.0, cy - 6.0,
            cx + 6.4, cy - 3.8,
            cx + 2.8, cy - 1.6,
            fill=color, outline=color,
        )
    elif icon == "log":
        # Minimal document icon
        canvas.create_rectangle(cx - 4.8, cy - 5.8, cx + 4.8, cy + 5.8, outline=color, width=1.4)
        canvas.create_line(cx - 2.6, cy - 2.3, cx + 2.6, cy - 2.3, fill=color, width=1.3, capstyle="round")
        canvas.create_line(cx - 2.6, cy + 0.5, cx + 2.6, cy + 0.5, fill=color, width=1.3, capstyle="round")
        canvas.create_line(cx - 2.6, cy + 3.3, cx + 0.8, cy + 3.3, fill=color, width=1.3, capstyle="round")
    elif icon == "quit":
        # Power symbol
        canvas.create_arc(
            cx - 4.8, cy - 4.5, cx + 4.8, cy + 5.1,
            start=125, extent=290, style="arc", outline=color, width=1.6,
        )
        canvas.create_line(cx, cy - 6.0, cx, cy - 0.8, fill=color, width=1.8, capstyle="round")


class _AppIconBadge(tk.Canvas):
    """40x40 rounded blue badge displaying a crisp white vector SD card."""

    def __init__(self, master: tk.Misc, size: int = 44) -> None:
        super().__init__(
            master,
            width=size,
            height=size,
            highlightthickness=0,
            bd=0,
        )
        self._size = size
        self._parent_bg = "#1C1C1E"
        self._accent = "#0A84FF"
        self._accent_top = "#2E96FF"
        self._redraw()

    def set_colors(self, parent_bg: str, accent: str, accent_top: str) -> None:
        self._parent_bg = parent_bg
        self._accent = accent
        self._accent_top = accent_top
        self.configure(background=parent_bg)
        self._redraw()

    def _redraw(self) -> None:
        self.delete("all")
        s = self._size
        _draw_rounded_rect(self, 1, 1, s - 1, s - 1, 11, fill=self._accent, outline="")
        # Subtle SD card body silhouette (beveled top-right corner)
        cx, cy = s / 2.0, s / 2.0
        pts = [
            cx - 9, cy - 11.5,
            cx + 3.5, cy - 11.5,
            cx + 9.5, cy - 5.5,
            cx + 9.5, cy + 11.5,
            cx - 9, cy + 11.5,
        ]
        self.create_polygon(pts, fill="#FFFFFF", outline="#FFFFFF", width=1.5, joinstyle="round")
        # Gold/blue pin strips near top of SD card
        for dx in (-4.8, -1.0, 2.8):
            self.create_line(
                cx + dx, cy - 8.2, cx + dx, cy - 2.8,
                fill=self._accent, width=2.0, capstyle="round",
            )
        # Subtle bottom accent bar
        self.create_line(
            cx - 5.0, cy + 5.8, cx + 5.5, cy + 5.8,
            fill="#C7E0FF", width=1.8, capstyle="round",
        )


class _StatusPill(tk.Canvas):
    """Compact rounded capsule showing live monitoring or paused state."""

    def __init__(self, master: tk.Misc, text: str = "監聽中", font=None) -> None:
        self._font = font or APP_FONT_SMALL
        self._tkfont = tkfont.Font(root=master, font=self._font)
        self._text = text
        self._height = 26
        super().__init__(
            master,
            width=self._calc_width(),
            height=self._height,
            highlightthickness=0,
            bd=0,
        )
        self._parent_bg = "#1C1C1E"
        self._bg = "#143322"
        self._border = "#1E4D33"
        self._fg = "#4ADE80"
        self._redraw()

    def _calc_width(self) -> int:
        tw = self._tkfont.measure(self._text)
        return max(68, tw + 34)

    def set_state(self, text: str, bg: str, border: str, fg: str, parent_bg: str) -> None:
        self._text = text
        self._bg = bg
        self._border = border
        self._fg = fg
        self._parent_bg = parent_bg
        self.configure(background=parent_bg, width=self._calc_width())
        self._redraw()

    def _redraw(self) -> None:
        self.delete("all")
        w = max(int(self.cget("width")), self.winfo_width())
        h = self._height
        _draw_rounded_rect(
            self, 0.8, 0.8, w - 0.8, h - 0.8, h / 2.0,
            fill=self._bg, outline=self._border, width=1.0,
        )
        dot_x = 14
        dot_y = h / 2.0
        self.create_oval(dot_x - 3.5, dot_y - 3.5, dot_x + 3.5, dot_y + 3.5, fill=self._fg, outline="")
        self.create_text(
            dot_x + 9, dot_y,
            text=self._text,
            fill=self._fg,
            font=self._font,
            anchor="w",
        )


class _RoundedButton(tk.Canvas):
    """Canvas-based rounded button with optional crisp vector icon and hover/press states."""

    def __init__(
        self,
        master: tk.Misc,
        text: str,
        command: Callable[[], None],
        *,
        height: int = 40,
        radius: int = 10,
        variant: str = "secondary",
        icon: str = "",
        font=None,
        min_width: int = 0,
        align: str = "center",
    ) -> None:
        self._text = text
        self._command = command
        self._height = height
        self._radius = radius
        self._variant = variant
        self._icon = icon
        self._font = font or APP_FONT
        self._tkfont = tkfont.Font(root=master, font=self._font)
        self._align = align
        self._hovered = False
        self._pressed = False
        self._colors = {
            "parent_bg": "#1C1C1E",
            "bg": "#2C2C2F",
            "hover_bg": "#38383C",
            "press_bg": "#444448",
            "border": "#3E3E42",
            "fg": "#F5F5F7",
            "hover_fg": "#F5F5F7",
        }

        calc_w = max(min_width, self._measure_content_width() + 28)
        super().__init__(
            master,
            width=calc_w,
            height=height,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
        )
        self.bind("<Configure>", lambda _e: self._redraw())
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self._redraw()

    def _measure_content_width(self) -> int:
        tw = self._tkfont.measure(self._text)
        iw = 20 if self._icon else 0
        return tw + iw

    def set_text(self, text: str) -> None:
        self._text = text
        self._redraw()

    def set_icon(self, icon: str) -> None:
        self._icon = icon
        self._redraw()

    def set_colors(
        self,
        *,
        parent_bg: str,
        bg: str,
        hover_bg: str,
        press_bg: str,
        border: str,
        fg: str,
        hover_fg: str | None = None,
    ) -> None:
        self._colors = {
            "parent_bg": parent_bg,
            "bg": bg,
            "hover_bg": hover_bg,
            "press_bg": press_bg,
            "border": border,
            "fg": fg,
            "hover_fg": hover_fg if hover_fg is not None else fg,
        }
        self.configure(background=parent_bg)
        self._redraw()

    def _on_enter(self, _e: tk.Event) -> None:
        self._hovered = True
        self._redraw()

    def _on_leave(self, _e: tk.Event) -> None:
        self._hovered = False
        self._pressed = False
        self._redraw()

    def _on_press(self, _e: tk.Event) -> None:
        self._pressed = True
        self._redraw()

    def _on_release(self, e: tk.Event) -> None:
        was_pressed = self._pressed
        self._pressed = False
        inside = 0 <= e.x <= self.winfo_width() and 0 <= e.y <= self.winfo_height()
        self._redraw()
        if was_pressed and inside:
            self._command()

    def _redraw(self) -> None:
        self.delete("all")
        w = self.winfo_width()
        h = self.winfo_height()
        if w <= 2 or h <= 2:
            w = int(self.cget("width"))
            h = self._height

        c = self._colors
        if self._pressed:
            fill = c["press_bg"]
            fg = c["hover_fg"]
        elif self._hovered:
            fill = c["hover_bg"]
            fg = c["hover_fg"]
        else:
            fill = c["bg"]
            fg = c["fg"]

        is_ghost = self._variant in ("ghost", "danger_ghost")
        if is_ghost:
            if self._hovered or self._pressed:
                _draw_rounded_rect(self, 1, 1, w - 1, h - 1, self._radius, fill=fill, outline="")
        else:
            outline = c["border"] if self._variant == "secondary" else ""
            _draw_rounded_rect(
                self, 0.8, 0.8, w - 0.8, h - 0.8, self._radius,
                fill=fill, outline=outline, width=1.0 if outline else 0.0,
            )

        content_w = self._measure_content_width()
        cy = h / 2.0
        if self._align == "left":
            start_x = 12.0
        elif self._align == "right":
            start_x = max(8.0, w - content_w - 12.0)
        else:
            start_x = (w - content_w) / 2.0

        if self._icon:
            _draw_vector_icon(self, self._icon, start_x + 7.0, cy, fg)
            text_x = start_x + 21.0
        else:
            text_x = start_x

        self.create_text(text_x, cy, text=self._text, fill=fg, font=self._font, anchor="w")


class _RoundedCard(tk.Canvas):
    """Rounded card surface wrapping an interior tk.Frame."""

    def __init__(self, master: tk.Misc, radius: int = 12, pad_x: int = 14, pad_y: int = 12) -> None:
        super().__init__(master, highlightthickness=0, bd=0, height=80)
        self._radius = radius
        self._pad_x = pad_x
        self._pad_y = pad_y
        self._parent_bg = "#1C1C1E"
        self._bg = "#262629"
        self._border = "#38383C"

        self.body = tk.Frame(self, background=self._bg, bd=0, highlightthickness=0)
        self._win_id = self.create_window(pad_x, pad_y, window=self.body, anchor="nw")

        self.bind("<Configure>", self._sync_layout)
        self.body.bind("<Configure>", self._sync_height)

    def set_colors(self, parent_bg: str, bg: str, border: str) -> None:
        self._parent_bg = parent_bg
        self._bg = bg
        self._border = border
        self.configure(background=parent_bg)
        self.body.configure(background=bg)
        self._redraw()

    def sync_height(self) -> int:
        """Synchronously measure interior frame and update canvas height."""
        self.body.update_idletasks()
        req_h = self.body.winfo_reqheight() + self._pad_y * 2
        if int(float(self.cget("height"))) != req_h:
            self.configure(height=req_h)
        self._redraw()
        return req_h

    def _sync_layout(self, event: tk.Event) -> None:
        inner_w = max(40, event.width - self._pad_x * 2)
        self.itemconfigure(self._win_id, width=inner_w)
        self.sync_height()

    def _sync_height(self, _event: tk.Event | None = None) -> None:
        req_h = self.body.winfo_reqheight() + self._pad_y * 2
        if abs(int(float(self.cget("height"))) - req_h) > 1:
            self.configure(height=req_h)
        self._redraw()

    def _redraw(self) -> None:
        self.delete("bg_rect")
        w = self.winfo_width()
        h = self.winfo_height()
        if w <= 2 or h <= 2:
            return
        rect_id = _draw_rounded_rect(
            self, 0.8, 0.8, w - 0.8, h - 0.8, self._radius,
            fill=self._bg, outline=self._border, width=1.0, tags=("bg_rect",),
        )
        self.tag_lower(rect_id)


def _shorten_path_display(path_str: str, max_len: int = 44) -> str:
    """Middle-truncate long folder paths cleanly for display inside the status card."""
    text = path_str.strip()
    if len(text) <= max_len:
        return text
    head_len = max(12, (max_len - 1) // 2 - 2)
    tail_len = max_len - 1 - head_len
    return f"{text[:head_len]}…{text[-tail_len:]}"


class MacControlPanel(tk.Frame):
    """Modern Apple-inspired control panel window for macOS (dark & light adaptive)."""

    def __init__(
        self,
        master: tk.Misc,
        *,
        version: str = APP_VERSION,
        target_dir: str = "",
        paused: bool = False,
        palette: ThemePalette | None = None,
        on_manual_scan: Callable[[], None],
        on_open_last_target: Callable[[], None],
        on_toggle_pause: Callable[[], None],
        on_open_settings: Callable[[], None],
        on_check_update: Callable[[], None],
        on_open_log: Callable[[], None],
        on_quit: Callable[[], None],
    ) -> None:
        super().__init__(master, bd=0, highlightthickness=0)
        self._version = version
        self._target_dir = target_dir.strip()
        self._paused = paused
        self._palette = palette or (DARK_PALETTE if is_system_dark_mode() else LIGHT_PALETTE)
        self._on_toggle_pause = on_toggle_pause

        self._build_ui(
            on_manual_scan=on_manual_scan,
            on_open_last_target=on_open_last_target,
            on_toggle_pause=on_toggle_pause,
            on_open_settings=on_open_settings,
            on_check_update=on_check_update,
            on_open_log=on_open_log,
            on_quit=on_quit,
        )
        self.apply_theme(self._palette)

    def _build_ui(
        self,
        *,
        on_manual_scan: Callable[[], None],
        on_open_last_target: Callable[[], None],
        on_toggle_pause: Callable[[], None],
        on_open_settings: Callable[[], None],
        on_check_update: Callable[[], None],
        on_open_log: Callable[[], None],
        on_quit: Callable[[], None],
    ) -> None:
        outer = tk.Frame(self, bd=0, highlightthickness=0, padx=20, pady=18)
        outer.pack(fill="both", expand=True)
        self._outer = outer

        # 1. Header row: App icon badge + title/version + status pill
        header = tk.Frame(outer, bd=0, highlightthickness=0)
        header.pack(fill="x", pady=(0, 14))
        self._header = header

        self._icon_badge = _AppIconBadge(header, size=44)
        self._icon_badge.pack(side="left", padx=(0, 12))

        title_col = tk.Frame(header, bd=0, highlightthickness=0)
        title_col.pack(side="left", fill="x", expand=True)
        self._title_col = title_col

        self._title_lbl = tk.Label(
            title_col,
            text="SD 卡自動分類小工具",
            font=APP_FONT_TITLE,
            anchor="w",
        )
        self._title_lbl.pack(anchor="w")

        self._subtitle_lbl = tk.Label(
            title_col,
            text=f"{self._version}  ·  插入 SD 卡自動分類備份",
            font=APP_FONT_SMALL,
            anchor="w",
        )
        self._subtitle_lbl.pack(anchor="w", pady=(1, 0))

        self._status_pill = _StatusPill(header, text="監聽中", font=APP_FONT_SMALL)
        self._status_pill.pack(side="right", anchor="n", pady=(4, 0))

        # 2. Info Card: Live status description + default destination folder
        self._card = _RoundedCard(outer, radius=12, pad_x=14, pad_y=12)
        self._card.pack(fill="x", pady=(0, 14))

        self._card_status_lbl = tk.Label(
            self._card.body,
            text="",
            font=APP_FONT_SMALL,
            anchor="w",
            justify="left",
            wraplength=460,
        )
        self._card_status_lbl.pack(fill="x", anchor="w")

        self._card_divider = tk.Frame(self._card.body, height=1, bd=0, highlightthickness=0)
        self._card_divider.pack(fill="x", pady=10)

        self._target_caption_lbl = tk.Label(
            self._card.body,
            text="預設目標資料夾",
            font=APP_FONT_SMALL,
            anchor="w",
        )
        self._target_caption_lbl.pack(anchor="w")

        self._target_value_lbl = tk.Label(
            self._card.body,
            text="",
            font=APP_FONT_BOLD,
            anchor="w",
            justify="left",
            wraplength=460,
        )
        self._target_value_lbl.pack(fill="x", anchor="w", pady=(2, 0))

        # 3. Primary CTA button
        self._scan_btn = _RoundedButton(
            outer,
            text="手動掃描資料夾...",
            command=on_manual_scan,
            height=42,
            radius=10,
            variant="primary",
            icon="scan",
            font=APP_FONT_BOLD,
        )
        self._scan_btn.pack(fill="x", pady=(0, 10))

        # 4. Secondary Quick Actions 2x2 Grid
        grid = tk.Frame(outer, bd=0, highlightthickness=0)
        grid.pack(fill="x", pady=(0, 14))
        grid.columnconfigure(0, weight=1, uniform="mac_act")
        grid.columnconfigure(1, weight=1, uniform="mac_act")
        self._grid = grid

        self._open_target_btn = _RoundedButton(
            grid,
            text="開啟目標資料夾",
            command=on_open_last_target,
            height=40,
            radius=10,
            variant="secondary",
            icon="folder",
            font=APP_FONT,
            min_width=176,
        )
        self._open_target_btn.grid(row=0, column=0, sticky="ew", padx=(0, 4), pady=(0, 8))

        self._pause_btn = _RoundedButton(
            grid,
            text="暫停自動偵測",
            command=on_toggle_pause,
            height=40,
            radius=10,
            variant="secondary",
            icon="pause",
            font=APP_FONT,
            min_width=176,
        )
        self._pause_btn.grid(row=0, column=1, sticky="ew", padx=(4, 0), pady=(0, 8))

        self._settings_btn = _RoundedButton(
            grid,
            text="偏好設定...",
            command=on_open_settings,
            height=40,
            radius=10,
            variant="secondary",
            icon="settings",
            font=APP_FONT,
            min_width=176,
        )
        self._settings_btn.grid(row=1, column=0, sticky="ew", padx=(0, 4))

        self._update_btn = _RoundedButton(
            grid,
            text="檢查更新...",
            command=on_check_update,
            height=40,
            radius=10,
            variant="secondary",
            icon="update",
            font=APP_FONT,
            min_width=176,
        )
        self._update_btn.grid(row=1, column=1, sticky="ew", padx=(4, 0))

        # 5. Footer Utility Row
        self._footer_sep = tk.Frame(outer, height=1, bd=0, highlightthickness=0)
        self._footer_sep.pack(fill="x", pady=(0, 10))

        footer = tk.Frame(outer, bd=0, highlightthickness=0)
        footer.pack(fill="x")
        self._footer = footer

        self._log_btn = _RoundedButton(
            footer,
            text="開啟紀錄檔",
            command=on_open_log,
            height=30,
            radius=8,
            variant="ghost",
            icon="log",
            font=APP_FONT_SMALL,
            align="left",
        )
        self._log_btn.pack(side="left")

        self._quit_btn = _RoundedButton(
            footer,
            text="結束程式",
            command=on_quit,
            height=30,
            radius=8,
            variant="danger_ghost",
            icon="quit",
            font=APP_FONT_SMALL,
            align="right",
        )
        self._quit_btn.pack(side="right")

        self._refresh_target_text()
        self._refresh_paused_state()

    def _refresh_target_text(self) -> None:
        if self._target_dir:
            self._target_value_lbl.configure(text=_shorten_path_display(self._target_dir))
        else:
            self._target_value_lbl.configure(text="尚未設定（可於偏好設定或首次匯入時指定）")

    def _refresh_paused_state(self) -> None:
        dark = self._palette.is_dark
        win_bg = "#1C1C1E" if dark else "#F5F5F7"
        if self._paused:
            self._card_status_lbl.configure(text="自動偵測已暫停，插卡時不會自動彈出視窗")
            self._pause_btn.set_text("恢復自動偵測")
            self._pause_btn.set_icon("play")
            self._status_pill.set_state(
                "已暫停",
                bg="#3A2B12" if dark else "#FEF3C7",
                border="#5C4318" if dark else "#FDE68A",
                fg="#FBBF24" if dark else "#B45309",
                parent_bg=win_bg,
            )
        else:
            self._card_status_lbl.configure(text="正在背景監聽 SD 卡，插卡即自動跳出匯入視窗")
            self._pause_btn.set_text("暫停自動偵測")
            self._pause_btn.set_icon("pause")
            self._status_pill.set_state(
                "監聽中",
                bg="#143322" if dark else "#E3F7EB",
                border="#1E4D33" if dark else "#BCE8CE",
                fg="#4ADE80" if dark else "#15803D",
                parent_bg=win_bg,
            )

    def sync_layout(self) -> None:
        """Synchronously measure interior card and widgets before sizing the window."""
        self.update_idletasks()
        self._card.sync_height()
        self.update_idletasks()

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)
        self._refresh_paused_state()

    def set_target_dir(self, target_dir: str) -> None:
        self._target_dir = target_dir.strip()
        self._refresh_target_text()
        self._refresh_target_color()

    def _refresh_target_color(self) -> None:
        dark = self._palette.is_dark
        if self._target_dir:
            fg = "#F5F5F7" if dark else "#1D1D1F"
        else:
            fg = "#8E8E93" if dark else "#6E6E73"
        self._target_value_lbl.configure(foreground=fg)

    def apply_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        dark = palette.is_dark
        if dark:
            win_bg = "#1C1C1E"
            card_bg = "#262629"
            card_border = "#38383C"
            divider = "#343438"
            fg = "#F5F5F7"
            muted = "#A1A1A6"
            accent = "#0A84FF"
            accent_hover = "#2997FF"
            accent_press = "#0071E3"
            sec_bg = "#2C2C2F"
            sec_hover = "#38383C"
            sec_press = "#444448"
            sec_border = "#3E3E42"
            ghost_fg = "#A1A1A6"
            ghost_hover_bg = "#2C2C2F"
            ghost_press_bg = "#38383C"
            danger_fg = "#FF6961"
            danger_hover_bg = "#3A2022"
            danger_press_bg = "#4A2629"
            danger_hover_fg = "#FF857D"
        else:
            win_bg = "#F5F5F7"
            card_bg = "#FFFFFF"
            card_border = "#DFDFE4"
            divider = "#EBEBF0"
            fg = "#1D1D1F"
            muted = "#6E6E73"
            accent = "#007AFF"
            accent_hover = "#006BE0"
            accent_press = "#005CC4"
            sec_bg = "#FFFFFF"
            sec_hover = "#EFEFF4"
            sec_press = "#E5E5EA"
            sec_border = "#D8D8DF"
            ghost_fg = "#6E6E73"
            ghost_hover_bg = "#E8E8ED"
            ghost_press_bg = "#DCDCE2"
            danger_fg = "#DC2626"
            danger_hover_bg = "#FEE2E2"
            danger_press_bg = "#FECACA"
            danger_hover_fg = "#B91C1C"

        self.configure(background=win_bg)
        for container in (self._outer, self._header, self._title_col, self._grid, self._footer):
            container.configure(background=win_bg)

        self._icon_badge.set_colors(win_bg, accent, accent_hover)
        self._title_lbl.configure(background=win_bg, foreground=fg)
        self._subtitle_lbl.configure(background=win_bg, foreground=muted)

        self._card.set_colors(win_bg, card_bg, card_border)
        self._card_status_lbl.configure(background=card_bg, foreground=muted)
        self._card_divider.configure(background=divider)
        self._target_caption_lbl.configure(background=card_bg, foreground=muted)
        self._target_value_lbl.configure(background=card_bg)
        self._refresh_target_color()

        self._scan_btn.set_colors(
            parent_bg=win_bg,
            bg=accent,
            hover_bg=accent_hover,
            press_bg=accent_press,
            border="",
            fg="#FFFFFF",
        )
        for btn in (self._open_target_btn, self._pause_btn, self._settings_btn, self._update_btn):
            btn.set_colors(
                parent_bg=win_bg,
                bg=sec_bg,
                hover_bg=sec_hover,
                press_bg=sec_press,
                border=sec_border,
                fg=fg,
            )

        self._footer_sep.configure(background=divider)
        self._log_btn.set_colors(
            parent_bg=win_bg,
            bg=win_bg,
            hover_bg=ghost_hover_bg,
            press_bg=ghost_press_bg,
            border="",
            fg=ghost_fg,
            hover_fg=fg,
        )
        self._quit_btn.set_colors(
            parent_bg=win_bg,
            bg=win_bg,
            hover_bg=danger_hover_bg,
            press_bg=danger_press_bg,
            border="",
            fg=danger_fg,
            hover_fg=danger_hover_fg,
        )
        self._refresh_paused_state()
