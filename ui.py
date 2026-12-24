from __future__ import annotations

import logging
import os
import sys
import tempfile
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable

from config import (
    APP_VERSION,
    DEFAULT_EXTENSIONS,
    AppConfig,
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
    build_destination_preview_groups,
    copy_media_files,
    format_bytes,
    format_duration,
    format_speed,
    resolve_target_folder,
    scan_source,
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

        self._build_ui(display_name)
        self.apply_theme(self._palette)
        self.scroll_frame.bind_mousewheel(self)
        self.target_var.trace_add("write", lambda *_: self._refresh_confirm_state())
        self.protocol("WM_DELETE_WINDOW", self._on_close_requested)

        _fit_and_center_window(self, self.scroll_frame.content, min_w=640, min_h=540)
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

        if has_files and self._scan_result is not None:
            preview_rows, type_folders = build_destination_preview_groups(
                self._scan_result.files, target_path
            )
            for item in self.tree.get_children():
                self.tree.delete(item)
            for folder_label, count, group_bytes in preview_rows:
                self.tree.insert(
                    "",
                    "end",
                    values=(folder_label, f"{count} 個", format_bytes(group_bytes)),
                )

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
                    resolve_target_folder(sample_file, target_path, type_folders)
                    / sample_file.source_path.name
                )
                self.preview_var.set(f"範例路徑：{sample_dest}")
            else:
                self.preview_var.set("請先選擇或輸入目標資料夾路徑")
        elif target_path is not None:
            self.preview_var.set(f"將建立於：{target_path / 'YYYY-MM-DD'}")
        else:
            self.preview_var.set("請先選擇或輸入目標資料夾路徑")

        if has_files and target_str:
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

        # Save remembered target location
        self.config_obj.remember_last_target = bool(self.remember_var.get())
        if self.config_obj.remember_last_target:
            self.config_obj.default_target_dir = str(target_root)
        try:
            save_config(self.config_obj)
            if self._on_config_updated:
                self._on_config_updated(self.config_obj)
        except OSError:
            logger.exception("Failed to save config")

        self._target_root = target_root
        self._phase = "copying"
        self._cancel_event.clear()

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
        ttk.Button(btn_row, text="取消", width=10, command=self._close).pack(side="right")
        ttk.Button(btn_row, text="儲存", width=12, command=self._save).pack(side="right", padx=(0, 8))

        def _update_wraplength(event: tk.Event) -> None:
            self.hint_label.configure(wraplength=max(240, event.width - 40))

        container.bind("<Configure>", _update_wraplength, add="+")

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
        self.progress.pack(fill="x", pady=(0, 12))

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
        self.status_var.set("下載完成，正在套用更新並重新啟動...")
        try:
            launch_in_place_update(downloaded_path)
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
        self.later_btn.configure(text="稍後再說")

    def _on_download_error(self, message: str) -> None:
        if self._destroyed:
            return
        self._downloading = False
        self.status_var.set(f"更新失敗：{message}")
        self.status_label.configure(style="Warn.TLabel")
        self.update_btn.configure(state="normal")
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
