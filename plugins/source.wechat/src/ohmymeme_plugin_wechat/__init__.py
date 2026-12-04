"""微信源库解密、helper 协议与 CDN 导入提供方。"""

import base64
import hashlib
import json
import logging
import os
import platform
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import time
from pathlib import Path
from threading import RLock

from ohmymeme_plugin_sdk import TaskCancelled

from .fetch import (
    FetchError,
    FetchPolicy,
    FetchRejected,
    validate_image_bytes,
)

logger = logging.getLogger(__name__)
_FETCH_POLICY = FetchPolicy()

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

_MAX_DOWNLOAD = 20 * 1024 * 1024


class WeChatError(RuntimeError):
    # 对外只暴露插件定义的稳定错误码与无密钥说明。
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def prepare_helper(context):
    # 工具先获取到任务 workspace，再验哈希；不调用宿主专属资源回调。
    settings = context.settings
    expected = settings.get("helper_sha256", "")
    if len(expected) != 64 or any(c not in "0123456789abcdef" for c in expected):
        raise WeChatError(
            "helper_hash_missing",
            "必须配置辅助工具的真实 SHA-256，空值和 PLACEHOLDER 均拒绝",
        )
    context.check_cancelled()
    root = Path(context.workspace) / "helper"
    root.mkdir(exist_ok=True)
    binary = root / "wechat_keyfinder.exe"
    source = settings.get("helper_path", "")
    if source:
        source = context.resolve_path(source, "read")
        if not Path(source).is_file():
            raise WeChatError("no_binary", "所选辅助工具不存在，请重新选择")
        shutil.copyfile(source, binary)
    else:
        # KV 只保存小型已验证工具副本；大文件需显式路径，不借宿主持久目录。
        cached = context.call("storage@1", "get", {"key": "helper-cache-v1"})
        value = cached.get("value") if cached.get("found") else None
        if isinstance(value, dict) and value.get("sha256") == expected:
            try:
                binary.write_bytes(
                    base64.b64decode(value.get("data", ""), validate=True)
                )
            except (ValueError, TypeError):
                binary.unlink(missing_ok=True)
        if not binary.is_file() or not verify_binary_integrity(binary, expected):
            url = settings.get("helper_url", "")
            if not url:
                raise WeChatError(
                    "no_binary", "请显式选择辅助工具，或配置可信 HTTPS 工具下载地址"
                )
            if not url.startswith("https://"):
                raise WeChatError(
                    "helper_url_invalid", "辅助工具下载地址必须使用 HTTPS"
                )
            context.check_cancelled()
            data = _FETCH_POLICY.fetch_bytes(
                url, max_bytes=8 * 1024 * 1024, expected_sha256=expected
            )
            context.check_cancelled()
            binary.write_bytes(data)
            if len(data) <= 512 * 1024 and verify_binary_integrity(binary, expected):
                context.call(
                    "storage@1",
                    "put",
                    {
                        "key": "helper-cache-v1",
                        "value": {
                            "sha256": expected,
                            "data": base64.b64encode(data).decode("ascii"),
                        },
                    },
                )
    if not verify_binary_integrity(binary, expected):
        binary.unlink(missing_ok=True)
        raise WeChatError("helper_hash_mismatch", "辅助工具 SHA-256 不匹配，已拒绝执行")
    resource = context.call("resource@1", "resolve", {"id": "offsets"})
    offsets = root / "offsets.json"
    shutil.copyfile(resource["path"], offsets)
    context.check_cancelled()
    return str(binary), str(offsets)


def verify_binary_integrity(path, expected, allow_missing=False):
    # 不接受开发绕过、空值或占位哈希，工具策略完全归插件。
    if (
        not isinstance(expected, str)
        or len(expected) != 64
        or any(c not in "0123456789abcdef" for c in expected)
    ):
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


def _find_wechat_root():
    """自动检测微信文件根目录"""
    if platform.system() != "Windows":
        return ""
    profile = os.environ.get("USERPROFILE", "")
    if not profile:
        return ""
    candidates = [
        Path(profile) / "Documents" / "xwechat_files",
        Path(profile) / "Documents" / "WeChat Files",
    ]
    for p in candidates:
        if p.is_dir():
            return str(p)
    return ""


def _find_account_dirs(root):
    """查找微信账号目录（wxid_ 开头）"""
    accounts = []
    try:
        for entry in os.listdir(root):
            if entry.startswith("wxid_"):
                p = os.path.join(root, entry)
                if (os.path.isdir(p) and not os.path.islink(p)
                        and Path(p).resolve().is_relative_to(Path(root).resolve())):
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
        if (os.path.isfile(p)
                and Path(p).resolve().is_relative_to(Path(account_root).resolve())):
            return p
    return ""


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
        return {
            "id": account_id,
            "path": account_root,
            "status": "resource_unmapped",
            "reason": "sticker_index_missing",
            "db_path": "",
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


def _helper_result(value):
    # 不信任 helper 的错误字段；密钥仅供本次解密消费。
    reasons = {
        "key_not_found", "wechat_not_running", "process_open_failed",
        "config_invalid", "invalid_key", "invalid_pid", "platform_unsupported",
        "missing_config",
    }
    if value.get("ok") is not True:
        reason = value.get("reason")
        return {
            "ok": False,
            "reason": reason if reason in reasons else "keyfinder_failed",
        }
    key = value.get("key", "")
    if (
        not isinstance(key, str)
        or len(key) != 64
        or any(c not in "0123456789abcdefABCDEF" for c in key)
    ):
        return {"ok": False, "reason": "no_key"}
    return {"ok": True, "key": key.lower()}


def _run_keyfinder(binary_path, db_path, offsets_path, cancelled, pid=None):
    """执行 helper 二进制，返回 JSON 结果"""
    config_path = str(offsets_path)
    cmd = [binary_path, "--config", config_path, "--db-path", db_path, "--no-snapshot"]
    if pid:
        cmd += ["--pid", str(pid)]
    kw = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
    if os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW
    proc = None
    try:
        if cancelled():
            return {"ok": False, "reason": "cancelled"}
        proc = subprocess.Popen(cmd, **kw)
        deadline = time.monotonic() + 90
        while True:
            if cancelled():
                return {"ok": False, "reason": "cancelled", "detail": "已取消"}
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(cmd, 90)
            try:
                stdout, stderr = proc.communicate(timeout=min(0.25, remaining))
                returncode = proc.returncode
                break
            except subprocess.TimeoutExpired:
                continue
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
    finally:
        if proc is not None:
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()
    stdout = stdout.decode("utf-8", errors="replace")
    stderr = stderr.decode("utf-8", errors="replace")
    if returncode != 0:
        try:
            err = json.loads(stdout)
            if isinstance(err, dict) and err.get("ok") is False:
                return _helper_result(err)
        except Exception:
            pass
        return {
            "ok": False,
            "reason": "binary_error",
            "returncode": returncode,
            "detail": f"辅助二进制异常退出（code {returncode}）",
        }
    try:
        err = json.loads(stdout)
        if isinstance(err, dict):
            return _helper_result(err)
        return {
            "ok": False,
            "reason": "parse_error",
            "detail": "二进制输出不是 JSON 对象",
        }
    except Exception:
        return {
            "ok": False,
            "reason": "parse_error",
            "detail": "二进制输出解析失败",
        }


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


def _apply_wal(output, key, wal_path, expected_page_size=4096):
    """将 WAL 帧合并进已解密数据库字节流（校验 magic/页大小 + salt 代际 + 截断）"""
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
    hdr_salt1 = wal[16:20]
    hdr_salt2 = wal[20:24]

    # 先解析所有完整帧，定位最后一个同代提交帧（db_size>0）作为提交边界
    frames = []
    pos = 32  # 跳过 WAL header
    while pos + 24 + page_size <= len(wal):
        frame = wal[pos : pos + 24]
        page_number = struct.unpack(">I", frame[0:4])[0]
        db_size = struct.unpack(">I", frame[4:8])[0]
        same_gen = frame[8:12] == hdr_salt1 and frame[12:16] == hdr_salt2
        frames.append(
            (page_number, db_size, wal[pos + 24 : pos + 24 + page_size], same_gen)
        )
        pos += 24 + page_size

    boundary = None
    for i, (pn, ds, _, same) in enumerate(frames):
        if same and ds > 0:
            boundary = i
    if boundary is None:
        return 0
    final_pages = frames[boundary][1]

    # 仅应用提交边界及之前的同代帧；边界后的未提交帧不应用
    applied = 0
    for i in range(boundary + 1):
        page_number, _db_size, page_data, same_gen = frames[i]
        if not same_gen or page_number == 0:
            continue
        offset = (page_number - 1) * page_size
        need = offset + page_size
        # WAL 帧可能引用超出主文件大小的页（库增长、主文件是 checkpoint 旧快照）
        if need > len(output):
            output.extend(b"\x00" * (need - len(output)))
        output[offset : offset + page_size] = _decrypt_page(
            key, page_data, page_number, page_size
        )
        applied += 1
    # 按提交帧的 db_size 截断（SQLite WAL 恢复会截断到该大小）
    if final_pages and final_pages * page_size < len(output):
        del output[final_pages * page_size :]
    return applied


def _decrypt_database(db_path, key_hex, merge_wal=True, cancelled=lambda: False):
    """AES-256-CBC 逐页解密微信数据库（可选合并 WAL），返回 bytearray"""
    key = bytes.fromhex(key_hex)
    if len(key) != 32:
        return None
    page_size = 4096
    try:
        with open(db_path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    if len(data) % page_size != 0:
        return None
    pages = len(data) // page_size
    output = bytearray()
    for page in range(1, pages + 1):
        if cancelled():
            return None
        page_data = data[(page - 1) * page_size : page * page_size]
        output.extend(_decrypt_page(key, page_data, page, page_size))
    if merge_wal:
        _apply_wal(output, key, db_path + "-wal", page_size)
    return output


def _query_sticker_metadata(db_bytes, temporary=None):
    """从解密后的数据库查询表情元数据"""
    fd, tmp = tempfile.mkstemp(suffix=".db", dir=temporary)
    os.close(fd)
    conn = None
    try:
        with open(tmp, "wb") as f:
            f.write(db_bytes)
        conn = sqlite3.connect(tmp)
        conn.row_factory = sqlite3.Row
        cur = conn.execute(
            "SELECT type, md5, aes_key, cdn_url, encrypt_url, extern_url, extern_md5 "
            "FROM kNonStoreEmoticonTable ORDER BY rowid ASC"
        )
        rows = []
        for r in cur.fetchall():
            md5 = (r["md5"] or "").lower()
            if len(md5) != 32:
                continue
            url = r["cdn_url"] or r["encrypt_url"] or r["extern_url"] or ""
            if not url:
                continue
            rows.append(
                {
                    "md5": md5,
                    "url": url,
                    "aes_key": r["aes_key"] or "",
                }
            )
        return rows
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        try:
            os.unlink(tmp)
        except OSError:
            pass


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


_WECHAT_CDN_HOSTS = {"vweixinf.tc.qq.com", "wxapp.tc.qq.com"}


def _url_allowed(url):
    """校验 URL：仅允许显式批准的微信 CDN 主机（http/https）"""
    try:
        _FETCH_POLICY.prepare(url, _WECHAT_CDN_HOSTS)
    except FetchError:
        return False
    return True


def _resolve_safe(host):
    """解析主机，拒绝回环/私网/链路本地/保留/未指定地址（防 DNS 投毒 SSRF）"""
    try:
        _FETCH_POLICY.prepare("https://" + host + "/", _WECHAT_CDN_HOSTS)
    except FetchError:
        return False
    return True


def _download_sticker(url, aes_key=None, expected_md5=None, log=None):
    """下载单个表情，返回图片字节或 None（校验 CDN 主机防 SSRF）"""
    try:
        data = _FETCH_POLICY.fetch_bytes(
            url,
            headers={"User-Agent": "OhMyMeme"},
            trusted_hosts=_WECHAT_CDN_HOSTS,
            max_bytes=_MAX_DOWNLOAD,
        )
        # 元数据可能带密钥，即使 CDN 返回的是普通图片。
        try:
            validate_image_bytes(data)
        except FetchRejected:
            if not aes_key or len(data) % 16:
                raise

            key = bytes.fromhex(aes_key)
            if len(key) != 16:
                raise
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

            cipher = Cipher(algorithms.AES(key), modes.CBC(key))
            data = cipher.decryptor().update(data)
            validate_image_bytes(data)
        if expected_md5 and hashlib.md5(data).hexdigest() != expected_md5:
            return None
        return data
    except (FetchError, ValueError, TypeError, OSError) as e:
        (log or logger).debug("download failed: %s", e)
        return None


def inspect_wechat_environment(user_root=None):
    """检测微信环境，返回状态字典（含账号列表）"""
    if platform.system() != "Windows":
        return {"status": "unsupported_platform", "reason": "仅支持 Windows"}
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
    if root_name.startswith("wxid_"):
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
            if a["id"] == account_path:
                return a
        return None
    if len(accounts) == 1:
        return accounts[0]
    return None


def _load_sticker_metadata(db_path, key, cancelled=lambda: False, temporary=None):
    """解密 DB 并查询表情元数据，优先主文件（通常已完整），失败/为空时回退 WAL 合并"""
    output = _decrypt_database(db_path, key, merge_wal=False, cancelled=cancelled)
    if output is None:
        return []
    try:
        meta = _query_sticker_metadata(output, temporary)
    except Exception:
        meta = None
    if meta:
        return meta
    # 主文件查询为空 → 复用同一缓冲合并 WAL，避免二次解密
    _apply_wal(output, bytes.fromhex(key), db_path + "-wal")
    try:
        return _query_sticker_metadata(output, temporary)
    except Exception:
        return []


def _read_plaintext_metadata(db_path, temporary=None):
    """直接读取明文 SQLite 库并查询表情元数据"""
    try:
        with open(db_path, "rb") as f:
            return _query_sticker_metadata(f.read(), temporary)
    except Exception as e:
        logger.debug("read plaintext metadata failed: %s", e)
        return []


_WECHAT_ACTIVE = (
    "scanning",
    "extracting_key",
    "decrypting_db",
    "querying",
    "downloading",
    "importing",
)


def _wechat_worker(provider, user_root, download, account_path):
    """后台：环境检测 -> 密钥提取 -> DB 解密 -> 下载 -> 入库"""
    context = provider._context
    _update_wechat = provider._update_wechat
    _check_cancel = provider._check_cancel
    logger = provider._log
    temporary = context.workspace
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
            metadata = _read_plaintext_metadata(db_path, temporary)
        else:
            _update_wechat(status="extracting_key", message="正在提取加密密钥...")
            if _check_cancel():
                _update_wechat(status="cancelled", message="已取消")
                return
            helper = prepare_helper(context)
            if _check_cancel():
                _update_wechat(status="cancelled", message="已取消")
                return
            if not helper:
                logger.error("wechat import: helper 二进制不可用")
                _update_wechat(
                    status="error",
                    error_code="no_binary",
                    error="helper 二进制不可用（下载失败或平台不支持）",
                )
                return
            result = _run_keyfinder(
                helper[0], db_path, helper[1], context.cancelled
            )
            if _check_cancel():
                _update_wechat(status="cancelled", message="已取消")
                return
            if not result.get("ok"):
                # helper stdout/stderr 可能含密钥，只回传稳定错误码和通用提示。
                detail = "辅助工具未能提取密钥，请确认微信已登录且版本受支持"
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
            metadata = _load_sticker_metadata(db_path, key, _check_cancel, temporary)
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
        temp_dir = Path(context.workspace) / "downloads"
        temp_dir.mkdir(exist_ok=True)
        imported_paths = []
        failed = 0
        for i, item in enumerate(metadata):
            if _check_cancel():
                _update_wechat(status="cancelled", message="已取消")
                return
            data = _download_sticker(
                item["url"],
                item.get("aes_key") or None,
                item.get("md5") or None,
                logger,
            )
            if data:
                ext = _detect_image_ext(data) or ".png"
                path = os.path.join(temp_dir, f"{item['md5']}{ext}")
                with open(path, "wb") as f:
                    f.write(data)
                imported_paths.append(path)
            else:
                failed += 1
            pct = int((i + 1) / len(metadata) * 100)
            _update_wechat(
                progress=pct,
                done=i + 1,
                message=f"正在下载: {i + 1}/{len(metadata)}",
            )
        _update_wechat(status="importing", message="正在导入...")
        if _check_cancel():
            _update_wechat(status="cancelled", message="已取消")
            return
        if imported_paths:
            result = provider._submit(imported_paths)
            imported = len(result.get("ids", []))
            rejected = result.get("rejected", 0)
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
    except TaskCancelled:
        _update_wechat(status="cancelled", message="已取消")
        raise
    except WeChatError as error:
        _update_wechat(status="error", error_code=error.code, error=str(error))
    except Exception:
        _update_wechat(
            status="error", error_code="import_failed",
            error="导入失败，请检查所选账号、辅助工具或重试",
        )


class WeChatProvider:

    def __init__(self):
        # 状态与 SDK2 context 仅属于本实例。
        self._state = dict(_WECHAT_STATE)
        self._lock = RLock()
        self._context = None
        self._cancel = False
        self._log = logger

    def register(self, registrar):
        # 入口动作与描述符严格一致。
        registrar.action("inspect", self.inspect)
        registrar.action("pick-path", self.pick_path)
        registrar.action("pick-tool", self.pick_tool)
        registrar.action("save-settings", self.save_settings)
        registrar.action("scan", self.run_scan)
        registrar.action("import", self.run_import)

    def _update_wechat(self, **kw):
        # Redact before retaining or emitting any worker output.
        with self._lock:
            self._state.update(kw)
            snapshot = dict(self._state)
        if self._context:
            self._context.report(snapshot)

    def get_progress(self):
        # Return a snapshot of this instance only.
        with self._lock:
            return dict(self._state)

    def stop(self):
        # The bounded helper loop observes the same cancellation flag.
        self._cancel = True

    def _check_cancel(self):
        # Coordinator cancellation and provider cancellation share one worker.
        if self._context:
            self._context.check_cancelled()
        if self._cancel:
            raise TaskCancelled("已取消")
        return False

    def _reset_state(self):
        # Reset only after the previous host operation has drained.
        self._cancel = False
        self._state = dict(_WECHAT_STATE)

    def inspect(self, context, arguments):
        # 检测只读来源，不启动 helper，不联网。
        grant = context.settings.get("user_root", "")
        if not grant:
            raise ValueError("migration_required: 请重新选择微信目录")
        return inspect_wechat_environment(context.resolve_path(grant, "read"))

    def pick_path(self, context, arguments):
        # 只有路径选择在宿主执行，账号校验和旧字段含义归插件。
        result = context.call("dialog@1", "pick_path", {
            "kind": "directory", "mode": "read", "setting": "user_root"})
        paths = result.get("grants", [])
        if not paths:
            return {"cancelled": True}
        grant = paths[0]["grant_id"]
        path = context.resolve_path(grant, "read")
        context.call("config@1", "patch", {"patch": {"user_root": grant}})
        return {"grant_id": grant, "display_path": paths[0]["display_path"],
                "environment": inspect_wechat_environment(path)}

    def pick_tool(self, context, arguments):
        # 显式选择不等于受信任，执行前仍须匹配用户确认的 SHA-256。
        result = context.call("dialog@1", "pick_path", {
            "kind": "file", "mode": "read", "setting": "helper_path"})
        paths = result.get("grants", [])
        if not paths:
            return {"cancelled": True}
        grant = paths[0]["grant_id"]
        context.resolve_path(grant, "read")
        context.call("config@1", "patch", {"patch": {"helper_path": grant}})
        return {"grant_id": grant, "display_path": paths[0]["display_path"]}

    def save_settings(self, context, arguments):
        # config 服务按本插件 schema 校验和持久化。
        return context.call("config@1", "patch", {"patch": arguments})

    def _submit(self, paths):
        # 永不向图库传来源文件或持久 helper 路径。
        root = Path(self._context.workspace).resolve()
        items = [
            {
                "path": Path(path).resolve().relative_to(root).as_posix(),
                "original_name": Path(path).name,
            }
            for path in paths
        ]
        result = self._context.call(
            "library.import@1", "import_batch", {"items": items}
        )
        if (
            type(result) is not dict
            or type(result.get("imported_ids")) is not list
            or any(type(value) is not int for value in result["imported_ids"])
            or type(result.get("rejected")) is not int
            or result["rejected"] < 0
        ):
            raise WeChatError("invalid_import_result", "图库返回无效结果")
        return {"ids": result["imported_ids"], "rejected": result["rejected"]}

    def run_scan(self, context, arguments):
        # 扫描也可能启动原生 helper，必须作为可取消任务执行。
        return self._run(context, arguments, False)

    def run_import(self, context, arguments):
        # helper 与 HTTP 完全排空后才允许执行器回收 workspace。
        return self._run(context, arguments, True)

    def _run(self, context, arguments, download):
        # 上次任务终止后重置状态，不保存提取出的密钥。
        context.check_cancelled()
        self._context = context
        try:
            self._reset_state()
            _wechat_worker(
                self,
                context.resolve_path(context.settings.get("user_root", ""), "read"),
                download,
                arguments.get("account_path", ""),
            )
            context.check_cancelled()
            return self.get_progress()
        finally:
            self._context = None


def create_plugin():
    # Exact official entry point; no host integration is imported here.
    return WeChatProvider()
