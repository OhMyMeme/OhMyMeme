"""Windows 文件选择使用独立 STA 线程，不经过 WinForms Invoke。"""

import ctypes
import logging
import ntpath
import re
import threading
from ctypes import wintypes

logger = logging.getLogger(__name__)


class _OpenFileName(ctypes.Structure):
    _fields_ = (
        ("lStructSize", wintypes.DWORD),
        ("hwndOwner", wintypes.HWND),
        ("hInstance", wintypes.HINSTANCE),
        ("lpstrFilter", wintypes.LPCWSTR),
        ("lpstrCustomFilter", wintypes.LPWSTR),
        ("nMaxCustFilter", wintypes.DWORD),
        ("nFilterIndex", wintypes.DWORD),
        ("lpstrFile", ctypes.c_void_p),
        ("nMaxFile", wintypes.DWORD),
        ("lpstrFileTitle", wintypes.LPWSTR),
        ("nMaxFileTitle", wintypes.DWORD),
        ("lpstrInitialDir", wintypes.LPCWSTR),
        ("lpstrTitle", wintypes.LPCWSTR),
        ("Flags", wintypes.DWORD),
        ("nFileOffset", wintypes.WORD),
        ("nFileExtension", wintypes.WORD),
        ("lpstrDefExt", wintypes.LPCWSTR),
        ("lCustData", wintypes.LPARAM),
        ("lpfnHook", ctypes.c_void_p),
        ("lpTemplateName", wintypes.LPCWSTR),
        ("pvReserved", ctypes.c_void_p),
        ("dwReserved", wintypes.DWORD),
        ("FlagsEx", wintypes.DWORD),
    )


class _BrowseInfo(ctypes.Structure):
    _fields_ = (
        ("hwndOwner", wintypes.HWND),
        ("pidlRoot", ctypes.c_void_p),
        ("pszDisplayName", wintypes.LPWSTR),
        ("lpszTitle", wintypes.LPCWSTR),
        ("ulFlags", wintypes.UINT),
        ("lpfn", ctypes.c_void_p),
        ("lParam", wintypes.LPARAM),
        ("iImage", ctypes.c_int),
    )


def _run_sta(operation):
    # COM 只在对话框线程初始化，成功初始化后必须在同一线程释放。
    result = None
    error = None

    def run():
        nonlocal result, error
        try:
            ole32 = ctypes.WinDLL("ole32")
            ole32.CoInitializeEx.argtypes = (ctypes.c_void_p, wintypes.DWORD)
            ole32.CoInitializeEx.restype = wintypes.LONG
            status = ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
            if status < 0:
                raise OSError(f"CoInitializeEx failed (0x{status & 0xffffffff:08x})")
            try:
                result = operation(ole32)
            finally:
                ole32.CoUninitialize.argtypes = ()
                ole32.CoUninitialize.restype = None
                ole32.CoUninitialize()
        except Exception as exc:
            error = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join()
    if error is not None:
        raise error
    return result


def _windows_filter(file_types):
    # pywebview 的每个过滤项转换成 Win32 要求的说明/通配符对。
    pairs = []
    for item in file_types:
        match = re.fullmatch(r"\s*(.*?)\s*\(([^)]*)\)\s*", item)
        label, pattern = match.groups() if match else ("文件", item)
        pairs.extend((f"{label} ({pattern})", pattern))
    return "\0".join(pairs or ("所有文件 (*.*)", "*.*")) + "\0\0"


def _pick_file(kind, hwnd, directory, multiple, filename, file_types):
    # OPEN 与 SAVE 共享 OPENFILENAME，只有 OPEN 支持多选。
    comdlg32 = ctypes.WinDLL("comdlg32", use_last_error=True)
    is_open = kind == "open"
    call = comdlg32.GetOpenFileNameW if is_open else comdlg32.GetSaveFileNameW
    call.argtypes = (ctypes.POINTER(_OpenFileName),)
    call.restype = wintypes.BOOL
    extended_error = comdlg32.CommDlgExtendedError
    extended_error.argtypes = ()
    extended_error.restype = wintypes.DWORD
    extension = re.search(r"\*\.(\w+)", " ".join(file_types))
    # EXPLORER | PATHMUSTEXIST | NOCHANGEDIR
    flags = 0x00080000 | 0x00000800 | 0x00000008
    if is_open:
        flags |= 0x00001000  # FILEMUSTEXIST
        if multiple:
            flags |= 0x00000200  # ALLOWMULTISELECT
    else:
        flags |= 0x00000002  # OVERWRITEPROMPT
    for capacity in (32768, 131072, 524288, 1048576):
        buffer = ctypes.create_unicode_buffer(capacity)
        if filename:
            buffer.value = filename
        info = _OpenFileName()
        info.lStructSize = ctypes.sizeof(info)
        info.hwndOwner = hwnd
        info.lpstrFilter = _windows_filter(file_types)
        info.nFilterIndex = 1
        info.lpstrFile = ctypes.addressof(buffer)
        info.nMaxFile = capacity
        info.lpstrInitialDir = directory or None
        info.Flags = flags
        if not is_open and extension:
            info.lpstrDefExt = extension.group(1)
        if call(ctypes.byref(info)):
            parts = buffer[:].partition("\0\0")[0].split("\0")
            if is_open and multiple and len(parts) > 1:
                return tuple(ntpath.join(parts[0], name) for name in parts[1:])
            return (parts[0],) if parts[0] else None
        error = extended_error()
        if error != 0x3003:  # FNERR_BUFFERTOOSMALL
            break
    if error:
        raise OSError(f"CommDlgExtendedError=0x{error:04x}")
    return None


def _pick_folder(ole32, hwnd, directory):
    # Shell 目录选择器返回 PIDL，由调用方释放。
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.SHBrowseForFolderW.argtypes = (ctypes.POINTER(_BrowseInfo),)
    shell32.SHBrowseForFolderW.restype = ctypes.c_void_p
    ole32.CoTaskMemFree.argtypes = (ctypes.c_void_p,)
    ole32.CoTaskMemFree.restype = None
    name = ctypes.create_unicode_buffer(260)
    info = _BrowseInfo()
    info.hwndOwner = hwnd
    info.pszDisplayName = ctypes.cast(name, wintypes.LPWSTR)
    info.lpszTitle = "选择文件夹"
    info.ulFlags = 0x1 | 0x40 | 0x10  # RETURNONLYFSDIRS | NEWDIALOGSTYLE | EDITBOX
    if directory:
        send = ctypes.WinDLL("user32").SendMessageW
        send.argtypes = (
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPCWSTR,
        )
        send.restype = wintypes.LPARAM
        callback_type = ctypes.WINFUNCTYPE(
            ctypes.c_int, wintypes.HWND, wintypes.UINT, wintypes.LPARAM, wintypes.LPARAM
        )

        @callback_type
        def select_initial(dialog, message, _parameter, _data):
            if message == 1:  # BFFM_INITIALIZED
                send(dialog, 0x0467, 1, directory)  # BFFM_SETSELECTIONW
            return 0

        info.lpfn = ctypes.cast(select_initial, ctypes.c_void_p).value
    pidl = shell32.SHBrowseForFolderW(ctypes.byref(info))
    if not pidl:
        return None
    try:
        path = ctypes.create_unicode_buffer(32768)
        get_long_path = getattr(shell32, "SHGetPathFromIDListEx", None)
        if get_long_path is not None:
            get_long_path.argtypes = (
                ctypes.c_void_p,
                wintypes.LPWSTR,
                wintypes.DWORD,
                wintypes.DWORD,
            )
            get_long_path.restype = wintypes.BOOL
            ok = get_long_path(pidl, path, len(path), 0)
        else:
            get_path = shell32.SHGetPathFromIDListW
            get_path.argtypes = (ctypes.c_void_p, wintypes.LPWSTR)
            get_path.restype = wintypes.BOOL
            ok = get_path(pidl, path)
        return (path.value,) if ok and path.value else None
    finally:
        ole32.CoTaskMemFree(pidl)


def windows_file_dialog(kind, hwnd, directory, multiple, filename, file_types):
    """在 STA 中显示 Win32 选择器。"""
    if kind == "folder":
        return _run_sta(lambda ole32: _pick_folder(ole32, hwnd, directory))
    return _run_sta(
        lambda _ole32: _pick_file(kind, hwnd, directory, multiple, filename, file_types)
    )
