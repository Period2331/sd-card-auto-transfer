from __future__ import annotations

import logging
import queue
import sys
import threading
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    # 64-bit-safe Win32 integer / pointer types
    LRESULT = ctypes.c_ssize_t
    WPARAM = ctypes.c_size_t
    LPARAM = ctypes.c_ssize_t
    HCURSOR = wintypes.HANDLE
    HBRUSH = wintypes.HANDLE

    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)

    # Win32 constants
    WM_NULL = 0x0000
    WM_DESTROY = 0x0002
    WM_CLOSE = 0x0010
    WM_COMMAND = 0x0111
    WM_APP = 0x8000
    WM_TRAYICON = WM_APP + 1
    WM_USER_UPDATE_TIP = WM_APP + 2
    WM_USER_NOTIFY = WM_APP + 3

    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONUP = 0x0205

    NIM_ADD = 0x00000000
    NIM_MODIFY = 0x00000001
    NIM_DELETE = 0x00000002

    NIF_MESSAGE = 0x00000001
    NIF_ICON = 0x00000002
    NIF_TIP = 0x00000004
    NIF_INFO = 0x00000010
    NIIF_INFO = 0x00000001

    IMAGE_ICON = 1
    LR_LOADFROMFILE = 0x0010
    LR_DEFAULTSIZE = 0x0040
    IDI_APPLICATION = 32512

    MF_STRING = 0x0000
    MF_SEPARATOR = 0x0800
    TPM_LEFTALIGN = 0x0000
    TPM_BOTTOMALIGN = 0x0020
    TPM_RIGHTBUTTON = 0x0002

    # Menu command IDs
    CMD_MANUAL_SCAN = 1001
    CMD_OPEN_LAST_TARGET = 1002
    CMD_TOGGLE_PAUSE = 1003
    CMD_SETTINGS = 1004
    CMD_CHECK_UPDATE = 1007
    CMD_OPEN_LOG = 1005
    CMD_QUIT = 1006

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", HCURSOR),
            ("hbrBackground", HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]

    class _DUMMYUNION(ctypes.Union):
        _fields_ = [
            ("uTimeout", wintypes.UINT),
            ("uVersion", wintypes.UINT),
        ]

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class NOTIFYICONDATAW(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON),
            ("szTip", wintypes.WCHAR * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", wintypes.WCHAR * 256),
            ("u", _DUMMYUNION),
            ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD),
            ("guidItem", GUID),
            ("hBalloonIcon", wintypes.HICON),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    _kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    _kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    _user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
    _user32.DefWindowProcW.restype = LRESULT

    _user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    _user32.RegisterClassExW.restype = wintypes.ATOM

    _user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    _user32.UnregisterClassW.restype = wintypes.BOOL

    _user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    _user32.CreateWindowExW.restype = wintypes.HWND

    _user32.DestroyWindow.argtypes = [wintypes.HWND]
    _user32.DestroyWindow.restype = wintypes.BOOL

    _user32.LoadImageW.argtypes = [
        wintypes.HINSTANCE,
        wintypes.LPCWSTR,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    _user32.LoadImageW.restype = wintypes.HANDLE

    _user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
    _user32.LoadIconW.restype = wintypes.HICON

    _user32.DestroyIcon.argtypes = [wintypes.HICON]
    _user32.DestroyIcon.restype = wintypes.BOOL

    _user32.GetMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
    ]
    _user32.GetMessageW.restype = wintypes.BOOL

    _user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.TranslateMessage.restype = wintypes.BOOL

    _user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.DispatchMessageW.restype = LRESULT

    _user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
    _user32.PostMessageW.restype = wintypes.BOOL

    _user32.PostQuitMessage.argtypes = [ctypes.c_int]
    _user32.PostQuitMessage.restype = None

    _user32.CreatePopupMenu.argtypes = []
    _user32.CreatePopupMenu.restype = wintypes.HMENU

    _user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
    _user32.AppendMenuW.restype = wintypes.BOOL

    _user32.DestroyMenu.argtypes = [wintypes.HMENU]
    _user32.DestroyMenu.restype = wintypes.BOOL

    _user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    _user32.GetCursorPos.restype = wintypes.BOOL

    _user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    _user32.SetForegroundWindow.restype = wintypes.BOOL

    _user32.TrackPopupMenu.argtypes = [
        wintypes.HMENU,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        ctypes.c_void_p,
    ]
    _user32.TrackPopupMenu.restype = wintypes.BOOL

    _shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    _shell32.Shell_NotifyIconW.restype = wintypes.BOOL

    class TrayIcon:
        """Pure-Python Win32 system tray icon running on its own message-loop thread."""

        def __init__(
            self,
            icon_path: Path | None,
            tooltip: str,
            event_queue: queue.Queue[tuple[str, object]],
            is_paused_fn: Callable[[], bool],
        ) -> None:
            self._icon_path = icon_path
            self._tooltip = tooltip[:127]
            self._event_queue = event_queue
            self._is_paused_fn = is_paused_fn

            self._lock = threading.Lock()
            self._pending_notifications: list[tuple[str, str]] = []
            self._hwnd: wintypes.HWND | None = None
            self._hicon: wintypes.HICON | None = None
            self._owns_icon = False
            self._wndproc_ref: WNDPROC | None = None
            self._class_name = f"SDCardOrganizerTray_{id(self)}"
            self._hinstance = _kernel32.GetModuleHandleW(None)
            self._ready = threading.Event()
            self._thread: threading.Thread | None = None
            self._nid_added = False

        def _make_nid(self, flags: int) -> NOTIFYICONDATAW:
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = self._hwnd
            nid.uID = 1
            nid.uFlags = flags
            nid.uCallbackMessage = WM_TRAYICON
            if flags & NIF_ICON and self._hicon:
                nid.hIcon = self._hicon
            if flags & NIF_TIP:
                nid.szTip = self._tooltip[:127]
            return nid

        def _show_context_menu(self, hwnd: wintypes.HWND) -> None:
            menu = _user32.CreatePopupMenu()
            if not menu:
                return
            try:
                paused = False
                try:
                    paused = bool(self._is_paused_fn())
                except Exception:
                    pass
                pause_label = "恢復自動偵測" if paused else "暫停自動偵測"

                _user32.AppendMenuW(menu, MF_STRING, CMD_MANUAL_SCAN, "手動掃描資料夾 / 裝置...")
                _user32.AppendMenuW(menu, MF_STRING, CMD_OPEN_LAST_TARGET, "開啟上次目標資料夾")
                _user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
                _user32.AppendMenuW(menu, MF_STRING, CMD_TOGGLE_PAUSE, pause_label)
                _user32.AppendMenuW(menu, MF_STRING, CMD_SETTINGS, "設定...")
                _user32.AppendMenuW(menu, MF_STRING, CMD_CHECK_UPDATE, "檢查更新...")
                _user32.AppendMenuW(menu, MF_STRING, CMD_OPEN_LOG, "開啟紀錄檔")
                _user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
                _user32.AppendMenuW(menu, MF_STRING, CMD_QUIT, "結束程式")

                pt = wintypes.POINT()
                _user32.GetCursorPos(ctypes.byref(pt))
                _user32.SetForegroundWindow(hwnd)
                _user32.TrackPopupMenu(
                    menu,
                    TPM_LEFTALIGN | TPM_BOTTOMALIGN | TPM_RIGHTBUTTON,
                    pt.x,
                    pt.y,
                    0,
                    hwnd,
                    None,
                )
                _user32.PostMessageW(hwnd, WM_NULL, 0, 0)
            finally:
                _user32.DestroyMenu(menu)

        def _handle_command(self, cmd_id: int) -> None:
            mapping = {
                CMD_MANUAL_SCAN: "manual_scan",
                CMD_OPEN_LAST_TARGET: "open_last_target",
                CMD_TOGGLE_PAUSE: "toggle_pause",
                CMD_SETTINGS: "open_settings",
                CMD_CHECK_UPDATE: "check_update",
                CMD_OPEN_LOG: "open_log",
                CMD_QUIT: "quit",
            }
            event_name = mapping.get(cmd_id)
            if event_name is not None:
                self._event_queue.put((event_name, None))

        def _wnd_proc(self, hwnd: wintypes.HWND, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_TRAYICON:
                mouse_msg = lparam & 0xFFFF
                if mouse_msg == WM_RBUTTONUP:
                    self._show_context_menu(hwnd)
                    return 0
                if mouse_msg == WM_LBUTTONDBLCLK:
                    self._event_queue.put(("open_settings", None))
                    return 0
                return 0

            if msg == WM_COMMAND:
                cmd_id = wparam & 0xFFFF
                self._handle_command(cmd_id)
                return 0

            if msg == WM_USER_UPDATE_TIP:
                if self._nid_added:
                    with self._lock:
                        nid = self._make_nid(NIF_TIP)
                    _shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
                return 0

            if msg == WM_USER_NOTIFY:
                if self._nid_added:
                    with self._lock:
                        pending = list(self._pending_notifications)
                        self._pending_notifications.clear()
                    for title, message in pending:
                        nid = self._make_nid(NIF_INFO)
                        nid.szInfoTitle = title[:63]
                        nid.szInfo = message[:255]
                        nid.dwInfoFlags = NIIF_INFO
                        nid.u.uTimeout = 4000
                        _shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
                return 0

            if msg == WM_CLOSE:
                if self._nid_added:
                    nid = self._make_nid(0)
                    _shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
                    self._nid_added = False
                _user32.DestroyWindow(hwnd)
                return 0

            if msg == WM_DESTROY:
                _user32.PostQuitMessage(0)
                return 0

            return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        def _load_icon(self) -> tuple[wintypes.HICON | None, bool]:
            if self._icon_path is not None and self._icon_path.exists():
                handle = _user32.LoadImageW(
                    None,
                    str(self._icon_path),
                    IMAGE_ICON,
                    0,
                    0,
                    LR_LOADFROMFILE | LR_DEFAULTSIZE,
                )
                if handle:
                    return wintypes.HICON(handle), True

            fallback = _user32.LoadIconW(None, ctypes.cast(IDI_APPLICATION, wintypes.LPCWSTR))
            return fallback, False

        def _run_loop(self) -> None:
            self._wndproc_ref = WNDPROC(self._wnd_proc)
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = self._wndproc_ref
            wc.hInstance = self._hinstance
            wc.lpszClassName = self._class_name

            atom = _user32.RegisterClassExW(ctypes.byref(wc))
            if not atom:
                err = ctypes.get_last_error()
                logger.error("RegisterClassExW failed: error=%s", err)
                self._ready.set()
                return

            hwnd = _user32.CreateWindowExW(
                0,
                self._class_name,
                "SDCardOrganizerHiddenWindow",
                0,
                0,
                0,
                0,
                0,
                None,
                None,
                self._hinstance,
                None,
            )
            if not hwnd:
                err = ctypes.get_last_error()
                logger.error("CreateWindowExW failed: error=%s", err)
                _user32.UnregisterClassW(self._class_name, self._hinstance)
                self._ready.set()
                return

            self._hwnd = hwnd
            self._hicon, self._owns_icon = self._load_icon()

            nid = self._make_nid(NIF_MESSAGE | NIF_ICON | NIF_TIP)
            if _shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
                self._nid_added = True
            else:
                logger.warning("Shell_NotifyIconW(NIM_ADD) returned False (may be running headless)")

            self._ready.set()

            msg = wintypes.MSG()
            while True:
                ret = _user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                _user32.TranslateMessage(ctypes.byref(msg))
                _user32.DispatchMessageW(ctypes.byref(msg))

            if self._nid_added:
                nid = self._make_nid(0)
                _shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
                self._nid_added = False
            if self._owns_icon and self._hicon:
                _user32.DestroyIcon(self._hicon)
                self._hicon = None
            self._hwnd = None
            _user32.UnregisterClassW(self._class_name, self._hinstance)

        def start(self, wait_timeout: float = 3.0) -> None:
            if self._thread is not None and self._thread.is_alive():
                return
            self._ready.clear()
            self._thread = threading.Thread(target=self._run_loop, name="SDTrayThread", daemon=True)
            self._thread.start()
            self._ready.wait(timeout=wait_timeout)

        def stop(self, timeout: float = 3.0) -> None:
            hwnd = self._hwnd
            if hwnd:
                _user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            thread = self._thread
            if thread is not None and thread.is_alive():
                thread.join(timeout=timeout)
            self._thread = None

        def set_tooltip(self, text: str) -> None:
            with self._lock:
                self._tooltip = text[:127]
            hwnd = self._hwnd
            if hwnd:
                _user32.PostMessageW(hwnd, WM_USER_UPDATE_TIP, 0, 0)

        def notify(self, title: str, message: str) -> None:
            with self._lock:
                self._pending_notifications.append((title, message))
            hwnd = self._hwnd
            if hwnd:
                _user32.PostMessageW(hwnd, WM_USER_NOTIFY, 0, 0)

else:

    class TrayIcon:
        """No-op tray fallback for non-Windows platforms (macOS uses a compact control window)."""

        def __init__(
            self,
            icon_path: Path | None,
            tooltip: str,
            event_queue: queue.Queue[tuple[str, object]],
            is_paused_fn: Callable[[], bool],
        ) -> None:
            self._tooltip = tooltip
            self._event_queue = event_queue
            self._is_paused_fn = is_paused_fn

        def start(self, wait_timeout: float = 3.0) -> None:
            return

        def stop(self, timeout: float = 3.0) -> None:
            return

        def set_tooltip(self, text: str) -> None:
            self._tooltip = text

        def notify(self, title: str, message: str) -> None:
            logger.info("Notification: %s - %s", title, message)
