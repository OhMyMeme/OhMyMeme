"""微信 4.x 收藏与商店套装提取器（接入统一提取流）。

本地文件 AES-128-CBC（key=IV=md5(f"{seed}{wxid}EMOTICON") 解码前 16B）
与容器格式参考开源项目（MIT License）：
  - CN-Grace/Wechat-Emoticon-Parser（v4.0-plus），Copyright (c) 2026 CN-Grace
    https://github.com/Zoeicx/Wechat-Emoticon-Parser/tree/v4.0-plus
  - YokiMango/wechat-sticker-exporter（收藏顺序 JOIN，MIT）

本模块不修改微信文件，密钥与 seed 仅在内存使用，数据库索引在内存反序列化查询。
"""

import hashlib
import logging
import os
import re
import stat
import struct
import threading
import time
from pathlib import Path

from . import wechat_probe

logger = logging.getLogger(__name__)

_MAGICS4 = (b"\x89PNG", b"GIF8", b"\xff\xd8\xff", b"wxgf", b"RIFF")
_SEED_RE = re.compile(rb"(?<![0-9])(\d{8,12})(?![0-9])")
_MACHINE_RE = re.compile(r"^[0-9a-fA-F]{16,}$")

_CACHE_LOCK = threading.Lock()
_CACHE_TTL = 600
_OVERVIEW_CACHE = {}
_LOCAL_KEY_CACHE = {}
_ACCOUNT_LOCKS = {}


class WeChatSourceError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def clean_caption(text):
    """只过滤控制字符、空串与纯哈希串；路径字符由导出器统一处理。"""
    if not isinstance(text, str):
        return ""
    text = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", text).split()).strip(" .")
    if not text or _MACHINE_RE.fullmatch(text):
        return ""
    return text[:64].rstrip(" .")


def _db_mtime_token(db_path):
    try:
        st = os.stat(db_path)
        try:
            wst = os.stat(db_path + "-wal")
            return (st.st_mtime_ns, st.st_size, wst.st_mtime_ns, wst.st_size)
        except OSError:
            return (st.st_mtime_ns, st.st_size, 0, 0)
    except OSError:
        return (0, 0, 0, 0)


def _pick_or_raise(account_path="", user_root=""):
    inspect_root = account_path or user_root or None
    env = wechat_probe.inspect_wechat_environment(inspect_root)
    if env.get("status") not in wechat_probe._PROCEEDABLE:
        msg = {
            "unsupported_platform": "当前平台不支持微信提取",
            "unsupported_version": "检测到微信 3.x 目录，支持微信 4.x",
            "not_found": "未找到微信数据目录（xwechat_files），请登录或手动选择",
        }.get(env.get("status"), "未找到可用表情库（请打开一次电脑微信表情面板）")
        raise WeChatSourceError(env.get("status", "not_found"), msg)
    account = wechat_probe._pick_account(env, account_path or None)
    if not account or not account.get("db_path"):
        raise WeChatSourceError(
            "account_required", "未找到唯一可用微信账号，请手动指定账号目录"
        )
    return account


def _key_hex_for(db_path):
    """提取并校验数据库密钥，失败抛出 key_not_found。"""
    key_hex = wechat_probe._extract_db_key_hex(db_path)
    if not key_hex:
        msg = (
            "无法获取微信表情数据库密钥：请确认微信已登录、在电脑端打开过一次表情面板，"
            "并保持 OhMyMeme 与微信权限级别一致"
        )
        if os.name != "nt":
            msg += "（Linux 请检查 kernel.yama.ptrace_scope 内存访问限制）"
        raise WeChatSourceError("key_not_found", msg)
    return key_hex


def load_wechat_metadata(
    account_path="", user_root="", force=False, should_cancel=None
):
    """读取元数据（缓存带 mtime 令牌与账号级单飞锁；密钥与 SQL 在全局锁外执行）。"""
    account = _pick_or_raise(account_path, user_root)
    db_path = account["db_path"]
    account_key = os.path.normcase(account["path"])
    cache_key = (account_key, _db_mtime_token(db_path))
    now = time.monotonic()
    with _CACHE_LOCK:
        hit = _OVERVIEW_CACHE.get(cache_key)
        if not force and hit and now - hit[0] < _CACHE_TTL:
            return hit[1], account
        acc_lock = _ACCOUNT_LOCKS.setdefault(account_key, threading.Lock())
    with acc_lock:
        now = time.monotonic()
        with _CACHE_LOCK:
            hit = _OVERVIEW_CACHE.get(cache_key)
            if not force and hit and now - hit[0] < _CACHE_TTL:
                return hit[1], account
        key_hex = (
            None if account.get("status") == "supported" else _key_hex_for(db_path)
        )
        try:
            with wechat_probe.connect_wechat_db(
                db_path, key_hex, should_cancel
            ) as conn:
                data = wechat_probe.query_emoticon_index(conn)
        except ValueError as e:
            if should_cancel and should_cancel():
                raise WeChatSourceError("cancelled", "已取消") from e
            raise WeChatSourceError("decrypt_failed", f"表情数据库读取失败：{e}") from e
        except Exception as e:
            raise WeChatSourceError("query_failed", f"查询表情库失败：{e}") from e
        with _CACHE_LOCK:
            if len(_OVERVIEW_CACHE) >= 8:
                _OVERVIEW_CACHE.pop(next(iter(_OVERVIEW_CACHE)))
            _OVERVIEW_CACHE[cache_key] = (time.monotonic(), data)
        return data, account


def get_wechat_overview(user_root="", account_path="", force=False):
    """供设置页展示账号、收藏数量与商店套装列表。"""
    try:
        data, account = load_wechat_metadata(
            account_path=account_path, user_root=user_root, force=force
        )
    except WeChatSourceError as e:
        return {"ok": False, "error_code": e.code, "error": e.message, "packs": []}
    except Exception as e:
        logger.exception("wechat overview failed")
        return {
            "ok": False,
            "error_code": "overview_failed",
            "error": str(e),
            "packs": [],
        }
    env = wechat_probe.inspect_wechat_environment(
        user_root or str(Path(account["path"]).parent)
    )
    return {
        "ok": True,
        "account": {"id": account["id"], "path": account["path"]},
        "accounts": [
            {"id": a["id"], "path": a["path"], "status": a["status"]}
            for a in env.get("accounts", [])
            if a.get("status") in wechat_probe._PROCEEDABLE
        ],
        "favorites": len(data["favorites"]),
        "custom": len(data["custom"]),
        "packs": [
            {
                "id": p["id"],
                "name": p["name"],
                "count": p["count"],
                "cached": _find_store_container(account["path"], p["id"]) is not None,
            }
            for p in data["packs"]
        ],
    }


def account_wxid(account_path, override=""):
    if override and str(override).strip():
        return str(override).strip()
    return re.sub(
        r"_[0-9a-fA-F]{4}$", "", os.path.basename(os.path.normpath(account_path))
    )


def derive_emoticon_key(seed, wxid):
    digest = hashlib.md5(f"{seed}{wxid}EMOTICON".encode("utf-8")).hexdigest()
    return bytes.fromhex(digest)[:16]


def _aes_cbc(key, data):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    dec = Cipher(algorithms.AES(key), modes.CBC(key)).decryptor()
    return dec.update(data) + dec.finalize()


def decrypt_local_bytes(blob, key16):
    """本地文件 AES-128-CBC（key=IV）+ 严格 PKCS7 去填充，失败返回 None。"""
    if not blob or len(blob) % 16 != 0:
        return None
    plain = _aes_cbc(key16, blob)
    pad = plain[-1]
    return (
        plain[:-pad] if 0 < pad <= 16 and plain[-pad:] == bytes([pad]) * pad else None
    )


def _iter_cache_files(root):
    """安全遍历缓存目录产出 (常规文件 Path, 大小)，目录/文件锁错与消失均忽略。"""
    root = Path(root)
    if not root.is_dir():
        return
    for current, dirs, names in os.walk(
        root, onerror=lambda _e: None, followlinks=False
    ):
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(current, d))]
        for name in names:
            p = Path(current) / name
            try:
                st = p.lstat()
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                yield p, st.st_size


def _sample_persist_heads(account_path):
    persist = Path(account_path) / "business" / "emoticon" / "Persist"
    files = sorted(
        ((size, p) for p, size in _iter_cache_files(persist) if size >= 32),
        key=lambda item: item[0],
    )
    heads = []
    for _, p in files:
        try:
            with open(p, "rb") as f:
                head = f.read(32)
        except OSError:
            continue
        if len(head) == 32:
            heads.append(head)
        if len(heads) >= 3:
            break
    return heads


def _valid_local_key(key16, samples):
    hits = 0
    for block in samples:
        if len(block) >= 16 and _aes_cbc(key16, block[:16])[:4] in _MAGICS4:
            hits += 1
    return hits >= 1


def find_local_emoticon_key(
    account_path, seed_override="", wxid_override="", budget_sec=15, should_cancel=None
):
    """只读扫描本地表情文件密钥（仅缓存校验通过的正结果密钥；仅 Windows 进程扫描）。"""
    samples = _sample_persist_heads(account_path)
    if not samples:
        return None
    wxid = account_wxid(account_path, wxid_override)
    ck = (os.path.normcase(account_path), wxid)
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _LOCAL_KEY_CACHE.get(ck)
        if cached and cached[0] and now < cached[1]:
            if _valid_local_key(cached[0], samples):
                return cached[0]

    def try_seed(s):
        k = derive_emoticon_key(str(s).strip(), wxid)
        return k if _valid_local_key(k, samples) else None

    found = None
    if seed_override and str(seed_override).strip().isdecimal():
        found = try_seed(seed_override)
    elif os.name == "nt":
        import ctypes

        deadline = time.monotonic() + budget_sec
        k32, _ = wechat_probe._mem_reader()
        seen = set()
        for pid in wechat_probe._weixin_pids():
            handle = k32.OpenProcess(0x0400 | 0x0010, False, pid)
            if not handle:
                continue
            try:
                mbi = wechat_probe._MemBasicInformation()
                addr, regions = 0x10000, []
                while addr < 0x7FFFFFFFFFFF and time.monotonic() < deadline:
                    if not k32.VirtualQueryEx(
                        handle, addr, ctypes.byref(mbi), ctypes.sizeof(mbi)
                    ):
                        break
                    nxt = mbi.BaseAddress + mbi.RegionSize
                    if nxt <= addr:
                        break
                    addr = nxt
                    if (
                        mbi.State == 0x1000
                        and mbi.Type == 0x20000
                        and mbi.Protect in (4, 8, 64)
                        and 0 < mbi.RegionSize <= 200 * 1024 * 1024
                    ):
                        regions.append((mbi.BaseAddress, mbi.RegionSize))
                for data, _ in wechat_probe._iter_region_chunks(
                    handle, regions, k32, ctypes, deadline=deadline
                ):
                    if should_cancel and should_cancel():
                        break
                    for idx, m in enumerate(_SEED_RE.finditer(data)):
                        if idx % 256 == 0 and (
                            time.monotonic() > deadline
                            or (should_cancel and should_cancel())
                        ):
                            break
                        val = int(m.group(1))
                        if not (100_000_000 < val < 4_000_000_000) or val in seen:
                            continue
                        seen.add(val)
                        found = try_seed(val)
                        if found:
                            break
                    if found or time.monotonic() > deadline:
                        break
            finally:
                k32.CloseHandle(handle)
            if found:
                break

    if found is not None:
        with _CACHE_LOCK:
            _LOCAL_KEY_CACHE[ck] = (found, time.monotonic() + _CACHE_TTL)
    return found


def _png_end(data, start):
    pos, n = start + 8, len(data)
    while pos + 8 <= n:
        ln = struct.unpack(">I", data[pos : pos + 4])[0]
        typ = data[pos + 4 : pos + 8]
        if pos + 8 + ln + 4 > n:
            return None
        if typ == b"IEND":
            return pos + 8 + ln + 4
        pos += 8 + ln + 4
    return None


def _gif_end(data, start):
    pos, n = start + 6, len(data)
    if pos + 7 > n:
        return None
    flags = data[pos + 4]
    pos += 7
    if flags & 0x80:
        pos += 3 * (2 ** ((flags & 7) + 1))
    while pos < n:
        b = data[pos]
        if b == 0x3B:
            return pos + 1
        if b == 0x21:
            pos += 2
        elif b == 0x2C:
            pos += 10
            if pos <= n and data[pos - 1] & 0x80:
                pos += 3 * (2 ** ((data[pos - 1] & 7) + 1))
            if pos >= n:
                return None
            pos += 1
        else:
            return None
        while pos < n:
            sz = data[pos]
            pos += 1
            if sz == 0:
                break
            pos += sz
        if pos > n:
            return None
    return None


def _jpeg_end(data, start):
    pos, n = start + 2, len(data)
    no_len = {0x01, *range(0xD0, 0xD8)}
    while pos + 2 <= n:
        if data[pos] != 0xFF or data[pos + 1] == 0x00:
            pos += 1 if data[pos] != 0xFF else 2
            continue
        marker = data[pos + 1]
        if marker == 0xD9:
            return pos + 2
        if marker in no_len:
            pos += 2
            continue
        if pos + 4 > n:
            return None
        seg_len = struct.unpack(">H", data[pos + 2 : pos + 4])[0]
        if seg_len < 2 or pos + 2 + seg_len > n:
            return None
        pos += 2 + seg_len
    return None


def split_container(data, budget_sec=5.0, max_candidates=5000):
    """流式解析 PNG/GIF/JPEG 边界；带时间预算与候选上限，避免畸形容器 O(n²) 卡死。"""
    parts, i, n = [], 0, len(data)
    deadline = time.monotonic() + budget_sec
    candidates = 0
    while i < n - 8 and candidates < max_candidates:
        end, step = None, 1
        if data[i : i + 8] == b"\x89PNG\r\n\x1a\n":
            candidates, step = candidates + 1, 8
            end = _png_end(data, i)
        elif data[i : i + 6] in (b"GIF87a", b"GIF89a"):
            candidates, step = candidates + 1, 6
            end = _gif_end(data, i)
        elif data[i : i + 2] == b"\xff\xd8":
            candidates += 1
            end = _jpeg_end(data, i)
        if candidates and candidates % 8 == 0 and time.monotonic() > deadline:
            break
        if end is not None and end - i >= 16:
            parts.append(data[i:end])
            i = end
        else:
            i += step
    return parts


def _remarks_for(options):
    raw = options.get("remarks")
    if isinstance(raw, str):
        out = {}
        for line in raw.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                out[k.strip().lower()] = v.strip()
        raw = out
    if not isinstance(raw, dict):
        return {}
    return {
        str(k).strip().lower(): str(v).strip() for k, v in raw.items() if str(v).strip()
    }


def _inside_root(path, root):
    """非符号链接且解析后仍位于指定根目录内。"""
    try:
        return not path.is_symlink() and path.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


def _local_plain(path, key16):
    if key16 is None or path.is_symlink():
        return None
    try:
        with open(path, "rb") as f:
            raw = f.read(16 * 1024 * 1024 + 1)
        if len(raw) > 16 * 1024 * 1024:
            return None
        plain = decrypt_local_bytes(raw, key16)
        if plain and wechat_probe._detect_image_ext(plain):
            return plain
    except OSError:
        pass
    return None


def _fetch_fav_job(it, name, lp, key16, allow_net, cancel):
    blob = _local_plain(lp, key16) if lp is not None and key16 else None
    if blob is None and allow_net and it.get("urls"):
        blob = wechat_probe.download_sticker_item(
            {"url": it["urls"][0], "urls": it["urls"], "aes_key": it.get("aes_key")},
            cancel=cancel,
        )
    return it, name, blob


def iter_wechat_favorites(context, skip_total=False, fav_pack_name="微信收藏"):
    """提取收藏（可选自定义）：本地图 + CDN 并发下载（默认 12 路，有界流式产出）。"""
    from concurrent.futures import ThreadPoolExecutor

    opts = context.options if isinstance(context.options, dict) else {}
    try:
        data, account = load_wechat_metadata(
            account_path=opts.get("account_path") or "",
            user_root=opts.get("user_root") or "",
            should_cancel=context.cancelled,
        )
    except WeChatSourceError as e:
        if e.code == "cancelled":
            return
        raise
    if context.cancelled():
        return
    items = [dict(x) for x in data["favorites"]]
    if bool(opts.get("include_custom", True)):
        have = {x["md5"] for x in items}
        items.extend(dict(x) for x in data["custom"] if x["md5"] not in have)
    if not items:
        raise WeChatSourceError("no_favorites", "该账号没有可导出的收藏或自定义表情")
    if not skip_total:
        context.set_total(len(items))
    allow_net = bool(opts.get("allow_network", True))
    remarks = _remarks_for(opts)
    try:
        conc = int(opts.get("concurrency", 12))
    except (TypeError, ValueError):
        conc = 12
    conc = max(1, min(32, conc))

    local_map = {}
    persist_dir = Path(account["path"]) / "business" / "emoticon" / "Persist"
    for p, _size in _iter_cache_files(persist_dir):
        if len(p.name) == 32 and _inside_root(p, persist_dir):
            local_map.setdefault(p.name.lower(), p)
    key16 = (
        find_local_emoticon_key(account["path"], should_cancel=context.cancelled)
        if local_map
        else None
    )
    if context.cancelled():
        return

    pool = ThreadPoolExecutor(max_workers=conc)
    try:
        for start in range(0, len(items), conc):
            if context.cancelled():
                return
            window = items[start : start + conc]
            jobs = []
            for j, it in enumerate(window):
                order = start + j + 1
                name = clean_caption(remarks.get(it["md5"])) or clean_caption(
                    it.get("caption")
                )
                jobs.append(
                    (
                        it["md5"],
                        order,
                        pool.submit(
                            _fetch_fav_job,
                            it,
                            name,
                            local_map.get(it["md5"]),
                            key16,
                            allow_net,
                            context.cancelled,
                        ),
                    )
                )
            for md5, order, fut in jobs:
                if context.cancelled():
                    return
                try:
                    _, name, blob = fut.result()
                except Exception:
                    blob, name = None, ""
                if context.cancelled():
                    return
                if not blob:
                    context.error(
                        f"收藏 {md5}："
                        + (
                            "本地无标准图且未开启网络下载"
                            if not allow_net
                            else "下载或解密失败"
                        )
                    )
                    continue
                yield {
                    "data": blob,
                    "name": name,
                    "source_id": md5,
                    "pack_name": fav_pack_name,
                    "order": order,
                    "metadata": {"type": items[order - 1].get("type") or ""},
                }
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _find_store_container(account_path, package_id):
    h = hashlib.md5(str(package_id).encode("utf-8")).hexdigest()
    ps = Path(account_path) / "business" / "emoticon" / "PersistStore"
    canonical = ps / h[:2] / h
    if canonical.is_file() and _inside_root(canonical, ps):
        return canonical
    for p, _size in _iter_cache_files(ps):
        if p.name == h and _inside_root(p, ps):
            return p
    return None


def iter_wechat_store(context, skip_total=False, _selected_packs=None):
    """离线切出本地 PersistStore 商店套装原图（含官方单图标题与顺序）。"""
    opts = context.options if isinstance(context.options, dict) else {}
    try:
        data, account = load_wechat_metadata(
            account_path=opts.get("account_path") or "",
            user_root=opts.get("user_root") or "",
            should_cancel=context.cancelled,
        )
    except WeChatSourceError as e:
        if e.code == "cancelled":
            return
        raise
    package_ids = opts.get("package_ids") or []
    wanted = {str(x) for x in package_ids}
    if _selected_packs is not None:
        selected = _selected_packs
    else:
        selected = (
            [p for p in data["packs"] if p["id"] in wanted]
            if wanted
            else list(data["packs"])
        )
    if not selected:
        raise WeChatSourceError(
            "no_store_packs", "未找到所选商店套装；请先在电脑微信表情面板下载套装"
        )
    if not skip_total:
        context.set_total(sum(len(p["items"]) for p in selected))

    account_path = account["path"]
    ps_dir = Path(account_path) / "business" / "emoticon" / "PersistStore"
    key16 = (
        find_local_emoticon_key(account_path, should_cancel=context.cancelled)
        if ps_dir.is_dir()
        else None
    )
    allow_net = bool(opts.get("allow_network", False))
    remarks = _remarks_for(opts)
    nonstore_by_md5 = {x["md5"]: x for x in data["favorites"] + data["custom"]}
    if key16 is None:
        context.warning("未找到本地表情解密密钥，套装离线切片不可用")

    for pack in selected:
        if context.cancelled():
            return
        pid = pack["id"]
        pname = clean_caption(pack["name"]) or pid
        container = None
        cpath = _find_store_container(account_path, pid)
        if key16 and cpath:
            try:
                if cpath.stat().st_size > 256 * 1024 * 1024:
                    context.warning(f"套装「{pname}」本地容器异常过大，已跳过")
                else:
                    container = decrypt_local_bytes(cpath.read_bytes(), key16)
            except OSError as e:
                context.warning(f"读取套装「{pname}」容器失败：{e}")
        if container is None:
            context.warning(
                f"套装「{pname}」本地容器不可用（需已在电脑微信下载到缓存）"
            )
        stream_by_md5 = None

        for item in pack["items"]:
            if context.cancelled():
                return
            label = clean_caption(remarks.get(item["md5"])) or clean_caption(
                item.get("caption")
            )
            blob = None
            if container:
                off, size = item.get("offset"), item.get("size")
                if type(off) is not int or type(size) is not int:
                    context.error(
                        f"套装「{pname}」第 {item.get('order')} 张偏移元数据非法"
                    )
                    continue
                if size > 0 and 0 <= off and off + size <= len(container):
                    sl = container[off : off + size]
                    if wechat_probe._detect_image_ext(sl):
                        blob = sl
                if blob is None:
                    if stream_by_md5 is None:
                        stream_by_md5 = {
                            hashlib.md5(b).hexdigest(): b
                            for b in split_container(container)
                        }
                    cand = stream_by_md5.get(item["md5"])
                    if cand and wechat_probe._detect_image_ext(cand):
                        blob = cand
            net_it = nonstore_by_md5.get(item["md5"])
            if blob is None and allow_net and net_it and net_it.get("urls"):
                blob = wechat_probe.download_sticker_item(
                    net_it, cancel=context.cancelled
                )
            if context.cancelled():
                return
            if not blob:
                context.error(f"套装「{pname}」第 {item['order']} 张本地无可用原图")
                continue
            yield {
                "data": blob,
                "name": label,
                "source_id": item["md5"],
                "pack_name": pname,
                "pack_id": pid,
                "order": item["order"],
            }


def _plan_wechat_selection(context, base_opts, sel):
    """计算单个账号选择项的可交付收藏数与已缓存套装列表。"""
    sub_opts = dict(
        base_opts,
        account_path=sel.get("account_path") or "",
        user_root=sel.get("user_root") or base_opts.get("user_root") or "",
        include_favorites=sel.get("include_favorites", True),
        include_custom=sel.get("include_custom", True),
        package_ids=sel.get("package_ids"),
        allow_network=sel.get("allow_network", base_opts.get("allow_network", True)),
        concurrency=sel.get("concurrency", base_opts.get("concurrency", 12)),
        remarks=sel.get("remarks", base_opts.get("remarks", {})),
    )
    include_fav = bool(sub_opts.get("include_favorites", True))
    package_ids = sub_opts.get("package_ids")
    try:
        data, account = load_wechat_metadata(
            account_path=sub_opts.get("account_path") or "",
            user_root=sub_opts.get("user_root") or "",
            should_cancel=context.cancelled,
        )
    except WeChatSourceError as e:
        if e.code == "cancelled":
            return None
        raise
    fav_count = 0
    if include_fav:
        fav_items = [x["md5"] for x in data["favorites"]]
        if bool(sub_opts.get("include_custom", True)):
            have = set(fav_items)
            fav_items.extend(x["md5"] for x in data["custom"] if x["md5"] not in have)
        fav_count = len(fav_items)
    if package_ids is None:
        selected = list(data["packs"])
    else:
        wanted = {str(x) for x in package_ids}
        selected = [p for p in data["packs"] if p["id"] in wanted] if wanted else []
    deliverable = [
        p
        for p in selected
        if _find_store_container(account["path"], p["id"]) is not None
    ]
    skipped_packs = len(selected) - len(deliverable)
    if skipped_packs:
        context.warning(f"{skipped_packs} 个所选套装未在本机缓存原图容器，已跳过")
    return sub_opts, account, fav_count, deliverable


def iter_wechat_local(context):
    """统一提取收藏与商店套装（支持 selections 多账号），共享总进度。"""
    from types import SimpleNamespace

    opts = context.options if isinstance(context.options, dict) else {}
    sels = opts.get("selections")
    if not (isinstance(sels, list) and sels):
        if (
            not bool(opts.get("include_favorites", True))
            and opts.get("package_ids") == []
        ):
            raise WeChatSourceError("no_selection", "请至少勾选个人收藏或一个商店套装")
        sels = [opts]
    multi = len(sels) > 1
    if hasattr(context, "stage"):
        context.stage("正在读取微信表情索引与取密钥…")

    plans = []
    for sel in sels:
        if context.cancelled():
            return
        if not isinstance(sel, dict):
            continue
        plan = _plan_wechat_selection(context, opts, sel)
        if plan is not None:
            plans.append(plan)

    total_fav = sum(p[2] for p in plans)
    total_store = sum(sum(len(pack["items"]) for pack in p[3]) for p in plans)
    if not total_fav and not total_store:
        if context.cancelled():
            return
        raise WeChatSourceError(
            "no_selection",
            "未找到所选收藏或商店套装；请确认账号有收藏或套装已下载到本地缓存",
        )
    context.set_total(total_fav + total_store)

    for sub_opts, account, fav_count, deliverable in plans:
        if context.cancelled():
            return
        proxy = SimpleNamespace(
            options=sub_opts,
            temp_dir=getattr(context, "temp_dir", None),
            cancelled=context.cancelled,
            set_total=lambda n: None,
            log=context.log,
            warning=context.warning,
            error=context.error,
        )
        if hasattr(context, "stage"):
            proxy.stage = context.stage
            context.stage(f"正在提取账号 {account.get('id')} 的收藏与套装…")
        if fav_count:
            fav_pack = f"{account['id']}收藏" if multi else "微信收藏"
            yield from iter_wechat_favorites(
                proxy, skip_total=True, fav_pack_name=fav_pack
            )
        elif sub_opts.get("include_favorites"):
            context.warning("该账号没有可导出的收藏或自定义表情，已跳过收藏")
        if deliverable and not context.cancelled():
            yield from iter_wechat_store(
                proxy, skip_total=True, _selected_packs=deliverable
            )
