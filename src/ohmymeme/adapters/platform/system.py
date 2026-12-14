"""平台工具 - 开机自启、系统相关"""

import logging
import os
import platform
import subprocess
import sys
from pathlib import Path

from .single_instance import acquire_single_instance as acquire_single_instance

APP_NAME = "OhMyMeme"
_LIBRARY_UPGRADE_PROMPT = "图库需要升级，升级前会自动备份。继续吗？"


def confirm_library_upgrade():
    # 原生对话框优先；无法显示时仅接受交互式终端的明确确认。
    answer = _startup_dialog(_LIBRARY_UPGRADE_PROMPT, confirm=True)
    if answer is not None:
        return answer
    if (
        sys.stdin is None
        or sys.stderr is None
        or not sys.stdin.isatty()
        or not sys.stderr.isatty()
    ):
        return None
    print(f"{_LIBRARY_UPGRADE_PROMPT} [y/N] ", end="", file=sys.stderr, flush=True)
    try:
        return input().strip().casefold() in {"y", "yes"}
    except (EOFError, KeyboardInterrupt):
        return False


def show_library_upgrade_failure():
    # 窗口版可执行文件可能没有终端，直接显示失败结果。
    _startup_dialog("图库升级失败。", confirm=False)


def _startup_dialog(message, *, confirm):
    # True/False 表示用户已选择，None 表示系统对话框不可用。
    system = platform.system()
    try:
        if system == "Windows":
            return _windows_startup_dialog(message, confirm=confirm)
        if system == "Darwin":
            return _macos_startup_dialog(message, confirm=confirm)
        if system == "Linux" and (
            os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
        ):
            return _gtk_startup_dialog(message, confirm=confirm)
    except Exception:
        logging.getLogger(__name__).debug("启动对话框不可用", exc_info=True)
    return None


def _windows_startup_dialog(message, *, confirm):
    # 先检查是否能访问交互桌面，避免非交互会话等待隐藏的窗口。
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.OpenInputDesktop.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    user32.OpenInputDesktop.restype = wintypes.HANDLE
    user32.CloseDesktop.argtypes = (wintypes.HANDLE,)
    desktop = user32.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
    if not desktop:
        return None
    user32.CloseDesktop(desktop)
    user32.MessageBoxW.argtypes = (
        wintypes.HWND,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.UINT,
    )
    # MB_OKCANCEL | MB_ICONQUESTION | MB_DEFBUTTON2 / MB_ICONERROR
    result = user32.MessageBoxW(None, message, APP_NAME, 0x121 if confirm else 0x10)
    return result == 1 if result else None


def _macos_startup_dialog(message, *, confirm):
    # 由系统提供对话框，取消和不可用需要返回不同结果。
    buttons = (
        'buttons {"取消", "继续"} default button "取消" cancel button "取消"'
        if confirm
        else 'buttons {"确定"} default button "确定"'
    )
    script = (
        "on run argv\n"
        "try\n"
        f"display dialog (item 1 of argv) with title (item 2 of argv) {buttons}\n"
        'return "confirmed"\n'
        "on error number -128\n"
        'return "cancelled"\n'
        "end try\n"
        "end run"
    )
    result = subprocess.run(
        ["/usr/bin/osascript", "-e", script, message, APP_NAME],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip() == b"confirmed"


def _gtk_startup_dialog(message, *, confirm):
    # 使用 Linux 桌面分发已提供的 GTK 3，无需先创建 WebView。
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    initialized, _ = Gtk.init_check()
    if not initialized:
        return None
    dialog = Gtk.MessageDialog(
        title=APP_NAME,
        modal=True,
        text=message,
        message_type=Gtk.MessageType.QUESTION if confirm else Gtk.MessageType.ERROR,
        buttons=Gtk.ButtonsType.OK_CANCEL if confirm else Gtk.ButtonsType.OK,
    )
    dialog.set_default_response(
        Gtk.ResponseType.CANCEL if confirm else Gtk.ResponseType.OK
    )
    try:
        return dialog.run() == Gtk.ResponseType.OK
    finally:
        dialog.destroy()


def configure_windows_dpi():
    # 在任何 HWND 创建前设置源码进程，已由 EXE 清单设置时直接复用。
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    logger = logging.getLogger(__name__)
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        current = user32.GetThreadDpiAwarenessContext
        current.argtypes = ()
        current.restype = wintypes.HANDLE
        equal = user32.AreDpiAwarenessContextsEqual
        equal.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        equal.restype = wintypes.BOOL
        per_monitor_v2 = -4
        if equal(current(), per_monitor_v2):
            return
        configure = user32.SetProcessDpiAwarenessContext
        configure.argtypes = (wintypes.HANDLE,)
        configure.restype = wintypes.BOOL
        if not configure(per_monitor_v2):
            error = ctypes.get_last_error()
            if error == 87 and configure(-3):  # 早期 Windows 10 仅支持 PMv1。
                return
            logger.warning("Cannot enable PerMonitorV2 (WinError %s)", error)
    except (AttributeError, OSError) as error:
        logger.debug("Windows DPI context unavailable: %s", error)


def configure_webview_gpu():
    # 在加载 webview 前按 GPU 能力配置 WebView2 参数。
    if platform.system() != "Windows" or not is_integrated_gpu():
        return
    logging.getLogger(__name__).debug(
        "integrated GPU detected, disable gpu compositing"
    )
    arguments = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "")
    if "--disable-gpu-compositing" not in arguments:
        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
            f"{arguments} --disable-gpu-compositing".strip()
        )


def is_integrated_gpu() -> bool:
    """DXGI 检测主 GPU 是否为核显（专用显存 < 1GB 视为核显）"""
    if platform.system() != "Windows":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        class DXGI_ADAPTER_DESC(ctypes.Structure):
            _fields_ = [
                ("Description", ctypes.c_wchar * 128),
                ("VendorId", wintypes.UINT),
                ("DeviceId", wintypes.UINT),
                ("SubSysId", wintypes.UINT),
                ("Revision", wintypes.UINT),
                ("DedicatedVideoMemory", ctypes.c_size_t),
                ("DedicatedSystemMemory", ctypes.c_size_t),
                ("SharedSystemMemory", ctypes.c_size_t),
                ("AdapterLuid", ctypes.c_uint64),
            ]

        dxgi = ctypes.WinDLL("dxgi.dll")
        create = dxgi.CreateDXGIFactory1
        create.restype = ctypes.HRESULT
        create.argtypes = [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]

        iid = GUID(
            0x770AAE78,
            0xF26F,
            0x4DBA,
            (ctypes.c_ubyte * 8)(0xA8, 0x29, 0x25, 0x3C, 0x83, 0xD1, 0xB3, 0x87),
        )
        factory = ctypes.c_void_p()
        if create(ctypes.byref(iid), ctypes.byref(factory)) < 0 or not factory.value:
            return False

        vtbl = ctypes.cast(
            ctypes.cast(factory, ctypes.POINTER(ctypes.c_void_p))[0],
            ctypes.POINTER(ctypes.c_void_p),
        )
        EnumAdapters = ctypes.WINFUNCTYPE(
            ctypes.HRESULT,
            ctypes.c_void_p,
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p),
        )(vtbl[7])
        adapter = ctypes.c_void_p()
        if EnumAdapters(factory, 0, ctypes.byref(adapter)) < 0 or not adapter.value:
            return False

        vtbl2 = ctypes.cast(
            ctypes.cast(adapter, ctypes.POINTER(ctypes.c_void_p))[0],
            ctypes.POINTER(ctypes.c_void_p),
        )
        GetDesc = ctypes.WINFUNCTYPE(
            ctypes.HRESULT, ctypes.c_void_p, ctypes.POINTER(DXGI_ADAPTER_DESC)
        )(vtbl2[8])
        desc = DXGI_ADAPTER_DESC()
        if GetDesc(adapter, ctypes.byref(desc)) < 0:
            return False
        return desc.DedicatedVideoMemory < 1024 * 1024 * 1024
    except Exception:
        return False


def set_auto_start(enabled: bool) -> bool:
    """设置开机自启"""
    system = platform.system()

    if system == "Windows":
        return _set_auto_start_windows(enabled)
    elif system == "Darwin":
        return _set_auto_start_macos(enabled)
    elif system == "Linux":
        return _set_auto_start_linux(enabled)
    return False


def _get_executable_path() -> str:
    """获取当前可执行文件路径（源码与冻结模式一致）"""
    return sys.executable


def _set_auto_start_windows(enabled: bool) -> bool:
    """Windows: 仅使用注册表 Run 键"""
    try:
        import winreg

        key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            key_path,
            0,
            winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE,
        ) as key:
            if enabled:
                exe = _get_executable_path()
                if not getattr(sys, "frozen", False):
                    args = f'"{exe}" -m ohmymeme --silent'
                else:
                    args = f'"{exe}" --silent'
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, args)
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
        return True
    except Exception:
        return False


def _set_auto_start_macos(enabled: bool) -> bool:
    """macOS: 使用 LaunchAgents plist"""
    plist_dir = Path.home() / "Library" / "LaunchAgents"
    plist_dir.mkdir(parents=True, exist_ok=True)
    plist_path = plist_dir / f"com.{APP_NAME.lower()}.plist"

    if enabled:
        exe = _get_executable_path()
        plist_content = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.{APP_NAME.lower()}</string>
    <key>ProgramArguments</key>
    <array>
        <string>{exe}</string>
        <string>--silent</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <false/>
</dict>
</plist>"""
        plist_path.write_text(plist_content, encoding="utf-8")
        subprocess.run(
            ["launchctl", "load", str(plist_path)], capture_output=True, timeout=10
        )
    else:
        if plist_path.exists():
            subprocess.run(
                ["launchctl", "unload", str(plist_path)],
                capture_output=True,
                timeout=10,
            )
            plist_path.unlink(missing_ok=True)
    return True


def _set_auto_start_linux(enabled: bool) -> bool:
    """Linux: 使用 .desktop autostart"""
    autostart_dir = Path.home() / ".config" / "autostart"
    autostart_dir.mkdir(parents=True, exist_ok=True)
    desktop_path = autostart_dir / f"{APP_NAME.lower()}.desktop"

    if enabled:
        exe = _get_executable_path()
        desktop_content = f"""[Desktop Entry]
Type=Application
Name={APP_NAME}
Exec={exe} --silent
Terminal=false
X-GNOME-Autostart-enabled=true
"""
        desktop_path.write_text(desktop_content, encoding="utf-8")
    else:
        desktop_path.unlink(missing_ok=True)
    return True


def _startup_folder_path() -> Path:
    """获取当前用户的 Startup 文件夹路径"""
    if platform.system() == "Windows":
        try:
            import winreg

            key_path = (
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders"
            )
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_QUERY_VALUE
            ) as key:
                val, _ = winreg.QueryValueEx(key, "Startup")
                if val:
                    return Path(val)
        except Exception:
            pass
    base = os.environ.get("APPDATA", "")
    return Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def is_auto_start_enabled() -> bool:
    """检查开机自启状态（仅检测注册表 Run 键）"""
    system = platform.system()
    if system == "Windows":
        legacy_source_command = "-m " + "src" + ".main --silent"
        try:
            import winreg

            key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_QUERY_VALUE
            ) as key:
                value, _ = winreg.QueryValueEx(key, APP_NAME)
                if not getattr(sys, "frozen", False) and legacy_source_command in value:
                    with winreg.OpenKey(
                        winreg.HKEY_CURRENT_USER,
                        key_path,
                        0,
                        winreg.KEY_SET_VALUE,
                    ) as write_key:
                        winreg.SetValueEx(
                            write_key,
                            APP_NAME,
                            0,
                            winreg.REG_SZ,
                            value.replace(
                                legacy_source_command, "-m ohmymeme --silent"
                            ),
                        )
                return True
        except (FileNotFoundError, OSError):
            pass
        return False
    elif system == "Darwin":
        plist_path = (
            Path.home() / "Library" / "LaunchAgents" / f"com.{APP_NAME.lower()}.plist"
        )
        return plist_path.exists()
    elif system == "Linux":
        desktop_path = (
            Path.home() / ".config" / "autostart" / f"{APP_NAME.lower()}.desktop"
        )
        return desktop_path.exists()
    return False
