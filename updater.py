from __future__ import annotations

import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from config import APP_VERSION, GITHUB_REPO, get_windows_install_dir

_CHUNK_SIZE = 64 * 1024  # 64 KB
_LEADING_INT_RE = re.compile(r"(\d+)")
_CACHED_SSL_CONTEXT: ssl.SSLContext | None = None


def _create_ssl_context() -> ssl.SSLContext:
    """Create an SSLContext with verified root CA certificates on all platforms.

    On macOS, PyInstaller-frozen Python bundles can lack a default OpenSSL CA path;
    explicitly load the system CA bundle or SystemRootCertificates keychain when needed.
    """
    env_ca = os.environ.get("SSL_CERT_FILE", "").strip()
    if env_ca and Path(env_ca).is_file():
        return ssl.create_default_context(cafile=env_ca)

    if sys.platform == "darwin":
        for ca_path in ("/etc/ssl/cert.pem", "/private/etc/ssl/cert.pem"):
            p = Path(ca_path)
            if p.is_file() and p.stat().st_size > 0:
                try:
                    ctx = ssl.create_default_context(cafile=str(p))
                    if ctx.cert_store_stats().get("x509_ca", 0) > 0:
                        return ctx
                except (OSError, ssl.SSLError):
                    pass

        try:
            proc = subprocess.run(
                [
                    "/usr/bin/security",
                    "find-certificate",
                    "-a",
                    "-p",
                    "/System/Library/Keychains/SystemRootCertificates.keychain",
                ],
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
            if proc.returncode == 0 and "BEGIN CERTIFICATE" in proc.stdout:
                ctx = ssl.create_default_context(cadata=proc.stdout)
                if ctx.cert_store_stats().get("x509_ca", 0) > 0:
                    return ctx
        except (OSError, subprocess.SubprocessError, ssl.SSLError):
            pass

    try:
        import certifi  # type: ignore[import-not-found]

        cert_path = Path(certifi.where())
        if cert_path.is_file():
            ctx = ssl.create_default_context(cafile=str(cert_path))
            if ctx.cert_store_stats().get("x509_ca", 0) > 0:
                return ctx
    except Exception:
        pass

    return ssl.create_default_context()


def _get_ssl_context() -> ssl.SSLContext:
    global _CACHED_SSL_CONTEXT
    if _CACHED_SSL_CONTEXT is None:
        _CACHED_SSL_CONTEXT = _create_ssl_context()
    return _CACHED_SSL_CONTEXT


@dataclass(frozen=True)
class ReleaseInfo:
    tag_name: str
    title: str
    notes: str
    html_url: str
    asset_name: str
    asset_url: str
    asset_size: int


def parse_version(tag: str) -> tuple[int, ...]:
    """Parse version tags like ``'v1.2.3'`` or ``'1.2.0-beta'`` into integer tuples."""
    cleaned = (tag or "").strip()
    if cleaned.lower().startswith("v"):
        cleaned = cleaned[1:]
    if not cleaned:
        return (0,)
    parts: list[int] = []
    for segment in cleaned.split("."):
        m = _LEADING_INT_RE.match(segment.strip())
        parts.append(int(m.group(1)) if m else 0)
    return tuple(parts) if parts else (0,)


def is_newer_version(latest_tag: str, current_tag: str) -> bool:
    """Return True if ``latest_tag`` represents a strictly newer version than ``current_tag``."""
    latest = parse_version(latest_tag)
    current = parse_version(current_tag)
    max_len = max(len(latest), len(current))
    latest_padded = latest + (0,) * (max_len - len(latest))
    current_padded = current + (0,) * (max_len - len(current))
    return latest_padded > current_padded


def select_platform_asset(assets: list[dict], platform: str | None = None) -> dict | None:
    """Select the most appropriate release asset dict for ``platform``."""
    plat = platform or sys.platform
    if not assets:
        return None

    if plat == "win32":
        candidates = [
            a for a in assets
            if str(a.get("name", "")).lower().endswith(".exe")
            and a.get("browser_download_url")
        ]
        if not candidates:
            return None
        preferred = [a for a in candidates if "windows" in str(a.get("name", "")).lower()]
        return preferred[0] if preferred else candidates[0]

    if plat == "darwin":
        candidates = [
            a for a in assets
            if str(a.get("name", "")).lower().endswith(".zip")
            and a.get("browser_download_url")
        ]
        if not candidates:
            return None
        preferred = [a for a in candidates if "macos" in str(a.get("name", "")).lower()]
        return preferred[0] if preferred else candidates[0]

    return None


def _default_fetcher(url: str, timeout: float) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"SDCardOrganizer/{APP_VERSION}",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout, context=_get_ssl_context()) as resp:
        return resp.read()


def check_for_update(
    current_version: str = APP_VERSION,
    repo: str = GITHUB_REPO,
    timeout: float = 10.0,
    fetcher: Callable[[str, float], bytes] | None = None,
) -> tuple[ReleaseInfo | None, str | None]:
    """Query GitHub latest release API.

    Returns ``(release_info, error_message)``:
    - ``(ReleaseInfo, None)`` when a newer version is available.
    - ``(None, None)`` when already up to date.
    - ``(None, error_str)`` when checking failed.
    """
    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    fetch = fetcher or _default_fetcher
    try:
        raw_bytes = fetch(api_url, timeout)
        data = json.loads(raw_bytes.decode("utf-8"))
        if not isinstance(data, dict):
            return None, "回應格式異常"
    except (urllib.error.URLError, OSError, json.JSONDecodeError, ValueError) as exc:
        return None, str(exc)

    tag_name = str(data.get("tag_name", "")).strip()
    if not tag_name or not is_newer_version(tag_name, current_version):
        return None, None

    assets = data.get("assets")
    chosen = select_platform_asset(assets if isinstance(assets, list) else [])

    asset_name = str(chosen.get("name", "")) if chosen else ""
    asset_url = str(chosen.get("browser_download_url", "")) if chosen else ""
    try:
        asset_size = int(chosen.get("size", 0)) if chosen else 0
    except (TypeError, ValueError):
        asset_size = 0

    info = ReleaseInfo(
        tag_name=tag_name,
        title=str(data.get("name") or tag_name),
        notes=str(data.get("body") or "").strip(),
        html_url=str(data.get("html_url") or f"https://github.com/{repo}/releases/latest"),
        asset_name=asset_name,
        asset_url=asset_url,
        asset_size=asset_size,
    )
    return info, None


def _default_opener(url: str, timeout: float):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": f"SDCardOrganizer/{APP_VERSION}"},
    )
    return urllib.request.urlopen(req, timeout=timeout, context=_get_ssl_context())


def download_update_asset(
    release: ReleaseInfo,
    dest_dir: Path,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    opener: Callable | None = None,
    timeout: float = 30.0,
) -> Path:
    """Download and validate the release asset into ``dest_dir``."""
    if not release.asset_url:
        raise ValueError("此版本未提供目前系統對應的執行檔下載連結。")

    dest_dir.mkdir(parents=True, exist_ok=True)
    filename = release.asset_name or "update.bin"
    dest_path = dest_dir / filename
    open_fn = opener or _default_opener

    downloaded = 0
    total = max(0, int(release.asset_size or 0))
    try:
        with open_fn(release.asset_url, timeout) as resp:
            if total == 0:
                header_len = resp.headers.get("Content-Length") if hasattr(resp, "headers") else None
                if header_len and str(header_len).isdigit():
                    total = int(header_len)

            with dest_path.open("wb") as out_fp:
                while True:
                    if cancel_event and cancel_event.is_set():
                        raise InterruptedError("已取消下載")
                    chunk = resp.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    out_fp.write(chunk)
                    downloaded += len(chunk)
                    if on_progress is not None:
                        on_progress(downloaded, total)
    except Exception:
        try:
            dest_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    # Validate downloaded payload
    actual_size = dest_path.stat().st_size if dest_path.exists() else 0
    if actual_size <= 0:
        dest_path.unlink(missing_ok=True)
        raise ValueError("下載的檔案是空的。")

    if release.asset_size > 0 and actual_size != release.asset_size:
        dest_path.unlink(missing_ok=True)
        raise ValueError(f"檔案大小不符（預期 {release.asset_size} bytes，實際 {actual_size} bytes）。")

    suffix = dest_path.suffix.lower()
    if suffix == ".exe":
        with dest_path.open("rb") as fp:
            magic = fp.read(2)
        if magic != b"MZ":
            dest_path.unlink(missing_ok=True)
            raise ValueError("下載的執行檔格式無效（缺少 MZ 檔頭）。")
    elif suffix == ".zip":
        if not zipfile.is_zipfile(dest_path):
            dest_path.unlink(missing_ok=True)
            raise ValueError("下載的壓縮檔格式無效或已損毀。")

    return dest_path


def can_self_update() -> bool:
    """Return True only when running as a frozen Windows .exe or macOS .app."""
    return bool(getattr(sys, "frozen", False)) and sys.platform in ("win32", "darwin")


def find_macos_app_bundle(executable_path: Path) -> Path | None:
    """Walk parent directories of ``executable_path`` to locate enclosing ``.app`` bundle."""
    resolved = executable_path.resolve()
    for parent in resolved.parents:
        if parent.suffix.lower() == ".app":
            return parent
    return None


def resolve_windows_final_exe(target_exe: Path, install_dir: Path | None = None) -> Path:
    """Return fixed per-user Windows install path (Plan B: ``%LOCALAPPDATA%\\SDCardOrganizer\\SDCardOrganizer.exe``)."""
    base_dir = install_dir if install_dir is not None else get_windows_install_dir()
    return base_dir / "SDCardOrganizer.exe"


def migrate_windows_config_if_needed(old_exe: Path, final_exe: Path) -> bool:
    """Copy existing ``config.json`` from ``old_exe`` folder to ``final_exe`` folder if different."""
    if os.path.normcase(str(old_exe.parent.resolve())) == os.path.normcase(str(final_exe.parent.resolve())):
        return False
    old_cfg = old_exe.parent / "config.json"
    if not old_cfg.is_file():
        return False
    final_exe.parent.mkdir(parents=True, exist_ok=True)
    dst_cfg = final_exe.parent / "config.json"
    tmp_cfg = final_exe.parent / "config.json.tmp"
    shutil.copy2(old_cfg, tmp_cfg)
    tmp_cfg.replace(dst_cfg)
    return True


def cleanup_old_update_files(executable_path: Path | None = None) -> int:
    """Delete leftover ``.old`` / ``.bak`` files from previous in-place updates."""
    removed = 0
    exe_path = (executable_path or Path(sys.executable)).resolve()

    if sys.platform == "win32" or (executable_path is not None and exe_path.suffix.lower() == ".exe"):
        parent = exe_path.parent
        if parent.is_dir():
            for entry in list(parent.iterdir()):
                if not entry.is_file():
                    continue
                low = entry.name.lower()
                if low.startswith("sdcardorganizer") and low.endswith(".exe.old"):
                    try:
                        entry.unlink(missing_ok=True)
                        removed += 1
                    except OSError:
                        pass
        return removed

    if sys.platform == "darwin":
        app_bundle = find_macos_app_bundle(exe_path)
        if app_bundle is not None:
            bak_path = app_bundle.with_name(f"{app_bundle.name}.bak")
            if bak_path.exists():
                try:
                    shutil.rmtree(bak_path)
                    removed += 1
                except OSError:
                    pass
    return removed


def _clean_subprocess_env() -> dict[str, str]:
    """Return environment stripped of PyInstaller/Tcl/Python vars that break relaunched binaries."""
    strip_prefixes = ("_PYI_", "_MEIPASS")
    strip_exact = {
        "TCL_LIBRARY",
        "TK_LIBRARY",
        "PYTHONHOME",
        "PYTHONPATH",
        "DYLD_LIBRARY_PATH",
        "DYLD_FALLBACK_LIBRARY_PATH",
        "LD_LIBRARY_PATH",
    }
    return {
        k: v
        for k, v in os.environ.items()
        if k not in strip_exact and not any(k.startswith(p) for p in strip_prefixes)
    }


def build_windows_updater_script(
    pid: int,
    downloaded_exe: Path,
    target_exe: Path,
    temp_dir: Path,
    final_exe: Path | None = None,
    parent_pid: int | None = None,
    create_shortcut: bool = True,
    auto_relaunch: bool = True,
) -> str:
    """Generate a safe Windows batch script that swaps .exe, creates shortcut, deletes old files, and relaunches."""
    dst_final = final_exe if final_exe is not None else resolve_windows_final_exe(target_exe)
    src = str(downloaded_exe)
    old_exe = str(target_exe)
    final_str = str(dst_final)
    final_dir = str(dst_final.parent)
    bak = f"{old_exe}.old"
    final_bak = f"{final_str}.old"
    same_path = os.path.normcase(old_exe) == os.path.normcase(final_str)
    tmp = str(temp_dir)
    ppid_val = int(parent_pid) if (parent_pid is not None and int(parent_pid) != int(pid)) else 0

    wait_ppid_block = ""
    if ppid_val > 0:
        wait_ppid_block = (
            f'set "PPID={ppid_val}"\r\n'
            "set /a PTRIES=0\r\n"
            ":wait_ppid\r\n"
            'tasklist /FI "PID eq %PPID%" 2>nul | find "%PPID%" >nul\r\n'
            "if errorlevel 1 goto settle\r\n"
            "set /a PTRIES+=1\r\n"
            "if %PTRIES% GEQ 20 goto settle\r\n"
            "ping -n 2 127.0.0.1 >nul\r\n"
            "goto wait_ppid\r\n"
        )

    # Always create/update Windows Start Menu shortcut; optionally Desktop shortcut too.
    # Pure ASCII PowerShell creates via ASCII temp .lnk then moves via Unicode .NET API
    # so "SD 卡自動分類小工具.lnk" succeeds on all Windows locales.
    desktop_ps = (
        "$desk=[Environment]::GetFolderPath('Desktop'); "
        "$dt=Join-Path $desk '_sdorg_tmp_desk.lnk'; "
        "$df=Join-Path $desk $name; "
        "$sc2=$ws.CreateShortcut($dt); "
        "$sc2.TargetPath=$env:SDORG_TARGET; "
        "$sc2.WorkingDirectory=$env:SDORG_WORKDIR; "
        "$sc2.IconLocation=$env:SDORG_TARGET+',0'; "
        "$sc2.Save(); "
        "if (Test-Path -LiteralPath $df) { Remove-Item -LiteralPath $df -Force }; "
        "[System.IO.File]::Move($dt, $df); "
        if create_shortcut
        else ""
    )
    shortcut_block = (
        'set "SDORG_TARGET=%FINAL_EXE%"\r\n'
        'set "SDORG_WORKDIR=%FINAL_DIR%"\r\n'
        'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command '
        '"$name=[string]::Concat(\'SD \',[char]0x5361,[char]0x81EA,[char]0x52D5,[char]0x5206,[char]0x985E,[char]0x5C0F,[char]0x5DE5,[char]0x5177,\'.lnk\'); '
        "$ws=New-Object -ComObject WScript.Shell; "
        "$prog=[Environment]::GetFolderPath('Programs'); "
        "$pt=Join-Path $prog '_sdorg_tmp_prog.lnk'; "
        "$pf=Join-Path $prog $name; "
        "$sc=$ws.CreateShortcut($pt); "
        "$sc.TargetPath=$env:SDORG_TARGET; "
        "$sc.WorkingDirectory=$env:SDORG_WORKDIR; "
        "$sc.IconLocation=$env:SDORG_TARGET+',0'; "
        "$sc.Save(); "
        "if (Test-Path -LiteralPath $pf) { Remove-Item -LiteralPath $pf -Force }; "
        "[System.IO.File]::Move($pt, $pf); "
        f'{desktop_ps}" >nul 2>&1\r\n'
    )

    relaunch_line = 'start "" /D "%FINAL_DIR%" "%FINAL_EXE%" --restarted\r\n' if auto_relaunch else ""

    backup_final_line = ""
    restore_final_line = ""
    del_final_bak_line = ""
    del_check_line = 'if not exist "%BAK%" goto cleanup\r\n'
    if not same_path:
        backup_final_line = (
            'if exist "%FINAL_BAK%" del /f /q "%FINAL_BAK%" >nul 2>&1\r\n'
            'if exist "%FINAL_EXE%" move /y "%FINAL_EXE%" "%FINAL_BAK%" >nul 2>&1\r\n'
        )
        restore_final_line = '  if exist "%FINAL_BAK%" move /y "%FINAL_BAK%" "%FINAL_EXE%" >nul 2>&1\r\n'
        del_final_bak_line = 'if exist "%FINAL_BAK%" del /f /q "%FINAL_BAK%" >nul 2>&1\r\n'
        del_check_line = 'if not exist "%BAK%" if not exist "%FINAL_BAK%" goto cleanup\r\n'

    return (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "setlocal\r\n"
        f'set "PID={int(pid)}"\r\n'
        f'set "SRC={src}"\r\n'
        f'set "OLD_EXE={old_exe}"\r\n'
        f'set "FINAL_EXE={final_str}"\r\n'
        f'set "FINAL_DIR={final_dir}"\r\n'
        f'set "BAK={bak}"\r\n'
        f'set "FINAL_BAK={final_bak}"\r\n'
        f'set "TMPDIR={tmp}"\r\n'
        "set /a TRIES=0\r\n"
        ":wait_loop\r\n"
        'tasklist /FI "PID eq %PID%" 2>nul | find "%PID%" >nul\r\n'
        f"if errorlevel 1 goto {'wait_ppid_start' if ppid_val > 0 else 'settle'}\r\n"
        "set /a TRIES+=1\r\n"
        f"if %TRIES% GEQ 30 goto {'wait_ppid_start' if ppid_val > 0 else 'settle'}\r\n"
        "ping -n 2 127.0.0.1 >nul\r\n"
        "goto wait_loop\r\n"
        + (":wait_ppid_start\r\n" + wait_ppid_block if ppid_val > 0 else "")
        + ":settle\r\n"
        "ping -n 2 127.0.0.1 >nul\r\n"
        ":do_swap\r\n"
        'if not exist "%FINAL_DIR%" mkdir "%FINAL_DIR%" >nul 2>&1\r\n'
        'if exist "%BAK%" del /f /q "%BAK%" >nul 2>&1\r\n'
        f"{backup_final_line}"
        'if exist "%OLD_EXE%" move /y "%OLD_EXE%" "%BAK%" >nul 2>&1\r\n'
        'copy /y "%SRC%" "%FINAL_EXE%" >nul 2>&1\r\n'
        "if errorlevel 1 (\r\n"
        '  if exist "%BAK%" move /y "%BAK%" "%OLD_EXE%" >nul 2>&1\r\n'
        f"{restore_final_line}"
        "  goto cleanup\r\n"
        ")\r\n"
        'del /f /q "%SRC%" >nul 2>&1\r\n'
        f"{shortcut_block}"
        f"{relaunch_line}"
        "set /a DEL_TRIES=0\r\n"
        ":del_loop\r\n"
        'if exist "%BAK%" del /f /q "%BAK%" >nul 2>&1\r\n'
        f"{del_final_bak_line}"
        f"{del_check_line}"
        "set /a DEL_TRIES+=1\r\n"
        "if %DEL_TRIES% GEQ 15 goto cleanup\r\n"
        "ping -n 2 127.0.0.1 >nul\r\n"
        "goto del_loop\r\n"
        ":cleanup\r\n"
        'if exist "%TMPDIR%" rmdir /s /q "%TMPDIR%" >nul 2>&1\r\n'
        'del /f /q "%~f0" >nul 2>&1\r\n'
    )


def build_macos_updater_script(
    pid: int,
    downloaded_zip: Path,
    app_bundle: Path,
    temp_dir: Path,
    create_shortcut: bool = True,
    auto_relaunch: bool = True,
) -> str:
    """Generate a bash script that replaces .app, removes old backup, optionally creates Desktop shortcut, and relaunches."""
    zip_q = _sh_quote(str(downloaded_zip))
    app_q = _sh_quote(str(app_bundle))
    bak_q = _sh_quote(f"{app_bundle}.bak")
    tmp_q = _sh_quote(str(temp_dir))
    extract_q = _sh_quote(str(temp_dir / "extracted"))

    shortcut_block = ""
    if create_shortcut:
        shortcut_block = (
            '  DESKTOP_LINK="$HOME/Desktop/$(basename "$APP_BUNDLE")"\n'
            '  if [ -d "$HOME/Desktop" ] && [ "$APP_BUNDLE" != "$DESKTOP_LINK" ]; then\n'
            '    if [ ! -e "$DESKTOP_LINK" ] || [ -L "$DESKTOP_LINK" ]; then\n'
            '      ln -sfn "$APP_BUNDLE" "$DESKTOP_LINK" 2>/dev/null || true\n'
            "    fi\n"
            "  fi\n"
        )

    relaunch_block = ""
    if auto_relaunch:
        relaunch_block = (
            "  sleep 1\n"
            '  open -n "$APP_BUNDLE" --args --restarted\n'
        )

    return (
        "#!/usr/bin/env bash\n"
        "set -u\n"
        f"PID={int(pid)}\n"
        f"ZIP_PATH={zip_q}\n"
        f"APP_BUNDLE={app_q}\n"
        f"BAK_BUNDLE={bak_q}\n"
        f"TMP_DIR={tmp_q}\n"
        f"EXTRACT_DIR={extract_q}\n"
        "TRIES=0\n"
        'while kill -0 "$PID" 2>/dev/null; do\n'
        "  TRIES=$((TRIES + 1))\n"
        '  if [ "$TRIES" -ge 30 ]; then\n'
        "    break\n"
        "  fi\n"
        "  sleep 1\n"
        "done\n"
        'rm -rf "$EXTRACT_DIR"\n'
        'mkdir -p "$EXTRACT_DIR"\n'
        'if ! ditto -x -k "$ZIP_PATH" "$EXTRACT_DIR"; then\n'
        '  rm -rf "$TMP_DIR"\n'
        '  rm -f "$0"\n'
        "  exit 1\n"
        "fi\n"
        'NEW_APP="$(find "$EXTRACT_DIR" -maxdepth 2 -name "*.app" -type d | head -n 1)"\n'
        'if [ -z "$NEW_APP" ]; then\n'
        '  rm -rf "$TMP_DIR"\n'
        '  rm -f "$0"\n'
        "  exit 1\n"
        "fi\n"
        'rm -rf "$BAK_BUNDLE"\n'
        'if [ -d "$APP_BUNDLE" ]; then\n'
        '  mv "$APP_BUNDLE" "$BAK_BUNDLE" || { rm -rf "$TMP_DIR"; rm -f "$0"; exit 1; }\n'
        "fi\n"
        'if mv "$NEW_APP" "$APP_BUNDLE" 2>/dev/null || ditto "$NEW_APP" "$APP_BUNDLE"; then\n'
        '  rm -rf "$BAK_BUNDLE"\n'
        '  xattr -cr "$APP_BUNDLE" 2>/dev/null || true\n'
        f"{shortcut_block}"
        f"{relaunch_block}"
        "else\n"
        '  if [ -d "$BAK_BUNDLE" ]; then\n'
        '    mv "$BAK_BUNDLE" "$APP_BUNDLE"\n'
        "  fi\n"
        "fi\n"
        'rm -rf "$TMP_DIR"\n'
        'rm -f "$0"\n'
    )


def _sh_quote(value: str) -> str:
    return "'" + value.replace("'", "'\"'\"'") + "'"


def launch_in_place_update(
    downloaded_file: Path,
    pid: int | None = None,
    create_shortcut: bool = True,
    auto_relaunch: bool = True,
) -> None:
    """Spawn a detached helper script that replaces the running binary and optionally restarts it."""
    current_pid = os.getpid() if pid is None else pid
    temp_dir = downloaded_file.resolve().parent
    clean_env = _clean_subprocess_env()

    if sys.platform == "win32":
        target_exe = Path(sys.executable).resolve()
        final_exe = resolve_windows_final_exe(target_exe)
        try:
            migrate_windows_config_if_needed(target_exe, final_exe)
        except OSError:
            pass
        parent_pid = os.getppid() if (pid is None and getattr(sys, "frozen", False)) else None
        script_path = Path(tempfile.gettempdir()) / f"sdorg_update_{current_pid}.bat"
        script_text = build_windows_updater_script(
            pid=current_pid,
            downloaded_exe=downloaded_file.resolve(),
            target_exe=target_exe,
            temp_dir=temp_dir,
            final_exe=final_exe,
            parent_pid=parent_pid,
            create_shortcut=create_shortcut,
            auto_relaunch=auto_relaunch,
        )
        script_path.write_text(script_text, encoding="utf-8")
        creation_flags = 0x08000000 | 0x00000008  # CREATE_NO_WINDOW | DETACHED_PROCESS
        subprocess.Popen(
            ["cmd.exe", "/c", str(script_path)],
            creationflags=creation_flags,
            close_fds=True,
            env=clean_env,
        )
        return

    if sys.platform == "darwin":
        app_bundle = find_macos_app_bundle(Path(sys.executable))
        if app_bundle is None:
            raise RuntimeError("找不到目前執行中的 .app 套件位置。")
        script_path = Path(tempfile.gettempdir()) / f"sdorg_update_{current_pid}.sh"
        script_text = build_macos_updater_script(
            pid=current_pid,
            downloaded_zip=downloaded_file.resolve(),
            app_bundle=app_bundle,
            temp_dir=temp_dir,
            create_shortcut=create_shortcut,
            auto_relaunch=auto_relaunch,
        )
        script_path.write_text(script_text, encoding="utf-8")
        os.chmod(script_path, 0o700)
        subprocess.Popen(
            ["/bin/bash", str(script_path)],
            start_new_session=True,
            close_fds=True,
            env=clean_env,
        )
        return

    raise RuntimeError("目前平台不支援自動原地更新。")
