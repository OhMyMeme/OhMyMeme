"""手机 ADB 收藏/公开可读目录与电脑 QQNT 聊天缓存来源（T0 提取流）。"""

import os
import re
import subprocess
import time
from pathlib import Path, PurePosixPath

from . import adb_util
from .qq_labels import label_for
from .qq_market import _image_label, _keywords, load_manifest, manifest_pack_id

_QQ_PUBLIC = "Android/data/com.tencent.mobileqq/Tencent"
_FAV_REL = _QQ_PUBLIC + "/QQ_Favorite"
_THUMB_STEM = re.compile(r"_(?:aio|thu|thumb)$", re.I)
_SUBPATH_RE = re.compile(r"^[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*$")


def _options(context):
    opts = context.options if isinstance(context.options, dict) else {}
    remarks = opts.get("remarks")
    return opts, remarks if isinstance(remarks, dict) else {}


def _image_ext(path):
    try:
        with open(path, "rb") as f:
            head = f.read(16)
    except OSError:
        return ""
    return adb_util._detect_ext(head) if head else ""


def _make_item(path, remarks, pack_name="", label=None):
    manual = remarks.get(path.name) or remarks.get(path.stem)
    name = (
        manual.strip()[:128]
        if isinstance(manual, str) and manual.strip()
        else (label if label is not None else label_for(path, remarks))
    )
    item = {
        "path": str(path),
        "name": name,
        "source_id": path.stem or path.name,
    }
    if pack_name:
        item["pack_name"] = pack_name
    return item


def _walk_files(root, context):
    for current, dirs, files in os.walk(root, onerror=lambda _e: None):
        dirs[:] = sorted(
            d
            for d in dirs
            if not d.startswith(".") and d.lower() not in ("thumb", "thumbs")
        )
        for name in sorted(files):
            if context.cancelled():
                return
            if _THUMB_STEM.search(Path(name).stem):
                continue
            yield Path(current) / name


def _market_pack_lookup(root):
    """从已拉取目录的 json 清单构建 pack_id -> (包名, 资源标签) 轻量索引。"""
    packs, labels = {}, {}
    jdir = Path(root) / "json"
    for f in sorted(jdir.glob("*.jtmp")) + sorted(jdir.glob("*.json")):
        try:
            data = load_manifest(f)
            pid = manifest_pack_id(data, f)
            packs[pid] = str(data.get("name") or pid).strip()[:80]
            for im in data["imgs"]:
                if isinstance(im, dict) and im.get("id"):
                    rid = str(im["id"])
                    lbl = _image_label(im, _keywords(im))
                    labels[(pid, rid)] = lbl or None
        except (OSError, ValueError):
            continue

    def lookup(path):
        parts = path.relative_to(root).parts
        pid = parts[0] if parts else ""
        return packs.get(pid, ""), labels.get((pid, path.stem))

    return lookup


def _adb(adb_path, args, timeout=15):
    return adb_util._run_adb(adb_path, args, timeout=timeout)


def _select_device(adb_path):
    r = _adb(adb_path, ["devices", "-l"])
    if r.returncode != 0:
        raise ValueError("ADB 设备检测失败，请检查 platform-tools 与数据线连接")
    states = []
    for line in (r.stdout or "").splitlines()[1:]:
        parts = line.split()
        if line.strip() and not line.startswith("*") and len(parts) >= 2:
            states.append((parts[0], parts[1]))
    devices = [s for s, st in states if st == "device"]
    unauth = [s for s, st in states if st == "unauthorized"]
    if unauth and not devices:
        raise ValueError(
            "手机已连接但未授权 USB 调试：请在手机弹窗勾选「始终允许」后点确定再重试"
        )
    if len(devices) == 0:
        raise ValueError(
            "未检测到已连接的 ADB 设备：请用数据线连接手机并开启 USB 调试（或稍后重试）"
        )
    if len(devices) > 1:
        raise ValueError(
            f"检测到 {len(devices)} 台已连接设备，请只保留一台手机连接后重试"
        )
    return devices[0]


def _remote_is_dir(adb_path, serial, remote):
    return (
        _adb(
            adb_path, ["-s", serial, "shell", "test", "-d", remote], timeout=10
        ).returncode
        == 0
    )


def _storage_roots(adb_path, serial):
    roots = ["/storage/emulated/0", "/sdcard"]
    try:
        r = _adb(adb_path, ["-s", serial, "shell", "ls", "/storage/"], timeout=10)
        for name in (r.stdout or "").splitlines():
            name = name.strip().rstrip("/")
            if (
                re.fullmatch(r"[A-Za-z0-9_.-]+", name)
                and name not in ("self", "emulated")
                and not name.startswith(".")
            ):
                cand = "/storage/" + name
                if cand not in roots:
                    roots.append(cand)
    except (OSError, subprocess.SubprocessError):
        pass
    return roots


def _find_remote(adb_path, serial, relative, roots, context):
    for base in roots:
        if context.cancelled():
            return None
        candidate = base.rstrip("/") + "/" + relative
        if _remote_is_dir(adb_path, serial, candidate):
            return candidate
    return None


def _stop_adb_proc(proc):
    """终止 ADB 子进程并 wait 收尸，确保子进程文件句柄已释放。"""
    if proc.poll() is None:
        proc.kill()
    try:
        proc.wait(timeout=10)
    except Exception:
        pass


def _pull_directory(adb_path, serial, remote, dest_dir, context, timeout=120):
    """用 Popen 拉取目录；以拉取日志字节增长判断进展，空闲超时才判挂死。"""
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    idle_limit = max(5.0, float(timeout))
    hard_deadline = time.monotonic() + 3600
    last_progress = time.monotonic()
    last_size = -1
    log_path = dest_dir / "adb_pull.log"
    with open(log_path, "wb") as logf:
        proc = subprocess.Popen(
            [adb_path, "-s", serial, "pull", remote, str(dest_dir)],
            stdout=logf,
            stderr=logf,
        )
        try:
            while proc.poll() is None:
                now = time.monotonic()
                if context.cancelled():
                    _stop_adb_proc(proc)
                    raise _CancelledPull()
                try:
                    sz = log_path.stat().st_size
                except OSError:
                    sz = last_size
                if sz != last_size:
                    last_size = sz
                    last_progress = now
                if now - last_progress > idle_limit or now > hard_deadline:
                    _stop_adb_proc(proc)
                    raise TimeoutError("ADB 拉取长时间无进展或超出总上限")
                time.sleep(0.2)
            rc = proc.wait(timeout=5)
        finally:
            if proc.poll() is None:
                _stop_adb_proc(proc)
    if rc != 0:
        try:
            with open(log_path, "rb") as f:
                f.seek(0, os.SEEK_END)
                end = f.tell()
                f.seek(max(0, end - 4096))
                tail = f.read().decode("utf-8", "ignore").strip()
        except OSError:
            tail = ""
        try:
            log_path.unlink()
        except OSError:
            pass
        raise RuntimeError(f"ADB 拉取失败（退出码 {rc}）：{tail[-200:]}") from None
    try:
        log_path.unlink()
    except OSError:
        pass
    local = dest_dir / PurePosixPath(remote).name
    if local.is_dir():
        return local
    raise FileNotFoundError("ADB 拉取完成但未找到目录")


class _CancelledPull(Exception):
    pass


def _market_subpath(value):
    text = str(value or "").strip().strip("/").replace("\\", "/")
    prefix = _QQ_PUBLIC + "/"
    if text.startswith(prefix):
        text = text[len(prefix) :]
    if not _SUBPATH_RE.fullmatch(text) or text.startswith("QQ_Favorite"):
        return None
    return text


def iter_mobile(context):
    """手机 ADB 来源：配置或设备异常直接抛错标记任务失败，逐项流式产出。"""
    opts, remarks = _options(context)
    want_fav = bool(opts.get("mobile_favorites", True))
    want_market = bool(opts.get("mobile_market", False))
    if not (want_fav or want_market):
        raise ValueError("未选择手机提取范围")
    subpath = None
    if want_market:
        subpath = _market_subpath(opts.get("mobile_market_subpath"))
        if not subpath:
            raise ValueError(
                "手机套装目录必须是 Tencent 下的公开子路径（如指定商城目录名）"
            )
    adb_path = adb_util.detect_adb()
    if not adb_path:
        raise ValueError(
            "未检测到 ADB：请安装 platform-tools 并配置路径，或点击面板上的「ADB 帮助」"
        )
    try:
        adb_util._run_adb(adb_path, ["start-server"], timeout=10)
    except Exception:
        pass
    serial = _select_device(adb_path)
    roots = _storage_roots(adb_path, serial)
    try:
        yielded_any = False
        counted = 0
        if want_fav and not context.cancelled():
            if hasattr(context, "stage"):
                context.stage("正在通过 ADB 拉取手机收藏目录…")
            remote = _find_remote(adb_path, serial, _FAV_REL, roots, context)
            if not remote:
                context.warning("未找到手机 QQ_Favorite 目录")
            else:
                local = _pull_directory(
                    adb_path, serial, remote, Path(context.temp_dir) / "fav", context
                )
                files = [p for p in _walk_files(local, context) if _image_ext(p)]
                counted += len(files)
                context.set_total(counted)
                for p in files:
                    if context.cancelled():
                        return
                    yielded_any = True
                    yield _make_item(p, remarks)
        if want_market and subpath and not context.cancelled():
            if hasattr(context, "stage"):
                context.stage("正在通过 ADB 拉取手机套装目录…")
            remote = _find_remote(
                adb_path, serial, _QQ_PUBLIC + "/" + subpath, roots, context
            )
            if not remote:
                context.warning("未找到指定的手机可读套装目录")
            else:
                local = _pull_directory(
                    adb_path, serial, remote, Path(context.temp_dir) / "market", context
                )
                lookup = _market_pack_lookup(local)
                files = [p for p in _walk_files(local, context) if _image_ext(p)]
                counted += len(files)
                context.set_total(counted)
                for p in files:
                    if context.cancelled():
                        return
                    pack_name, label = lookup(p)
                    yielded_any = True
                    yield _make_item(p, remarks, pack_name, label)
        if not yielded_any and not context.cancelled():
            raise ValueError("手机端未找到可提取的明文表情图片")
    except _CancelledPull:
        return


def _emoji_root(opts):
    account = str(opts.get("account") or "").strip()
    if not account or account in (".", "..") or any(c in account for c in "/\\\x00"):
        raise ValueError("QQ 账号无效")
    raw = str(opts.get("userdata_path") or "").strip()
    if not raw:
        raise ValueError("缺少 userdata_path")
    root = Path(raw).expanduser() / account / "nt_qq" / "nt_data" / "Emoji"
    if not root.is_dir():
        raise ValueError(f"未找到 QQNT Emoji 目录：{root}")
    return root


def iter_received(context):
    """电脑端聊天接收原图及可选零散商城明文图，流式产出。"""
    opts, remarks = _options(context)
    want_orig = bool(opts.get("received_originals", True))
    want_market = bool(opts.get("received_market_plain", False))
    if not (want_orig or want_market):
        raise ValueError("未选择聊天缓存提取范围")
    root = _emoji_root(opts)
    paths = []
    if want_orig:
        recv = root / "emoji-recv"
        if recv.is_dir():
            for month in sorted(
                (p for p in recv.iterdir() if p.is_dir()), key=lambda p: p.name
            ):
                ori = month / "Ori"
                if ori.is_dir():
                    paths.extend(p for p in _walk_files(ori, context) if _image_ext(p))
    if want_market and not context.cancelled():
        market = root / "marketface"
        if market.is_dir():
            covered = {"json"}
            jdir = market / "json"
            for f in list(jdir.glob("*.jtmp")) + list(jdir.glob("*.json")):
                covered.add(f.stem.lower())
                try:
                    m = load_manifest(f)
                    covered.add(str(m.get("id", "")).lower())
                except (OSError, ValueError):
                    continue
            for path in _walk_files(market, context):
                rel = path.relative_to(market)
                if rel.parts and rel.parts[0].lower() in covered:
                    continue
                if path.suffix.lower() not in (".jtmp", ".json") and _image_ext(path):
                    paths.append(path)
    context.set_total(len(paths))
    for p in paths:
        if context.cancelled():
            return
        yield _make_item(p, remarks)
