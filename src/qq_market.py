"""QQ 商城套装清单、本机原图与公开 CDN 提取（T0 提取流来源）。"""

import ctypes
import html
import json
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from PIL import Image

_ORIGIN = "https://gxh.vip.qq.com"
_HOST = "gxh.vip.qq.com"
_MANIFEST_LIMIT = 8 * 1024 * 1024
_IMAGE_LIMIT = 64 * 1024 * 1024
_XOR_FF = bytes(i ^ 0xFF for i in range(256))
_PLAIN_MAGIC = (b"GIF8", b"\x89PNG", b"\xff\xd8\xff", b"BM")
_PACK_ID_RE = re.compile(r"^[0-9]{1,12}$")
_RES_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_MARKET_PARTS = ("nt_qq", "nt_data", "Emoji", "marketface")


class _Cancelled(Exception):
    pass


def _documents_dir():
    if os.name == "nt":
        try:
            buf = ctypes.create_unicode_buffer(32768)
            if (
                ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0
                and buf.value
            ):
                return Path(buf.value)
        except (AttributeError, OSError):
            pass
    return Path.home() / "Documents"


def marketface_dirs(userdata_path="", account=""):
    """返回候选 marketface 目录列表（用于本机清单与原图定位）。"""
    wanted = str(account or "").strip()
    found = {}

    def add(p):
        try:
            if p.is_dir():
                found.setdefault(os.path.normcase(str(p.resolve())), p)
        except OSError:
            pass

    def scan_parent(parent):
        try:
            children = list(parent.iterdir())
        except OSError:
            return
        for child in children:
            if not wanted or child.name == wanted:
                add(child.joinpath(*_MARKET_PARTS))

    if not userdata_path:
        scan_parent(_documents_dir() / "Tencent Files")
    else:
        try:
            raw = Path(os.fspath(userdata_path)).expanduser()
        except (TypeError, ValueError):
            return []
        add(raw)
        add(raw.joinpath(*_MARKET_PARTS))
        scan_parent(raw / "Tencent Files")
        scan_parent(raw)
    return sorted(found.values(), key=lambda p: str(p).casefold())


def load_manifest(path):
    """读取不超过 8MiB 的套装清单 JSON 字典；读取失败抛 ValueError。"""
    path = Path(path)
    if path.stat().st_size > _MANIFEST_LIMIT:
        raise ValueError("清单超过大小限制")
    with open(path, "rb") as f:
        raw = f.read(_MANIFEST_LIMIT + 1)
    if len(raw) > _MANIFEST_LIMIT:
        raise ValueError("清单超过大小限制")
    try:
        data = json.loads(raw)
    except Exception as e:
        raise ValueError("清单不是有效 JSON") from e
    if not isinstance(data, dict) or not isinstance(data.get("imgs"), list):
        raise ValueError("清单缺少 imgs 列表")
    return data


def canonical_pack_id(value):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError("包 ID 必须是数字")
    text = str(value).strip()
    if not _PACK_ID_RE.fullmatch(text):
        raise ValueError("包 ID 必须是数字")
    return text.lstrip("0") or "0"


def manifest_pack_id(data, path):
    try:
        return canonical_pack_id(data.get("id"))
    except ValueError:
        return canonical_pack_id(Path(path).stem)


def extract_pack_id(value):
    """从纯数字或分享链接 id/packageId 参数解析包 ID。"""
    if isinstance(value, int) and not isinstance(value, bool):
        return canonical_pack_id(value)
    text = html.unescape(str(value or "").strip())
    if _PACK_ID_RE.fullmatch(text):
        return canonical_pack_id(text)
    try:
        parsed = urlsplit(text)
    except ValueError as e:
        raise ValueError("分享链接格式无效") from e
    for query in (
        parsed.query,
        parsed.fragment.split("?", 1)[1] if "?" in parsed.fragment else "",
    ):
        for key, raw in parse_qsl(query, keep_blank_values=True):
            if key.lower() in ("id", "packageid"):
                try:
                    return canonical_pack_id(raw)
                except ValueError:
                    continue
    raise ValueError("分享链接缺少数字 id 或 packageId 参数")


def _manifest_label(data, pack_id):
    name = data.get("name")
    return name.strip() if isinstance(name, str) and name.strip() else pack_id


def _catalog(userdata_path="", account=""):
    """返回 id -> {id, name, count, path} 轻量摘要索引，不驻留完整清单。"""
    json_dirs = {}
    for mf in marketface_dirs(userdata_path, account):
        jdir = mf / "json"
        try:
            files = list(jdir.glob("*.jtmp")) + list(jdir.glob("*.json"))
        except OSError:
            continue
        for f in files:
            try:
                st = f.stat().st_mtime
            except OSError:
                continue
            json_dirs.setdefault(str(f), (st, f))
    items = {}
    for _, f in sorted(json_dirs.values(), key=lambda x: -x[0]):
        try:
            data = load_manifest(f)
            pid = manifest_pack_id(data, f)
        except (OSError, ValueError):
            continue
        imgs = [
            x
            for x in data["imgs"]
            if isinstance(x, dict) and not str(x.get("id", "")).endswith("_aio")
        ]
        if pid not in items and imgs:
            items[pid] = {
                "id": pid,
                "name": _manifest_label(data, pid),
                "count": len(imgs),
                "path": str(f),
            }
    return items


def scan_packs(userdata_path="", account=""):
    """供设置页展示的轻量套装列表。"""
    return list(_catalog(userdata_path, account).values())


def _check_url(url):
    try:
        p = urlsplit(url)
    except ValueError as e:
        raise ValueError("公开地址无效") from e
    if (
        p.scheme != "https"
        or p.hostname != _HOST
        or p.username
        or p.password
        or p.port not in (None, 443)
    ):
        raise ValueError("仅允许 QQ 公开表情 CDN")
    return url


class _PublicRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_PublicRedirect())


def _download(url, limit, cancel=None, timeout=10, budget=20):
    """固定域名公开 HTTPS 下载：分块读、总预算、取消立即中断。"""
    _check_url(url)
    deadline = time.monotonic() + budget
    for attempt in range(2):
        if cancel and cancel():
            raise _Cancelled()
        try:
            open_timeout = min(timeout, 4, max(1, int(deadline - time.monotonic()) + 1))
            with _OPENER.open(url, timeout=open_timeout) as resp:
                _check_url(resp.geturl() or url)
                buf = bytearray()
                read_chunk = getattr(resp, "read1", None) or resp.read
                while True:
                    if cancel and cancel():
                        raise _Cancelled()
                    if time.monotonic() > deadline:
                        raise TimeoutError("下载超过总时限")
                    chunk = read_chunk(min(64 * 1024, limit + 1 - len(buf)))
                    if cancel and cancel():
                        raise _Cancelled()
                    if time.monotonic() > deadline:
                        raise TimeoutError("下载超过总时限")
                    if not chunk:
                        return bytes(buf)
                    buf.extend(chunk)
                    if len(buf) > limit:
                        raise ValueError("响应超过大小限制")
        except _Cancelled:
            raise
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == 1:
                raise ValueError(f"HTTP {e.code}") from e
        except (TimeoutError, OSError) as e:
            if attempt == 1 or time.monotonic() > deadline:
                raise TimeoutError("下载超时") from e
        for _ in range(4):
            if cancel and cancel():
                raise _Cancelled()
            time.sleep(0.05)
    raise ValueError("下载失败")


def _fetch_manifest(pack_id, cancel=None):
    raw = _download(
        f"{_ORIGIN}/club/item/parcel/{pack_id[-1]}/{pack_id}.json",
        _MANIFEST_LIMIT,
        cancel,
    )
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("imgs"), list):
        raise ValueError("公开清单格式无效")
    return data


def _max_size(manifest):
    nums = [int(x) for x in re.findall(r"\d+", json.dumps(manifest.get("supportSize")))]
    return max(nums) if nums else 270


def _valid_res_id(image):
    rid = str(image.get("id", "")).strip() if isinstance(image, dict) else ""
    if not _RES_ID_RE.fullmatch(rid) or rid.lower().endswith("_aio"):
        return None
    return rid


def _keywords(image):
    raw = image.get("keywords")
    vals = raw if isinstance(raw, list) else ([raw] if isinstance(raw, str) else [])
    return [v.strip() for v in vals if isinstance(v, str) and v.strip()][:8]


def _image_label(image, keywords):
    name = image.get("name")
    if isinstance(name, str) and name.strip():
        cand = name.strip()
        if not re.fullmatch(r"(?:[0-9a-fA-F]{16,}|\d{6,})", cand):
            return cand[:80]
    return keywords[0][:80] if keywords else ""


def _unmask(data, period, start, span):
    """50 字节分段异或还原，使用 C 级 translate 处理异或段。"""
    out = bytearray(data)
    for s in range(start, len(data), period):
        end = min(s + span, len(data))
        out[s:end] = data[s:end].translate(_XOR_FF)
    return bytes(out)


def _pil_verify(data):
    try:
        with Image.open(BytesIO(data)) as im:
            if im.format not in ("GIF", "PNG", "JPEG", "WEBP"):
                return False
            im.verify()
        return True
    except Exception:
        return False


def decode_market_image(raw):
    """还原本地商城缓存为可解码原图字节；已是标准图片时原样返回。

    QQNT 商城本地缓存每 50 字节为一个周期、前 20 字节异或 0xFF（内容为 GIF）；
    少数静态文件本身为明文 PNG，另兼容旧版异或段排布。参考公开项目：
    WhiteFeather127/qq-marketface-decrypt（XOR 50/20 规则）与 clonewith 博客。
    """
    if raw.startswith(_PLAIN_MAGIC) or (raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"):
        return raw
    for period, start, span in ((50, 0, 20), (50, 30, 20), (50, 0, 30)):
        if not _unmask(raw[:64], period, start, span).startswith(_PLAIN_MAGIC):
            continue
        cand = _unmask(raw, period, start, span)
        if cand.startswith(_PLAIN_MAGIC) and _pil_verify(cand):
            return cand
    return None


def _local_payload(dirs, pack_id, rid):
    """查找本地原图：明文标准图返回 ("path", 路径)，解混淆图返回 ("data", 字节)。"""
    for d in dirs:
        p = Path(d) / pack_id / rid
        try:
            # 本地 200×200 缓存通常几十 KB，限制 16MiB 避免超大畸形文件按并发放大内存
            if not p.is_file() or p.stat().st_size > 16 * 1024 * 1024:
                continue
            raw = p.read_bytes()
        except OSError:
            continue
        if not raw:
            continue
        if raw.startswith(_PLAIN_MAGIC) or (
            raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
        ):
            if _pil_verify(raw):
                return ("path", str(p))
            continue
        cand = decode_market_image(raw)
        if cand and cand is not raw:
            return ("data", cand)
    return None


def _cdn_download(job, rid, cancel):
    size = _max_size(job["manifest"])
    url = f"{_ORIGIN}/club/item/parcel/item/{rid[:2]}/{rid}/raw{size}.gif"
    data = _download(url, _IMAGE_LIMIT, cancel)
    if not _pil_verify(data):
        raise ValueError("下载内容不是有效图片")
    return data


def _fetch_one(job, image, order, allow_network, cancel, stats=None, prefer_hd=True):
    """高清模式（默认）固定只取 CDN 原图、失败记失败，保证重跑按内容哈希稳定去重；
    非高清模式（prefer_hd=False）才本地 200×200 缓存优先、网络补齐。"""
    rid = _valid_res_id(image)
    local = None if prefer_hd else _local_payload(job["dirs"], job["pack_id"], rid)
    keywords = _keywords(image)
    name = job.get("remarks", {}).get(rid.lower()) or _image_label(image, keywords)
    item = {
        "name": name,
        "source_id": rid,
        "pack_name": job["pack_name"],
        "pack_id": job["pack_id"],
        "order": order,
        "keywords": keywords,
    }
    manifest = job["manifest"]
    metadata = {}
    for key in ("author", "mark"):
        val = manifest.get(key)
        if isinstance(val, str) and val.strip():
            metadata[key] = val.strip()[:120]
    if metadata:
        item["metadata"] = metadata

    if local is not None:
        item[local[0]] = local[1]
        if stats is not None:
            stats["local"] += 1
        return item
    if allow_network:
        item["data"] = _cdn_download(job, rid, cancel)
        if stats is not None:
            stats["net"] += 1
        return item
    raise FileNotFoundError(
        "高清原图未允许联网下载" if prefer_hd else "本地无原图且未允许联网"
    )


def _lines(value):
    if isinstance(value, str):
        return [x.strip() for x in value.splitlines() if x.strip()]
    return [str(x).strip() for x in (value or []) if str(x or "").strip()]


FAVORITES_PACK_NAME = "QQ收藏"


def _remark_map(raw):
    out = {}
    if isinstance(raw, dict):
        items = raw.items()
    else:
        items = []
        for line in str(raw or "").splitlines():
            if "=" in line:
                items.append(line.split("=", 1))
    for k, v in items:
        if str(k).strip() and str(v).strip():
            out[str(k).strip().lower()] = str(v).strip()
    return out


def _market_entries(opts, context):
    """收集所选商城套装的有效图片条目列表，返回 [(job, image, order)]。"""
    allow_net = bool(opts.get("allow_network", True))
    userdata_path = opts.get("userdata_path") or ""
    account = opts.get("account") or ""
    cancel = context.cancelled

    catalog = _catalog(userdata_path, account)
    manifest_cache_dirs = marketface_dirs(userdata_path, account)
    jobs, seen, warns = [], set(), []
    remarks = _remark_map(opts.get("remarks"))

    def add_job(pack_id, manifest, dirs):
        if pack_id in seen:
            return
        imgs = [im for im in manifest["imgs"] if _valid_res_id(im)]
        if not imgs:
            warns.append(f"套装 {pack_id} 无有效原图条目")
            return
        seen.add(pack_id)
        jobs.append(
            {
                "pack_id": pack_id,
                "pack_name": _manifest_label(manifest, pack_id),
                "manifest": manifest,
                "imgs": imgs,
                "dirs": dirs,
                "remarks": remarks,
            }
        )

    for raw_path in _lines(opts.get("manifests")):
        try:
            m = load_manifest(raw_path)
            pid = manifest_pack_id(m, raw_path)
            derived = Path(raw_path).resolve().parent.parent
            dirs = list(dict.fromkeys([derived] + manifest_cache_dirs))
            add_job(pid, m, dirs)
        except (OSError, ValueError) as e:
            warns.append(f"清单 {raw_path} 不可用：{e}")

    for raw_id in _lines(opts.get("ids")):
        try:
            pid = extract_pack_id(raw_id)
        except ValueError as e:
            warns.append(f"忽略无效链接/ID「{raw_id}」：{e}")
            continue
        if pid in seen:
            continue
        local = catalog.get(pid)
        if local:
            try:
                m = load_manifest(local["path"])
                dirs = list(
                    dict.fromkeys(
                        [Path(local["path"]).resolve().parent.parent]
                        + manifest_cache_dirs
                    )
                )
                add_job(pid, m, dirs)
                continue
            except (OSError, ValueError) as e:
                warns.append(f"本机清单 {pid} 读取失败：{e}")
        if not allow_net:
            warns.append(f"套装 {pid} 本地无清单且未允许联网")
            continue
        try:
            m = _fetch_manifest(pid, cancel)
            add_job(pid, m, manifest_cache_dirs)
        except _Cancelled:
            return []
        except Exception as e:
            warns.append(f"套装 {pid} 获取公开清单失败：{e}")

    for w in warns:
        context.warning(w)
    return [
        (job, image, order)
        for job in jobs
        for order, image in enumerate(job["imgs"], 1)
    ]


def _fetch_to_tempfile(
    job, image, order, allow_net, cancel, stats, prefer_hd, spool_dir
):
    """并发取图后把字节落盘成 path 条目，避免下载结果以大字节块驻留内存。"""
    item = _fetch_one(job, image, order, allow_net, cancel, stats, prefer_hd)
    data = item.pop("data", None)
    if data is None:
        return item
    fd, tmp_name = tempfile.mkstemp(prefix="qqm_", suffix=".img", dir=spool_dir)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise
    item["path"] = str(tmp_path)
    return item


def _run_market_entries(context, entries, opts):
    allow_net = bool(opts.get("allow_network", True))
    local_stop = threading.Event()

    def cancel():
        return local_stop.is_set() or context.cancelled()

    spool_dir = getattr(context, "temp_dir", None)
    try:
        conc = int(opts.get("concurrency", 12))
    except (TypeError, ValueError):
        conc = 12
    conc = max(1, min(32, conc))
    stats = {"local": 0, "net": 0}
    prefer_hd = bool(opts.get("prefer_hd", True))
    pool = ThreadPoolExecutor(max_workers=conc)
    try:
        for start in range(0, len(entries), conc):
            if cancel():
                return
            window = entries[start : start + conc]
            futs = [
                pool.submit(
                    _fetch_to_tempfile,
                    job,
                    im,
                    order,
                    allow_net,
                    cancel,
                    stats,
                    prefer_hd,
                    spool_dir,
                )
                for job, im, order in window
            ]
            for idx, (job, image, _) in enumerate(window):
                fut = futs[idx]
                futs[idx] = None
                if cancel():
                    return
                try:
                    yield fut.result()
                except _Cancelled:
                    return
                except Exception as e:
                    context.error(f"套装 {job['pack_id']} 资源 {image.get('id')}: {e}")
    finally:
        local_stop.set()
        pool.shutdown(wait=False, cancel_futures=True)
    context.log(
        f"商城原图来源统计：本地缓存 {stats['local']} 张，联网下载 {stats['net']} 张"
    )


def iter_market(context):
    """单独提取商城套装来源（第三方可复用）；默认开启联网、高清优先、12 路并发。"""
    opts = context.options if isinstance(context.options, dict) else {}
    entries = _market_entries(opts, context)
    if not entries:
        raise ValueError("没有可提取的商城套装（请确认本地有清单或开启网络下载）")
    context.set_total(len(entries))
    yield from _run_market_entries(context, entries, opts)


def _collect_qq_account(context, base_opts, sel, fav_pack_name):
    """按单个账号选项收集收藏条目与该账号商城套装候选。"""
    from types import SimpleNamespace

    from . import qqnt_extract

    sub_opts = dict(
        base_opts,
        account=str(sel.get("account") or "").strip(),
        include_favorites=sel.get("include_favorites", True),
        ids=sel.get("ids", []),
        manifests=sel.get("manifests", []),
    )
    fav_items = []
    if bool(sub_opts.get("include_favorites", True)):
        if not sub_opts["account"]:
            raise ValueError("勾选了个人收藏的账号无效")
        proxy = SimpleNamespace(
            options=sub_opts,
            temp_dir=getattr(context, "temp_dir", None),
            cancelled=context.cancelled,
            set_total=lambda n: None,
            log=context.log,
            warning=context.warning,
            error=context.error,
        )
        try:
            for it in qqnt_extract.iter_favorites(proxy):
                if context.cancelled():
                    return [], []
                item = dict(it, pack_name=fav_pack_name)
                item.pop("pack_id", None)
                fav_items.append(item)
        except FileNotFoundError as e:
            context.warning(str(e))
    entries = _market_entries(sub_opts, context)
    return fav_items, entries


def iter_local(context):
    """「电脑 QQ 表情包」统一来源：支持单账号参数或 selections 多账号选择合并产出。"""
    opts = context.options if isinstance(context.options, dict) else {}
    if hasattr(context, "stage"):
        context.stage("正在读取 QQ 收藏与套装目录…")

    sels = opts.get("selections")
    fav_items, entries = [], []
    if isinstance(sels, list) and sels:
        valid_sels = [s for s in sels if isinstance(s, dict)]
        multi = len(valid_sels) > 1
        for sel in valid_sels:
            if context.cancelled():
                return
            acc = str(sel.get("account") or "").strip()
            fav_pack = (
                FAVORITES_PACK_NAME if not multi else f"{FAVORITES_PACK_NAME}-{acc}"
            )
            fav_part, market_part = _collect_qq_account(context, opts, sel, fav_pack)
            fav_items.extend(fav_part)
            entries.extend(market_part)
        extra_ids = opts.get("ids") or []
        extra_manifests = opts.get("manifests") or []
        if extra_ids or extra_manifests:
            first_acc = str(valid_sels[0].get("account") or "") if valid_sels else ""
            extra_opts = dict(
                opts,
                account=first_acc,
                include_favorites=False,
                ids=extra_ids,
                manifests=extra_manifests,
            )
            entries.extend(_market_entries(extra_opts, context))
        dedup_entries, seen_pack = [], set()
        for job, im, order in entries:
            key = (job["pack_id"], str(im.get("id")))
            if key in seen_pack:
                continue
            seen_pack.add(key)
            dedup_entries.append((job, im, order))
        entries = dedup_entries
    else:
        fav_items, entries = _collect_qq_account(
            context, opts, opts, FAVORITES_PACK_NAME
        )

    if not fav_items and not entries:
        if context.cancelled():
            return
        raise ValueError(
            "没有可提取的内容：请勾选至少一项个人收藏或套装，或输入有效清单/链接"
        )
    context.set_total(len(fav_items) + len(entries))
    for it in fav_items:
        if context.cancelled():
            return
        yield it
    if entries and not context.cancelled():
        yield from _run_market_entries(context, entries, opts)
