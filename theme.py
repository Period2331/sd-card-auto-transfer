from __future__ import annotations

import ctypes
import subprocess
import sys
import tkinter as tk
from dataclasses import dataclass
from tkinter import ttk

if sys.platform == "win32":
    import winreg


@dataclass(frozen=True)
class ThemePalette:
    is_dark: bool
    bg: str
    surface: str
    surface_alt: str
    hover: str
    border: str
    fg: str
    muted: str
    accent: str
    success: str
    warn: str
    select_bg: str
    select_fg: str
    progress_fg: str
    progress_trough: str


LIGHT_PALETTE = ThemePalette(
    is_dark=False,
    bg="#F0F0F0",
    surface="#FFFFFF",
    surface_alt="#F3F3F3",
    hover="#E5E5E5",
    border="#C8C8C8",
    fg="#111111",
    muted="#555555",
    accent="#1A5FB4",
    success="#1B7F3A",
    warn="#B25000",
    select_bg="#0078D4",
    select_fg="#FFFFFF",
    progress_fg="#06B025",
    progress_trough="#E6E6E6",
)

DARK_PALETTE = ThemePalette(
    is_dark=True,
    bg="#1E1E1E",
    surface="#2B2B2B",
    surface_alt="#333333",
    hover="#404040",
    border="#454545",
    fg="#F3F3F3",
    muted="#B0B0B0",
    accent="#6CB4FF",
    success="#4ADE80",
    warn="#FBBF24",
    select_bg="#2563EB",
    select_fg="#FFFFFF",
    progress_fg="#3B82F6",
    progress_trough="#2B2B2B",
)


def get_ui_fonts() -> tuple[tuple, tuple, tuple, tuple]:
    """Return (APP_FONT, APP_FONT_BOLD, APP_FONT_TITLE, APP_FONT_SMALL) for current OS."""
    if sys.platform == "win32":
        family = "Microsoft JhengHei UI"
        return (
            (family, 10),
            (family, 10, "bold"),
            (family, 12, "bold"),
            (family, 9),
        )
    if sys.platform == "darwin":
        family = "PingFang TC"
        return (
            (family, 12),
            (family, 12, "bold"),
            (family, 15, "bold"),
            (family, 11),
        )
    return (
        ("TkDefaultFont", 10),
        ("TkDefaultFont", 10, "bold"),
        ("TkDefaultFont", 12, "bold"),
        ("TkDefaultFont", 9),
    )


def is_system_dark_mode() -> bool:
    """Detect whether the operating system is currently using dark mode for apps."""
    if sys.platform == "win32":
        try:
            key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_READ) as key:
                value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
                return int(value) == 0
        except (FileNotFoundError, OSError, ValueError, TypeError):
            return False

    if sys.platform == "darwin":
        try:
            proc = subprocess.run(
                ["defaults", "read", "-g", "AppleInterfaceStyle"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            return "dark" in proc.stdout.lower()
        except (OSError, subprocess.SubprocessError):
            return False

    return False


def apply_windows_titlebar_theme(win: tk.Misc, dark: bool) -> None:
    """Enable/disable Windows 10/11 immersive dark mode title bar on a Tk window."""
    if sys.platform != "win32":
        return
    try:
        win.update_idletasks()
        widget_id = win.winfo_id()
        if not widget_id:
            return
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        hwnd = user32.GetParent(widget_id) or widget_id
        flag = ctypes.c_int(1 if dark else 0)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (Win11 / Win10 1809+)
            res = dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd),
                ctypes.c_uint(attr),
                ctypes.byref(flag),
                ctypes.sizeof(flag),
            )
            if res == 0:
                break
    except Exception:
        pass


def _make_checkbox_image(
    master: tk.Misc,
    fill: str,
    border: str,
    check_color: str | None = None,
    size: int = 16,
) -> tk.PhotoImage:
    """Create a crisp 16x16 rounded-square checkbox PhotoImage with an optional ✓ mark."""
    img = tk.PhotoImage(master=master, width=size, height=size)
    corners = {(1, 1), (size - 2, 1), (1, size - 2), (size - 2, size - 2)}

    # Draw box body and 1px border
    for y in range(1, size - 1):
        for x in range(1, size - 1):
            if (x, y) in corners:
                continue
            on_edge = x == 1 or x == size - 2 or y == 1 or y == size - 2
            adjacent_corner = (
                (x in (2, size - 3) and y in (1, size - 2))
                or (y in (2, size - 3) and x in (1, size - 2))
            )
            if on_edge or adjacent_corner:
                img.put(border, (x, y))
            else:
                img.put(fill, (x, y))

    # Draw clean 2px-thick ✓ checkmark: (3,8)->(6,11)->(12,4)
    if check_color:
        stroke: set[tuple[int, int]] = set()
        for i in range(4):  # (3,8) -> (6,11)
            x, y = 3 + i, 8 + i
            stroke.add((x, y))
            stroke.add((x, y - 1))
        for i in range(7):  # (6,11) -> (12,5) / (12,4)
            x, y = 6 + i, 11 - i
            stroke.add((x, y))
            stroke.add((x, y - 1))
        for x, y in stroke:
            if 2 <= x <= size - 3 and 2 <= y <= size - 3:
                img.put(check_color, (x, y))

    return img


def _ensure_dark_checkbutton_element(root: tk.Misc, style: ttk.Style) -> None:
    """Register a custom image-based ✓ checkbox element for the clam dark theme."""
    element_name = "SDDark.Checkbutton.indicator"
    if not hasattr(root, "_sdorg_chk_images"):
        root._sdorg_chk_images = {
            "unchecked": _make_checkbox_image(root, fill="#2B2B2B", border="#7A7A7A"),
            "unchecked_hover": _make_checkbox_image(root, fill="#353535", border="#A8A8A8"),
            "unchecked_disabled": _make_checkbox_image(root, fill="#252525", border="#4A4A4A"),
            "checked": _make_checkbox_image(root, fill="#3B82F6", border="#3B82F6", check_color="#FFFFFF"),
            "checked_hover": _make_checkbox_image(root, fill="#60A5FA", border="#60A5FA", check_color="#FFFFFF"),
            "checked_disabled": _make_checkbox_image(root, fill="#3A4B63", border="#3A4B63", check_color="#B0B0B0"),
        }
    imgs = root._sdorg_chk_images
    if element_name not in style.element_names():
        try:
            style.element_create(
                element_name,
                "image",
                imgs["unchecked"],
                ("selected", "disabled", imgs["checked_disabled"]),
                ("disabled", imgs["unchecked_disabled"]),
                ("selected", "active", imgs["checked_hover"]),
                ("selected", imgs["checked"]),
                ("active", imgs["unchecked_hover"]),
                width=20,
                sticky="w",
            )
        except tk.TclError:
            pass

    style.layout(
        "TCheckbutton",
        [
            (
                "Checkbutton.padding",
                {
                    "sticky": "nswe",
                    "children": [
                        (element_name, {"side": "left", "sticky": ""}),
                        (
                            "Checkbutton.focus",
                            {
                                "side": "left",
                                "sticky": "w",
                                "children": [("Checkbutton.label", {"sticky": "nswe"})],
                            },
                        ),
                    ],
                },
            )
        ],
    )


def apply_ttk_theme(root: tk.Misc, dark: bool) -> ThemePalette:
    """Configure ttk styles for light or dark mode and return the active ThemePalette."""
    app_font, app_font_bold, app_font_title, app_font_small = get_ui_fonts()
    style = ttk.Style(root)

    if dark:
        palette = DARK_PALETTE
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        style.configure(
            ".",
            font=app_font,
            background=palette.bg,
            foreground=palette.fg,
            fieldbackground=palette.surface,
            bordercolor=palette.border,
            darkcolor=palette.border,
            lightcolor=palette.surface_alt,
            troughcolor=palette.progress_trough,
            focuscolor=palette.accent,
        )
        style.configure("TFrame", background=palette.bg)
        style.configure("TLabelframe", background=palette.bg, bordercolor=palette.border)
        style.configure(
            "TLabelframe.Label",
            background=palette.bg,
            foreground=palette.fg,
            font=app_font_bold,
        )
        style.configure("TLabel", background=palette.bg, foreground=palette.fg, font=app_font)
        style.configure("Title.TLabel", background=palette.bg, foreground=palette.fg, font=app_font_title)
        style.configure("Bold.TLabel", background=palette.bg, foreground=palette.fg, font=app_font_bold)
        style.configure("Muted.TLabel", background=palette.bg, foreground=palette.muted, font=app_font_small)
        style.configure("Preview.TLabel", background=palette.bg, foreground=palette.accent, font=app_font_small)
        style.configure("Success.TLabel", background=palette.bg, foreground=palette.success, font=app_font_bold)
        style.configure("Warn.TLabel", background=palette.bg, foreground=palette.warn, font=app_font_bold)

        style.configure(
            "TButton",
            background=palette.surface_alt,
            foreground=palette.fg,
            bordercolor=palette.border,
            padding=(8, 4),
            font=app_font,
        )
        style.map(
            "TButton",
            background=[
                ("disabled", "#252525"),
                ("pressed", "#4A4A4A"),
                ("active", palette.hover),
            ],
            foreground=[("disabled", "#6E6E6E")],
        )

        _ensure_dark_checkbutton_element(root, style)
        style.configure(
            "TCheckbutton",
            background=palette.bg,
            foreground=palette.fg,
            font=app_font,
        )
        style.map(
            "TCheckbutton",
            background=[("active", palette.bg)],
            foreground=[("disabled", "#6E6E6E")],
        )

        style.configure(
            "TEntry",
            fieldbackground=palette.surface,
            foreground=palette.fg,
            insertcolor=palette.fg,
            bordercolor=palette.border,
            selectbackground=palette.select_bg,
            selectforeground=palette.select_fg,
        )
        style.map(
            "TEntry",
            fieldbackground=[("disabled", "#252525")],
            foreground=[("disabled", "#777777")],
        )

        style.configure(
            "TCombobox",
            fieldbackground=palette.surface,
            background=palette.surface_alt,
            foreground=palette.fg,
            arrowcolor=palette.fg,
            bordercolor=palette.border,
            selectbackground=palette.select_bg,
            selectforeground=palette.select_fg,
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", palette.surface), ("disabled", "#252525")],
            foreground=[("readonly", palette.fg), ("disabled", "#777777")],
            background=[("active", palette.hover)],
            selectbackground=[("readonly", palette.surface)],
            selectforeground=[("readonly", palette.fg)],
        )

        style.configure(
            "Treeview",
            rowheight=24,
            font=app_font,
            background=palette.surface,
            fieldbackground=palette.surface,
            foreground=palette.fg,
            bordercolor=palette.border,
        )
        style.map(
            "Treeview",
            background=[("selected", palette.select_bg)],
            foreground=[("selected", palette.select_fg)],
        )
        style.configure(
            "Treeview.Heading",
            font=app_font_bold,
            background=palette.surface_alt,
            foreground=palette.fg,
            bordercolor=palette.border,
        )
        style.map(
            "Treeview.Heading",
            background=[("active", palette.hover)],
        )

        style.configure(
            "Vertical.TScrollbar",
            background=palette.surface_alt,
            troughcolor=palette.bg,
            arrowcolor=palette.fg,
            bordercolor=palette.border,
        )
        style.map(
            "Vertical.TScrollbar",
            background=[("active", palette.hover), ("pressed", "#555555")],
        )

        style.configure(
            "Horizontal.TProgressbar",
            background=palette.progress_fg,
            troughcolor=palette.progress_trough,
            bordercolor=palette.border,
            lightcolor=palette.progress_fg,
            darkcolor=palette.progress_fg,
        )

        root.option_add("*TCombobox*Listbox.background", palette.surface)
        root.option_add("*TCombobox*Listbox.foreground", palette.fg)
        root.option_add("*TCombobox*Listbox.selectBackground", palette.select_bg)
        root.option_add("*TCombobox*Listbox.selectForeground", palette.select_fg)
    else:
        palette = LIGHT_PALETTE
        preferred_themes = ("vista", "xpnative", "clam") if sys.platform == "win32" else (
            ("aqua", "clam") if sys.platform == "darwin" else ("clam",)
        )
        for theme_name in preferred_themes:
            if theme_name in style.theme_names():
                style.theme_use(theme_name)
                break

        style.configure(".", font=app_font)
        style.configure("Title.TLabel", font=app_font_title, foreground=palette.fg)
        style.configure("Bold.TLabel", font=app_font_bold, foreground=palette.fg)
        style.configure("Muted.TLabel", font=app_font_small, foreground=palette.muted)
        style.configure("Preview.TLabel", font=app_font_small, foreground=palette.accent)
        style.configure("Success.TLabel", font=app_font_bold, foreground=palette.success)
        style.configure("Warn.TLabel", font=app_font_bold, foreground=palette.warn)
        style.configure("Treeview", rowheight=24, font=app_font)
        style.configure("Treeview.Heading", font=app_font_bold)

        root.option_add("*TCombobox*Listbox.background", palette.surface)
        root.option_add("*TCombobox*Listbox.foreground", palette.fg)
        root.option_add("*TCombobox*Listbox.selectBackground", palette.select_bg)
        root.option_add("*TCombobox*Listbox.selectForeground", palette.select_fg)

    return palette
