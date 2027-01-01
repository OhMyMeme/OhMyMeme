"""微信表情包导入 - 协调 helper 二进制完成内存取证 + Python 侧 DB 解密/下载/入库

架构：
  Python (本模块) -> subprocess -> wechat_keyfinder (C++ 二进制，内存取证)
  Python -> AES-256-CBC 解密数据库 -> SQLite 查询 -> CDN 下载 -> _do_import 入库

安全：
  - helper 随安装包分发（不再运行时下载），执行前校验 SHA-256（防篡改）
  - 90s 超时
  - 支持 Windows 与 Linux
"""

import contextlib
import ctypes
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import platform
import re
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from ctypes import wintypes as wt
from pathlib import Path
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

_SUPPORTED_PLATFORMS = ("Windows", "Linux")

# helper 二进制完整性校验（重编译 helper 后必须同步更新）
_WECHAT_KEYFINDER_SHA256 = {
    "Windows": "82732c333e929865fcf645bb98b2a59d85f76fdc008547d289a83f7aa01d9b25",
    "Linux": "PLACEHOLDER_UPDATE_ON_RELEASE",
}

_WECHAT_STATE = {
    "status": "idle",
    "progress": 0,
    "message": "",
    "error": "",
    "error_code": "",
    "total": 0,
    "done": 0,
    "imported": 0,
    "failed": 0,
    "rejected": 0,
}

_WECHAT_LOCK = threading.Lock()
_WECHAT_CANCEL = False

_MAX_DOWNLOAD = 20 * 1024 * 1024


def _update_wechat(**kw):
    """更新微信导入进度状态"""
    with _WECHAT_LOCK:
        _WECHAT_STATE.update(**kw)


def get_wechat_progress():
    """返回微信导入进度状态副本"""
    with _WECHAT_LOCK:
        return dict(_WECHAT_STATE)


def cancel_wechat_import():
    """请求取消微信导入"""
    global _WECHAT_CANCEL
    _WECHAT_CANCEL = True


def _check_cancel():
    """是否请求了取消"""
    return _WECHAT_CANCEL


def _reset_state():
    """重置导入状态（调用方需已持有锁或不在锁内）"""
    global _WECHAT_CANCEL
    _WECHAT_CANCEL = False
    _update_wechat(
        status="idle",
        progress=0,
        message="",
        error="",
        error_code="",
        total=0,
        done=0,
        imported=0,
        failed=0,
        rejected=0,
    )


def _binary_name():
    """helper 二进制文件名"""
    if platform.system() == "Windows":
        return "wechat_keyfinder.exe"
    return "wechat_keyfinder"


def _bundled_binary_path():
    """随安装包分发的 helper 路径（PyInstaller onefile 时位于 _MEIPASS）"""
    name = _binary_name()
    base = getattr(sys, "_MEIPASS", None)
    if base:
        candidate = Path(base) / "src" / "wechat_keyfinder" / name
        if candidate.is_file():
            return str(candidate)
    candidate = Path(__file__).resolve().parent / "wechat_keyfinder" / name
    if candidate.is_file():
        return str(candidate)
    return ""


def _offsets_path():
    """offsets.json 配置路径（随包分发，优先取冻结资源目录）"""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        candidate = Path(base) / "config" / "offsets.json"
        if candidate.is_file():
            return candidate
    return Path(__file__).resolve().parent.parent / "config" / "offsets.json"


def _is_frozen():
    """是否为打包产物（发布态）——区分随包哈希校验与开发态本地构建"""
    return bool(getattr(sys, "frozen", False))


_DEV_BUILD_LOCK = threading.Lock()
_DEV_BUILD_DONE = False
# 冷启动首次构建可能较慢，超时仅用于兜底防止无限期挂起（打包态不走此路径）
_DEV_CMAKE_CONFIGURE_TIMEOUT = 300
_DEV_CMAKE_BUILD_TIMEOUT = 900


def _cmake_failure_tail(result):
    """截取 cmake 输出尾部用于告警（失败原因通常只在末尾几行）"""
    text = (result.stderr or "") + (result.stdout or "")
    tail = text.strip()[-300:]
    return f": {tail}" if tail else ""


def _ensure_dev_helper():
    """源码运行时按需构建 helper（打包环境跳过；失败仅告警）

    与 main._ensure_vue_frontend 同思路：开发态缺构建产物时自动补一次，避免
    新克隆仓库执行 python -m src 时微信导入静默不可用。pytest 下跳过，避免
    测试期间触发编译（沿用 hotkey.py 的 PYTEST_CURRENT_TEST 守卫）。
    """
    global _DEV_BUILD_DONE
    current_os = platform.system()
    if _is_frozen() or current_os not in _SUPPORTED_PLATFORMS:
        return
    if "PYTEST_CURRENT_TEST" in os.environ:
        return
    with _DEV_BUILD_LOCK:
        if _DEV_BUILD_DONE:
            return
        _DEV_BUILD_DONE = True
    bin_name = _binary_name()
    src_dir = Path(__file__).resolve().parent / "wechat_keyfinder"
    if (src_dir / bin_name).is_file():
        return
    if not shutil.which("cmake"):
        logger.warning("wechat_keyfinder 缺失且未找到 cmake，微信导入不可用")
        return
    build_dir = Path(__file__).resolve().parent.parent / "build" / "wechat_keyfinder"
    logger.info("wechat_keyfinder 缺失，尝试用 cmake 构建（开发态）...")
    configure_cmd = [
        "cmake",
        "-S",
        str(src_dir),
        "-B",
        str(build_dir),
    ]
    if current_os == "Windows":
        configure_cmd += ["-A", "x64"]
    else:
        configure_cmd += ["-DCMAKE_BUILD_TYPE=Release"]
    configure_cmd += ["-DWKF_ENABLE_TEST_KEY=OFF"]
    try:
        configured = subprocess.run(
            configure_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_DEV_CMAKE_CONFIGURE_TIMEOUT,
        )
        if configured.returncode != 0:
            logger.warning(
                "wechat_keyfinder 配置失败，微信导入不可用%s",
                _cmake_failure_tail(configured),
            )
            return
        built = subprocess.run(
            ["cmake", "--build", str(build_dir), "--config", "Release"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_DEV_CMAKE_BUILD_TIMEOUT,
        )
        if built.returncode != 0:
            logger.warning(
                "wechat_keyfinder 构建失败，微信导入不可用%s",
                _cmake_failure_tail(built),
            )
            return
        # 与 build.py 一致：只认确定的 Release 输出路径，拷回源码目录供后续解析
        produced = build_dir / "Release" / bin_name
        if not produced.is_file():
            produced = build_dir / bin_name
        if not produced.is_file():
            logger.warning("wechat_keyfinder 未产出可执行文件")
            return
        shutil.copy2(produced, src_dir / bin_name)
        logger.info("wechat_keyfinder 构建完成")
    except subprocess.TimeoutExpired as e:
        # TimeoutExpired 非 OSError 子类，须单独捕获：否则会穿透到调用方
        # （ensure_wechat_keyfinder -> 导入流程），变成异常中断而非「不可用」告警
        logger.warning("wechat_keyfinder 构建超时（%ss），微信导入不可用", e.timeout)
    except OSError as e:
        logger.warning("wechat_keyfinder 构建失败: %s", e)


def detect_wechat_keyfinder():
    """检测 helper 二进制路径，不存在返回空串（仅随包内置位置）"""
    return _bundled_binary_path()


def verify_binary_integrity(path):
    """校验二进制 SHA-256；未配置真实哈希默认拒绝（开发用环境变量跳过）

    发布态（sys.frozen）始终严格比对随包注入的哈希。源码运行用的是本地构建
    产物，其哈希与随包固定值必然不同（MSVC 构建非确定性），故开发态不比对
    固定值——该哈希描述的是打包产物，此处的防篡改目标是发布件而非工作副本。
    """
    if not _is_frozen():
        logger.debug("源码运行：跳过 wechat_keyfinder 固定哈希比对")
        return True
    expected = _WECHAT_KEYFINDER_SHA256.get(platform.system(), "")
    if not expected or expected == "PLACEHOLDER_UPDATE_ON_RELEASE":
        if os.environ.get("OHMYMEME_INSECURE_SKIP_HELPER_HASH") == "1":
            logger.warning("跳过 wechat_keyfinder 完整性校验（开发开关）")
            return True
        logger.error("wechat_keyfinder SHA256 未配置，拒绝执行")
        return False
    sha256 = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            sha256.update(chunk)
    actual = sha256.hexdigest()
    if actual != expected:
        logger.error("integrity check failed: expected=%s actual=%s", expected, actual)
        return False
    return True


def ensure_wechat_keyfinder():
    """确保 helper 二进制可用，返回路径或空串（随包内置，校验通过才返回）"""
    _ensure_dev_helper()
    candidate = detect_wechat_keyfinder()
    if candidate and verify_binary_integrity(candidate):
        return candidate
    if candidate:
        logger.error("wechat_keyfinder 完整性校验未通过: %s", candidate)
    else:
        logger.error("wechat_keyfinder 缺失（安装包不完整或平台不支持）")
    return ""


def _xdg_documents_dir(home):
    """读取 Linux user-dirs.dirs 中的 XDG_DOCUMENTS_DIR"""
    cfg_home = os.environ.get("XDG_CONFIG_HOME")
    cfg_dir = Path(cfg_home) if cfg_home else home / ".config"
    user_dirs = cfg_dir / "user-dirs.dirs"
    try:
        text = user_dirs.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith("XDG_DOCUMENTS_DIR="):
            continue
        val = line.split("=", 1)[1].strip()
        if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
            val = val[1:-1]
        if val.startswith("$HOME/"):
            return home / val[6:]
        if val == "$HOME":
            return home
        p = Path(val)
        if p.is_absolute():
            return p
    return None


def _find_wechat_root():
    """自动检测微信文件根目录"""
    current_os = platform.system()
    if current_os == "Windows":
        profile = os.environ.get("USERPROFILE", "")
        if not profile:
            return ""
        v4_candidates = [Path(profile) / "Documents" / "xwechat_files"]
        for extra in _ini_configured_roots():
            if extra not in v4_candidates:
                v4_candidates.append(extra)
        candidates = v4_candidates + [
            Path(profile) / "Documents" / "WeChat Files",
        ]
    elif current_os == "Linux":
        home = Path(os.environ.get("HOME", "") or str(Path.home()))
        candidates = []
        xdg_docs = _xdg_documents_dir(home)
        if xdg_docs:
            candidates.append(xdg_docs / "xwechat_files")
        candidates += [
            home / "Documents" / "xwechat_files",
            home / "文档" / "xwechat_files",
            home / "xwechat_files",
            home / ".var" / "app" / "com.tencent.WeChat" / "xwechat_files",
            home / ".var" / "app" / "com.tencent.WeChat" / "data" / "xwechat_files",
            home
            / ".var"
            / "app"
            / "com.tencent.WeChat"
            / "Documents"
            / "xwechat_files",
        ]
    else:
        return ""
    seen = set()
    existing = []
    for p in candidates:
        key = str(p)
        if key in seen:
            continue
        seen.add(key)
        if p.is_dir():
            existing.append((key, p.name.lower() != "wechat files"))
            if _find_account_dirs(key) and p.name.lower() != "wechat files":
                return key
    for key, is_v4 in existing:
        if _find_account_dirs(key):
            return key
    return existing[0][0] if existing else ""


# 微信「设置 → 文件管理」改到非默认盘时，xwechat 的 ini 配置里存有父目录。
def _ini_configured_roots():
    roots = []
    appdata = os.environ.get("APPDATA", "")
    if not appdata:
        return roots
    cfg_dir = Path(appdata) / "Tencent" / "xwechat" / "config"
    try:
        inis = list(cfg_dir.glob("*.ini"))[:16]
    except OSError:
        return roots
    for ini in inis:
        try:
            raw = ini.read_bytes()
        except OSError:
            continue
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            text = raw.decode("utf-16", errors="ignore")
        else:
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("gb18030", errors="ignore")
        for line in text.splitlines():
            s = line.lstrip("\ufeff").strip().strip('"').strip()
            if s.startswith("MyDocument:"):
                s = s[len("MyDocument:") :].strip()
            if not re.match(r"^[A-Za-z]:[\\/]", s) or len(s) > 220:
                continue
            p = Path(s)
            cand = p if p.name.lower() == "xwechat_files" else p / "xwechat_files"
            if cand not in roots:
                roots.append(cand)
    return roots


def _find_account_dirs(root):
    """查找微信账号目录（wxid_ 开头或含表情库）"""
    accounts = []
    try:
        for entry in os.listdir(root):
            p = os.path.join(root, entry)
            if not os.path.isdir(p):
                continue
            if entry.startswith("wxid_") or _find_emoticon_db(p):
                accounts.append(p)
    except OSError:
        pass
    return accounts


def _find_emoticon_db(account_root):
    """查找表情数据库路径"""
    candidates = [
        os.path.join(account_root, "db_storage", "emoticon", "emoticon.db"),
        os.path.join(account_root, "Msg", "emoticon.db"),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return _find_emoticon_db_wide(account_root)


def _find_emoticon_db_wide(account_root):
    """db_storage 一层内兜底查找 emoticon.db（覆盖布局差异）"""
    storage = os.path.join(account_root, "db_storage")
    p = os.path.join(storage, "emoticon.db")
    if os.path.isfile(p):
        return p
    try:
        entries = os.listdir(storage)
    except OSError:
        return ""
    for entry in entries:
        cand = os.path.join(storage, entry, "emoticon.db")
        if os.path.isfile(cand):
            return cand
    return ""


def _list_account_dbs(account_root):
    """列出账号目录 db_storage 内实际存在的 .db 文件（诊断用，有界）"""
    names = []
    storage = os.path.join(account_root, "db_storage")
    try:
        with os.scandir(storage) as it:
            for entry in it:
                if entry.name.lower().endswith(".db") and entry.is_file():
                    names.append(entry.name)
                elif entry.is_dir():
                    with os.scandir(entry.path) as sub_it:
                        for sub in sub_it:
                            if sub.name.lower().endswith(".db") and sub.is_file():
                                names.append(f"{entry.name}/{sub.name}")
                                break
                if len(names) >= 30:
                    return names
    except OSError:
        pass
    return names


def _is_sqlite_header(path):
    """文件头是否为 SQLite 格式"""
    try:
        with open(path, "rb") as f:
            return f.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


def _inspect_account(account_root):
    """检查单个账号目录，返回 {id, path, status, reason, db_path}"""
    account_id = os.path.basename(account_root)
    db_path = _find_emoticon_db(account_root)
    if not db_path:
        # 无表情库文件（favorite.db 等非表情索引存在与否都不影响）
        # db_files 附带实际存在的库名，供前端在 no_database 时诊断真实布局
        return {
            "id": account_id,
            "path": account_root,
            "status": "resource_unmapped",
            "reason": "sticker_index_missing",
            "db_path": "",
            "db_files": _list_account_dbs(account_root),
        }
    if not _is_sqlite_header(db_path):
        return {
            "id": account_id,
            "path": account_root,
            "status": "encrypted_index",
            "reason": "wechat_index_encrypted",
            "db_path": db_path,
        }
    return {
        "id": account_id,
        "path": account_root,
        "status": "supported",
        "reason": "sticker_index_found",
        "db_path": db_path,
    }


def _run_keyfinder(binary_path, db_path, pid=None):
    """执行 helper 二进制，返回 JSON 结果"""
    config_path = str(_offsets_path())
    cmd = [binary_path, "--config", config_path, "--db-path", db_path]
    if pid:
        cmd += ["--pid", str(pid)]
    kw = {"capture_output": True, "timeout": 90}
    if os.name == "nt" and getattr(sys, "frozen", False):
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        result = subprocess.run(cmd, **kw)
    except FileNotFoundError:
        return {
            "ok": False,
            "reason": "binary_not_found",
            "detail": f"找不到辅助二进制: {binary_path}",
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "reason": "binary_timeout",
            "detail": "辅助二进制执行超时（90s）",
        }
    except OSError as e:
        return {
            "ok": False,
            "reason": "binary_launch_failed",
            "detail": f"启动辅助二进制失败: {e}",
        }
    stdout = result.stdout.decode("utf-8", errors="replace")
    stderr = result.stderr.decode("utf-8", errors="replace")
    if result.returncode != 0:
        try:
            err = json.loads(stdout)
            if isinstance(err, dict) and err.get("ok") is False:
                return err
        except Exception:
            pass
        tail = (stdout or stderr).strip()[-400:]
        return {
            "ok": False,
            "reason": "binary_error",
            "returncode": result.returncode,
            "detail": tail or f"辅助二进制异常退出（code {result.returncode}）",
        }
    try:
        err = json.loads(stdout)
        if isinstance(err, dict):
            return err
        return {
            "ok": False,
            "reason": "parse_error",
            "detail": "二进制输出不是 JSON 对象",
        }
    except Exception as e:
        return {
            "ok": False,
            "reason": "parse_error",
            "detail": str(e) or "二进制输出解析失败",
        }


# ================ 进程内存只读原语与 SQLCipher 密钥校验 ================


def _weixin_pids():
    """只读获取 Weixin.exe 的 PID 列表。"""
    if os.name != "nt":
        return []
    try:
        kw = {}
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            kw["creationflags"] = subprocess.CREATE_NO_WINDOW
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq Weixin.exe", "/FO", "CSV", "/NH"],
            capture_output=True,
            timeout=10,
            **kw,
        ).stdout.decode("utf-8", errors="ignore")
    except Exception:
        return []
    pids = []
    for line in out.splitlines():
        parts = line.split('","')
        if len(parts) > 1 and parts[0].strip('"').lower() == "weixin.exe":
            try:
                pids.append(int(parts[1].strip('"')))
            except ValueError:
                continue
    return pids


class _MemBasicInformation(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_uint64),
        ("AllocationBase", ctypes.c_uint64),
        ("AllocationProtect", wt.DWORD),
        ("_pad1", wt.DWORD),
        ("RegionSize", ctypes.c_uint64),
        ("State", wt.DWORD),
        ("Protect", wt.DWORD),
        ("Type", wt.DWORD),
        ("_pad2", wt.DWORD),
    ]


def _mem_reader():
    """返回配置好签名的 kernel32 句柄与 ctypes 模块（仅 Windows）。"""
    if os.name != "nt":
        raise OSError("仅 Windows 支持进程内存扫描")
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    k32.OpenProcess.restype = wt.HANDLE
    k32.VirtualQueryEx.argtypes = [
        wt.HANDLE,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wt.ULONG,
    ]
    k32.VirtualQueryEx.restype = wt.ULONG
    k32.ReadProcessMemory.argtypes = [
        wt.HANDLE,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    k32.ReadProcessMemory.restype = wt.BOOL
    k32.CloseHandle.argtypes = [wt.HANDLE]
    return k32, ctypes


def _read_mem(h, addr, size, k32, ctypes):
    """读取目标进程一段内存，失败返回空字节串。"""
    buf = ctypes.create_string_buffer(size)
    got = ctypes.c_size_t(0)
    if k32.ReadProcessMemory(h, addr, buf, size, ctypes.byref(got)) and got.value:
        return buf.raw[: got.value]
    return b""


def _iter_region_chunks(
    h, regions, k32, ctypes, chunk_size=16 * 1024 * 1024, deadline=None
):
    """按块迭代给定内存区域并保留重叠尾部，超时即停止。"""
    for base, size in regions:
        off = 0
        carry = b""
        while off < size:
            if deadline and time.monotonic() > deadline:
                return
            length = min(chunk_size, size - off)
            chunk = _read_mem(h, base + off, length, k32, ctypes)
            off += length
            if not chunk:
                carry = b""
                continue
            data = carry + chunk
            dbase = (base + off - len(chunk)) - len(carry)
            yield data, dbase
            carry = data[-256:]


def verify_db_enc_key(enc_key, page1, reserve=80):
    """按 SQLCipher4 规范验证 32 字节 AES 主密钥（mac_key 32B，页码小端）。"""
    if len(enc_key) != 32 or len(page1) < 4096 or page1[:16] == b"SQLite format 3\x00":
        return False
    salt = page1[:16]
    mac_salt = bytes(b ^ 0x3A for b in salt)
    mac_key = hashlib.pbkdf2_hmac("sha512", enc_key, mac_salt, 2, 32)
    body_end = 4096 - reserve + 16
    mac = hmac.new(
        mac_key, page1[16:body_end] + struct.pack("<I", 1), hashlib.sha512
    ).digest()
    stored = page1[4096 - 64 :]
    return hmac.compare_digest(mac, stored)


def _extract_db_key_hex(db_path):
    """通过内置/开发态编译的 C++ helper 获取并校验 32B 数据库密钥。"""
    binary_path = ensure_wechat_keyfinder()
    if not binary_path:
        return ""
    result = _run_keyfinder(binary_path, db_path)
    raw_key = result.get("key", "") if result.get("ok") else ""
    try:
        key = bytes.fromhex(raw_key) if len(raw_key) == 64 else b""
    except ValueError:
        key = b""
    if len(key) != 32:
        return ""
    with open(db_path, "rb") as f:
        page1 = f.read(4096)
    if verify_db_enc_key(key, page1):
        return key.hex()
    derived = hashlib.pbkdf2_hmac("sha512", key, page1[:16], 256000, 32)
    return derived.hex() if verify_db_enc_key(derived, page1) else ""


def _decrypt_page(key, page_data, page_number, page_size=4096):
    """解密单个 4096 字节页，首页替换为 SQLite header"""
    from cryptography.hazmat.backends import default_backend
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    iv = page_data[page_size - 80 : page_size - 64]
    enc_offset = 16 if page_number == 1 else 0
    enc_size = page_size - 80 - enc_offset
    cipher = Cipher(algorithms.AES(key), modes.CBC(iv), backend=default_backend())
    decryptor = cipher.decryptor()
    plain = (
        decryptor.update(page_data[enc_offset : enc_offset + enc_size])
        + decryptor.finalize()
    )
    out = bytearray(page_size)
    if page_number == 1:
        out[:16] = b"SQLite format 3\x00"
        out[16 : 16 + len(plain)] = plain
    else:
        out[: len(plain)] = plain
    return out


_WAL_MAGIC_BE = b"\x37\x7f\x06\x82"
_WAL_MAGIC_LE = b"\x37\x7f\x06\x83"
_MAX_WAL_DB_BYTES = 512 * 1024 * 1024


def _wal_cksum(data, s0, s1, big):
    """按 SQLite WAL 规范计算成对 32 位字的滚动校验和。"""
    words = struct.unpack(("<" if not big else ">") + f"{len(data) // 4}I", data)
    for i in range(0, len(words), 2):
        s0 = (s0 + words[i] + s1) & 0xFFFFFFFF
        s1 = (s1 + words[i + 1] + s0) & 0xFFFFFFFF
    return s0, s1


def _apply_wal(output, key, wal_path, expected_page_size=4096):
    """合并通过滚动 checksum 校验的 WAL 帧（带页界上限与提交截断）。"""
    if isinstance(key, str):
        try:
            key = bytes.fromhex(key)
        except ValueError:
            return 0
    try:
        with open(wal_path, "rb") as f:
            wal = f.read()
    except OSError:
        return 0
    if len(wal) < 32:
        return 0
    if wal[0:4] not in (_WAL_MAGIC_BE, _WAL_MAGIC_LE):
        return 0
    header_page_size = struct.unpack(">I", wal[8:12])[0]
    if header_page_size < 512 or header_page_size > 65536:
        return 0
    if header_page_size != expected_page_size:
        return 0
    page_size = header_page_size
    big = wal[0:4] == _WAL_MAGIC_LE
    hdr_salts = wal[16:24]
    s0, s1 = struct.unpack(">II", wal[24:32])

    # 顺序读取同代且滚动 checksum 连续的完整帧；首个失配/脏帧立即终止恢复
    frames = []
    pos = 32
    while pos + 24 + page_size <= len(wal):
        frame = wal[pos : pos + 24]
        page_data = wal[pos + 24 : pos + 24 + page_size]
        if frame[8:16] != hdr_salts:
            break
        ns0, ns1 = _wal_cksum(frame[:8] + page_data, s0, s1, big)
        if struct.pack(">II", ns0, ns1) != frame[16:24]:
            break
        page_number, db_size = struct.unpack(">II", frame[:8])
        need = (page_number - 1) * page_size + page_size if page_number else 0
        if need <= 0 or need > _MAX_WAL_DB_BYTES:
            break
        s0, s1 = ns0, ns1
        frames.append((page_number, db_size, page_data))
        pos += 24 + page_size

    boundary = None
    for i, (_, ds, _) in enumerate(frames):
        if ds > 0:
            boundary = i
    if boundary is None:
        return 0
    final_pages = frames[boundary][1]

    applied = 0
    for page_number, _db_size, page_data in frames[: boundary + 1]:
        offset = (page_number - 1) * page_size
        need = offset + page_size
        if need > len(output):
            output.extend(b"\x00" * (need - len(output)))
        output[offset : offset + page_size] = _decrypt_page(
            key, page_data, page_number, page_size
        )
        applied += 1
    if final_pages and final_pages * page_size < len(output):
        del output[final_pages * page_size :]
    return applied


def _decrypt_database(db_path, key_hex, merge_wal=True, should_cancel=None):
    """AES-256-CBC 逐页解密并合并 WAL；should_cancel 指定时替代旧全局取消标志。"""
    key = bytes.fromhex(key_hex)
    if len(key) != 32:
        return None
    cancelled = should_cancel if should_cancel is not None else _check_cancel
    page_size = 4096
    try:
        with open(db_path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    if len(data) % page_size != 0:
        return None
    if data[:16] != b"SQLite format 3\x00" and not verify_db_enc_key(
        key, data[:page_size]
    ):
        logger.warning("decrypt database rejected: page 1 HMAC mismatch")
        return None
    output = bytearray()
    for page in range(1, len(data) // page_size + 1):
        if cancelled():
            return None
        output.extend(
            _decrypt_page(
                key, data[(page - 1) * page_size : page * page_size], page, page_size
            )
        )
    if merge_wal and not cancelled():
        _apply_wal(output, key, db_path + "-wal", page_size)
    return output


def _deserialize_conn(raw_bytes):
    """在内存反序列化数据库字节；WAL 已合入字节流，头部模式字节改为传统模式(1)。"""
    buf = bytearray(raw_bytes)
    if len(buf) > 19 and buf[:16] == b"SQLite format 3\x00":
        buf[18] = buf[19] = 1
    conn = sqlite3.connect(":memory:")
    conn.deserialize(bytes(buf))
    conn.row_factory = sqlite3.Row
    return conn


def _query_db_bytes(db_bytes, query_fn):
    """在内存中反序列化数据库字节并查询，不创建临时文件。"""
    conn = _deserialize_conn(db_bytes)
    try:
        return query_fn(conn)
    finally:
        conn.close()


_URL_RE = re.compile(r"https?://[^\s\"'<>\\]+")


def _extract_urls(value):
    if not value:
        return []
    text = (
        value
        if isinstance(value, str)
        else (
            value.decode("utf-8", errors="ignore")
            if isinstance(value, (bytes, bytearray))
            else ""
        )
    )
    urls = []
    for m in _URL_RE.finditer(text):
        u = m.group(0)
        if u not in urls:
            urls.append(u)
    return urls


def _table_exists(conn, name):
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        is not None
    )


def query_emoticon_index(conn):
    """统一查询收藏顺序、自定义顺序与商店套装（返回超集，供新旧两条路径复用）。"""
    if not _table_exists(conn, "kNonStoreEmoticonTable"):
        raise ValueError("emoticon.db 缺少 kNonStoreEmoticonTable 表")
    cols = [r[1] for r in conn.execute("PRAGMA table_info(kNonStoreEmoticonTable)")]
    names = (
        "md5",
        "caption",
        "aes_key",
        "cdn_url",
        "tp_url",
        "encrypt_url",
        "extern_url",
        "thumb_url",
        "type",
    )

    def sticker(r):
        md5 = str(r["md5"] or "").strip().lower()
        if len(md5) != 32:
            return None
        urls = []
        for col in ("cdn_url", "tp_url", "encrypt_url", "extern_url"):
            if col in cols and r[col]:
                for u in _extract_urls(str(r[col])):
                    if u not in urls:
                        urls.append(u)
        cap = (
            r["caption"] if "caption" in cols and isinstance(r["caption"], str) else ""
        )
        return {
            "md5": md5,
            "caption": cap.strip(),
            "aes_key": (r["aes_key"] or "") if "aes_key" in cols else "",
            "urls": urls,
            "url": urls[0] if urls else "",
            "type": r["type"] if "type" in cols else "",
        }

    local_sql = ", ".join(c if c in cols else f"'' AS {c}" for c in names)
    local_rows = conn.execute(
        f"SELECT {local_sql} FROM kNonStoreEmoticonTable ORDER BY rowid ASC"
    ).fetchall()
    ns_map = {}
    for r in local_rows:
        k = str(r["md5"] or "").strip().lower()
        if len(k) == 32:
            ns_map.setdefault(k, r)

    def order_rows(table):
        if not _table_exists(conn, table):
            return []
        out, seen = [], set()
        for (raw_md5,) in conn.execute(
            f"SELECT md5 FROM {table} ORDER BY rowid ASC"
        ).fetchall():
            md5 = str(raw_md5 or "").strip().lower()
            if len(md5) != 32 or md5 in seen:
                continue
            seen.add(md5)
            base = ns_map.get(md5)
            if base is not None:
                out.append(sticker(base))
            else:
                out.append(
                    {
                        "md5": md5,
                        "caption": "",
                        "aes_key": "",
                        "urls": [],
                        "url": "",
                        "type": "",
                    }
                )
        return out

    favorites = order_rows("kFavEmoticonOrderTable")
    custom = order_rows("kCustomEmoticonOrderTable")
    if not favorites and not custom:
        for r in local_rows:
            it = sticker(r)
            if it:
                custom.append(it)

    packs = []
    if _table_exists(conn, "kStoreEmoticonPackageTable"):
        pcols = [
            r[1] for r in conn.execute("PRAGMA table_info(kStoreEmoticonPackageTable)")
        ]
        where = "WHERE COALESCE(remove_time_,0)=0" if "remove_time_" in pcols else ""
        order = "ORDER BY sort_order_ ASC" if "sort_order_" in pcols else ""
        pack_rows = conn.execute(
            f"SELECT package_id_, package_name_ "
            f"FROM kStoreEmoticonPackageTable {where} {order}"
        ).fetchall()
        caps = {}
        if _table_exists(conn, "kStoreEmoticonCaptionsTable"):
            for pid, md5, lang, cap in conn.execute(
                "SELECT package_id_, md5_, language_, caption_ "
                "FROM kStoreEmoticonCaptionsTable"
            ).fetchall():
                if not cap or not str(cap).strip():
                    continue
                score = 2 if lang in ("default", "zh_CN", "zh") else 1
                key = (pid, str(md5).lower())
                if key not in caps or caps[key][0] < score:
                    caps[key] = (score, str(cap))
        files_by_pack = {}
        if _table_exists(conn, "kStoreEmoticonFilesTable"):
            for pid, md5, sort_o, eoff, esz in conn.execute(
                "SELECT package_id_, md5_, sort_order_, emoticon_offset_, "
                "emoticon_size_ FROM kStoreEmoticonFilesTable"
            ).fetchall():
                files_by_pack.setdefault(pid, []).append(
                    {
                        "md5": str(md5 or "").lower(),
                        "sort": sort_o if type(sort_o) is int else 0,
                        "offset": eoff if type(eoff) is int else 0,
                        "size": esz if type(esz) is int else 0,
                    }
                )
        for pr in pack_rows:
            pid = str(pr["package_id_"] or "")
            if not pid:
                continue
            pname = str(pr["package_name_"] or "").strip() or pid
            frows = sorted(
                files_by_pack.get(pid, []), key=lambda x: (x["sort"], x["md5"])
            )
            items = [
                {**fr, "order": idx, "caption": caps.get((pid, fr["md5"]), (0, ""))[1]}
                for idx, fr in enumerate(frows, 1)
            ]
            packs.append(
                {"id": pid, "name": pname, "count": len(items), "items": items}
            )
    return {"favorites": favorites, "custom": custom, "packs": packs}


@contextlib.contextmanager
def connect_wechat_db(db_path, key_hex=None, should_cancel=None):
    """只读打开微信索引数据库；加密库解密后在内存反序列化（含 WAL），不落临时文件。"""
    conn = None
    try:
        if key_hex:
            raw = _decrypt_database(
                db_path, key_hex, merge_wal=True, should_cancel=should_cancel
            )
            if not raw:
                raise ValueError("数据库解密失败或已取消")
            conn = _deserialize_conn(raw)
        else:
            from urllib.parse import quote

            path_str = str(Path(db_path).resolve()).replace("\\", "/")
            uri = "file:" + quote(path_str, safe="/:") + "?mode=ro"
            try:
                conn = sqlite3.connect(uri, uri=True)
                conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
            except sqlite3.Error:
                if conn is not None:
                    conn.close()
                conn = _deserialize_conn(Path(db_path).read_bytes())
        conn.row_factory = sqlite3.Row
        yield conn
    finally:
        if conn is not None:
            conn.close()


def _query_sticker_metadata(db_bytes):
    """旧入口兼容：按非商店表 rowid 返回有原图 URL 的元数据（md5 去重，不混缩略图）。"""

    def query(conn):
        if not _table_exists(conn, "kNonStoreEmoticonTable"):
            return []
        cols = [r[1] for r in conn.execute("PRAGMA table_info(kNonStoreEmoticonTable)")]
        wanted = [
            c
            for c in (
                "md5",
                "caption",
                "aes_key",
                "cdn_url",
                "tp_url",
                "encrypt_url",
                "extern_url",
                "type",
            )
            if c in cols
        ]
        out, seen = [], set()
        for r in conn.execute(
            f"SELECT {', '.join(wanted)} FROM kNonStoreEmoticonTable "
            "ORDER BY rowid ASC"
        ).fetchall():
            md5 = str(r["md5"] or "").strip().lower()
            if len(md5) != 32 or md5 in seen:
                continue
            urls = []
            for col in ("cdn_url", "encrypt_url", "extern_url", "tp_url"):
                if col in cols and r[col]:
                    for u in _extract_urls(str(r[col])):
                        if u not in urls:
                            urls.append(u)
            if not urls:
                continue
            seen.add(md5)
            out.append(
                {
                    "md5": md5,
                    "caption": (
                        (r["caption"] or "").strip()
                        if "caption" in cols and isinstance(r["caption"], str)
                        else ""
                    ),
                    "aes_key": (r["aes_key"] or "") if "aes_key" in cols else "",
                    "urls": urls,
                    "url": urls[0],
                    "type": r["type"] if "type" in cols else "",
                }
            )
        return out

    return _query_db_bytes(db_bytes, query)


def _detect_image_ext(data):
    """通过魔数识别图片扩展名"""
    if data[:4] == b"\x89PNG":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:4] == b"GIF8":
        return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data[:2] == b"BM":
        return ".bmp"
    return ""


_WECHAT_CDN_HOSTS = {"vweixinf.tc.qq.com", "wxapp.tc.qq.com", "mmbiz.qpic.cn"}
_FAKEIP_NET = ipaddress.ip_network("198.18.0.0/15")


def _url_allowed(url):
    """仅允许明确的微信 CDN 主机（防任意 *.tc.qq.com 子域横向跳转）。"""
    try:
        parts = urlparse(url)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or parts.username or parts.password:
        return False
    if port not in (None, 80, 443):
        return False
    return (parts.hostname or "").lower() in _WECHAT_CDN_HOSTS


def _resolve_safe(host):
    """解析主机，拒绝回环/私网/链路本地/保留/未指定地址（防 DNS 投毒 SSRF）。"""
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if (
            ip.is_loopback
            or ip.is_private
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_unspecified
        ):
            return False
    return True


def _resolve_fakeip(host):
    """仅当全部解析结果落在 198.18.0.0/15（代理 fake-ip 保留段）时视为可放行。"""
    try:
        ips = {
            ipaddress.ip_address(i[4][0])
            for i in socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
        }
    except (socket.gaierror, ValueError):
        return False
    return bool(ips) and all(ip in _FAKEIP_NET for ip in ips)


class _WechatRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _url_allowed(newurl):
            return None
        host = (urlparse(newurl).hostname or "").lower()
        if not _resolve_safe(host) and not _resolve_fakeip(host):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _unpad_pkcs7(data):
    if data and 0 < data[-1] <= 16 and len(data) >= data[-1]:
        pad = data[-1]
        if data[-pad:] == bytes([pad]) * pad:
            return data[:-pad]
    return data


def _download_sticker(url, aes_key=None, cancel=None, budget=15):
    """从白名单 CDN 分块下载（逐块查取消与总时限；原生 http 不强行升级 https）。"""
    if not _url_allowed(url):
        return None
    host = (urlparse(url).hostname or "").lower()
    if not _resolve_safe(host) and not _resolve_fakeip(host):
        return None
    deadline = time.monotonic() + budget
    for attempt in range(2):
        if (cancel and cancel()) or time.monotonic() > deadline:
            return None
        try:
            opener = urllib.request.build_opener(_WechatRedirect())
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            buf = bytearray()
            with opener.open(
                req,
                timeout=max(0.5, min(5.0, deadline - time.monotonic())),
            ) as resp:
                read1_fn = getattr(resp, "read1", None)
                use_read1 = callable(read1_fn)
                reader = read1_fn if use_read1 else resp.read
                while True:
                    if (cancel and cancel()) or time.monotonic() > deadline:
                        return None
                    want = min(65536, _MAX_DOWNLOAD + 1 - len(buf))
                    if want <= 0:
                        return None
                    chunk = reader(want)
                    if (cancel and cancel()) or time.monotonic() > deadline:
                        return None
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if len(buf) > _MAX_DOWNLOAD:
                        return None
                    if not use_read1 and len(chunk) < want:
                        break
            data = bytes(buf)
            if not data:
                return None
            if _detect_image_ext(data):
                return data
            if aes_key:
                from cryptography.hazmat.primitives.ciphers import (
                    Cipher,
                    algorithms,
                    modes,
                )

                try:
                    key = bytes.fromhex(aes_key)
                except ValueError:
                    key = b""
                if len(key) == 16 and len(data) % 16 == 0 and data:
                    dec = Cipher(algorithms.AES(key), modes.CBC(key)).decryptor()
                    plain = dec.update(data) + dec.finalize()
                    for cand in (_unpad_pkcs7(plain), plain):
                        if _detect_image_ext(cand):
                            return cand
            return None
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == 1:
                logger.debug("download HTTP %s on %s", e.code, host)
                return None
        except Exception as e:
            if (cancel and cancel()) or attempt == 1 or time.monotonic() > deadline:
                logger.debug("download failed on %s: %s", host, e)
                return None
        if (cancel and cancel()) or time.monotonic() > deadline:
            return None
        for _ in range(4):
            if cancel and cancel():
                return None
            time.sleep(0.05)
    return None


def download_sticker_item(item, cancel=None, budget=25):
    """按候选 URL 回退下载（候选上限与单张总预算封顶），支持取消立即中止。"""
    deadline = time.monotonic() + budget
    urls = list(item.get("urls") or [])[:4]
    if item.get("url") and item["url"] not in urls:
        urls.insert(0, item["url"])
    candidates, seen = [], set()
    for u in urls:
        uu = u
        for variant in (uu, uu.replace("vweixinf.tc.qq.com", "wxapp.tc.qq.com")):
            if variant not in seen and _url_allowed(variant):
                seen.add(variant)
                candidates.append(variant)
    for c_url in candidates[:8]:
        if (cancel and cancel()) or time.monotonic() > deadline:
            return None
        remaining = deadline - time.monotonic()
        if remaining <= 1:
            return None
        data = _download_sticker(
            c_url, item.get("aes_key") or None, cancel=cancel, budget=min(15, remaining)
        )
        if data:
            return data
    return None


def inspect_wechat_environment(user_root=None):
    """检测微信环境，返回状态字典（含账号列表）"""
    if platform.system() not in _SUPPORTED_PLATFORMS:
        return {"status": "unsupported_platform", "reason": "仅支持 Windows 和 Linux"}
    explicit = bool(user_root)
    root = user_root or _find_wechat_root()
    if not root or not os.path.isdir(root):
        if explicit:
            reason = "account_root_missing"
            root_source = "explicit"
        else:
            reason = "default_root_missing"
            root_source = "default"
        return {
            "status": "not_found",
            "reason": reason,
            "root": root or "",
            "root_source": root_source,
            "root_exists": False,
            "account_directory_count": 0,
            "accounts": [],
        }
    root_name = os.path.basename(root)
    if root_name.startswith("wxid_") or _find_emoticon_db(root):
        accounts = [_inspect_account(root)]
    else:
        accounts = []
        for acc in _find_account_dirs(root):
            accounts.append(_inspect_account(acc))
    supported = [a for a in accounts if a["status"] == "supported"]
    encrypted = any(a["status"] == "encrypted_index" for a in accounts)
    if supported:
        status = "supported"
        reason = "sticker_index_found"
    elif encrypted:
        status = "encrypted_index"
        reason = "wechat_index_encrypted"
    elif accounts:
        # 微信 3.x 旧版布局（WeChat Files/<wxid>/Msg/Multi 或 Msg/MicroMsg.db）
        # 的表情库为 Emotion.db，表结构与 4.x 不同，整条链路不支持，明确引导升级
        legacy = any(
            os.path.isdir(os.path.join(a["path"], "Msg", "Multi"))
            or os.path.isfile(os.path.join(a["path"], "Msg", "MicroMsg.db"))
            for a in accounts
        )
        if legacy:
            status = "unsupported_version"
            reason = "wechat_3x_unsupported"
        else:
            status = "no_database"
            reason = "sticker_index_missing"
    else:
        status = "no_accounts"
        reason = "account_root_missing"
    root_source = "explicit" if explicit else "default"
    return {
        "status": status,
        "reason": reason,
        "root": root,
        "root_source": root_source,
        "root_exists": True,
        "account_directory_count": len(accounts),
        "accounts": accounts,
    }


_PROCEEDABLE = ("supported", "encrypted_index")


def _pick_account(env, account_path=None):
    """从环境账号列表中选择目标账号，返回账号 dict 或 None（多账号未指定）"""
    accounts = [a for a in env.get("accounts", []) if a["status"] in _PROCEEDABLE]
    if account_path:
        for a in accounts:
            if a["path"] == account_path or a["id"] == account_path:
                return a
        return None
    if len(accounts) == 1:
        return accounts[0]
    return None


def _load_sticker_metadata(db_path, key):
    """解密 DB 并合并校验后的 WAL 再查询，避免只读到主库旧快照。"""
    main_only = _decrypt_database(db_path, key, merge_wal=False)
    if main_only is None:
        logger.warning("wechat DB decrypt failed (key/format mismatch): %s", db_path)
        return []
    merged = bytearray(main_only)
    _apply_wal(merged, key, db_path + "-wal")
    try:
        meta = _query_sticker_metadata(merged)
        if meta:
            return meta
        return _query_sticker_metadata(main_only)
    except Exception as e:
        logger.warning("wechat DB query failed: %s", e)
        try:
            return _query_sticker_metadata(main_only)
        except Exception:
            return []


def _read_plaintext_metadata(db_path):
    """直接读取明文 SQLite 库并查询表情元数据"""
    try:
        with open(db_path, "rb") as f:
            return _query_sticker_metadata(f.read())
    except Exception as e:
        logger.debug("read plaintext metadata failed: %s", e)
        return []


def _load_metadata_for_account(account):
    """按账号状态加载表情元数据：supported 直读明文，encrypted_index 走密钥+解密"""
    db_path = account.get("db_path", "")
    if not db_path:
        return []
    if account.get("status") == "supported":
        return _read_plaintext_metadata(db_path)
    key_hex = _extract_db_key_hex(db_path)
    if not key_hex:
        return []
    return _load_sticker_metadata(db_path, key_hex)


def _list_stickers_for_account(account):
    """对单个账号列出可导入的表情"""
    metadata = _load_metadata_for_account(account)
    return {
        "status": "supported",
        "total": len(metadata),
        "files": metadata[:50],
        "account": account.get("id", ""),
    }


def list_wechat_stickers(user_root, account_path=None):
    """列出可导入的表情（不实际下载）"""
    env = inspect_wechat_environment(user_root)
    if env.get("status") not in _PROCEEDABLE:
        return env
    account = _pick_account(env, account_path)
    if not account:
        if env.get("account_directory_count", 0) > 1:
            return {
                "status": "multiple_accounts",
                "reason": "检测到多个微信账号，请选择账号",
                "accounts": [a["id"] for a in env.get("accounts", [])],
            }
        return {"status": "no_account", "reason": "未找到可用账号"}
    return _list_stickers_for_account(account)


_WECHAT_ACTIVE = (
    "scanning",
    "extracting_key",
    "decrypting_db",
    "querying",
    "downloading",
    "importing",
)


def start_wechat_import(webui, user_root=None, download=True, account_path=None):
    """后台启动微信表情包导入，已有任务时返回 False"""
    global _WECHAT_CANCEL
    with _WECHAT_LOCK:
        if _WECHAT_STATE["status"] in _WECHAT_ACTIVE:
            return False
        # 持锁内直接重置状态（_reset_state 内部会再取锁，非可重入会死锁）
        _WECHAT_CANCEL = False
        _WECHAT_STATE.update(
            status="scanning",
            progress=0,
            message="",
            error="",
            error_code="",
            total=0,
            done=0,
            imported=0,
            failed=0,
            rejected=0,
        )
    threading.Thread(
        target=_wechat_worker,
        args=(webui, user_root, download, account_path),
        daemon=True,
    ).start()
    return True


def _wechat_worker(webui, user_root, download, account_path):
    """后台：环境检测 -> 密钥提取 -> DB 解密 -> 下载 -> 入库"""
    temp_dir = None
    try:
        _update_wechat(status="scanning", message="正在检测微信环境...")
        if _check_cancel():
            _update_wechat(status="cancelled", message="已取消")
            return
        env = inspect_wechat_environment(user_root)
        if env.get("status") not in _PROCEEDABLE:
            logger.error(
                "wechat import: 环境检测失败 status=%s reason=%s",
                env.get("status"),
                env.get("reason"),
            )
            _update_wechat(
                status="error",
                error_code=env.get("status", "unknown"),
                error=env.get("reason", "微信环境检测失败"),
            )
            return
        account = _pick_account(env, account_path)
        if not account:
            multi = env.get("account_directory_count", 0) > 1
            error_msg = "检测到多个微信账号，请选择账号" if multi else "未找到可用账号"
            logger.error("wechat import: %s", error_msg)
            _update_wechat(
                status="error",
                error_code="multiple_accounts",
                error=error_msg,
            )
            return
        db_path = account["db_path"]
        if not db_path:
            logger.error("wechat import: 未找到表情数据库: %s", account.get("path"))
            _update_wechat(
                status="error",
                error_code="no_database",
                error="未找到表情数据库",
            )
            return
        if account.get("status") == "supported":
            _update_wechat(status="querying", message="正在查询表情元数据...")
            if _check_cancel():
                _update_wechat(status="cancelled", message="已取消")
                return
            metadata = _read_plaintext_metadata(db_path)
        else:
            _update_wechat(status="extracting_key", message="正在提取加密密钥...")
            if _check_cancel():
                _update_wechat(status="cancelled", message="已取消")
                return
            binary_path = ensure_wechat_keyfinder()
            if not binary_path:
                logger.error("wechat import: helper 二进制不可用")
                _update_wechat(
                    status="error",
                    error_code="no_binary",
                    error="helper 二进制不可用（下载失败或平台不支持）",
                )
                return
            result = _run_keyfinder(binary_path, db_path)
            if not result.get("ok"):
                detail = result.get("detail", "")
                rc = result.get("returncode")
                if rc is not None:
                    detail = (
                        f"{detail} (exit code {rc})"
                        if detail
                        else f"辅助二进制退出码 {rc}"
                    )
                _update_wechat(
                    status="error",
                    error_code=result.get("reason", "keyfinder_failed"),
                    error=detail or "密钥提取失败",
                )
                logger.error("wechat import: 密钥提取失败: %s", detail)
                return
            key = result.get("key", "")
            if not key:
                logger.error("wechat import: 无法提取加密密钥")
                _update_wechat(
                    status="error",
                    error_code="no_key",
                    error="无法提取加密密钥（微信版本不兼容或未登录）",
                )
                return
            _update_wechat(status="decrypting_db", message="正在解密数据库...")
            if _check_cancel():
                _update_wechat(status="cancelled", message="已取消")
                return
            _update_wechat(status="querying", message="正在查询表情元数据...")
            if _check_cancel():
                _update_wechat(status="cancelled", message="已取消")
                return
            metadata = _load_sticker_metadata(db_path, key)
        if _check_cancel():
            _update_wechat(status="cancelled", message="已取消")
            return
        if not metadata:
            _update_wechat(
                status="done",
                message="未找到可导入的表情",
                total=0,
                done=0,
            )
            return
        if not download:
            _update_wechat(
                status="done",
                message=f"发现 {len(metadata)} 个表情（仅扫描模式）",
                total=len(metadata),
                done=len(metadata),
            )
            return
        _update_wechat(
            status="downloading",
            message="正在下载表情...",
            total=len(metadata),
            done=0,
        )
        if _check_cancel():
            _update_wechat(status="cancelled", message="已取消")
            return
        temp_dir = tempfile.mkdtemp(prefix="wechat_import_")
        imported_paths = []
        failed = 0
        for done_dl, item in enumerate(metadata, 1):
            if _check_cancel():
                _update_wechat(status="cancelled", message="已取消")
                return
            data = download_sticker_item(item, cancel=_check_cancel)
            if data:
                ext = _detect_image_ext(data) or ".png"
                path = os.path.join(temp_dir, f"{item['md5']}{ext}")
                with open(path, "wb") as f:
                    f.write(data)
                imported_paths.append(path)
            else:
                failed += 1
            _update_wechat(
                progress=int(done_dl / len(metadata) * 100),
                done=done_dl,
                message=f"正在下载: {done_dl}/{len(metadata)}",
            )
        _update_wechat(status="importing", message="正在导入...")
        if _check_cancel():
            _update_wechat(status="cancelled", message="已取消")
            return
        if imported_paths:
            result = webui._do_import(imported_paths)
            imported = len(result.get("ids", []))
            rejected = result.get("rejected", 0)
            if imported:
                try:
                    webui.ensure_import_collection(result.get("ids", []), "微信")
                except Exception as e:
                    logger.error("wechat 自动分组失败: %s", e)
        else:
            imported = 0
            rejected = 0
        msg = f"导入完成，共 {imported} 个表情"
        if failed:
            msg += f"（{failed} 个下载失败）"
        if rejected:
            msg += f"（{rejected} 个被拒绝）"
        _update_wechat(
            status="done",
            message=msg,
            progress=100,
            done=len(metadata),
            imported=imported,
            failed=failed,
            rejected=rejected,
        )
    except Exception as e:
        logger.error("wechat import error: %s", e)
        _update_wechat(status="error", error_code="", error=str(e))
    finally:
        if temp_dir and os.path.isdir(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)
