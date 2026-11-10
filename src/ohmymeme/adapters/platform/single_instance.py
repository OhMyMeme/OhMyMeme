"""跨进程单实例互斥。"""

import logging
import os
import re
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_NAME = "OhMyMeme_SingleInstance"
ERROR_ALREADY_EXISTS = 183

_handles = []
_posix_fds = []


def _windows_mutex_name(name):
    # 互斥体名不能包含反斜杠，其余字符按原样保留以区分测试实例
    return name.replace("\\", "_")


def _acquire_windows(name):
    # Windows 用命名互斥体；句柄必须常驻模块级，避免被回收后互斥失效
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.CreateMutexW(None, False, _windows_mutex_name(name))
    if not handle:
        return True
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return False
    _handles.append(handle)
    return True


def _posix_lock_path(name):
    # 默认实例沿用 ohmymeme-<uid>.lock，其余名称带上名称前缀便于并行测试
    uid = os.getuid() if hasattr(os, "getuid") else 0
    if name == DEFAULT_NAME:
        stem = "ohmymeme"
    else:
        stem = re.sub(r"[^0-9A-Za-z_.-]", "_", name).lower()
    return Path(tempfile.gettempdir()) / f"{stem}-{uid}.lock"


def _acquire_posix(name):
    # POSIX 用 flock 非阻塞独占锁；文件描述符常驻模块级以保持锁定
    import fcntl

    fd = os.open(_posix_lock_path(name), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False
    _posix_fds.append(fd)
    return True


def _acquire(name):
    # 按平台分派互斥实现
    if os.name == "nt":
        return _acquire_windows(name)
    return _acquire_posix(name)


def acquire_single_instance(name=DEFAULT_NAME):
    """已有实例时返回 False；机制自身失败返回 True 以继续启动。"""
    try:
        return _acquire(name)
    except Exception:
        logger.warning("单实例互斥检测失败，继续启动", exc_info=True)
        return True
