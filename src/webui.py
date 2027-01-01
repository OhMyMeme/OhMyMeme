"""PyWebView 现代化 UI 窗口管理器 + JS API"""

import ctypes
import io
import logging
import math
import os
import platform
import re
import socket
import tempfile
import threading
import time
from pathlib import Path

# WSL 环境强制软件渲染（必须在导入 webview/GUI 之前设置）
if platform.system() == "Linux":
    try:
        with open("/proc/version", "r", encoding="utf-8") as _f:
            if "microsoft" in _f.read().lower():
                os.environ["MESA_LOADER_DRIVER_OVERRIDE"] = "llvmpipe"
                os.environ["LIBGL_ALWAYS_SOFTWARE"] = "1"
                os.environ["VK_ICD_FILENAMES"] = ""
    except Exception:
        pass

# 仅核显禁用 WebView2 GPU 合成，独显保持硬件加速避免 CPU 滥用
if platform.system() == "Windows":
    from .platform_util import is_integrated_gpu

    if is_integrated_gpu():
        logging.getLogger(__name__).debug(
            "integrated GPU detected, disable gpu compositing"
        )
        _wv2_args = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "")
        if "--disable-gpu-compositing" not in _wv2_args:
            os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
                f"{_wv2_args} --disable-gpu-compositing".strip()
            )

try:
    from PIL import Image as PILImage

    HAS_PIL = True
except ImportError:
    HAS_PIL = False

try:
    import webview

    HAS_WEBVIEW = True
except ImportError:
    HAS_WEBVIEW = False

try:
    import bottle

    HAS_BOTTLE = True
except ImportError:
    HAS_BOTTLE = False

from . import adb_util, backup, qqnt_extract, tg_stickers, updater
from . import sync as sync_module
from .clipboard_util import (
    _animated_or_none,
    convert_avoid_webp,
    convert_image_mode_1,
    convert_image_mode_2,
    convert_image_mode_3,
    convert_image_mode_4,
    copy_image_to_clipboard,
)
from .config import (
    exceeds_import_limit,
    get_config,
    guide_ok,
    set_guide_ok,
)
from .database import _name_sort_key, get_db, pinyin_matches
from .env_check import accept_agreement, agreement_accepted
from .extraction_job import current_job
from .manifest import build as build_manifest
from .manifest import index_order, index_path
from .plugin_manager import get_plugin_manager, route_content_type
from .zip_source import iter_zip

logger = logging.getLogger(__name__)

# 内存日志缓冲：固定收集 DEBUG 级日志，供设置页"导出日志"
_LOG_BUFFER = []
_LOG_LOCK = threading.Lock()
_LOG_MAX = 5000

# 分页：主窗口单页展示的表情包数量（与前端 index.js MEME_PAGE 保持一致）
MEME_PAGE = 200

# 窗口坐标合法范围：最小化时系统返回 -32000 之类哨兵值，超出即视为无效坐标
_WINDOW_COORD_MIN = -10000
_WINDOW_COORD_MAX = 20000

# 贡献者 SVG 缓存：TTL 1 小时，避免每次打开设置页都请求外网；刷新失败退避
# 重试，避免上游不可用时每个请求都反复触发 10s 慢抓取
_CONTRIBUTORS_TTL = 3600
_CONTRIBUTORS_RETRY_INTERVAL = 60
_CONTRIBUTORS_LOCK = threading.Lock()
_CONTRIBUTORS_CACHE = {"svg": None, "at": 0.0, "next_retry": 0.0}


class _LogBufferHandler(logging.Handler):
    """把 DEBUG 级日志缓存在内存中（限量 5000 条）"""

    def emit(self, record):
        try:
            line = self.format(record)
        except Exception:
            line = record.getMessage()
        with _LOG_LOCK:
            _LOG_BUFFER.append(line)
            if len(_LOG_BUFFER) > _LOG_MAX:
                del _LOG_BUFFER[: len(_LOG_BUFFER) - _LOG_MAX]


def install_log_buffer():
    """挂载内存日志缓冲，根 logger 固定 DEBUG（控制台级别由 main 控制）"""
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    handler = _LogBufferHandler()
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(logging.Formatter("[%(levelname)s] %(name)s: %(message)s"))
    root.addHandler(handler)
    return handler


install_log_buffer()

HTML_DIR = Path(__file__).resolve().parent / "webui"
RESOURCES_DIR = Path(__file__).resolve().parent / "resources"


def _contributors_svg():
    """剥离缓存 SVG 的白色背景矩形，适配深色主题后返回"""
    white_rect = '<rect width="100%" height="100%" fill="#ffffff"/>'
    svg = _CONTRIBUTORS_CACHE["svg"].replace(white_rect, "")
    bottle.response.content_type = "image/svg+xml; charset=utf-8"
    return svg


# 启动动画视频边缘主色（OhMyMeme.mp4 边框纯黑，写死避免运行时 ffmpeg 抽帧采样）
_STARTUP_BG_COLOR = "#000000"


# 静态资源扩展名 → 强制 Content-Type：本机 mimetypes/注册表 .js 映射可能为
# text/plain，叠加 nosniff 会被 Chromium 拒执行脚本
_STATIC_MIME_TYPES = {
    ".js": "text/javascript",
    ".css": "text/css",
    ".html": "text/html",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}

# 主窗口启动动画默认视频源（插件可经 startup 覆盖）
_DEFAULT_STARTUP_VIDEO = "/resources/OhMyMeme.mp4"


# 在脚本加载前设置主题与底色，避免独立窗口首次绘制闪烁。
def _theme_html(html, theme):
    theme = "light" if theme == "light" else "dark"
    background = "#f8fafc" if theme == "light" else "#0d0d0f"
    return html.replace(
        "<html ",
        f'<html data-theme="{theme}" '
        f'style="background:{background};color-scheme:{theme}" ',
        1,
    )


def _inject_before(html: str, marker: str, inject: str) -> str:
    """在最后一个 marker 前插入 inject（无 marker 或无内容时原样返回）"""
    if not inject or marker not in html:
        return html
    idx = html.rfind(marker)
    return html[:idx] + inject + "\n" + html[idx:]


def _inject_after(html: str, marker: str, inject: str) -> str:
    """在第一个 marker 后插入 inject"""
    if not inject or marker not in html:
        return html
    idx = html.index(marker)
    return html[: idx + len(marker)] + "\n" + inject + html[idx + len(marker) :]


def _split_asset_tags(tags: str):
    """asset_tags 输出拆成 (link 标签块, script 标签块)"""
    links = [ln for ln in tags.splitlines() if ln.startswith("<link")]
    scripts = [ln for ln in tags.splitlines() if ln.startswith("<script")]
    return "\n".join(links), "\n".join(scripts)


def _make_plugin_route_cb(pid: str, rule: str, fn):
    """插件自定义路由回调：返回 str 或 dict（JSON），Content-Type 按扩展名推断"""
    import json as _json

    def cb():
        try:
            ok, val = get_plugin_manager().call_route(
                pid, fn, dict(bottle.request.params)
            )
        except Exception as e:
            logger.warning(f"plugin route error: {e}")
            bottle.response.status = 500
            return ""
        if not ok:
            bottle.response.status = 404
            return ""
        if isinstance(val, dict):
            bottle.response.content_type = "application/json"
            return _json.dumps(val, ensure_ascii=False)
        ctype = route_content_type(rule)
        if ctype:
            bottle.response.content_type = ctype
        return val if isinstance(val, str) else str(val)

    return cb


# ─── 工具函数  ───


def _strip_url_modifiers(url: str) -> str:
    """去掉图片 URL 中的 @ 修饰参数，返回原图 URL"""
    from urllib.parse import urlparse, urlunparse

    parsed = urlparse(url)
    if "@" in parsed.path:
        clean_path = parsed.path[: parsed.path.index("@")]
    else:
        clean_path = parsed.path
    return urlunparse(
        (
            parsed.scheme,
            parsed.netloc,
            clean_path,
            parsed.params,
            parsed.query,
            parsed.fragment,
        )
    )


def _safe_serve_filename(name: str) -> bool:
    """校验用于文件服务/DB 查询的文件名，拒绝路径穿越与绝对路径"""
    return (
        bool(name)
        and name not in (".", "..")
        and not name.startswith((".", "/", "\\", "~", ".."))
        and "/" not in name
        and "\\" not in name
    )


# 动图缩略图帧数上限：超限抽帧并按步长放大帧延时，控制动画 WebP 体积
_THUMB_MAX_FRAMES = 100


def _animated_thumb_frames(img, size):
    """动图逐帧缩放到 size 内，抽帧限幅后返回 (frames, durations) 供动画 WebP 编码"""
    n = img.n_frames
    step = max(1, math.ceil(n / _THUMB_MAX_FRAMES))
    frames, durations = [], []
    has_alpha = False
    i = 0
    while i < n:
        img.seek(i)
        frame = img.copy()
        frame.thumbnail((size, size), PILImage.LANCZOS)
        alpha = frame.mode in ("RGBA", "LA", "PA") or (
            frame.mode == "P" and "transparency" in frame.info
        )
        if frame.mode not in ("RGB", "RGBA"):
            frame = frame.convert("RGBA" if alpha else "RGB")
        has_alpha = has_alpha or alpha or "A" in frame.getbands()
        durations.append(max(20, int(img.info.get("duration") or 100)) * step)
        frames.append(frame)
        i += step
    if has_alpha:
        frames = [f if f.mode == "RGBA" else f.convert("RGBA") for f in frames]
    else:
        frames = [f if f.mode == "RGB" else f.convert("RGB") for f in frames]
    return frames, durations


def _migrate_thumbnails(thumb_dir) -> int:
    """升级迁移：清除旧命名缩略图（{id}_{size}.png 等），新命名按需懒重建，幂等"""
    removed = 0
    try:
        if not thumb_dir.is_dir():
            return 0
        for f in thumb_dir.iterdir():
            if f.is_file() and not re.fullmatch(r"[0-9a-f]{64}\.webp", f.name):
                try:
                    f.unlink()
                    removed += 1
                except OSError:
                    pass
    except OSError:
        return removed
    if removed:
        logger.info(f"缩略图迁移: 清除旧命名文件 {removed} 个")
    return removed


# 云端直接使用：内存清单状态（刷新线程与查询线程共享；missing 按本地集合懒重算）
_cloud_lock = threading.Lock()
_cloud_state = {
    "manifest": None,
    "missing": [],
    "local": frozenset(),
    "loaded": False,
    "refreshing": False,
}
_cloud_inflight = set()
_cloud_inflight_lock = threading.Lock()

# 主窗口排序模式：manifest=清单序（默认）/manifest_desc 反向/name_asc|name_desc 显示名
_SORT_MODES = ("manifest", "manifest_desc", "name_asc", "name_desc")

# 本地清单顺序缓存（按文件 mtime+size 失效），避免每次排序查询都重解析 JSON
_local_manifest_cache = {"key": None, "order": []}
_local_manifest_lock = threading.Lock()

# 动图标记缓存（文件名 → 是否动图）：清单序/名称序排序会取回全部行，
# 逐行开文件判定动图在 2000 张时每次翻页近 200ms；文件名由内容哈希生成、
# 从不原地改写，故可长期缓存（字典读写受 GIL 保护，上限后整体清空）
_anim_cache = {}
_ANIM_CACHE_MAX = 20000


def _local_manifest_order():
    """本地清单 memes 文件名顺序（不可用时空列表）"""
    try:
        st = index_path().stat()
    except OSError:
        return []
    key = (st.st_mtime_ns, st.st_size)
    with _local_manifest_lock:
        if _local_manifest_cache["key"] == key:
            return _local_manifest_cache["order"]
    order = index_order()
    with _local_manifest_lock:
        _local_manifest_cache["key"] = key
        _local_manifest_cache["order"] = order
    return order


def _cloud_ensure_loaded():
    # 冷启动：先读 cloud-index.json 缓存出图，网络刷新由后台线程负责
    with _cloud_lock:
        if _cloud_state["loaded"]:
            return
    data = sync_module.load_cloud_manifest()
    with _cloud_lock:
        if not _cloud_state["loaded"]:
            _cloud_state["manifest"] = data if isinstance(data, dict) else None
            _cloud_state["loaded"] = True


def _cloud_reset():
    # 清空云态并删除本地清单缓存（开关切换/云后端变更时调用）
    with _cloud_lock:
        _cloud_state.update(
            manifest=None,
            missing=[],
            local=frozenset(),
            loaded=False,
            refreshing=False,
        )
    try:
        path = get_config().data_dir / sync_module.CLOUD_INDEX_FILENAME
        if path.exists():
            path.unlink()
    except OSError:
        pass
    _sync_status_reset()


# 顶栏同步状态：内存缓存远端清单 + 后台刷新，供主窗口低开销轮询
_sync_status_lock = threading.Lock()
_sync_status_state = {
    "manifest": None,
    "cache_loaded": False,
    "checked": False,
    "refreshing": False,
    "error": "",
    "updated_at": 0.0,
}
_sync_status_gen = 0


def _sync_status_reset():
    # 云配置变更：作废在途刷新并清空清单缓存
    global _sync_status_gen
    with _sync_status_lock:
        _sync_status_gen += 1
        _sync_status_state.update(
            manifest=None,
            cache_loaded=False,
            checked=False,
            refreshing=False,
            error="",
            updated_at=0.0,
        )


def _sync_status_invalidate():
    # 同步完成后远端清单已变化：作废在途刷新并标记待重拉（保留旧清单供离线时展示）
    global _sync_status_gen
    with _sync_status_lock:
        _sync_status_gen += 1
        _sync_status_state.update(
            checked=False,
            refreshing=False,
            error="",
        )


def _sync_status_set_manifest(manifest):
    # 复用已有拉取结果（启动自动同步/云清单刷新），避免重复请求远端
    with _sync_status_lock:
        _sync_status_state.update(
            manifest=manifest if isinstance(manifest, dict) else None,
            cache_loaded=True,
            checked=True,
            error="",
            updated_at=time.time(),
        )


def _sync_status_ensure_cache_locked():
    # 首次查询先读 cloud-index.json 缓存出值，网络刷新由后台线程完成
    if _sync_status_state["cache_loaded"]:
        return
    _sync_status_state["cache_loaded"] = True
    data = sync_module.load_cloud_manifest()
    if isinstance(data, dict):
        _sync_status_state["manifest"] = data


def _start_sync_status_refresh(force=False) -> bool:
    # 后台拉取远端清单（refreshing 去重；已检查过则仅 force 重拉）
    global _sync_status_gen
    with _sync_status_lock:
        if _sync_status_state["refreshing"]:
            return False
        if _sync_status_state["checked"] and not force:
            return False
        _sync_status_state["refreshing"] = True
        _sync_status_state["error"] = ""
        gen = _sync_status_gen
    threading.Thread(target=_sync_status_worker, args=(gen,), daemon=True).start()
    return True


def _sync_status_worker(gen):
    # 拉取远端清单并写入状态；代次不匹配（配置重置/同步完成）时丢弃结果
    try:
        data = sync_module.download_index()
        with _sync_status_lock:
            if gen != _sync_status_gen:
                return
            _sync_status_state.update(
                manifest=data if isinstance(data, dict) else None,
                cache_loaded=True,
                checked=True,
                refreshing=False,
                error="",
                updated_at=time.time(),
            )
    except Exception as e:
        logger.info("sync status refresh failed: %s", e)
        with _sync_status_lock:
            if gen != _sync_status_gen:
                return
            _sync_status_state.update(
                checked=True,
                refreshing=False,
                error=str(e),
                updated_at=time.time(),
            )


def _sync_status_snapshot(force=False) -> dict:
    # 组装顶栏所需状态：配置/清单差集/后台传输进度
    cfg = get_config()
    if not str(cfg.get("sync_type", "") or "").strip():
        return {"configured": False}
    with _sync_status_lock:
        _sync_status_ensure_cache_locked()
        need_refresh = force or not _sync_status_state["checked"]
    if need_refresh:
        _start_sync_status_refresh(force=force)
    with _sync_status_lock:
        manifest = _sync_status_state["manifest"]
        checked = _sync_status_state["checked"]
        refreshing = _sync_status_state["refreshing"]
        error = _sync_status_state["error"]
        checked_at = _sync_status_state["updated_at"]
    local = set(get_db().get_all_filenames() or [])
    remote_names = set()
    remote_ready = set()
    if isinstance(manifest, dict):
        for entry in manifest.get("memes") or []:
            if not isinstance(entry, dict):
                continue
            fname = entry.get("filename")
            if not sync_module._safe_remote_fname(fname):
                continue
            remote_names.add(fname)
            if sync_module._safe_sha(entry.get("sha256")):
                remote_ready.add(fname)
    local_missing = len(remote_ready - local) if manifest is not None else 0
    cloud_missing = len(local - remote_names) if manifest is not None else 0
    if manifest is not None:
        manifest_state = "ok"
    elif refreshing or not checked:
        manifest_state = "loading"
    elif error:
        manifest_state = "error"
    else:
        manifest_state = "missing"
    progress = sync_module.get_sync_progress()
    status = str(progress.get("status", "idle") or "idle")
    active = status in ("uploading", "downloading", "deleting")

    def _int(value):
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    files_done = _int(progress.get("files_done"))
    files_total = _int(progress.get("files_total"))
    return {
        "configured": True,
        "manifest_state": manifest_state,
        "refreshing": refreshing,
        "checked": checked,
        "error": error,
        "checked_at": checked_at,
        "local_count": len(local),
        "remote_count": len(remote_names),
        "local_missing": local_missing,
        "cloud_missing": cloud_missing,
        "synced": manifest is not None and local_missing == 0 and cloud_missing == 0,
        "transfer": {
            "active": active,
            "status": status,
            "direction": progress.get("direction", ""),
            "files_done": files_done,
            "files_total": files_total,
            "remaining": max(files_total - files_done, 0) if files_total else 0,
            "bytes_done": _int(progress.get("bytes_done")),
            "bytes_total": _int(progress.get("bytes_total")),
            "progress": _int(progress.get("progress")),
            "speed": _int(progress.get("speed")),
            "current_file": progress.get("current_file", "") or "",
        },
    }


def _cloud_view():
    # 可见云条目：本地文件名集合变化时重算差集，否则复用缓存
    with _cloud_lock:
        manifest = _cloud_state["manifest"]
        cached = _cloud_state["missing"]
        cached_local = _cloud_state["local"]
    if not manifest:
        return []
    local = frozenset(get_db().get_all_filenames())
    if local == cached_local:
        return cached
    missing = sync_module.cloud_missing(manifest, local)
    with _cloud_lock:
        if _cloud_state["manifest"] is manifest:
            _cloud_state["missing"] = missing
            _cloud_state["local"] = local
    return missing


def _start_cloud_refresh(fetched=None) -> bool:
    # 启动云端清单刷新线程（refreshing 中去重，未开云端直接返回）
    if not get_config().get("cloud_direct", False):
        return False
    with _cloud_lock:
        if _cloud_state["refreshing"]:
            return False
        _cloud_state["refreshing"] = True
    threading.Thread(target=_cloud_refresh_worker, args=(fetched,), daemon=True).start()
    return True


_thumb_autopush_lock = threading.Lock()
_thumb_autopush_running = False


def _start_thumb_autopush(worker) -> bool:
    # 启动缩略图静默补传线程（单飞去重，异常仅告警不外抛）
    global _thumb_autopush_running
    with _thumb_autopush_lock:
        if _thumb_autopush_running:
            return False
        _thumb_autopush_running = True

    def _run():
        global _thumb_autopush_running
        try:
            worker()
        except Exception as e:
            logger.warning("cloud thumb autopush failed: %s", e)
        finally:
            with _thumb_autopush_lock:
                _thumb_autopush_running = False

    threading.Thread(target=_run, daemon=True).start()
    return True


def _cloud_refresh_worker(fetched=None):
    # 后台拉云端清单 → 写缓存 → 差集 → 预取缩略图 → 通知前端
    try:
        data = fetched
        if data is None:
            data = sync_module.download_index()
        if isinstance(data, dict):
            sync_module.save_cloud_manifest(data)
            local = frozenset(get_db().get_all_filenames())
            missing = sync_module.cloud_missing(data, local)
            with _cloud_lock:
                _cloud_state.update(
                    manifest=data,
                    missing=missing,
                    local=local,
                    loaded=True,
                )
            _sync_status_set_manifest(data)
            cfg = get_config()
            if cfg.get("cloud_direct", False):
                try:
                    ready = sync_module.prefetch_thumbs(missing, cfg.thumbnail_dir)
                    logger.info(f"cloud prefetch: {ready}/{len(missing)}")
                except Exception as e:
                    logger.warning(f"cloud prefetch failed: {e}")
            _notify_cloud_ready()
        else:
            # 拉取失败：保留既有缓存，下次启动或保存设置时重试
            logger.info("cloud refresh: no manifest fetched")
    except Exception as e:
        logger.warning(f"cloud refresh failed: {e}")
    finally:
        with _cloud_lock:
            _cloud_state["refreshing"] = False


def _notify_cloud_ready():
    # 通知主窗口云端数据就绪（前端刷新搜索/计数/分组/标签）
    try:
        if HAS_WEBVIEW and webview.windows:
            webview.windows[0].evaluate_js("window.onCloudReady&&window.onCloudReady()")
    except Exception:
        pass


def _flatten_manifest_collection(node) -> list:
    # 清单分组节点子树展平：本组 filenames 在前，递归子组接后
    out = []
    for fname in node.get("filenames") or []:
        if isinstance(fname, str):
            out.append(fname)
    for child in node.get("children") or []:
        if isinstance(child, dict):
            out.extend(_flatten_manifest_collection(child))
    return out


def _find_manifest_collection(node_list, target, prefix=""):
    # 按全路径（父/子）在清单分组树中定位节点
    if not isinstance(node_list, list):
        return None
    for node in node_list:
        if not isinstance(node, dict):
            continue
        name = str(node.get("name") or "")
        path = f"{prefix}/{name}" if prefix else name
        if path == target:
            return node
        found = _find_manifest_collection(node.get("children") or [], target, path)
        if found is not None:
            return found
    return None


_THUMB_FETCH_LOCK = threading.Lock()
_THUMB_FETCH_QUEUE = []
_THUMB_FETCH_QUEUED = set()
_THUMB_FETCH_WAKE = threading.Event()
_THUMB_FETCH_RUNNING = [False]


def _enqueue_thumb_fetch(sha):
    # 云缩略图缺失时按需入队后台补拉（下载期间单飞防重，整批完成通知前端重载）
    with _THUMB_FETCH_LOCK:
        if sha in _THUMB_FETCH_QUEUED:
            return
        _THUMB_FETCH_QUEUED.add(sha)
        _THUMB_FETCH_QUEUE.append(sha)
        if not _THUMB_FETCH_RUNNING[0]:
            _THUMB_FETCH_RUNNING[0] = True
            threading.Thread(target=_thumb_fetch_worker, daemon=True).start()
    _THUMB_FETCH_WAKE.set()


def _thumb_fetch_worker():
    # 后台逐个预取队列中的云缩略图；整批完成后通知前端（滚动到缺图处即自愈，无需重启）
    fetched = False
    try:
        while True:
            _THUMB_FETCH_WAKE.wait()
            while True:
                with _THUMB_FETCH_LOCK:
                    if not _THUMB_FETCH_QUEUE:
                        _THUMB_FETCH_WAKE.clear()
                        break
                    sha = _THUMB_FETCH_QUEUE.pop(0)
                try:
                    n = sync_module.prefetch_thumbs(
                        [{"sha256": sha}], get_config().thumbnail_dir
                    )
                    if n:
                        fetched = True
                except Exception as e:
                    logger.warning(f"on-demand thumb {sha[:12]} failed: {e}")
                with _THUMB_FETCH_LOCK:
                    _THUMB_FETCH_QUEUED.discard(sha)
            if fetched:
                fetched = False
                _notify_cloud_ready()
    except Exception as e:
        logger.warning(f"thumb fetch worker failed: {e}")
    finally:
        with _THUMB_FETCH_LOCK:
            _THUMB_FETCH_RUNNING[0] = False


def _host_allowed(host: str, port: int) -> bool:
    """仅接受本地回环 Host，阻断 DNS rebinding / 跨站直连"""
    host = (host or "").strip()
    if not host:
        return False
    base = host.split(":")[0] if ":" in host else host
    if base not in ("127.0.0.1", "localhost"):
        return False
    if ":" in host and host.rsplit(":", 1)[-1] != str(port):
        return False
    return True


def _check_connectivity() -> dict:
    """检查互联网连接，返回 {ok, latency}"""
    import socket as _socket

    hosts = [("baidu.com", 80), ("www.baidu.com", 443)]
    for host, port in hosts:
        try:
            t0 = time.time()
            s = _socket.create_connection((host, port), timeout=3)
            s.close()
            latency = int((time.time() - t0) * 1000)
            return {"ok": True, "latency": f"{latency}ms"}
        except Exception:
            continue
    return {"ok": False, "latency": ""}


def _storage_dir_validation(new_dir, old_dir, protected=()):
    # 校验自定义存储目录，返回 (ok, error)
    if not new_dir or not isinstance(new_dir, str):
        return False, "目录不能为空"
    if not os.path.isabs(new_dir):
        return False, "请选择绝对路径"
    try:
        new = Path(new_dir).resolve()
        old = Path(old_dir).resolve()
    except OSError:
        return False, "路径无效"
    if new == old:
        return False, "与当前目录相同"
    if old in new.parents:
        return False, "不能选择当前目录的子目录"
    if new in old.parents:
        return False, "不能选择当前目录的上级目录"
    for p in protected:
        try:
            p = Path(p).resolve()
        except OSError:
            continue
        if new == p or new in p.parents or p in new.parents:
            return False, "不能选择应用数据/缩略图目录或其上下级目录"
    return True, ""


def _find_hotkey_window_position(cursor, work_area, width, height):
    """按固定候选顺序选择完整落入工作区的窗口位置。

    四个入参必须使用同一坐标系（本模块调用方传入物理像素）；返回值与该坐标系
    一致，再由调用方按 pywebview Window.move() 的 DPI 倍率换算。
    """
    cursor_x, cursor_y = cursor
    left, top, right, bottom = work_area
    candidates = (
        (cursor_x, cursor_y),
        (right - width, cursor_y),
        (cursor_x, bottom - height),
        (right - width, bottom - height),
    )
    for x, y in candidates:
        if left <= x and top <= y and x + width <= right and y + height <= bottom:
            return x, y
    return None


class _OPENFILENAMEW(ctypes.Structure):
    _fields_ = (
        ("lStructSize", ctypes.c_uint32),
        ("hwndOwner", ctypes.c_void_p),
        ("hInstance", ctypes.c_void_p),
        ("lpstrFilter", ctypes.c_wchar_p),
        ("lpstrCustomFilter", ctypes.c_wchar_p),
        ("nMaxCustFilter", ctypes.c_uint32),
        ("nFilterIndex", ctypes.c_uint32),
        ("lpstrFile", ctypes.c_wchar_p),
        ("nMaxFile", ctypes.c_uint32),
        ("lpstrFileTitle", ctypes.c_wchar_p),
        ("nMaxFileTitle", ctypes.c_uint32),
        ("lpstrInitialDir", ctypes.c_wchar_p),
        ("lpstrTitle", ctypes.c_wchar_p),
        ("Flags", ctypes.c_uint32),
        ("nFileOffset", ctypes.c_uint16),
        ("nFileExtension", ctypes.c_uint16),
        ("lpstrDefExt", ctypes.c_wchar_p),
        ("lCustData", ctypes.c_void_p),
        ("lpfnHook", ctypes.c_void_p),
        ("lpTemplateName", ctypes.c_wchar_p),
        ("pvReserved", ctypes.c_void_p),
        ("dwReserved", ctypes.c_uint32),
        ("FlagsEx", ctypes.c_uint32),
    )


class _BROWSEINFOW(ctypes.Structure):
    _fields_ = (
        ("hwndOwner", ctypes.c_void_p),
        ("pidlRoot", ctypes.c_void_p),
        ("pszDisplayName", ctypes.c_wchar_p),
        ("lpszTitle", ctypes.c_wchar_p),
        ("ulFlags", ctypes.c_uint32),
        ("lpfn", ctypes.c_void_p),
        ("lParam", ctypes.c_void_p),
        ("iImage", ctypes.c_int),
    )


def _window_hwnd(win):
    try:
        return int(win.native.Handle.ToInt64())
    except Exception:
        return None


def _win32_filter(file_types):
    """pywebview 风格过滤项 → Win32 通用对话框的双 NUL 过滤器串。"""
    pairs = []
    for item in file_types or ():
        m = re.match(r"^\s*(.*?)\s*\(([^)]*)\)\s*$", str(item))
        desc, pattern = (m.group(1), m.group(2)) if m else ("文件", str(item))
        pairs.append("%s (%s)" % (desc, pattern))
        pairs.append(pattern)
    if not pairs:
        pairs = ["所有文件 (*.*)", "*.*"]
    return "\0".join(pairs) + "\0\0"


def _run_on_sta_thread(func):
    """在专用 STA 线程执行 func（Win32 通用对话框要求 STA 且有自建消息循环）。"""
    box = {}

    def runner():
        try:
            ctypes.windll.ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
        except Exception:
            pass
        try:
            box["value"] = func()
        except Exception as e:
            box["error"] = e
        finally:
            try:
                ctypes.windll.ole32.CoUninitialize()
            except Exception:
                pass

    t = threading.Thread(target=runner, daemon=True)
    t.start()
    t.join()
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _native_file_dialog(
    kind,
    parent_hwnd=None,
    directory="",
    allow_multiple=False,
    save_filename="",
    file_types=(),
):
    """用 Win32 通用对话框取路径，返回元组或 None（取消/失败）。

    不走 pywebview：它的对话框要么在 JS API 工作线程创建（WinForms 模态框不显示、
    主窗口 WM_NULL 超时挂起），要么经 Control.Invoke 回到 UI 线程创建（CLR 回调
    需要 GIL，与持有 GIL 的 JS 线程互等，实测整窗挂死）。这里自建 STA 线程直接调
    comdlg32/shell32，不产生任何 CLR→Python 回调，因此不碰 GIL 交互。
    """
    open_flags = 0x00080000 | 0x00001000 | 0x00000800 | 0x00000008
    save_flags = 0x00080000 | 0x00000008 | 0x00000002

    def show():
        comdlg32 = ctypes.WinDLL("comdlg32", use_last_error=True)
        if kind == 20:  # webview.FileDialog.FOLDER
            shell32 = ctypes.WinDLL("shell32", use_last_error=True)
            ole32 = ctypes.WinDLL("ole32", use_last_error=True)
            shell32.SHBrowseForFolderW.argtypes = (ctypes.POINTER(_BROWSEINFOW),)
            shell32.SHBrowseForFolderW.restype = ctypes.c_void_p
            shell32.SHGetPathFromIDListW.argtypes = (
                ctypes.c_void_p,
                ctypes.c_wchar_p,
            )
            shell32.SHGetPathFromIDListW.restype = ctypes.c_int
            ole32.CoTaskMemFree.argtypes = (ctypes.c_void_p,)
            name_buf = ctypes.create_unicode_buffer(260)
            info = _BROWSEINFOW()
            info.hwndOwner = parent_hwnd
            info.pszDisplayName = ctypes.cast(name_buf, ctypes.c_wchar_p)
            info.lpszTitle = "选择文件夹"
            info.ulFlags = 0x1 | 0x40 | 0x10  # RETURNONLYFSDIRS|NEWDIALOGSTYLE|EDITBOX
            callback = None
            if directory:
                # BROWSEINFO 没有 initial-dir 字段：在 BFFM_INITIALIZED 里发
                # BFFM_SETSELECTIONW 选中传入目录；回调对象必须保持引用到对话框返回。
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                user32.SendMessageW.argtypes = (
                    ctypes.c_void_p,
                    ctypes.c_uint,
                    ctypes.c_void_p,
                    ctypes.c_wchar_p,
                )
                user32.SendMessageW.restype = ctypes.c_void_p
                browse_cb = ctypes.WINFUNCTYPE(
                    ctypes.c_int,
                    ctypes.c_void_p,
                    ctypes.c_uint,
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                )

                def _init_dir(hwnd, msg, lparam, data):
                    if msg == 1:  # BFFM_INITIALIZED
                        user32.SendMessageW(
                            hwnd, 0x0467, True, directory
                        )  # BFFM_SETSELECTIONW
                    return 0

                callback = browse_cb(_init_dir)
                info.lpfn = ctypes.cast(callback, ctypes.c_void_p)
            pidl = shell32.SHBrowseForFolderW(ctypes.byref(info))
            if not pidl:
                return None
            path_buf = ctypes.create_unicode_buffer(32768)
            # 优先用 Ex：SHGetPathFromIDListW 自身受 MAX_PATH 限制，给再大的缓冲区
            # 也拿不到超长路径（用户确认后会被当成取消）。Ex 显式传缓冲区长度。
            ok = 0
            try:
                shell32.SHGetPathFromIDListEx.argtypes = (
                    ctypes.c_void_p,
                    ctypes.c_wchar_p,
                    ctypes.c_uint32,
                    ctypes.c_uint32,
                )
                shell32.SHGetPathFromIDListEx.restype = ctypes.c_int
                ok = shell32.SHGetPathFromIDListEx(pidl, path_buf, len(path_buf), 0)
            except AttributeError:
                ok = shell32.SHGetPathFromIDListW(pidl, path_buf)
            ole32.CoTaskMemFree(pidl)
            return (path_buf.value,) if ok and path_buf.value else None

        comdlg32.CommDlgExtendedError.argtypes = ()
        comdlg32.CommDlgExtendedError.restype = ctypes.c_uint32
        comdlg32.GetOpenFileNameW.argtypes = (ctypes.POINTER(_OPENFILENAMEW),)
        comdlg32.GetOpenFileNameW.restype = ctypes.c_int
        comdlg32.GetSaveFileNameW.argtypes = (ctypes.POINTER(_OPENFILENAMEW),)
        comdlg32.GetSaveFileNameW.restype = ctypes.c_int
        call = comdlg32.GetOpenFileNameW if kind == 10 else comdlg32.GetSaveFileNameW
        m = re.search(r"\*\.(\w+)", " ".join(str(t) for t in file_types or ()))

        def _run(buf_chars):
            buf = ctypes.create_unicode_buffer(buf_chars)
            if save_filename:
                buf.value = save_filename
            ofn = _OPENFILENAMEW()
            ofn.lStructSize = ctypes.sizeof(_OPENFILENAMEW)
            ofn.hwndOwner = parent_hwnd
            ofn.lpstrFilter = _win32_filter(file_types)
            ofn.lpstrFile = ctypes.cast(buf, ctypes.c_wchar_p)
            ofn.nMaxFile = len(buf)
            ofn.lpstrInitialDir = directory or None
            if kind == 10:  # OPEN
                ofn.Flags = open_flags | (0x00000200 if allow_multiple else 0)
            else:  # SAVE
                ofn.Flags = save_flags
                # 补默认扩展名：用户只输入文件名时系统会自动加 .zip/.txt
                ofn.lpstrDefExt = m.group(1) if m else None
            if call(ctypes.byref(ofn)):
                return buf, 0
            return None, comdlg32.CommDlgExtendedError()

        result, err = _run(32768)
        # 多选路径总长可能超过初始缓冲区：按 FNERR_BUFFERTOOSMALL 逐级扩容，
        # 直到成功或达到上限；不要把"缓冲区不足"当成用户取消。
        for size in (131072, 524288, 1048576):
            if err != 0x3003:  # FNERR_BUFFERTOOSMALL
                break
            result, err = _run(size)
        if result is None:
            if err:
                logger.warning("file dialog failed, CommDlgExtendedError=0x%04x", err)
            return None
        buf = result
        raw = ctypes.string_at(ctypes.addressof(buf), ctypes.sizeof(buf)).decode(
            "utf-16-le", "ignore"
        )
        parts = [p for p in raw.split("\0") if p]
        if not parts:
            return None
        if kind == 10 and allow_multiple and len(parts) > 1:
            base = parts[0]
            return tuple(os.path.join(base, name) for name in parts[1:])
        return (parts[0],)

    return _run_on_sta_thread(show)


_DIALOG_LOCKS = {}
_DIALOG_LOCKS_GUARD = threading.Lock()


def _dialog_lock(win):
    """同一窗口同一时刻只允许一个模态对话框：重复点击不应再叠加第二个。"""
    key = id(win)
    with _DIALOG_LOCKS_GUARD:
        lock = _DIALOG_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _DIALOG_LOCKS[key] = lock
        return lock


def _window_drag_update(win_x, win_y, origin, last_move, dx, dy):
    # 窗口拖动一步计算：返回 (origin, last_move, target)。
    # origin 为空时记录拖动起点并返回（本次不动）；8ms 节流期内丢弃；
    # 否则按起点+总偏移移动到绝对目标（自愈，无累积滞后）。
    now = time.monotonic()
    if origin is None:
        return (win_x - dx, win_y - dy), now, None
    if now - last_move < 0.008:
        return origin, last_move, None
    return origin, now, (origin[0] + dx, origin[1] + dy)


class JsApi:
    """暴露给前端的 JS API"""

    def __init__(self, webui):
        self._webui = webui
        self._cfg = get_config()
        self._db = get_db()
        self._drag_origin = None
        self._drag_last_move = 0.0

    def _dialog(self, kind, **kw):
        """主窗口上下文打开文件对话框（owner 为主窗口，无需焦点恢复）"""
        win = webview.windows[0] if webview.windows else None
        if win is None:
            return None
        lock = _dialog_lock(win)
        if not lock.acquire(blocking=False):
            logger.debug("file dialog already open, ignore duplicate request")
            return None
        try:
            if platform.system() != "Windows":
                return win.create_file_dialog(kind, **kw)
            return _native_file_dialog(
                int(kind),
                _window_hwnd(win),
                directory=kw.get("directory", ""),
                allow_multiple=kw.get("allow_multiple", False),
                save_filename=kw.get("save_filename", ""),
                file_types=kw.get("file_types", ()),
            )
        except Exception as e:
            # 不再静默吞掉：参数不合法/平台不支持时前端只会看到"取消"，无从排查
            logger.warning("file dialog error (kind=%s): %s", kind, e)
            return None
        finally:
            lock.release()

    def _cloud_base(self) -> list:
        """可见云条目（无关键字/标签过滤）；云端直接使用关闭时返回空"""
        if not self._cfg.get("cloud_direct", False):
            return []
        _cloud_ensure_loaded()
        return _cloud_view()

    def _collection_path(self, collection_id, by_id=None) -> str:
        """分组 id → 全路径名（顶级/子级），供云条目按分组过滤"""
        if by_id is None:
            by_id = {r[0]: r for r in self._db.get_collections()}
        parts = []
        cur = collection_id
        seen = set()
        while cur is not None and cur in by_id and cur not in seen:
            seen.add(cur)
            _, name, parent_id, _ = by_id[cur]
            parts.append(str(name))
            cur = parent_id
        return "/".join(reversed(parts))

    def _cloud_filtered(self, keyword, tags, collection_id) -> list:
        """按关键字/标签/分组筛选云条目（最近使用 -3 不混云）"""
        if collection_id == -3:
            return []
        items = self._cloud_base()
        if not items:
            return []
        kw = (keyword or "").strip().lower()
        tag_set = set(tags) if tags else None
        path_prefix = None
        if collection_id is not None and collection_id > 0:
            path_prefix = self._collection_path(collection_id)
            if not path_prefix:
                return []
        out = []
        for it in items:
            if collection_id == -2 and not it["favorited"]:
                continue
            if collection_id == -4 and it["collections"]:
                continue
            if tag_set and not tag_set.issubset(it["tags"]):
                continue
            if kw:
                hay = (
                    it["name"] + " " + it["filename"] + " " + " ".join(it["tags"])
                ).lower()
                if kw not in hay and not pinyin_matches(
                    kw, it["name"], it["filename"], *it["tags"]
                ):
                    continue
            if path_prefix and not any(
                cp == path_prefix or cp.startswith(path_prefix + "/")
                for cp in it["collections"]
            ):
                continue
            out.append(it)
        return out

    def _cloud_order(self, collection_id):
        """当前云清单的展示顺序（文件名列表）；分组取子树序，其余取全局 memes 序"""
        with _cloud_lock:
            manifest = _cloud_state["manifest"]
        if not isinstance(manifest, dict):
            return None
        if collection_id is not None and collection_id > 0:
            path = self._collection_path(collection_id)
            node = (
                _find_manifest_collection(manifest.get("collections") or [], path)
                if path
                else None
            )
            if node is None:
                return []
            return _flatten_manifest_collection(node)
        order = []
        for m in manifest.get("memes") or []:
            if isinstance(m, dict) and isinstance(m.get("filename"), str):
                order.append(m["filename"])
        return order

    def _merge_manifest_order(self, local_rows, cloud_rows, order) -> list:
        """本地与云行按清单序穿插；不在清单的本地行保持原查询序排最前"""
        pos = {fname: i for i, fname in enumerate(order)}
        extras = [r for r in local_rows if r["filename"] not in pos]
        paired = [(pos[r["filename"]], r) for r in local_rows if r["filename"] in pos]
        cloud_out = [self._cloud_row(it) for it in cloud_rows]
        paired.extend(
            (pos[c["filename"]], c) for c in cloud_out if c["filename"] in pos
        )
        paired.sort(key=lambda t: t[0])
        rest = [c for c in cloud_out if c["filename"] not in pos]
        return extras + [r for _, r in paired] + rest

    def _sort_rows(self, rows, order, mode):
        """按 manifest/名称模式排序行（本地+云混合）；order 为空时保持原查询序"""
        if mode in ("manifest", "manifest_desc"):
            if not order:
                return rows
            pos = {fname: i for i, fname in enumerate(order)}
            extras = [r for r in rows if r["filename"] not in pos]
            paired = [(pos[r["filename"]], r) for r in rows if r["filename"] in pos]
            paired.sort(key=lambda t: t[0], reverse=(mode == "manifest_desc"))
            if mode == "manifest_desc":
                return [r for _, r in paired] + extras
            return extras + [r for _, r in paired]
        return sorted(
            rows,
            key=lambda r: _name_sort_key(r.get("name") or r["filename"]),
            reverse=(mode == "name_desc"),
        )

    def _cloud_row(self, it) -> dict:
        """云条目 → 前端行（无 id，cloud 标记，file_hash 为 sha256）"""
        fname = it["filename"].lower()
        return {
            "filename": it["filename"],
            "name": it["name"],
            "file_hash": it["sha256"],
            "from_stego": 0,
            "width": 0,
            "height": 0,
            "mime_type": "",
            "is_gif": fname.endswith(".gif"),
            "is_animated": False,
            "favorited": it["favorited"],
            "auto_play_gif": self._cfg.get("auto_play_gif", True),
            "hover_to_play": self._cfg.get("hover_to_play", False),
            "cloud": True,
        }

    def search_memes(
        self,
        keyword="",
        tags=None,
        collection_id=None,
        offset=0,
        limit=200,
        sort_mode="",
    ):
        """搜索表情，支持分页与 manifest/名称排序；有云行时按清单序穿插后切片"""
        if tags is not None and len(tags) == 0:
            tags = None
        mode = sort_mode if sort_mode in _SORT_MODES else ""
        fav_only = collection_id == -2
        recent_only = collection_id == -3
        uncategorized = collection_id == -4
        cid = None if (fav_only or recent_only or uncategorized) else collection_id
        cloud = self._cloud_filtered(keyword, tags, collection_id)
        order = self._cloud_order(collection_id) if cloud else None
        if mode in ("manifest", "manifest_desc"):
            # 云清单不可用时回退本地清单序（仍为空则退化为默认查询序）
            if not order:
                order = _local_manifest_order() or None
        elif mode:
            order = None
        sorting = bool(mode)
        merging = bool(cloud) and order is not None
        fetch_all = merging or sorting
        if recent_only:
            rows = self._db.get_recent(
                -1 if fetch_all else limit, 0 if fetch_all else offset
            )
        else:
            if cid is not None and cid > 0:
                cid = self._get_collection_ids_recursive(cid)
            rows = self._db.search(
                keyword=keyword,
                tags=tags,
                collection_id=cid,
                favorite_only=fav_only,
                uncategorized_only=uncategorized,
                offset=0 if fetch_all else offset,
                limit=-1 if fetch_all else limit,
            )
        favorited_ids = set()
        try:
            conn = self._db._get_conn()
            fav_rows = conn.execute("SELECT meme_id FROM favorites").fetchall()
            favorited_ids = {r[0] for r in fav_rows}
        except Exception:
            pass
        auto_gif = self._cfg.get("auto_play_gif", True)
        hover_play = self._cfg.get("hover_to_play", False)
        cache_dir = self._cfg.cache_dir
        result = []
        for r in rows:
            fname = r["filename"].lower()
            is_gif = r.get("mime_type", "").endswith("gif") or fname.endswith(".gif")
            # 动画检测：GIF 或 WebP 动图（直连路径优先，结果按文件名缓存）
            if is_gif:
                is_animated = True
            elif fname.endswith(".webp"):
                is_animated = self._anim_flag(
                    r["filename"], r.get("file_hash", ""), cache_dir
                )
            else:
                is_animated = False
            oname = r.get("original_name", "")
            if not oname:
                oname = os.path.splitext(r["filename"])[0]
            result.append(
                {
                    "id": r["id"],
                    "filename": r["filename"],
                    "name": oname,
                    "file_hash": r.get("file_hash", ""),
                    "from_stego": r.get("from_stego", 0),
                    "width": r.get("width", 0),
                    "height": r.get("height", 0),
                    "mime_type": r.get("mime_type", ""),
                    "is_gif": is_gif,
                    "is_animated": is_animated,
                    "favorited": r["id"] in favorited_ids,
                    "auto_play_gif": auto_gif,
                    "hover_to_play": hover_play,
                }
            )
        if sorting:
            # manifest/名称排序后统一切片（本地全量+云行已取回）
            combined = result
            if cloud:
                combined = combined + [self._cloud_row(it) for it in cloud]
            combined = self._sort_rows(combined, order, mode)
            return combined[offset : offset + limit]
        if merging:
            # 清单序穿插合并后统一切片（本地全量已取回）
            merged = self._merge_manifest_order(result, cloud, order)
            return merged[offset : offset + limit]
        if cloud:
            # 清单不可用回退：本地在前原序，云条目接尾分页跨两段切片
            local_total = self._db.count(
                keyword=keyword,
                tags=tags,
                collection_id=cid,
                favorite_only=fav_only,
                uncategorized_only=uncategorized,
            )
            start = max(0, offset - local_total)
            end = offset + limit - local_total
            if end > 0:
                result.extend(self._cloud_row(it) for it in cloud[start:end])
        return result

    def count_memes(self, keyword="", tags=None, collection_id=None) -> int:
        """统计符合搜索条件（关键字/标签/分组/收藏/最近使用）的表情总数，供分页"""
        if tags is not None and len(tags) == 0:
            tags = None
        fav_only = collection_id == -2
        recent_only = collection_id == -3
        uncategorized = collection_id == -4
        if recent_only:
            return self._db.count_recent()
        cid = None if (fav_only or recent_only or uncategorized) else collection_id
        if cid is not None and cid > 0:
            cid = self._get_collection_ids_recursive(cid)
        total = self._db.count(
            keyword=keyword,
            tags=tags,
            collection_id=cid,
            favorite_only=fav_only,
            uncategorized_only=uncategorized,
        )
        return total + len(self._cloud_filtered(keyword, tags, collection_id))

    def locate_meme(self, meme_id, page_size=MEME_PAGE):
        """定位表情在默认「全部」列表中的序号与页码（与 search_memes 默认视图同序）

        云清单合并顺序必须与 search_memes 的默认分支保持一致：改那里的
        `_cloud_filtered`/`_cloud_order`/`_merge_manifest_order` 时同步改这里。
        """
        try:
            mid = int(meme_id)
        except (TypeError, ValueError):
            return {"ok": False, "error": "无效的表情 id"}
        if mid <= 0:
            return {"ok": False, "error": "无效的表情 id"}
        try:
            size = int(page_size)
        except (TypeError, ValueError):
            size = MEME_PAGE
        size = size if size > 0 else MEME_PAGE
        mode = self._cfg.get("sort_mode", "")
        mode = mode if mode in _SORT_MODES else ""
        if mode:
            # 排序模式下与 search_memes 同序计算页码（本地全量+云行）
            rows = [
                {
                    "id": r["id"],
                    "filename": r["filename"],
                    "name": r.get("original_name")
                    or os.path.splitext(r["filename"])[0],
                }
                for r in self._db.search(limit=-1)
            ]
            cloud = self._cloud_filtered("", None, None)
            if cloud:
                rows = rows + [self._cloud_row(it) for it in cloud]
            order = self._cloud_order(None) if cloud else None
            if mode in ("manifest", "manifest_desc") and not order:
                order = _local_manifest_order() or None
            rows = self._sort_rows(rows, order, mode)
        else:
            rows = [{"id": i, "filename": f} for i, f in self._db.ordered_ids()]
            cloud = self._cloud_filtered("", None, None)
            if cloud:
                order = self._cloud_order(None)
                if order is not None:
                    rows = self._merge_manifest_order(rows, cloud, order)
        for idx, r in enumerate(rows):
            if r.get("id") == mid:
                return {
                    "ok": True,
                    "id": mid,
                    "index": idx,
                    "page": idx // size + 1,
                    "index_in_page": idx % size,
                    "total": len(rows),
                    "page_size": size,
                }
        return {"ok": False, "id": mid, "error": "表情不在默认列表中"}

    def get_tags(self) -> list:
        """标签列表（云端直接使用开启时并入云端独有标签）"""
        local = self._db.get_all_tags()
        if not self._cfg.get("cloud_direct", False):
            return local
        cloud = self._cloud_base()
        extra = {t for it in cloud for t in it["tags"] if t}
        if not extra:
            return local
        return sorted(set(local) | extra)

    def get_meme_tags(self, meme_id):
        """返回某表情的标签列表"""
        try:
            return self._db.get_meme_tags(meme_id) or []
        except Exception as e:
            logger.error(f"get_meme_tags error: {e}")
            return []

    def set_meme_tags(self, meme_id, tags):
        """覆盖式设置某表情的标签"""
        try:
            self._db.set_meme_tags(meme_id, tags or [])
            build_manifest()
            return True
        except Exception as e:
            logger.error(f"set_meme_tags error: {e}")
            return False

    def get_init_data(self) -> dict:
        """批返回初始化所需数据，减少 JS bridge 往返"""
        sort_mode = self._cfg.get("sort_mode", "manifest")
        memes = self.search_memes("", None, None, 0, MEME_PAGE, sort_mode)
        collections = self._sys_collections() + self._build_collection_tree()
        fields = get_plugin_manager().init_fields()
        return {
            "theme": self._cfg.get("theme", "dark"),
            "sort_mode": sort_mode,
            **self._cfg.grid_zoom_snapshot(),
            "memes": memes,
            "tags": self.get_tags(),
            "collections": collections,
            "hidden_collections": self._cfg.get("hidden_collections", []),
            "show_startup_animation": self._cfg.get("show_startup_animation", True),
            "hover_zoom": self._cfg.get("hover_zoom", True),
            "window_resize_enabled": self._cfg.get("window_resize_enabled", False),
            "startup_bg_color": fields.get("startup_bg_color") or _STARTUP_BG_COLOR,
            "startup_video_src": fields.get("startup_video_src")
            or _DEFAULT_STARTUP_VIDEO,
            "startup_media_duration_ms": fields.get("startup_media_duration_ms") or 0,
            "startup_media_type": fields.get("startup_media_type") or "",
            "plugin_buttons": fields.get("plugin_buttons") or [],
            "plugin_button_constraints": fields.get("plugin_button_constraints")
            or {"hide": [], "order": {}},
            "guide_ok": guide_ok() and not getattr(self._webui, "_init_debug", False),
            "agreement_required": getattr(self._webui, "_init_debug", False)
            or not agreement_accepted(),
        }

    def complete_guide(self) -> dict:
        """设置向导完成：写入配置 guide=ok 标记（虚拟首次运行不落盘）"""
        if not self._webui._init_debug:
            set_guide_ok()
        return {"ok": True}

    def accept_agreement(self) -> dict:
        """用户协议同意：写入 agreement.json 标记（同首次环境检测模式）"""
        accept_agreement()
        return {"ok": True}

    def get_meme_path(self, meme_id: int) -> str:
        """返回表情本地文件路径（供拖拽到外部应用），不存在返回空串"""
        row = self._db.get_by_id(meme_id)
        if not row:
            return ""
        return self._find_meme_file(row["filename"])

    def get_meme_paths(self, meme_ids: list) -> dict:
        """批量返回表情本地文件路径 {id: path}，供拖拽到外部应用"""
        out = {}
        for mid in meme_ids:
            try:
                row = self._db.get_by_id(int(mid))
                if row:
                    p = self._find_meme_file(row["filename"])
                    if p:
                        out[int(mid)] = p
            except Exception:
                continue
        return out

    def start_native_drag(self, meme_id: int) -> bool:
        """用 WinForms DoDragDrop 启动原生文件拖拽（QQ/微信可接收真实文件）"""
        row = self._db.get_by_id(meme_id)
        if not row:
            return False
        p = self._find_meme_file(row["filename"])
        if not p:
            return False
        try:
            from .native_drag import start_native_drag as _start

            ok = bool(_start(p))
            if ok:
                self._webui.schedule_hide()
            return ok
        except Exception:
            return False

    def copy_meme(self, meme_id):
        # 复制表情到剪贴板；copy_resize_mode: 0不处理 1webp缩放 2转gif
        # 3转gif隐写原图 4仅改后缀为gif
        row = self._db.get_by_id(meme_id)
        if not row:
            return {"ok": False, "status": "copy_failed"}
        path = self._find_meme_file(row["filename"])
        if not path:
            return {"ok": False, "status": "copy_failed"}
        resize_mode = int(self._cfg.get("copy_resize_mode", 4) or 0)
        resize_max = int(self._cfg.get("copy_resize_max", 200) or 200)
        avoid_webp = bool(self._cfg.get("copy_avoid_webp", False))
        match resize_mode:
            case 1:
                path = convert_image_mode_1(path, resize_max, avoid_webp) or path
            case 2:
                path = convert_image_mode_2(path, resize_max) or path
            case 3:
                path = convert_image_mode_3(path, resize_max) or path
            case 4:
                path = convert_image_mode_4(path, resize_max) or path
        # 复制微信等应用会把 WebP 当文件，故兜底把残余 WebP 转为 GIF/JPG
        # 模式 4 要求字节完全不变，不参与该兜底
        if avoid_webp and resize_mode != 4:
            path = convert_avoid_webp(path, resize_max)
        ok = copy_image_to_clipboard(path)
        if not ok:
            return {"ok": False, "status": "copy_failed"}
        if self._cfg.get("record_recent_use", True):
            self._db.record_use(meme_id)
        self._webui.schedule_hide()
        return {"ok": True, "status": "copied"}

    def toggle_favorite(self, meme_id: int) -> bool:
        return self._db.toggle_favorite(meme_id)

    def is_favorite(self, meme_id: int) -> bool:
        return self._db.is_favorite(meme_id)

    def rename_meme(self, meme_id: int, new_name: str) -> bool:
        if not new_name:
            return False
        try:
            self._db.update_meme(meme_id, original_name=new_name)
            build_manifest()
            return True
        except Exception as e:
            logging.getLogger(__name__).error(f"rename error: {e}")
            return False

    def _legacy_thumb_index(self, thumb_dir):
        """旧版 {id}_* 缩略图索引：id → 路径列表（一次目录扫描）"""
        index = {}
        try:
            with os.scandir(str(thumb_dir)) as it:
                for entry in it:
                    head, sep, _ = entry.name.partition("_")
                    if sep and head.isdigit():
                        index.setdefault(int(head), []).append(entry.path)
        except OSError:
            pass
        return index

    def _delete_meme_files(self, meme_id, legacy_thumbs=None) -> bool:
        """删除磁盘原图+缩略图+file_cache 条目；id 不存在返回 False

        legacy_thumbs 传入 _legacy_thumb_index() 结果时复用同一次扫描（批量删除）。
        """
        import os

        row = self._db.get_by_id(meme_id)
        if not row:
            return False
        file_path = self._find_meme_file(row["filename"])
        if file_path:
            try:
                os.remove(file_path)
            except Exception:
                pass
        thumb_dir = self._cfg.thumbnail_dir
        fhash = row.get("file_hash", "")
        if fhash:
            thumb = thumb_dir / f"{fhash}.webp"
            if thumb.exists():
                try:
                    thumb.unlink()
                except Exception:
                    pass
        if legacy_thumbs is None:
            legacy_glob = [str(f) for f in thumb_dir.glob(f"{meme_id}_*")]
        else:
            legacy_glob = legacy_thumbs.get(meme_id, ())
        for f in legacy_glob:
            try:
                os.remove(f)
            except Exception:
                pass
        if hasattr(self._webui, "_file_cache"):
            self._webui._file_cache.pop(row["filename"], None)
        if hasattr(self, "_file_cache"):
            self._file_cache.pop(row["filename"], None)
        return True

    def delete_meme(self, meme_id: int) -> bool:
        if not self._delete_meme_files(meme_id):
            return False
        self._db.delete_meme(meme_id)
        build_manifest()
        return True

    def delete_memes(self, meme_ids: list) -> dict:
        """批量删除，返回 {ok, deleted}"""
        ids = list(dict.fromkeys(int(x) for x in (meme_ids or [])))
        if not ids:
            return {"ok": True, "deleted": 0}
        deleted = 0
        legacy_thumbs = self._legacy_thumb_index(self._cfg.thumbnail_dir)
        for mid in ids:
            if self._delete_meme_files(mid, legacy_thumbs=legacy_thumbs):
                deleted += 1
        if deleted:
            self._db.delete_memes(ids)
            build_manifest()  # 只重建一次 manifest
        return {"ok": True, "deleted": deleted}

    # 递归获取分组及其所有子分组的 ID 列表
    def _get_collection_ids_recursive(self, collection_id):
        ids = [collection_id]
        children = self._db.get_child_collections(collection_id)
        for child in children:
            ids.extend(self._get_collection_ids_recursive(child["id"]))
        return ids

    # ── 表情包导出：显示名命名 + 目录镜像分组树 ──────────────

    def _export_name(self, name) -> str:
        """导出文件/文件夹名净化：非法字符替换为下划线，去首尾点与空格"""
        return (
            re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(name or ""))
            .strip()
            .strip(".")
            .strip()
        )

    def _export_base_name(self, row) -> str:
        """表情导出基础名（不含扩展名）：优先显示名，缺失回退原文件名"""
        name = (row.get("original_name") or "").strip()
        if not name:
            name = os.path.splitext(row["filename"])[0]
        return self._export_name(name) or f"meme_{row['id']}"

    def _export_rows(self, meme_ids, collection_id) -> list:
        """解析待导出表情：多选 id 或整个分组（含子分组）"""
        if meme_ids:
            rows = []
            for mid in dict.fromkeys(int(x) for x in meme_ids):
                row = self._db.get_by_id(mid)
                if row:
                    rows.append(row)
            return rows
        if collection_id is not None:
            return self._db.search(
                collection_id=self._get_collection_ids_recursive(collection_id),
                limit=100000,
            )
        return []

    def _export_row_dirs(self, rows) -> dict:
        """表情 id → 全分组路径（顶级→子级）；多组归属取最深组，未分组为空"""
        by_id = {r[0]: r for r in self._db.get_collections()}

        def walk(cid):
            parts = []
            cur = cid
            seen = set()
            while cur is not None and cur in by_id and cur not in seen:
                seen.add(cur)
                parts.append(self._export_name(by_id[cur][1]) or str(cur))
                cur = by_id[cur][2]
            return parts[::-1]

        ids = [r["id"] for r in rows]
        members = {}
        if ids:
            conn = self._db._get_conn()
            for i in range(0, len(ids), 500):
                chunk = ids[i : i + 500]
                ph = ",".join("?" for _ in chunk)
                sql = (
                    "SELECT meme_id, collection_id FROM meme_collections "
                    "WHERE meme_id IN (" + ph + ")"
                )
                for mid, cid in conn.execute(sql, chunk):
                    members.setdefault(mid, []).append(cid)
        dirs = {}
        for r in rows:
            cids = members.get(r["id"], [])
            best = min(cids, key=lambda c: (-len(walk(c)), c)) if cids else None
            dirs[r["id"]] = walk(best) if best is not None else []
        return dirs

    def export_memes(self, target_dir=None, meme_ids=None, collection_id=None) -> dict:
        """导出表情包：文件名用显示名，目录结构镜像分组树；target_dir 为空弹目录选择"""
        if not target_dir:
            result = self._dialog(webview.FileDialog.FOLDER)
            if not result:
                return {"ok": False, "cancelled": True}
            target_dir = result[0] if isinstance(result, (tuple, list)) else result
        rows = self._export_rows(meme_ids, collection_id)
        if not rows:
            return {"ok": True, "exported": 0, "skipped": 0, "dir": target_dir}
        file_map = {}
        for root, _, files in os.walk(self._cfg.cache_dir):
            for fn in files:
                file_map.setdefault(fn, os.path.join(root, fn))
        dirs = self._export_row_dirs(rows)
        seen = {}
        exported = 0
        skipped = 0
        import shutil

        for row in rows:
            src = file_map.get(row["filename"], "")
            if not src or not os.path.isfile(src):
                skipped += 1
                continue
            dest_dir = os.path.join(target_dir, *dirs[row["id"]])
            try:
                os.makedirs(dest_dir, exist_ok=True)
                base = self._export_base_name(row)
                ext = os.path.splitext(row["filename"])[1]
                d = seen.setdefault(os.path.normcase(dest_dir), {})
                k = os.path.normcase(base + ext)
                if k in d:
                    d[k] += 1
                    fname = f"{base} ({d[k]}){ext}"
                else:
                    d[k] = 1
                    fname = base + ext
                shutil.copy2(src, os.path.join(dest_dir, fname))
                exported += 1
            except OSError:
                skipped += 1
        return {"ok": True, "exported": exported, "skipped": skipped, "dir": target_dir}

    # 虚拟分组（收藏/最近/未分类）计数，含云端贡献
    def _sys_collections(self) -> list:
        show_uncat = self._cfg.get("show_uncategorized", True)
        sys_cols = [
            {"id": -2, "name": "收藏夹", "count": self._db.count(favorite_only=True)},
            {"id": -3, "name": "最近使用", "count": len(self._db.get_recent(9999))},
        ]
        if show_uncat:
            sys_cols.append(
                {
                    "id": -4,
                    "name": "未分类",
                    "count": self._db.count(uncategorized_only=True),
                }
            )
        cloud = self._cloud_base()
        if cloud:
            sys_cols[0]["count"] += sum(1 for it in cloud if it["favorited"])
            if show_uncat:
                sys_cols[2]["count"] += sum(1 for it in cloud if not it["collections"])
        return sys_cols

    # 构建嵌套分组树并统计各分组成员数（cloud 由顶层传入避免逐节点重算）
    def _build_collection_tree(self, parent_id=None, cloud=None):
        raw = self._db.get_collections()
        if cloud is None:
            cloud = self._cloud_base()
        by_id = {r[0]: r for r in raw} if cloud else None
        result = []
        for cid, name, pid, _ in raw:
            if pid != parent_id:
                continue
            children = self._build_collection_tree(parent_id=cid, cloud=cloud)
            all_ids = self._get_collection_ids_recursive(cid)
            cnt = self._db.count(collection_id=all_ids)
            if cloud:
                path = self._collection_path(cid, by_id)
                cnt += sum(
                    1
                    for it in cloud
                    if any(
                        cp == path or cp.startswith(path + "/")
                        for cp in it["collections"]
                    )
                )
            item = {"id": cid, "name": name, "count": cnt}
            if children:
                item["children"] = children
            result.append(item)
        return result

    def get_collections(self) -> list:
        return self._sys_collections() + self._build_collection_tree()

    def get_child_collections(self, parent_id: int) -> list:
        return self._db.get_child_collections(parent_id)

    def search_collections(self, keyword: str = "") -> list:
        """按名称搜索已有分组（顶层 + 子分组），供添加分组弹窗下拉框"""
        kw = (keyword or "").strip().lower()
        out = []
        for item in self._flatten_collections():
            if not kw or kw in item["name"].lower():
                out.append(
                    {"id": item["id"], "name": item["name"], "depth": item["depth"]}
                )
        return out[:20]

    def get_collection_members(self, collection_id: int) -> list:
        """返回分组内表情成员，供添加分组弹窗右侧栏展示"""
        try:
            return self._db.search(collection_id=collection_id, limit=5000) or []
        except Exception:
            return []

    def _flatten_collections(self) -> list:
        """展平分组树（含子分组），带 depth"""
        out = []

        def walk(items, depth):
            for c in items:
                if c.get("id", 0) > 0:
                    out.append({"id": c["id"], "name": c["name"], "depth": depth})
                for ch in c.get("children", []) or []:
                    walk([ch], depth + 1)

        walk(self._build_collection_tree(), 0)
        return out

    def add_to_collection(self, meme_id: int, name: str) -> bool:
        cid = self._db.create_collection(name)
        if cid < 0:
            return False
        self._db.add_to_collection(meme_id, cid)
        return True

    def add_to_existing_collection(self, meme_id: int, collection_id: int) -> bool:
        try:
            self._db.add_to_collection(meme_id, collection_id)
            return True
        except Exception:
            return False

    def batch_add_to_collection(
        self, meme_ids: list, collection_id: int = 0, name: str = ""
    ) -> dict:
        """批量加入分组（追加语义）；collection_id<=0 时按 name 创建/复用顶层分组"""
        ids = list(dict.fromkeys(int(x) for x in (meme_ids or [])))
        try:
            cid = int(collection_id or 0)
            if cid <= 0:
                name = (name or "").strip()
                if not name:
                    return {"ok": False, "error": "分组名为空"}
                cid = self._db.create_collection(name)
                if cid < 0:
                    return {"ok": False}
            added = self._db.add_memes_to_collection(ids, cid)
            if added:
                build_manifest()
            return {"ok": True, "added": added}
        except Exception:
            return {"ok": False}

    def batch_move_to_collection(
        self, meme_ids: list, from_id: int, to_id: int = 0, name: str = ""
    ) -> dict:
        """批量从 from 分组（含子分组）移动到 to 分组；to_id<=0 时按 name 建目标"""
        ids = list(dict.fromkeys(int(x) for x in (meme_ids or [])))
        try:
            # 分组视图递归展示子分组成员，移出时需从整棵子树移除才算真正"移走"
            from_ids = self._get_collection_ids_recursive(int(from_id))
            cid = int(to_id or 0)
            if cid <= 0:
                name = (name or "").strip()
                if not name:
                    return {"ok": False, "error": "分组名为空"}
                cid = self._db.create_collection(name)
                if cid < 0:
                    return {"ok": False}
            # create_collection 会复用同名顶层分组（可能是源分组自身），解析后统一校验：
            # 移入源分组自身或其子分组 = 移出后又加回递归视图，等于没移动，拒绝
            if cid in from_ids:
                return {"ok": False, "error": "不能移动到当前分组自身或其子分组"}
            moved = self._db.move_memes_to_collection(ids, from_ids, cid)
            # moved==0 时成员关系仍可能变化（成员已在目标、仅从源移除），manifest 需重建
            if ids:
                build_manifest()
            return {"ok": True, "moved": moved}
        except Exception:
            return {"ok": False}

    def move_meme_to_folder(self, meme_id: int, to_id: int, from_id: int = 0) -> dict:
        """拖拽移动单个表情到目标分组（支持拖入当前分组的子分组，不做源子树校验）"""
        try:
            mid = int(meme_id)
            cid = int(to_id or 0)
            if cid <= 0:
                return {"ok": False, "error": "目标分组不存在"}
            fid = int(from_id or 0)
            if fid > 0:
                from_ids = self._get_collection_ids_recursive(fid)
                moved = self._db.move_memes_to_collection([mid], from_ids, cid)
                if moved == 0:
                    # 表情不在源子树（边界情况），直接追加到目标
                    self._db.add_to_collection(mid, cid)
            else:
                self._db.add_to_collection(mid, cid)
            build_manifest()
            return {"ok": True}
        except Exception:
            return {"ok": False}

    def batch_add_tags(self, meme_ids: list, tags: list) -> dict:
        """批量合并追加标签（不清空各表情已有标签），返回 {ok, count}"""
        try:
            ids = list(dict.fromkeys(int(x) for x in (meme_ids or [])))
            count = self._db.add_tags_to_memes(ids, list(tags or []))
            build_manifest()
            return {"ok": True, "count": count}
        except Exception:
            return {"ok": False}

    def set_collection_members(self, collection_id: int, meme_ids: list) -> bool:
        """批量设置分组内成员（先清空再写入），供添加分组弹窗确定时保存右侧列表"""
        try:
            self._db.set_collection_members(collection_id, meme_ids)
            build_manifest()
            return True
        except Exception:
            return False

    def set_collection_members_new(self, name: str, meme_ids: list) -> dict:
        """创建新分组并批量设置成员，返回 {ok, id}"""
        try:
            if self._db.collection_exists(name):
                return {"ok": False, "error": "同名分组已存在，请从下拉框选择已有分组"}
            cid = self._db.create_collection(name)
            if cid < 0:
                return {"ok": False}
            self._db.set_collection_members(cid, meme_ids)
            build_manifest()
            return {"ok": True, "id": cid}
        except Exception:
            return {"ok": False}

    def reorder_memes(self, meme_ids: list) -> bool:
        try:
            self._db.reorder_memes(meme_ids)
            build_manifest()
            return True
        except Exception:
            return False

    def reorder_collections(self, collection_ids: list) -> bool:
        try:
            self._db.reorder_collections(collection_ids)
            build_manifest()
            return True
        except Exception:
            return False

    def reorder_collection_members(self, collection_id: int, meme_ids: list) -> bool:
        try:
            self._db.reorder_collection_members(collection_id, meme_ids)
            build_manifest()
            return True
        except Exception:
            return False

    def delete_collection(self, collection_id: int) -> bool:
        try:
            self._db.delete_collection(collection_id)
            return True
        except Exception:
            return False

    def rename_collection(self, collection_id: int, new_name: str) -> bool:
        if not new_name:
            return False
        try:
            self._db.rename_collection(collection_id, new_name)
            build_manifest()
            return True
        except Exception:
            return False

    def create_subcollection(self, name: str, parent_id: int) -> dict:
        depth = self._db.get_collection_depth(parent_id)
        if depth >= 1:
            return {"ok": False, "error": "最大支持1层小分组"}
        cid = self._db.create_collection(name, parent_id=parent_id)
        if cid < 0:
            return {"ok": False}
        return {"ok": True, "id": cid}

    def record_meme_use(self, meme_id: int) -> bool:
        try:
            self._db.record_use(meme_id)
            return True
        except Exception:
            return False

    def remove_from_recent(self, meme_id: int) -> bool:
        try:
            self._db.remove_from_recent(meme_id)
            return True
        except Exception:
            return False

    def clear_recent(self) -> bool:
        try:
            self._db.clear_recent()
            return True
        except Exception:
            return False

    def remove_from_collection(self, meme_id: int, collection_id: int) -> bool:
        self._db.remove_from_collection(meme_id, collection_id)
        return True

    def log(self, msg, level="info"):
        """供前端输出调试日志到终端"""
        getattr(logger, level, logger.info)(msg)

    def rescan_cache(self) -> bool:
        self._webui.scan_cache()
        return True

    # 非阻塞检查更新：新鲜缓存即返，首次/过期/force 触发后台检查返回 pending
    def check_update(self, debug=False, force=False) -> dict:
        info = updater.update_info(force=bool(debug) or bool(force))
        if debug or self._webui._update_debug:
            info["has_update"] = True
        return info

    def open_url(self, url: str) -> bool:
        """用系统默认浏览器打开外链（更新跳商店/关于页），仅允许 http(s)"""
        from urllib.parse import urlparse

        if urlparse(url or "").scheme not in ("http", "https"):
            return False
        try:
            if platform.system() == "Windows":
                os.startfile(url)
            elif platform.system() == "Darwin":
                import subprocess

                subprocess.Popen(["open", url])
            else:
                import subprocess

                subprocess.Popen(["xdg-open", url])
            return True
        except Exception:
            return False

    def start_download(self, url: str) -> bool:
        return updater.start_download(url)

    def get_download_progress(self) -> dict:
        return updater.get_download_progress()

    def run_downloaded_installer(self) -> bool:
        path = updater.last_downloaded_path()
        ok = updater.run_downloaded_installer()
        if ok:
            self._webui._schedule_quit(path)
        return ok

    def rerun_installer(self) -> bool:
        """重新运行已下载的安装包（启动失败后不必重新下载）"""
        path = updater.last_downloaded_path()
        if not path:
            return False
        ok = updater.run_installer(path)
        if ok:
            self._webui._schedule_quit(path)
        return ok

    def download_update(self, url: str) -> dict:
        """同步下载（旧版，保留兼容）"""
        path = updater.download_release(url)
        if not path:
            return {"ok": False, "error": "download failed"}
        ok = updater.run_installer(path)
        return {"ok": ok, "error": "" if ok else "run installer failed"}

    def check_connectivity(self) -> dict:
        return _check_connectivity()

    def download_original_image(self, url: str) -> dict:
        """下载浏览器来源的原始图片，或导入本地文件"""
        s = url.strip()
        # 本地文件：file:// URI 或裸绝对路径
        local_path = None
        if s.startswith("file://"):
            from urllib.parse import unquote, urlparse

            local_path = unquote(urlparse(s).path)
            # Windows: file:///C:/path → /C:/path → 去掉前导 /
            if len(local_path) > 3 and local_path[2] == ":":
                local_path = local_path.lstrip("/")
        elif s.startswith("/") and os.path.isfile(s):
            local_path = s
        elif len(s) > 2 and s[1] == ":" and os.path.isfile(s):
            # Windows 裸路径: C:\Users\...
            local_path = s
        if local_path:
            return self._import_with_similar_decision(
                local_path, os.path.basename(local_path)
            )

        clean_url = _strip_url_modifiers(s)

        # 网络图片原图下载
        if not self._cfg.get("try_original_image", False):
            return {"ok": False, "error": "功能未启用"}
        conn = _check_connectivity()
        if not conn["ok"]:
            return {"ok": False, "error": "无网络连接"}
        import shutil
        import tempfile
        from urllib.error import URLError
        from urllib.parse import urlparse
        from urllib.request import urlopen

        # 从 URL 路径推断扩展名
        parsed_path = urlparse(clean_url).path
        _, ext = os.path.splitext(parsed_path)
        ext = ext.lower() if ext else ""
        allowed_img_ext = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}

        # URL 路径无扩展名时，从响应 Content-Type 推断
        need_type = not ext or ext not in allowed_img_ext

        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".download")
        tmp_path = tmp.name
        tmp.close()
        try:
            with urlopen(clean_url, timeout=15) as resp:
                if need_type:
                    ct = resp.headers.get("Content-Type", "")
                    content_type = ct.split(";")[0].strip()
                    type_map = {
                        "image/gif": ".gif",
                        "image/png": ".png",
                        "image/jpeg": ".jpg",
                        "image/webp": ".webp",
                        "image/bmp": ".bmp",
                    }
                    ext = type_map.get(content_type, ".png")
                with open(tmp_path, "wb") as f:
                    shutil.copyfileobj(resp, f)
            # 重命名为正确扩展名
            final_path = tmp_path + ext
            os.rename(tmp_path, final_path)
            r = self._import_with_similar_decision(
                final_path, os.path.splitext(os.path.basename(clean_url))[0] or None
            )
            return r
        except URLError as e:
            return {"ok": False, "error": f"下载失败: {e.reason}"}
        except Exception as e:
            return {"ok": False, "error": str(e)}
        finally:
            try:
                os.unlink(tmp_path)
            except Exception:
                pass
            try:
                os.unlink(tmp_path + ext)
            except Exception:
                pass

    def _import_with_similar_decision(self, path, oname=""):
        """单图导入决策：哈希命中提示已存在；内容近似转相似（委托 WebUI 统一逻辑）"""
        return self._webui._import_with_similar_decision(path, oname)

    def resolve_similar_import(self, token: str, action: str) -> dict:
        """响应用户对相似图的导入决策（action: discard/keep_old/keep_new/keep_both）"""
        item = _pop_pending_similar(token)
        if not item:
            return {"ok": False, "error": "决策已过期，请重新导入"}
        path = item["path"]
        action = action or "keep_new"
        # 取最相似候选（distance 最小）作为"旧图"：定位跳转与 keep_new 替换共用
        cands = item.get("candidates") or []
        best_id = (
            min(cands, key=lambda c: c.get("distance", 99))["id"] if cands else None
        )
        if action in ("discard", "keep_old"):
            # 丢弃/仅保留旧图：删掉待决策临时文件，不导入
            try:
                os.unlink(path)
            except OSError:
                pass
            return {
                "ok": True,
                "action": action,
                "imported": False,
                "existing_id": best_id or 0,
            }
        try:
            r = self._webui._do_import(
                [path], [item.get("oname")] if item.get("oname") else None
            )
        except Exception as e:
            logger.error("resolve similar import error: %s", e)
            return {"ok": False, "error": "导入失败"}
        finally:
            try:
                os.unlink(path)  # 清理待决策临时文件
            except OSError:
                pass
        ids = r.get("ids") or []
        if ids:
            replaced = False
            if action == "keep_new" and best_id:
                # keep_new：导入新图并替换旧图——完整删除链（文件+缩略图+缓存+DB）
                try:
                    replaced = self.delete_meme(best_id)
                except Exception as e:
                    logger.error("keep_new 替换旧图失败: %s", e)
            return {
                "ok": True,
                "id": ids[0],
                "imported": True,
                "replaced": replaced,
            }
        if r.get("rejected"):
            return {"ok": False, "error": "文件超过大小/分辨率限制，已跳过"}
        return {"ok": False, "error": "导入失败"}

    def resolve_overlimit_import(self, token: str, action: str) -> dict:
        """响应用户对超限图片的导入决策（action: keep 保留 / cancel 取消导入）"""
        item = _pop_pending_overlimit(token)
        if not item:
            return {"ok": False, "error": "决策已过期，请重新导入"}
        path = item["path"]
        if (action or "cancel") != "keep":
            # 取消导入：删除待决策临时文件，不导入
            try:
                os.unlink(path)
            except OSError:
                pass
            return {"ok": True, "cancelled": True}
        try:
            r = self._webui._do_import(
                [path],
                [item.get("oname")] if item.get("oname") else None,
                allow_overlimit=True,
            )
        except Exception as e:
            logger.error("resolve overlimit import error: %s", e)
            return {"ok": False, "error": "导入失败"}
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        ids = r.get("ids") or []
        if ids:
            return {"ok": True, "id": ids[0], "imported": True}
        if r.get("skipped_dup"):
            return {
                "ok": False,
                "duplicate": True,
                "existing_id": (r.get("dup_ids") or [0])[0],
                "error": "已存在相同表情包",
            }
        return {"ok": False, "error": "导入失败"}

    def get_sync_progress(self) -> dict:
        return sync_module.get_sync_progress()

    def get_sync_status(self, force: bool = False) -> dict:
        """顶栏同步状态：是否配置云端、清单差集、后台传输进度（force 重拉清单）"""
        try:
            return _sync_status_snapshot(bool(force))
        except Exception as e:
            logger.warning("get_sync_status error: %s", e)
            return {
                "configured": bool(get_config().get("sync_type", "")),
                "manifest_state": "error",
                "error": str(e),
                "transfer": {"active": False, "status": "idle"},
            }

    def sync_push(self) -> dict:
        try:
            self._webui.ensure_local_thumbs()
            r = sync_module.push()
            r["ok"] = True
            return r
        except Exception as e:
            return {
                "ok": False,
                "error": str(e),
                "failed_files": sync_module.get_sync_progress().get("failed_items", []),
            }
        finally:
            _sync_status_invalidate()

    def sync_pull(self) -> dict:
        try:
            r = sync_module.pull()
            r["ok"] = True
            return r
        except Exception as e:
            return {
                "ok": False,
                "error": str(e),
                "failed_files": sync_module.get_sync_progress().get("failed_items", []),
            }
        finally:
            _sync_status_invalidate()

    def run_auto_sync(self) -> dict:
        """启动时自动同步：根据配置拉取远端索引和/或全量同步"""
        result = {"fetched": False, "synced": False, "error": ""}
        sync_type = self._cfg.get("sync_type", "")
        if not sync_type:
            return result
        fetched = None
        try:
            if self._cfg.get("sync_auto_fetch_index", False):
                from .sync import download_index

                fetched = download_index()
                result["fetched"] = fetched is not None
                if isinstance(fetched, dict):
                    _sync_status_set_manifest(fetched)
            if self._cfg.get("cloud_direct", False):
                # 云端直接使用：复用本次 fetch 结果（fetch 关闭则线程内自拉）
                _start_cloud_refresh(fetched)
                if self._cfg.get("cloud_thumb_auto_push", True):
                    # 启动静默补传：生成本地缺失缩略图并差集上传云端
                    _start_thumb_autopush(self._auto_push_thumbs)
            if self._cfg.get("sync_auto_sync", False):
                from .sync import pull

                r = pull()
                result["synced"] = r.get("downloaded", 0) > 0
        except Exception as e:
            result["error"] = str(e)
        return result

    def _auto_push_thumbs(self):
        """启动静默补传：本地缺失缩略图先补齐，再差集上传云端"""
        if not self._cfg.get("cloud_thumb_auto_push", True):
            return
        self._webui.ensure_local_thumbs()
        n = sync_module.auto_push_thumbs()
        if n:
            logger.info("cloud thumb auto-push: uploaded %d", n)

    def cloud_refresh(self) -> bool:
        """手动触发云端清单刷新与缩略图预取（刷新按钮；开关/refreshing 中去重）"""
        return _start_cloud_refresh()

    def cloud_download(self, filename: str) -> dict:
        """下载云端缺失表情：校验→去重入库→自动复制；标签/分组/收藏异步后补"""
        import hashlib

        if not self._cfg.get("cloud_direct", False):
            return {"ok": False, "status": "disabled"}
        if not self._cfg.get("sync_type", ""):
            return {"ok": False, "status": "no_sync"}
        entry = next(
            (it for it in self._cloud_base() if it["filename"] == filename), None
        )
        if entry is None:
            return {"ok": False, "status": "not_found"}
        with _cloud_inflight_lock:
            if filename in _cloud_inflight:
                return {"ok": False, "status": "busy"}
            _cloud_inflight.add(filename)
        cfg = self._cfg
        sha = entry["sha256"]
        ext = os.path.splitext(filename)[1].lower() or ".png"
        tmp = None
        try:
            fd, tmp_name = tempfile.mkstemp(
                prefix="cloud-", suffix=ext, dir=str(cfg.cache_dir)
            )
            os.close(fd)
            tmp = Path(tmp_name)
            remote_root = sync_module._remote_root(cfg).rstrip("/")
            remote_path = f"{remote_root}/{sync_module.REMOTE_MEME_DIR}/{filename}"
            if not sync_module.download_single(remote_path, tmp):
                return {"ok": False, "status": "download_failed"}
            h = hashlib.sha256()
            with open(tmp, "rb") as f:
                for chunk in iter(lambda: f.read(65536), b""):
                    h.update(chunk)
            if h.hexdigest() != sha:
                return {"ok": False, "status": "sha_mismatch"}
            fsize = tmp.stat().st_size
            if exceeds_import_limit(fsize):
                return {"ok": False, "status": "too_large"}
            w = hgt = 0
            if HAS_PIL:
                try:
                    with PILImage.open(tmp) as img:
                        w, hgt = img.size
                except Exception:
                    return {"ok": False, "status": "invalid_image"}
                if exceeds_import_limit(0, w, hgt):
                    return {"ok": False, "status": "too_large"}
            src_phash = _perceptual_hash_path(tmp)
            with _IMPORT_LOCK:
                existing = self._db.get_by_hash(sha)
                if existing:
                    meme_id = existing["id"]
                    try:
                        tmp.unlink()
                        tmp = None
                    except OSError:
                        pass
                else:
                    dst = cfg.cache_dir / filename
                    os.replace(tmp, dst)
                    tmp = None
                    meme_id = self._db.add_meme(
                        filename=filename,
                        file_hash=sha,
                        width=w,
                        height=hgt,
                        file_size=fsize,
                        mime_type=f"image/{ext[1:]}",
                        original_name=entry["name"],
                        perceptual_hash=src_phash,
                    )
            with _cloud_lock:
                _cloud_state["missing"] = [
                    m for m in _cloud_state["missing"] if m["filename"] != filename
                ]
            threading.Thread(
                target=self._cloud_backfill, args=(meme_id, entry), daemon=True
            ).start()
            copied = False
            try:
                copied = bool(self.copy_meme(meme_id).get("ok"))
            except Exception as e:
                logger.warning(f"cloud copy failed: {e}")
            return {
                "ok": True,
                "status": "copied" if copied else "imported",
                "id": meme_id,
            }
        finally:
            if tmp is not None:
                try:
                    tmp.unlink()
                except OSError:
                    pass
            with _cloud_inflight_lock:
                _cloud_inflight.discard(filename)

    def _cloud_backfill(self, meme_id, entry):
        """异步补齐云端元数据：标签/分组/收藏 + 重建 manifest + 通知前端刷新"""
        try:
            tags = [t for t in entry.get("tags") or [] if t]
            if tags:
                self._db.add_tags_to_memes([meme_id], tags)
            for path in entry.get("collections") or []:
                cid = None
                for seg in str(path).split("/"):
                    if not seg:
                        continue
                    cid = self._db.create_collection(seg, parent_id=cid)
                    if cid is None or cid < 0:
                        break
                if cid and cid > 0:
                    self._db.add_to_collection(meme_id, cid)
            if entry.get("favorited"):
                self._db.add_favorite(meme_id)
            build_manifest()
            _notify_cloud_ready()
        except Exception as e:
            logger.warning(f"cloud backfill failed: {e}")

    def sync_test(self) -> str:
        try:
            from .sync import sync_test as _test

            return _test()
        except Exception as e:
            return str(e)

    def import_memes(self) -> bool:
        # 通过系统文件对话框选择导入（后台执行，避免大数量导入阻塞界面）
        result = self._dialog(
            webview.FileDialog.OPEN,
            allow_multiple=True,
            file_types=("图片文件 (*.png;*.jpg;*.jpeg;*.gif;*.webp;*.bmp)",),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        paths = list(result)
        if not start_import_job(self._webui, paths, None, False, ""):
            return {"ok": False, "error": "已有导入在进行中"}
        return {"ok": True, "async": True}

    def import_folder(self, make_collection=True, confirmed=False, folder="") -> dict:
        """选择文件夹并按原始层级导入图片；make_collection 时按文件夹层级建分组

        目前仅支持两级分类（顶层分组 + 一层子分组）：超过两级时若未确认
        （confirmed=False），返回 need_confirm 由前端弹窗提醒后带原 folder 重试。
        """
        if folder:
            path = folder
        else:
            result = self._dialog(webview.FileDialog.FOLDER)
            if not result:
                return {"ok": False, "cancelled": True}
            path = result[0] if isinstance(result, (tuple, list)) else result
        try:
            files = []
            names = []
            rels = []
            deep = False
            deep_count = 0
            for root, _, fnames in os.walk(path):
                for fn in sorted(fnames):
                    ext = os.path.splitext(fn)[1].lower()
                    if ext not in _ALLOWED_IMPORT_EXT:
                        continue
                    rel_dir = os.path.relpath(root, path)
                    parts = [] if rel_dir == os.curdir else rel_dir.split(os.sep)
                    if len(parts) > 1:
                        deep = True
                        deep_count += 1
                    files.append(os.path.join(root, fn))
                    names.append(os.path.splitext(fn)[0])
                    # 超过两级时截断到一级（并入所属子分组）
                    rels.append("/".join(parts[:1]))
            if not files:
                return {"ok": False, "error": "文件夹中没有支持的图片"}
            folder_name = os.path.basename(os.path.normpath(path))
            if make_collection and deep and not confirmed:
                return {
                    "ok": True,
                    "need_confirm": True,
                    "total": len(files),
                    "deep_count": deep_count,
                    "folder": path,
                }
            if not start_import_job(
                self._webui, files, names, make_collection, folder_name, rels
            ):
                return {"ok": False, "error": "已有导入在进行中"}
            return {"ok": True, "async": True, "total": len(files)}
        except Exception as e:
            logger.error(f"import_folder failed: {e}")
            return {"ok": False, "error": str(e)}

    def get_import_progress(self):
        # 后台导入进度快照（前端轮询用）
        return get_import_progress()

    def cancel_import_job(self):
        # 请求取消当前后台导入
        return cancel_import_job()

    def import_from_clipboard(self) -> dict:
        import hashlib
        import tempfile

        from PIL import ImageGrab

        try:
            clip = ImageGrab.grabclipboard()
        except Exception:
            return {"ok": False, "error": "读取剪贴板失败"}
        if clip is None:
            return {"ok": False, "error": "剪贴板中没有图片"}
        try:
            if isinstance(clip, list):
                paths = [p for p in clip if os.path.isfile(p)]
                if not paths:
                    return {"ok": False, "error": "剪贴板中没有图片文件"}
                r = self._webui._do_import(paths)
                ids = r.get("ids") or []
                rejected = r.get("rejected", 0)
                if ids:
                    row = self._db.get_by_id(ids[0])
                    orig = row["original_name"] if row else ""
                    return {
                        "ok": True,
                        "id": ids[0],
                        "name": orig or "未命名",
                        "rejected": rejected,
                    }
                if r.get("skipped_dup"):
                    return {
                        "ok": False,
                        "duplicate": True,
                        "existing_id": (r.get("dup_ids") or [0])[0],
                        "error": "已存在相同表情包",
                    }
                return {"ok": True, "id": 0, "name": "未命名", "rejected": rejected}
            img = clip
            tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
            tmp_path = tmp.name
            tmp.close()
            try:
                img.save(tmp_path, "PNG")
                sha256 = hashlib.sha256()
                with open(tmp_path, "rb") as f:
                    for chunk in iter(lambda: f.read(65536), b""):
                        sha256.update(chunk)
                dup_row = self._db.get_by_hash(sha256.hexdigest())
                if dup_row:
                    return {
                        "ok": False,
                        "duplicate": True,
                        "existing_id": dup_row["id"],
                        "error": "已存在相同表情包",
                    }
                if exceeds_import_limit(
                    os.path.getsize(tmp_path), img.width, img.height
                ):
                    token = _register_pending_overlimit(tmp_path, "")
                    if token:
                        return {"ok": False, "over_limit": True, "token": token}
                r = self._webui._do_import([tmp_path], [""])
                ids = r.get("ids") or []
                rejected = r.get("rejected", 0)
                if ids:
                    row = self._db.get_by_id(ids[0])
                    orig = row["original_name"] if row else ""
                    return {
                        "ok": True,
                        "id": ids[0],
                        "name": orig or "未命名",
                        "rejected": rejected,
                    }
                return {"ok": True, "id": 0, "name": "未命名", "rejected": rejected}
            finally:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def open_settings(self):
        return self._webui.open_settings()

    def lan_confirm_device(self, approved: bool) -> dict:
        from . import lan

        lan.confirm_device(bool(approved))
        return {"ok": True}

    def plugin_call(self, plugin_id: str, method: str, args=None) -> dict:
        """分发主窗口插件方法（manifest main_api 声明的逻辑）"""
        return get_plugin_manager().call_main(str(plugin_id), str(method), args or [])

    def plugin_button_click(self, plugin_id: str, key: str) -> dict:
        """主窗口顶栏插件按钮点击分发"""
        return get_plugin_manager().call_button(str(plugin_id), str(key))

    def get_settings(self) -> dict:
        d = self._cfg.to_dict()
        from .platform_util import is_auto_start_enabled

        return {
            "theme": d.get("theme", "dark"),
            "hotkey": d.get("hotkey", "Ctrl+Alt+N"),
            "hotkey_show_at_mouse": d.get("hotkey_show_at_mouse", False),
            "auto_play_gif": d.get("auto_play_gif", True),
            "try_original_image": d.get("try_original_image", False),
            "auto_start": is_auto_start_enabled(),
            "silent_start": d.get("silent_start", False),
            "sync_auto_fetch_index": d.get("sync_auto_fetch_index", False),
            "sync_auto_sync": d.get("sync_auto_sync", False),
            "sync_type": d.get("sync_type", ""),
            "sync_delete_remote": d.get("sync_delete_remote", False),
            "sync_remove_local": d.get("sync_remove_local", False),
            "sync_hide_upload_warning": d.get("sync_hide_upload_warning", False),
            "ftp_host": d.get("ftp_host", ""),
            "ftp_port": d.get("ftp_port", 21),
            "ftp_user": d.get("ftp_user", ""),
            "ftp_password": d.get("ftp_password", ""),
            "ftp_path": d.get("ftp_path", "/"),
            "s3_endpoint": d.get("s3_endpoint", ""),
            "s3_region": d.get("s3_region", ""),
            "s3_bucket": d.get("s3_bucket", ""),
            "s3_access_key": d.get("s3_access_key", ""),
            "s3_secret_key": d.get("s3_secret_key", ""),
            "s3_path": d.get("s3_path", ""),
            "r2_account_id": d.get("r2_account_id", ""),
            "r2_access_key_id": d.get("r2_access_key_id", ""),
            "r2_secret_access_key": d.get("r2_secret_access_key", ""),
            "r2_bucket": d.get("r2_bucket", ""),
            "r2_path": d.get("r2_path", ""),
            "webdav_url": d.get("webdav_url", ""),
            "webdav_user": d.get("webdav_user", ""),
            "webdav_password": d.get("webdav_password", ""),
            "webdav_path": d.get("webdav_path", ""),
            "webdav_allow_insecure": d.get("webdav_allow_insecure", False),
            "show_upload_progress": d.get("show_upload_progress", True),
            "show_upload_done": d.get("show_upload_done", True),
            "show_download_progress": d.get("show_download_progress", True),
            "show_download_done": d.get("show_download_done", True),
            "show_uncategorized": d.get("show_uncategorized", True),
            "record_recent_use": d.get("record_recent_use", True),
            "show_startup_animation": d.get("show_startup_animation", True),
            "hover_zoom": d.get("hover_zoom", True),
            "copy_avoid_webp": d.get("copy_avoid_webp", False),
            "disable_auto_hide": d.get("disable_auto_hide", False),
            "window_resize_enabled": d.get("window_resize_enabled", False),
        }

    def save_grid_zoom(self, level, reset_gen):
        """保存本机图片网格缩放档位"""
        if not self._cfg.valid_grid_zoom(level):
            return {"ok": False, "error": "invalid grid zoom"}
        try:
            if not self._cfg.set_and_save("grid_zoom", level, reset_gen):
                return {"ok": False, **self._cfg.grid_zoom_snapshot()}
        except OSError:
            logger.warning("图片大小保存失败", exc_info=True)
            return {"ok": False, "error": "图片大小保存失败"}
        return {"ok": True}

    def save_sort_mode(self, mode) -> dict:
        """保存主窗口排序模式（_SORT_MODES 之一）"""
        if mode not in _SORT_MODES:
            return {"ok": False, "error": "invalid sort mode"}
        self._cfg.set("sort_mode", mode)
        self._cfg.save()
        return {"ok": True}

    def save_hidden_collections(self, ids) -> dict:
        """保存左侧栏隐藏的子分组 id 列表（右侧主页面子分组文件夹不受影响）"""
        if not isinstance(ids, list):
            return {"ok": False, "error": "invalid ids"}
        cleaned = []
        for i in ids:
            try:
                cleaned.append(int(i))
            except (TypeError, ValueError):
                return {"ok": False, "error": "invalid ids"}
        self._cfg.set("hidden_collections", cleaned)
        self._cfg.save()
        return {"ok": True}

    def save_settings(self, settings: dict):
        if isinstance(settings, dict):
            if "auto_start" in settings:
                from .platform_util import set_auto_start

                set_auto_start(settings["auto_start"])
            prev_cloud = bool(self._cfg.get("cloud_direct", False))
            prev_sync_type = self._cfg.get("sync_type", "")
            self._cfg.update_from_dict(settings)
            self._cfg.save()
            if "cloud_direct" in settings or "sync_type" in settings:
                cloud = bool(self._cfg.get("cloud_direct", False))
                sync_changed = (
                    "sync_type" in settings
                    and settings.get("sync_type", "") != prev_sync_type
                )
                if cloud != prev_cloud or sync_changed:
                    _cloud_reset()
                    if cloud:
                        _start_cloud_refresh()
            if "hotkey" in settings:
                self._webui._on_hotkey_change(settings["hotkey"])

    def reset_settings(self) -> dict:
        self._cfg.reset(keep=("cache_dir",), persist=True)
        hotkey = self._cfg.get("hotkey", "Ctrl+Alt+N")
        self._webui._on_hotkey_change(hotkey)
        from .platform_util import set_auto_start

        set_auto_start(False)
        _cloud_reset()
        return {
            **self._cfg.grid_zoom_snapshot(),
            "theme": self._cfg.get("theme", "dark"),
            "hotkey": hotkey,
            "hotkey_show_at_mouse": self._cfg.get("hotkey_show_at_mouse", False),
            "auto_play_gif": self._cfg.get("auto_play_gif", True),
            "copy_resize_mode": self._cfg.get("copy_resize_mode", 4),
            "auto_start": False,
            "silent_start": False,
            "sync_auto_fetch_index": False,
            "sync_auto_sync": False,
            "sync_type": "",
            "sync_delete_remote": False,
            "sync_remove_local": False,
            "sync_hide_upload_warning": False,
            "ftp_host": "",
            "ftp_port": 21,
            "ftp_user": "",
            "ftp_password": "",
            "ftp_path": "/",
            "s3_endpoint": "",
            "s3_region": "",
            "s3_bucket": "",
            "s3_access_key": "",
            "s3_secret_key": "",
            "s3_path": "",
            "r2_account_id": "",
            "r2_access_key_id": "",
            "r2_secret_access_key": "",
            "r2_bucket": "",
            "r2_path": "",
            "webdav_url": "",
            "webdav_user": "",
            "webdav_password": "",
            "webdav_path": "",
            "webdav_allow_insecure": False,
            "show_upload_progress": True,
            "show_upload_done": True,
            "show_download_progress": True,
            "show_download_done": True,
            "show_startup_animation": True,
            "hover_zoom": True,
            "window_resize_enabled": False,
        }

    def resize_window(self, width: int, height: int):
        """拖动边框调整主窗口大小（window_resize_enabled 开启时前端调用）"""
        w = self._webui._window
        if not w:
            return
        try:
            nw = max(480, min(8000, int(width)))
            nh = max(360, min(6000, int(height)))
            w.resize(nw, nh)
        except Exception:
            pass

    def move_window(self, dx: int, dy: int):
        w = self._webui._window
        if not w:
            return
        try:
            origin, last, target = _window_drag_update(
                w.x, w.y, self._drag_origin, self._drag_last_move, dx, dy
            )
            self._drag_origin, self._drag_last_move = origin, last
            if target:
                w.move(*target)
        except Exception:
            pass

    def stop_window_drag(self):
        self._drag_origin = None

    def start_window_drag(self, button: int, root_x: int, root_y: int) -> bool:
        """Linux 用 GTK begin_move_drag 合成器拖动；其他平台走增量回退"""
        self._drag_origin = None
        if platform.system() != "Linux":
            return False
        w = self._webui._window
        if not w:
            return False
        try:
            from gi.repository import Gdk, GLib

            native = getattr(w, "native", None)
            if native is None:
                return False
            # Gdk.CURRENT_TIME(0)：GDK 文档明确允许未知时间时用它，X11 下回填最近
            # 一次真实输入事件时间，Wayland 下该参数不参与合成器拖动
            GLib.idle_add(
                native.begin_move_drag, button, root_x, root_y, Gdk.CURRENT_TIME
            )
            return True
        except Exception:
            return False

    def hide_window(self):
        self._webui.hide()

    def _anim_flag(self, filename, file_hash, cache_dir):
        """WebP 动图判定：按「文件名 + 内容哈希」缓存，缺失或读失败不缓存"""
        key = (filename, file_hash)
        cached = _anim_cache.get(key)
        if cached is not None:
            return cached
        if not _safe_serve_filename(filename):
            return False
        path = cache_dir / filename
        if not path.is_file():
            path = self._find_meme_file(filename)
        if not path:
            return False
        flag = _animated_or_none(str(path))
        if flag is None:
            return False
        if len(_anim_cache) >= _ANIM_CACHE_MAX:
            _anim_cache.clear()
        _anim_cache[key] = flag
        return flag

    def _find_meme_file(self, filename: str) -> str:
        """解析表情真实路径：直连优先，未命中才递归搜索缓存目录"""
        if not _safe_serve_filename(filename):
            return ""
        cache_dir = self._cfg.cache_dir
        direct = cache_dir / filename
        if direct.is_file():
            return str(direct)
        if not hasattr(self, "_file_cache") or self._file_cache_dir != cache_dir:
            self._file_cache = {}
            self._file_cache_dir = cache_dir
        cached = self._file_cache.get(filename)
        if cached and os.path.exists(cached):
            return cached
        for root, _, files in os.walk(cache_dir):
            if filename in files:
                full = os.path.join(root, filename)
                self._file_cache[filename] = full
                return full
        return ""


# ─── QQNT 提取驱动（后台线程 + 状态，供设置页向导轮询） ───

_QQNT_STATE = {
    "status": "idle",  # idle|running|done|cancelled|error
    "progress": 0,
    "message": "",
    "error": "",
    "log": [],
    "result": None,
}
_QQNT_LOCK = threading.Lock()
_QQNT_CANCEL = False


def _set_qqnt(**kw):
    with _QQNT_LOCK:
        _QQNT_STATE.update(**kw)


def _append_qqnt_log(msg):
    with _QQNT_LOCK:
        _QQNT_STATE["log"] = (_QQNT_STATE["log"] + [msg])[-100:]


def get_qqnt_progress() -> dict:
    with _QQNT_LOCK:
        return dict(_QQNT_STATE)


def cancel_qqnt_extract():
    global _QQNT_CANCEL
    _QQNT_CANCEL = True


def start_qqnt_extract(
    qq_number: str,
    output_dir: str,
    image_only: bool = False,
    overwrite: bool = False,
    ini_path: str = None,
    userdata_save_path: str = None,
) -> bool:
    global _QQNT_CANCEL
    _QQNT_CANCEL = False
    _set_qqnt(
        status="running", progress=0, message="准备中", error="", log=[], result=None
    )
    threading.Thread(
        target=_qqnt_worker,
        args=(
            qq_number,
            output_dir,
            image_only,
            overwrite,
            ini_path,
            userdata_save_path,
        ),
        daemon=True,
    ).start()
    return True


def _qqnt_worker(
    qq_number, output_dir, image_only, overwrite, ini_path, userdata_save_path
):
    """后台执行 QQNT 表情提取：调用 qqnt_extract 并转发进度/错误到 _QQNT_STATE"""

    def on_progress(done, total, src, dst):
        pct = int(done * 100 / total) if total else 0
        _set_qqnt(progress=pct, message="复制中 %d/%d" % (done, total))

    def on_error(src, msg):
        _append_qqnt_log("失败: %s (%s)" % (src, msg))

    def on_log(msg):
        _append_qqnt_log(msg)

    try:
        result = qqnt_extract.extract_qq_emojis(
            qq_number,
            output_dir,
            userdata_save_path=userdata_save_path,
            ini_path=ini_path or qqnt_extract.DEFAULT_INI_PATH,
            image_only=image_only,
            overwrite=overwrite,
            should_stop=lambda: _QQNT_CANCEL,
            on_progress=on_progress,
            on_error=on_error,
            on_log=on_log,
        )
        if _QQNT_CANCEL:
            _set_qqnt(status="cancelled", message="已取消", result=result)
        else:
            _set_qqnt(status="done", progress=100, message="提取完成", result=result)
    except Exception as e:
        logger.error("qqnt extract error: %s", e)
        _set_qqnt(status="error", message="提取失败", error=str(e))


# ─── 存储位置迁移进度（后台线程 + 轮询） ───
_STORAGE_MIGRATE_STATE = {
    "status": "idle",  # idle|running|done|error|cancelled
    "progress": 0,
    "message": "",
    "current": "",
    "moved": 0,
    "total": 0,
    "failed": [],
    "error": "",
    "cancel_requested": False,
}
_STORAGE_MIGRATE_LOCK = threading.Lock()
_STORAGE_MIGRATE_THREAD = None

# ─── 本地备份/恢复进度（后台线程 + 轮询） ───
_BACKUP_STATE = {
    "kind": "",  # create|restore
    "status": "idle",  # idle|running|done|error
    "done": 0,
    "total": 0,
    "error": "",
    "result": None,
}
_BACKUP_LOCK = threading.Lock()


def _set_backup_state(**kw):
    with _BACKUP_LOCK:
        _BACKUP_STATE.update(**kw)


def get_backup_progress() -> dict:
    import copy

    with _BACKUP_LOCK:
        return copy.deepcopy(_BACKUP_STATE)


def start_backup_thread(kind: str, zip_path: str = "") -> bool:
    """启动备份/恢复后台线程；已有任务运行时返回 False"""
    if kind not in ("create", "restore"):
        return False
    with _BACKUP_LOCK:
        if _BACKUP_STATE["status"] == "running":
            return False
        _BACKUP_STATE.update(
            kind=kind, status="running", done=0, total=0, error="", result=None
        )
    threading.Thread(target=_backup_worker, args=(kind, zip_path), daemon=True).start()
    return True


def _backup_worker(kind: str, zip_path: str):
    cfg = get_config()
    db = get_db()
    cb = _backup_progress_tick
    try:
        if kind == "create":
            result = backup.create_backup(
                backup.get_backup_dir(cfg), cfg.data_dir, cfg.cache_dir, db, cb
            )  # create_backup 内部校验 backup_dir 与 cache_dir 的嵌套关系
        else:
            # 恢复全程持有导入互斥锁：_do_import/同步 pull 走同一把锁，
            # 恢复期间的写入请求阻塞等待，避免 add_meme 与整库替换并发
            with _IMPORT_LOCK:
                result = backup.restore_backup(
                    zip_path, cfg.data_dir, cfg.cache_dir, db, cb
                )
                if result.get("ok"):
                    build_manifest()
    except Exception as e:
        logger.warning(f"备份任务({kind})失败: {e}")
        _set_backup_state(status="error", error=str(e))
        return
    if result.get("ok"):
        _set_backup_state(status="done", result=result)
    else:
        _set_backup_state(status="error", error=result.get("error", "恢复失败"))


def _backup_progress_tick(done, total):
    _set_backup_state(done=done, total=total)


def _set_storage_migrate(**kw):
    with _STORAGE_MIGRATE_LOCK:
        _STORAGE_MIGRATE_STATE.update(**kw)


def get_storage_migration_progress() -> dict:
    import copy

    with _STORAGE_MIGRATE_LOCK:
        return copy.deepcopy(_STORAGE_MIGRATE_STATE)


def cancel_storage_migration():
    with _STORAGE_MIGRATE_LOCK:
        if _STORAGE_MIGRATE_STATE["status"] == "running":
            _STORAGE_MIGRATE_STATE["cancel_requested"] = True
    return {"ok": True}


def _storage_migrate_manifest_path() -> Path:
    """迁移清单文件路径（崩溃后续跑依据）"""
    return get_config().data_dir / "storage_migration.json"


def _write_storage_migration_manifest(old: Path, new: Path):
    import json

    try:
        with open(_storage_migrate_manifest_path(), "w", encoding="utf-8") as f:
            json.dump({"old": str(old), "new": str(new)}, f)
    except OSError:
        pass


def _clear_storage_migration_manifest():
    try:
        _storage_migrate_manifest_path().unlink(missing_ok=True)
    except OSError:
        pass


def resume_pending_storage_migration():
    """启动自愈：存在未完成迁移清单则后台幂等续迁，成功前不阻塞启动"""
    import json

    manifest = _storage_migrate_manifest_path()
    try:
        if not manifest.is_file():
            return
        with open(manifest, "r", encoding="utf-8") as f:
            data = json.load(f)
        old, new = Path(data["old"]), Path(data["new"])
    except (OSError, ValueError, KeyError) as e:
        logger.warning("storage migration manifest invalid: %s", e)
        _clear_storage_migration_manifest()
        return
    if not start_storage_migration_thread(new, old_override=old):
        return

    def _watch():
        global _STORAGE_MIGRATE_THREAD
        thread = _STORAGE_MIGRATE_THREAD
        if thread is not None:
            thread.join()
        if _STORAGE_MIGRATE_STATE["status"] != "done":
            # 目标盘不可用等：放弃自愈并清除清单，保持旧配置
            logger.warning("storage migration resume failed, keeping old cache_dir")
            _clear_storage_migration_manifest()

    threading.Thread(target=_watch, daemon=True).start()


def start_storage_migration_thread(new_dir: Path, old_override: Path = None):
    """后台迁移 cache_dir 文件到 new_dir，避免阻塞桥接与 UI"""
    global _STORAGE_MIGRATE_THREAD
    old = old_override or get_config().cache_dir
    with _STORAGE_MIGRATE_LOCK:
        if _STORAGE_MIGRATE_STATE["status"] == "running":
            return False
        _STORAGE_MIGRATE_STATE.update(
            status="running",
            progress=0,
            message="准备迁移",
            current="",
            moved=0,
            total=0,
            failed=[],
            error="",
            cancel_requested=False,
        )
    _write_storage_migration_manifest(old, new_dir)
    _STORAGE_MIGRATE_THREAD = threading.Thread(
        target=_storage_migrate_worker,
        args=(old, new_dir),
        daemon=True,
    )
    _STORAGE_MIGRATE_THREAD.start()
    return True


def _storage_migrate_worker(old: Path, new: Path):
    """三阶段迁移：复制（源只读）→ 切换配置 → 清理源；全程幂等可续跑

    阶段1 只写新目录，崩溃/取消只需清理本次新副本（源完好无分裂）；
    阶段2 写配置是唯一切换点，此后新目录已完整；阶段3 删源失败仅残留
    旧目录冗余文件（rescan 只扫 cache_dir，无害）。

    文件复制采用"迁移临时文件 + 原子提交"：先写入 dst 同目录的
    .migrating 临时文件，完成后 os.replace 原子提交到 dst，避免写入中途
    崩溃在最终路径留下半写文件（恢复时只需删除临时文件，不回滚已提交文件）。
    """
    import shutil

    copied_pairs = []
    created_dsts = []  # 本次运行实际新建的目标（取消/失败时清理，不动既有文件）
    config_switched = False  # 阶段2 配置已切换时禁止清理新目录文件
    migrating_suffix = ".migrating"
    try:
        # 阶段一：扫描 + 复制（幂等：dst 已存在且内容一致视为已复制）
        plan = []
        for root, dirs, files in os.walk(str(old)):
            rel = os.path.relpath(root, str(old))
            for d in list(dirs):
                if d == "thumbnails":
                    dirs.remove(d)
            for name in files:
                src = os.path.join(root, name)
                dst = (new if rel == "." else new / rel) / name
                plan.append((src, dst))
        total = len(plan)
        _set_storage_migrate(total=total, message="复制文件到新目录...")
        conflicts = []
        for src, dst in plan:
            with _STORAGE_MIGRATE_LOCK:
                cancel_requested = _STORAGE_MIGRATE_STATE["cancel_requested"]
            if cancel_requested:
                break
            try:
                src_size = os.path.getsize(src)
            except OSError:
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp_dst = dst.parent / (dst.name + migrating_suffix)
            # 清理上次中断留下的同路径临时文件（恢复入口）
            if tmp_dst.exists():
                tmp_dst.unlink()
            if dst.exists():
                if dst.stat().st_size == src_size and _file_sha256(src) == _file_sha256(
                    str(dst)
                ):
                    copied_pairs.append((src, dst))
                    _set_storage_migrate(
                        progress=int(len(copied_pairs) * 100 / total) if total else 100,
                        moved=len(copied_pairs),
                        current=os.path.basename(src),
                    )
                    continue
                conflicts.append(dst)
                continue
            try:
                with open(src, "rb") as in_f, open(tmp_dst, "wb") as out_f:
                    shutil.copyfileobj(in_f, out_f)
            except Exception:
                # 写入中途失败：仅删除本次临时文件，最终路径未触及
                if tmp_dst.exists():
                    tmp_dst.unlink()
                raise
            # 原子提交到最终路径（os.replace 同文件系统原子；不覆盖既有目标）
            if dst.exists():
                # 提交瞬间目标出现：校验内容，一致则视为已复制否则冲突
                tmp_dst.unlink()
                if dst.stat().st_size == src_size and _file_sha256(src) == _file_sha256(
                    str(dst)
                ):
                    copied_pairs.append((src, dst))
                    _set_storage_migrate(
                        progress=int(len(copied_pairs) * 100 / total) if total else 100,
                        moved=len(copied_pairs),
                        current=os.path.basename(src),
                    )
                    continue
                conflicts.append(dst)
                continue
            try:
                os.replace(str(tmp_dst), str(dst))
            except OSError:
                # 提交瞬间目标出现（极小窗口）：回退到内容校验
                if (
                    dst.exists()
                    and dst.stat().st_size == src_size
                    and _file_sha256(src) == _file_sha256(str(dst))
                ):
                    tmp_dst.unlink()
                    copied_pairs.append((src, dst))
                    _set_storage_migrate(
                        progress=int(len(copied_pairs) * 100 / total) if total else 100,
                        moved=len(copied_pairs),
                        current=os.path.basename(src),
                    )
                    continue
                tmp_dst.unlink()
                conflicts.append(dst)
                continue
            copied_pairs.append((src, dst))
            created_dsts.append(dst)
            _set_storage_migrate(
                progress=int(len(copied_pairs) * 100 / total) if total else 100,
                moved=len(copied_pairs),
                current=os.path.basename(src),
            )
        with _STORAGE_MIGRATE_LOCK:
            cancel_requested = _STORAGE_MIGRATE_STATE["cancel_requested"]
        if conflicts:
            for d in created_dsts:
                try:
                    d.unlink()
                except OSError:
                    pass
            _set_storage_migrate(
                status="error",
                message="目标目录已存在同名但内容不同的文件，未迁移",
                error=f"目标已存在内容不同的同名文件: {conflicts[0]} 等 "
                f"{len(conflicts)} 个",
            )
            _clear_storage_migration_manifest()
            return
        if cancel_requested:
            for d in created_dsts:
                try:
                    d.unlink()
                except OSError:
                    pass
            _set_storage_migrate(status="cancelled", message="已取消，目录保持原状")
            _clear_storage_migration_manifest()
            return
        # 阶段二：切换配置（唯一危险点，此后新目录已完整）
        get_config().set("cache_dir", str(new))
        get_config().save()
        # 依据磁盘上实际持久化的 cache_dir 判断是否已切换（原子保存保证一致，
        # 但异常路径下以磁盘为准，避免误判为未切换而删除新目录）
        try:
            import json as _json

            on_disk = _json.loads(get_config()._path.read_text(encoding="utf-8"))
            config_switched = on_disk.get("cache_dir") == str(new)
        except Exception:
            config_switched = False
        # 阶段三：清理源文件（失败仅残留，不阻断不回滚）
        failed = []
        for src, _dst in copied_pairs:
            try:
                os.unlink(src)
            except OSError as e:
                failed.append(
                    {"name": os.path.basename(src), "path": src, "error": str(e)}
                )
        _set_storage_migrate(
            status="done",
            progress=100,
            message="迁移完成",
            current="",
            failed=failed,
        )
        _clear_storage_migration_manifest()
        try:
            if len(webview.windows) > 0:
                webview.windows[0].evaluate_js("refreshMemes();")
        except Exception:
            pass
    except Exception as e:
        logger.error("storage migrate error: %s", e)
        # 配置未切换时源未动，仅清理本次新建副本即回到原状（既有文件不动）；
        # 配置已切换则新目录已完整，禁止删除新目录文件
        if not config_switched:
            for d in created_dsts:
                try:
                    d.unlink()
                except OSError:
                    pass
        _set_storage_migrate(status="error", message="迁移失败", error=str(e))
        _clear_storage_migration_manifest()


class SettingsApi:
    """暴露给设置窗口的 JS API（仅设置相关方法）"""

    def __init__(self, webui):
        self._webui = webui
        self._cfg = get_config()
        self._drag_origin = None
        self._drag_last_move = 0.0

    def check_connectivity(self) -> dict:
        return _check_connectivity()

    def lan_start(self, port: int = None, secret: str = None) -> dict:
        from . import lan

        p = int(port or self._cfg.get("lan_port", 17852))
        s = secret if secret is not None else self._cfg.get("lan_secret", "")
        ok = lan.start(p, s)
        return {"ok": ok, "status": lan.get_status()}

    def lan_stop(self) -> dict:
        from . import lan

        lan.stop_lan()
        return {"ok": True, "status": lan.get_status()}

    def usb_enable(self, on: bool, port: int = None, secret: str = None) -> dict:
        from . import lan

        p = int(port or self._cfg.get("lan_port", 17852))
        s = secret if secret is not None else self._cfg.get("lan_secret", "")
        ok = lan.set_usb_enabled(bool(on), p, s)
        return {"ok": ok, "status": lan.get_status()}

    def lan_get_status(self) -> dict:
        from . import lan

        return lan.get_status()

    def lan_get_ip(self) -> str:
        from . import lan

        return lan.get_lan_ip()

    def lan_qr(self) -> dict:
        """生成局域网连接二维码（IP + 端口 + 密钥，仅局域网服务运行时）"""
        from . import lan

        st = lan.get_status()
        if st.get("status") != "running":
            return {"ok": False, "error": "局域网服务未运行"}
        if st.get("usb_on") and not st.get("lan_on"):
            return {"ok": False, "error": "仅 USB 模式请用 USB 二维码"}
        ip = lan.get_lan_ip()
        if not ip:
            return {"ok": False, "error": "未获取到局域网 IP"}
        return self._interconnect_qr(ip)

    def usb_qr(self) -> dict:
        """生成 USB 互联二维码（127.0.0.1 + 端口 + 密钥，USB 互联开启时）"""
        from . import lan

        st = lan.get_status()
        if st.get("status") != "running":
            return {"ok": False, "error": "互联服务未运行"}
        if not st.get("usb_on"):
            return {"ok": False, "error": "USB 互联未开启"}
        return self._interconnect_qr("127.0.0.1")

    def _interconnect_qr(self, ip: str) -> dict:
        """按互联服务当前运行参数生成二维码（密钥取握手实际使用的值）"""
        import base64
        import json

        import qrcode

        from . import lan

        st = lan.get_status()
        # 用握手实际使用的密钥（设置页可能用未保存的输入值启动服务）
        secret = lan.runtime_secret()
        if secret is None:
            secret = self._cfg.get("lan_secret", "")
        payload = json.dumps(
            {
                "v": 1,
                "app": "ohmymeme",
                "ip": ip,
                "port": st.get("port"),
                "secret": secret,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        img = qrcode.make(payload, box_size=8, border=2)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return {"ok": True, "qr": "data:image/png;base64," + b64}

    def lan_set_allow_secret_config(self, enabled: bool) -> dict:
        from . import lan

        lan.set_allow_secret_config(bool(enabled))
        return {
            "ok": True,
            "allow_secret_config": lan.get_status()["allow_secret_config"],
        }

    def plugin_list(self) -> list:
        """插件列表（manifest 元信息 + 状态 + 权限清单）"""
        return get_plugin_manager().list_info()

    def plugin_set_enabled(self, plugin_id: str, enabled: bool) -> dict:
        """切换插件启用状态（禁用立即生效，启用需重启）"""
        return get_plugin_manager().set_enabled(str(plugin_id), bool(enabled))

    def plugin_get_settings(self, plugin_id: str) -> dict:
        """读取插件自有设置"""
        return get_plugin_manager().get_settings(str(plugin_id))

    def plugin_save_settings(self, plugin_id: str, data: dict) -> dict:
        """保存插件自有设置（成功后通知前端刷新插件样式）"""
        result = get_plugin_manager().save_settings(str(plugin_id), data or {})
        if result.get("ok"):
            import json as _json

            get_plugin_manager().evaluate_js(
                "window.ommPluginRefresh&&window.ommPluginRefresh(%s)"
                % _json.dumps(str(plugin_id))
            )
        return result

    def plugin_open_dir(self) -> dict:
        """在系统文件管理器打开插件安装目录"""
        return get_plugin_manager().open_plugins_dir()

    def plugin_call(self, plugin_id: str, method: str, args=None) -> dict:
        """分发设置窗口插件方法（manifest settings_api 声明的逻辑）"""
        return get_plugin_manager().call_settings(
            str(plugin_id), str(method), args or []
        )

    def lan_confirm_device(self, approved: bool) -> dict:
        from . import lan

        lan.confirm_device(bool(approved))
        return {"ok": True}

    def get_settings(self) -> dict:
        d = self._cfg.to_dict()
        from .platform_util import is_auto_start_enabled

        return {
            "theme": d.get("theme", "dark"),
            "hotkey": d.get("hotkey", "Ctrl+Alt+N"),
            "hotkey_show_at_mouse": d.get("hotkey_show_at_mouse", False),
            "auto_play_gif": d.get("auto_play_gif", True),
            "try_original_image": d.get("try_original_image", False),
            "copy_resize_mode": int(d.get("copy_resize_mode", 4) or 0),
            "cache_dir": str(self._cfg.cache_dir),
            "lan_port": d.get("lan_port", 17852),
            "lan_secret": d.get("lan_secret", ""),
            "auto_start": is_auto_start_enabled(),
            "silent_start": d.get("silent_start", False),
            "sync_auto_fetch_index": d.get("sync_auto_fetch_index", False),
            "sync_auto_sync": d.get("sync_auto_sync", False),
            "sync_type": d.get("sync_type", ""),
            "sync_delete_remote": d.get("sync_delete_remote", False),
            "sync_remove_local": d.get("sync_remove_local", False),
            "sync_hide_upload_warning": d.get("sync_hide_upload_warning", False),
            "ftp_host": d.get("ftp_host", ""),
            "ftp_port": d.get("ftp_port", 21),
            "ftp_user": d.get("ftp_user", ""),
            "ftp_password": d.get("ftp_password", ""),
            "ftp_path": d.get("ftp_path", "/"),
            "s3_endpoint": d.get("s3_endpoint", ""),
            "s3_region": d.get("s3_region", ""),
            "s3_bucket": d.get("s3_bucket", ""),
            "s3_access_key": d.get("s3_access_key", ""),
            "s3_secret_key": d.get("s3_secret_key", ""),
            "s3_path": d.get("s3_path", ""),
            "r2_account_id": d.get("r2_account_id", ""),
            "r2_access_key_id": d.get("r2_access_key_id", ""),
            "r2_secret_access_key": d.get("r2_secret_access_key", ""),
            "r2_bucket": d.get("r2_bucket", ""),
            "r2_path": d.get("r2_path", ""),
            "webdav_url": d.get("webdav_url", ""),
            "webdav_user": d.get("webdav_user", ""),
            "webdav_password": d.get("webdav_password", ""),
            "webdav_path": d.get("webdav_path", ""),
            "webdav_allow_insecure": d.get("webdav_allow_insecure", False),
            "show_upload_progress": d.get("show_upload_progress", True),
            "show_upload_done": d.get("show_upload_done", True),
            "show_download_progress": d.get("show_download_progress", True),
            "show_download_done": d.get("show_download_done", True),
            "show_uncategorized": d.get("show_uncategorized", True),
            "record_recent_use": d.get("record_recent_use", True),
            "show_startup_animation": d.get("show_startup_animation", True),
            "tg_tdata_path": d.get("tg_tdata_path", ""),
            "hover_to_play": d.get("hover_to_play", False),
            "hover_zoom": d.get("hover_zoom", True),
            "copy_avoid_webp": d.get("copy_avoid_webp", False),
            "disable_auto_hide": d.get("disable_auto_hide", False),
            "import_no_limit": d.get("import_no_limit", False),
            "manifest_include_tags": d.get("manifest_include_tags", True),
            "manifest_include_collections": d.get("manifest_include_collections", True),
            "manifest_include_favorites": d.get("manifest_include_favorites", True),
            "cloud_direct": d.get("cloud_direct", True),
            "cloud_thumb_auto_push": d.get("cloud_thumb_auto_push", True),
            "window_resize_enabled": d.get("window_resize_enabled", False),
        }

    def _safe_refresh(self, js_function: str) -> dict:
        """执行前端刷新函数，并在异常时记录日志"""
        try:
            if len(webview.windows) > 0:
                webview.windows[0].evaluate_js(f"{js_function}();")
        except Exception:
            logger.exception("前端刷新函数 %s 执行失败", js_function)
        return {"ok": True}

    def refresh_memes(self):
        """设置窗口同步完成后刷新主窗口表情列表"""
        return self._safe_refresh("refreshMemes")

    def refresh_tags(self):
        """设置窗口同步完成后刷新主窗口标签栏"""
        return self._safe_refresh("refreshTags")

    def refresh_collections(self):
        """设置窗口同步完成后刷新主窗口分组树"""
        return self._safe_refresh("refreshCollections")

    def open_guide(self) -> bool:
        """设置页入口：同步打开向导并显示主窗口。

        两步各限时执行（后台线程 join 超时兜底），任一步挂起也不阻塞本方法返回，
        避免前端 Promise 永不 resolve 表现为「按钮无响应」。同步执行保证与随后的
        设置窗口关闭不并发，防止窗口操作竞态导致 UI 冻结。
        """
        win = getattr(self._webui, "_window", None)
        if win is None:
            return False

        def _call(fn, name: str, timeout: float = 5.0) -> bool:
            box: dict = {}

            def _run():
                try:
                    box["ok"] = fn()
                except Exception as e:
                    logger.warning("open_guide %s failed: %s", name, e)
                    box["ok"] = False

            t = threading.Thread(target=_run, daemon=True)
            t.start()
            t.join(timeout)
            if t.is_alive():
                logger.warning("open_guide %s timed out (%ss)", name, timeout)
                return False
            return box.get("ok", False) is not False

        ok = _call(lambda: win.evaluate_js("window.showGuide && showGuide();"), "eval")
        _call(self._webui.show, "show")
        return ok

    def open_env_check(self) -> bool:
        """设置页入口：打开环境检测窗口（独立子进程，非阻塞）"""
        try:
            from .env_check import spawn_ui

            return spawn_ui()
        except Exception as e:
            logger.warning("open_env_check failed: %s", e)
            return False

    def save_settings(self, settings: dict):
        if isinstance(settings, dict):
            previous_hotkey = self._cfg.get("hotkey", "Ctrl+Alt+N")
            if "auto_start" in settings and settings["auto_start"] != self._cfg.get(
                "auto_start", False
            ):
                from .platform_util import set_auto_start

                set_auto_start(settings["auto_start"])
            prev_cloud = bool(self._cfg.get("cloud_direct", False))
            prev_sync_type = self._cfg.get("sync_type", "")
            self._cfg.update_from_dict(settings)
            self._cfg.save()
            # 云端直接使用开关/云后端变更：重置云态与缓存，开启时立即重拉
            if "cloud_direct" in settings or "sync_type" in settings:
                cloud = bool(self._cfg.get("cloud_direct", False))
                sync_changed = (
                    "sync_type" in settings
                    and settings.get("sync_type", "") != prev_sync_type
                )
                if cloud != prev_cloud or sync_changed:
                    _cloud_reset()
                    if cloud:
                        _start_cloud_refresh()
            self._refresh_main_settings()
            if "hotkey" in settings and settings["hotkey"] != previous_hotkey:
                self._webui._on_hotkey_change(settings["hotkey"])
            return {"ok": True, "theme": self._cfg.get("theme", "dark")}
        return {"ok": False, "error": "invalid_settings"}

    # 将已保存的界面设置直接推送到主窗口。
    def _refresh_main_settings(self, reset=False):
        import json

        settings = {
            "theme": self._cfg.get("theme", "dark"),
            "hover_zoom": self._cfg.get("hover_zoom", True),
            "window_resize_enabled": self._cfg.get("window_resize_enabled", False),
        }
        if reset:
            settings.update(self._cfg.grid_zoom_snapshot())
        try:
            if webview.windows:
                webview.windows[0].evaluate_js(f"refreshMemes({json.dumps(settings)});")
        except Exception:
            logger.debug("主窗口设置刷新失败", exc_info=True)

    def reset_settings(self) -> dict:
        self._cfg.reset(keep=("cache_dir",), persist=True)
        hotkey = self._cfg.get("hotkey", "Ctrl+Alt+N")
        self._webui._on_hotkey_change(hotkey)
        from .platform_util import set_auto_start

        set_auto_start(False)
        _cloud_reset()
        self._refresh_main_settings(reset=True)
        return {
            "theme": self._cfg.get("theme", "dark"),
            "hotkey": hotkey,
            "hotkey_show_at_mouse": self._cfg.get("hotkey_show_at_mouse", False),
            "auto_play_gif": self._cfg.get("auto_play_gif", True),
            "copy_resize_mode": self._cfg.get("copy_resize_mode", 4),
            "auto_start": False,
            "silent_start": False,
            "sync_auto_fetch_index": False,
            "sync_auto_sync": False,
            "sync_type": "",
            "sync_delete_remote": False,
            "sync_remove_local": False,
            "sync_hide_upload_warning": False,
            "ftp_host": "",
            "ftp_port": 21,
            "ftp_user": "",
            "ftp_password": "",
            "ftp_path": "/",
            "s3_endpoint": "",
            "s3_region": "",
            "s3_bucket": "",
            "s3_access_key": "",
            "s3_secret_key": "",
            "s3_path": "",
            "r2_account_id": "",
            "r2_access_key_id": "",
            "r2_secret_access_key": "",
            "r2_bucket": "",
            "r2_path": "",
            "webdav_url": "",
            "webdav_user": "",
            "webdav_password": "",
            "webdav_path": "",
            "webdav_allow_insecure": False,
            "show_upload_progress": True,
            "show_upload_done": True,
            "show_download_progress": True,
            "show_download_done": True,
            "record_recent_use": True,
            "show_startup_animation": True,
            "tg_tdata_path": self._cfg.get("tg_tdata_path", ""),
            "hover_to_play": self._cfg.get("hover_to_play", False),
            "hover_zoom": True,
            "copy_avoid_webp": self._cfg.get("copy_avoid_webp", False),
            "disable_auto_hide": False,
            "import_no_limit": False,
            "manifest_include_tags": True,
            "manifest_include_collections": True,
            "manifest_include_favorites": True,
            "cloud_direct": True,
            "cloud_thumb_auto_push": True,
            "window_resize_enabled": False,
        }

    def resize_window(self, width: int, height: int, persist: bool = False):
        """拖动边框调整设置窗口大小；persist=True 时同时持久化尺寸"""
        w = self._webui._settings_window
        if not w:
            return
        try:
            nw = max(600, min(8000, int(width)))
            nh = max(480, min(6000, int(height)))
            w.resize(nw, nh)
            if persist:
                self._cfg.set("settings_window_width", nw)
                self._cfg.set("settings_window_height", nh)
                self._cfg.save()
        except Exception:
            pass

    def reset_main_window_size(self) -> dict:
        """恢复主窗口默认大小 960x640 并清除持久化尺寸"""
        try:
            self._cfg.set("window_width", 0)
            self._cfg.set("window_height", 0)
            self._cfg.save()
            w = self._webui._window
            if w:
                w.resize(960, 640)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def move_window(self, dx: int, dy: int):
        w = self._webui._settings_window
        if not w:
            return
        try:
            origin, last, target = _window_drag_update(
                w.x, w.y, self._drag_origin, self._drag_last_move, dx, dy
            )
            self._drag_origin, self._drag_last_move = origin, last
            if target:
                w.move(*target)
        except Exception:
            pass

    def stop_window_drag(self):
        self._drag_origin = None

    def start_window_drag(self, button: int, root_x: int, root_y: int) -> bool:
        """Linux 用 GTK begin_move_drag 合成器拖动；其他平台走增量回退"""
        self._drag_origin = None
        if platform.system() != "Linux":
            return False
        w = self._webui._settings_window
        if not w:
            return False
        try:
            from gi.repository import Gdk, GLib

            native = getattr(w, "native", None)
            if native is None:
                return False
            # Gdk.CURRENT_TIME(0)：GDK 文档明确允许未知时间时用它，X11 下回填最近
            # 一次真实输入事件时间，Wayland 下该参数不参与合成器拖动
            GLib.idle_add(
                native.begin_move_drag, button, root_x, root_y, Gdk.CURRENT_TIME
            )
            return True
        except Exception:
            return False

    def start_qq_import(self) -> dict:
        adb_util.start_qq_import()
        return {"ok": True}

    def get_qq_import_progress(self) -> dict:
        return adb_util.get_qq_progress()

    def save_qq_zip(self) -> dict:
        """把生成的 QQ ZIP 通过另存为对话框保存到用户选择的位置"""
        st = adb_util.get_qq_progress()
        if st["status"] != "done" or not st["zip_path"]:
            return {"ok": False, "error": "no zip ready"}
        result = self._dialog(
            webview.FileDialog.SAVE,
            allow_multiple=False,
            # 给一个默认文件名，否则「另存为」框的文件名为空，点保存会被系统拒绝
            save_filename=os.path.basename(st["zip_path"]),
            file_types=("ZIP 文件 (*.zip)",),
        )
        if not result:
            return {"ok": False, "error": "cancelled"}
        import shutil

        dst = result[0] if isinstance(result, (tuple, list)) else result
        if not dst.lower().endswith(".zip"):
            dst += ".zip"
        src = st["zip_path"]
        # 用户选的目标就是源文件本身：视为已保存，避免重建后把源删掉。
        if os.path.abspath(dst) == os.path.abspath(src):
            adb_util.reset_qq_import()
            return {"ok": True, "path": dst}
        # 先复制到目标目录内独占创建的临时文件再原子替换：复制中途失败不会留下
        # 半个目标文件，也不会覆盖同名旧文件；源 ZIP 始终保留。
        target_dir = os.path.dirname(os.path.abspath(dst)) or "."
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(
                dir=target_dir, prefix=os.path.basename(dst) + ".", suffix=".part"
            )
            os.close(fd)
            shutil.copy2(src, tmp)
            os.replace(tmp, dst)
        except Exception as e:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
            logger.warning("save qq zip failed: %s -> %s: %s", src, dst, e)
            return {"ok": False, "error": "保存失败: %s" % e}
        try:
            os.unlink(src)
        except OSError:
            pass
        adb_util.reset_qq_import()
        return {"ok": True, "path": dst}

    def open_adb_folder(self) -> bool:
        try:
            adb_util.open_adb_folder()
            return True
        except Exception:
            return False

    def export_logs(self) -> dict:
        """导出本次运行收集的日志（DEBUG 级）到用户选择的位置"""
        result = self._dialog(
            webview.FileDialog.SAVE,
            allow_multiple=False,
            save_filename="OhMyMeme-logs.txt",
            file_types=("文本文件 (*.txt)",),
        )
        if not result:
            return {"ok": False, "error": "cancelled"}
        dst = result[0] if isinstance(result, (tuple, list)) else result
        if not dst.lower().endswith(".txt"):
            dst += ".txt"
        with _LOG_LOCK:
            lines = list(_LOG_BUFFER)
        if not lines:
            return {"ok": False, "error": "no logs"}
        try:
            with open(dst, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        except OSError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "path": dst, "count": len(lines)}

    def open_adb_help(self) -> bool:
        try:
            adb_util.open_adb_help()
            return True
        except Exception:
            return False

    def open_url(self, url: str) -> bool:
        """用系统默认浏览器打开外链（关于页 GitHub/QQ 群），仅允许 http(s)"""
        from urllib.parse import urlparse

        if urlparse(url or "").scheme not in ("http", "https"):
            return False
        try:
            if platform.system() == "Windows":
                os.startfile(url)
            elif platform.system() == "Darwin":
                import subprocess

                subprocess.Popen(["open", url])
            else:
                import subprocess

                subprocess.Popen(["xdg-open", url])
            return True
        except Exception:
            return False

    def cancel_qq_import(self):
        adb_util.cancel_qq_import()

    def pick_tg_tdata(self) -> dict:
        """手动选择 Telegram Desktop tdata 目录（校验并持久化）"""
        result = self._dialog(webview.FileDialog.FOLDER)
        if not result:
            return {"ok": False, "cancelled": True}
        path = result[0] if isinstance(result, (tuple, list)) else result
        if not tg_stickers.is_valid_tdata(path):
            return {
                "ok": False,
                "error": "所选目录不是有效的 tdata 目录（未找到 key_datas）",
            }
        self._cfg.set("tg_tdata_path", path)
        self._cfg.save()
        return {"ok": True, "path": path}

    def start_tg_import(self, tdata_path=None, passcode="", convert_webm=True) -> dict:
        """启动 Telegram 缓存导入，已有任务时返回 {"ok": False, "error"}"""
        if not tdata_path:
            tdata_path = self._cfg.get("tg_tdata_path", "") or None
        started = tg_stickers.start_tg_import(
            self._webui, tdata_path, passcode, convert_webm
        )
        if not started:
            return {"ok": False, "error": "已有导入任务正在进行"}
        return {"ok": True}

    def get_tg_import_progress(self) -> dict:
        return tg_stickers.get_tg_progress()

    def cancel_tg_import(self):
        tg_stickers.cancel_tg_import()

    def start_douyin_import(self, cookie: str) -> dict:
        """启动抖音表情包下载导入（全部下载）"""
        try:
            from . import douyin
        except ImportError as e:
            return {"ok": False, "error": f"缺少依赖: {e}"}

        started = douyin.start_douyin_import(self._webui, cookie)
        if not started:
            return {"ok": False, "error": "已有导入任务正在进行"}
        return {"ok": True}

    def get_douyin_import_progress(self) -> dict:
        from . import douyin

        return douyin.get_douyin_progress()

    def cancel_douyin_import(self):
        from . import douyin

        douyin.cancel_douyin_import()

    def pick_wechat_root(self):
        """手动选择微信文件根目录"""
        result = self._dialog(webview.FileDialog.FOLDER)
        if not result:
            return {"ok": False, "cancelled": True}
        path = result[0] if isinstance(result, (tuple, list)) else result
        if not os.path.isdir(path):
            return {"ok": False, "error": "所选目录不存在"}
        return {"ok": True, "path": path}

    def inspect_wechat_environment(self, user_root=None):
        """检测微信环境"""
        from . import wechat_probe

        return wechat_probe.inspect_wechat_environment(user_root)

    def list_wechat_stickers(self, user_root, account_path=None):
        """列出可导入的微信表情"""
        from . import wechat_probe

        return wechat_probe.list_wechat_stickers(user_root, account_path)

    def start_wechat_import(self, user_root=None, download=True, account_path=None):
        """启动微信表情包导入，已有任务时返回 {"ok": False}"""
        from . import wechat_probe

        started = wechat_probe.start_wechat_import(
            self._webui, user_root, download, account_path
        )
        if not started:
            return {"ok": False, "error": "已有导入任务正在进行"}
        return {"ok": True}

    def get_wechat_import_progress(self):
        """获取微信导入进度"""
        from . import wechat_probe

        return wechat_probe.get_wechat_progress()

    def cancel_wechat_import(self):
        """取消微信导入"""
        from . import wechat_probe

        wechat_probe.cancel_wechat_import()

    def _qq_root(self):
        ini = self._cfg.get("qqnt_ini_path") or qqnt_extract.DEFAULT_INI_PATH
        return (
            self._cfg.get("qqnt_userdata_path")
            or qqnt_extract.get_userdata_save_path(ini)
            or str(Path.home() / "Documents" / "Tencent Files")
        )

    def extraction_qq_accounts(self):
        return qqnt_extract.get_extract_status(userdata_save_path=self._qq_root())

    # 内置来源和插件共享同一个任务接口，插件只接收自己的参数。
    def _builtin_extractors(self):
        from . import qq_extra, qq_market

        return {
            "qqnt.local": ("电脑 QQ 表情包", qq_market.iter_local),
            "qq.mobile": ("手机 QQ · ADB 收藏和套装", qq_extra.iter_mobile),
            "qqnt.received": ("电脑版 QQ · 聊天缓存（可选）", qq_extra.iter_received),
            "zip.images": ("本地 ZIP · 直接读取图片", iter_zip),
        }

    def qq_stream_accounts(self):
        root = self._qq_root()
        return [
            a
            for a in qqnt_extract.get_numeric_subdirectories(root)
            if (Path(root) / a / "nt_qq/nt_data/Emoji").is_dir()
        ]

    def scan_qq_market(self, account=""):
        from .qq_market import scan_packs

        return scan_packs(self._qq_root(), account)

    def pick_qq_manifests(self):
        result = self._dialog(
            webview.FileDialog.OPEN,
            allow_multiple=True,
            file_types=("QQ 套装清单 (*.jtmp;*.json)",),
        )
        return [result] if isinstance(result, str) else list(result or [])

    def list_extractors(self):
        sources = [
            {"id": key, "name": name, "options": {}}
            for key, (name, _) in self._builtin_extractors().items()
        ]
        return sources + get_plugin_manager().list_extractors()

    def start_extraction(self, source, source_options, output_options):
        if not isinstance(source_options, dict) or not isinstance(output_options, dict):
            return {"ok": False, "error": "提取参数应为对象"}
        opts = dict(output_options, source_options=dict(source_options))
        if opts.get("mode") not in ("import", "export", "both"):
            return {"ok": False, "error": "请选择输出方式"}
        if opts["mode"] != "import":
            out = Path(opts.get("output_dir") or "")
            if not out.is_absolute() or out.resolve().is_relative_to(
                Path(self._cfg.cache_dir).resolve()
            ):
                return {"ok": False, "error": "请选择图库缓存以外的导出目录"}
        is_qq = source.startswith("qqnt.") or source == "qq.mobile"
        if is_qq:
            opts["mark_names"] = bool(opts.get("mark_names", False))
            if not isinstance(source_options.get("remarks", {}), dict):
                return {"ok": False, "error": "请输入有效的备注映射"}
        builtin = self._builtin_extractors().get(source)
        if builtin:
            extractor = builtin[1]
            if source == "zip.images":
                paths = self._dialog(
                    webview.FileDialog.OPEN,
                    allow_multiple=False,
                    file_types=("ZIP 文件 (*.zip)",),
                )
                if not paths:
                    return {"ok": False, "error": "已取消选择 ZIP"}
                opts["source_options"]["archive"] = (
                    paths[0] if isinstance(paths, (tuple, list)) else paths
                )
            if source.startswith("qqnt."):
                opts["source_options"]["userdata_path"] = self._qq_root()
        else:
            extractor = get_plugin_manager().get_extractor(source)
        if not callable(extractor):
            return {"ok": False, "error": "来源不可用或插件已停用"}
        changed = False
        group_members = {}
        group_root_name = "QQ" if is_qq else ""

        def batch(paths, names, pack_names=None):
            nonlocal changed
            result = self._webui._do_import(
                paths, names, defer_manifest=True, fill_names=is_qq
            )
            changed |= bool(result["ids"] or result.get("renamed"))
            if group_root_name and opts["mode"] in ("import", "both") and pack_names:
                db = get_db()
                for src, pname in zip(paths, pack_names):
                    pname = str(pname or "").strip().replace("\n", " ")[:60]
                    if not pname:
                        continue
                    try:
                        row = db.get_by_hash(_file_sha256(src))
                    except OSError:
                        continue
                    if row:
                        group_members.setdefault(pname, set()).add(row["id"])
            return result

        def finish():
            nonlocal changed
            if group_members:
                try:
                    db = get_db()
                    root_id = db.create_collection(group_root_name)
                    for pname in sorted(group_members):
                        cid = db.create_collection(pname, parent_id=root_id)
                        added = db.add_memes_to_collection(
                            sorted(group_members[pname]), cid
                        )
                        if added:
                            changed = True
                except Exception:
                    logger.warning("按包建分组失败", exc_info=True)
            if changed:
                build_manifest()
                self._invalidate_cache_refresh()
                try:
                    if len(webview.windows) > 0:
                        webview.windows[0].evaluate_js(
                            "refreshTags();refreshCollections();"
                        )
                except Exception:
                    pass

        return current_job.start(source, extractor, opts, batch, finish)

    def get_extraction_progress(self, job_id=""):
        return current_job.snapshot(job_id)

    def cancel_extraction(self, job_id):
        return current_job.cancel(job_id)

    def qqnt_check_env(self) -> dict:
        """检查 QQNT 提取环境，返回 get_extract_status 结果"""
        return qqnt_extract.get_extract_status(
            ini_path=self._cfg.get("qqnt_ini_path") or qqnt_extract.DEFAULT_INI_PATH,
            userdata_save_path=self._cfg.get("qqnt_userdata_path") or None,
            fetch_nicknames=True,
        )

    def qqnt_pick_ini(self) -> dict:
        """选择 UserDataInfo.ini，保存到配置并返回环境状态"""
        result = self._dialog(
            webview.FileDialog.OPEN,
            allow_multiple=False,
            # pywebview 的 file_types 以"每个元素一条过滤项"，且必须匹配
            # '说明 (*.扩展名)'；Windows 风格用 ";;" 拼成一条会被
            # webview.util.parse_file_type 判为非法 → ValueError → 对话框不出现
            file_types=("INI 文件 (*.ini)", "所有文件 (*.*)"),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        path = result[0] if isinstance(result, (tuple, list)) else result
        self._cfg.set("qqnt_ini_path", path)
        self._cfg.set("qqnt_userdata_path", "")
        self._cfg.save()
        return self.qqnt_check_env()

    def qqnt_pick_userdata(self) -> dict:
        """选择用户数据目录，保存到配置并返回环境状态"""
        result = self._dialog(webview.FileDialog.FOLDER)
        if not result:
            return {"ok": False, "cancelled": True}
        path = result[0] if isinstance(result, (tuple, list)) else result
        self._cfg.set("qqnt_userdata_path", path)
        self._cfg.save()
        return self.qqnt_check_env()

    def qqnt_pick_base(self) -> dict:
        """选择保存基础目录"""
        result = self._dialog(webview.FileDialog.FOLDER)
        if not result:
            return {"ok": False, "cancelled": True}
        path = result[0] if isinstance(result, (tuple, list)) else result
        return {"ok": True, "base": path}

    def get_storage_info(self):
        """返回存储目录信息（供设置页展示）"""
        cfg = self._cfg
        cache = cfg.cache_dir
        count = 0
        total = 0
        try:
            if cache.exists():
                for root, dirs, files in os.walk(str(cache)):
                    for d in list(dirs):
                        if d == "thumbnails":
                            dirs.remove(d)
                    for name in files:
                        count += 1
                        try:
                            total += (Path(root) / name).stat().st_size
                        except OSError:
                            pass
        except OSError:
            pass
        return {
            "cache_dir": str(cache),
            "data_dir": str(cfg.data_dir),
            "custom": bool(cfg.get("cache_dir", "")),
            "file_count": count,
            "total_size": total,
        }

    def _dialog(self, kind, **kw):
        """以设置窗口为 owner 打开文件对话框，返回原始 result（None 表示取消/失败）。

        对话框关闭后自动恢复设置窗口前台焦点，避免主窗口抢焦遮挡设置页。
        kind: webview.FileDialog.FOLDER / OPEN / SAVE
        其余关键字透传给 create_file_dialog。
        """
        win = self._webui._settings_window
        if win is None:
            win = webview.windows[0] if webview.windows else None
        if win is None:
            return None
        lock = _dialog_lock(win)
        if not lock.acquire(blocking=False):
            logger.debug("file dialog already open, ignore duplicate request")
            return None
        try:
            if platform.system() != "Windows":
                result = win.create_file_dialog(kind, **kw)
            else:
                result = _native_file_dialog(
                    int(kind),
                    _window_hwnd(win),
                    directory=kw.get("directory", ""),
                    allow_multiple=kw.get("allow_multiple", False),
                    save_filename=kw.get("save_filename", ""),
                    file_types=kw.get("file_types", ()),
                )
        except Exception as e:
            logger.warning("file dialog error (kind=%s): %s", kind, e)
            return None
        finally:
            lock.release()
        # 对话框关闭后焦点可能回到主窗口，恢复设置窗口到前台
        try:
            self._webui.focus_settings_window()
        except Exception:
            pass
        return result

    def pick_storage_dir(self):
        """选择新的表情包存储目录（只返回路径，不立即生效）"""
        result = self._dialog(webview.FileDialog.FOLDER)
        if not result:
            return {"ok": False, "cancelled": True}
        path = result[0] if isinstance(result, (tuple, list)) else result
        return {"ok": True, "path": path}

    def plugin_pick_file(self, plugin_id: str, media: str = "any") -> dict:
        """为插件打开文件选择对话框（插件设置区块用，media=video/image/any）"""
        pid = str(plugin_id)
        info = get_plugin_manager().list_info()
        if not any(p.get("id") == pid and p.get("status") == "loaded" for p in info):
            return {"ok": False, "error": "plugin_disabled"}
        types = {
            "video": ("Video (*.mp4;*.webm;*.mov;*.mkv;*.avi)",),
            "image": ("Images (*.png;*.jpg;*.jpeg;*.gif;*.webp;*.bmp;*.avif)",),
            "any": (
                "Media (*.mp4;*.webm;*.mov;*.gif;*.png;*.jpg;*.jpeg;*.webp;*.bmp)",
                "All files (*.*)",
            ),
        }.get(str(media), ("All files (*.*)",))
        result = self._dialog(webview.FileDialog.OPEN, file_types=types)
        if not result:
            return {"ok": False, "cancelled": True}
        path = result[0] if isinstance(result, (tuple, list)) else result
        return {"ok": True, "path": str(path)}

    def apply_storage_dir(self, path, move_files=False):
        """应用新的表情包存储目录；move_files=True 时后台迁移现有文件"""
        old = self._cfg.cache_dir
        protected = (self._cfg.data_dir, self._cfg.thumbnail_dir)
        ok, err = _storage_dir_validation(path, str(old), protected)
        if not ok:
            return {"ok": False, "error": err}
        ok, err = backup.validate_backup_dir(path, backup.get_backup_dir(self._cfg))
        if not ok:
            return {"ok": False, "error": f"新存储目录与备份目录冲突: {err}"}
        new = Path(path).resolve()
        try:
            new.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            return {"ok": False, "error": f"创建目录失败: {e}"}
        if not os.access(new, os.W_OK):
            return {"ok": False, "error": "目标目录不可写"}
        if not move_files:
            self._cfg.set("cache_dir", str(new))
            self._cfg.save()
            self._invalidate_cache_refresh()
            return {"ok": True, "cache_dir": str(new), "moved": 0, "failed": []}
        started = start_storage_migration_thread(new)
        if not started:
            return {"ok": False, "error": "有迁移任务正在运行"}
        # 后台迁移进行中，前端轮询 get_storage_migration_progress()
        return {"ok": True, "async": True, "cache_dir": str(new)}

    def _invalidate_cache_refresh(self):
        fc = getattr(self._webui, "_file_cache", None)
        if fc is not None:
            fc.clear()
        try:
            if len(webview.windows) > 0:
                webview.windows[0].evaluate_js("refreshMemes();")
        except Exception:
            pass

    def get_storage_migration_progress(self) -> dict:
        return get_storage_migration_progress()

    def cancel_storage_migration(self) -> dict:
        return cancel_storage_migration()

    # ─── 本地备份与恢复 ───

    def backup_get_info(self) -> dict:
        """备份目录与已有备份列表"""
        d = backup.get_backup_dir(self._cfg)
        return {
            "ok": True,
            "backup_dir": str(d),
            "custom": bool(self._cfg.get("backup_dir", "")),
            "list": backup.list_backups(d),
        }

    def backup_pick_dir(self) -> dict:
        """选择备份输出目录并立即生效"""
        result = self._dialog(webview.FileDialog.FOLDER)
        if not result:
            return {"ok": False, "cancelled": True}
        path = result[0] if isinstance(result, (tuple, list)) else result
        new = Path(path).resolve()
        try:
            new.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            return {"ok": False, "error": f"创建目录失败: {e}"}
        if not os.access(new, os.W_OK):
            return {"ok": False, "error": "目标目录不可写"}
        ok, err = backup.validate_backup_dir(str(new), self._cfg.cache_dir)
        if not ok:
            return {"ok": False, "error": err}
        self._cfg.set("backup_dir", str(new))
        self._cfg.save()
        return {"ok": True, "backup_dir": str(new)}

    def backup_create(self) -> dict:
        if start_backup_thread("create"):
            return {"ok": True, "async": True}
        return {"ok": False, "error": "有备份/恢复任务正在进行"}

    def backup_delete(self, name: str) -> dict:
        if backup.delete_backup(backup.get_backup_dir(self._cfg), name):
            return {"ok": True}
        return {"ok": False, "error": "删除失败：无效的备份文件名或文件不存在"}

    def backup_pick_zip(self) -> dict:
        """选择要恢复的备份 ZIP 文件"""
        result = self._dialog(
            webview.FileDialog.OPEN,
            allow_multiple=False,
            file_types=("备份包 (*.zip)",),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        path = result[0] if isinstance(result, (tuple, list)) else result
        return {"ok": True, "path": path}

    def backup_restore(self, path: str) -> dict:
        """从备份 ZIP 恢复；仅允许空库，拒绝时返回当前条数"""
        if (
            get_db().has_any_data()
        ):  # 含 stego 载体行与空分组/标签，任何业务数据都视为非空
            return {
                "ok": False,
                "error": "当前数据库已有表情/分组/标签等数据，恢复仅在空库时可用。"
                "如需保留现有数据，请先手动备份或使用远端同步。",
            }
        if not Path(path).is_file():
            return {"ok": False, "error": "备份文件不存在"}
        if start_backup_thread("restore", path):
            return {"ok": True, "async": True}
        return {"ok": False, "error": "有备份/恢复任务正在进行"}

    def backup_progress(self) -> dict:
        return get_backup_progress()

    def qqnt_default_dir(self, base: str, qq_number: str) -> dict:
        """按账号生成默认输出目录（昵称+QQ号）"""
        try:
            d = qqnt_extract.get_default_output_dir(
                base, qq_number, fetch_nickname=True
            )
        except Exception:
            return {"ok": False}
        return {"ok": True, "dir": d}

    def qqnt_start(
        self,
        qq_number: str,
        output_dir: str,
        image_only: bool = False,
        overwrite: bool = False,
    ) -> dict:
        ok = start_qqnt_extract(
            qq_number,
            output_dir,
            image_only=image_only,
            overwrite=overwrite,
            ini_path=self._cfg.get("qqnt_ini_path") or None,
            userdata_save_path=self._cfg.get("qqnt_userdata_path") or None,
        )
        return {"ok": ok}

    def qqnt_get_progress(self) -> dict:
        return get_qqnt_progress()

    def qqnt_cancel(self):
        cancel_qqnt_extract()

    def qqnt_open_dir(self, path: str) -> bool:
        try:
            if platform.system() == "Windows":
                os.startfile(path)
            elif platform.system() == "Darwin":
                import subprocess

                subprocess.Popen(["open", path])
            else:
                import subprocess

                subprocess.Popen(["xdg-open", path])
            return True
        except Exception:
            return False

    def import_memes(self) -> dict:
        result = self._dialog(
            webview.FileDialog.OPEN,
            allow_multiple=True,
            file_types=("图片文件 (*.png;*.jpg;*.jpeg;*.gif;*.webp;*.bmp)",),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        r = self._webui._do_import(result)
        return {
            "ok": True,
            "imported": len(r.get("ids") or []),
            "rejected": r.get("rejected", 0),
        }

    def close_settings(self):
        self._webui.close_settings()

    def get_current_version(self) -> str:
        from . import __version__

        return __version__

    def get_build_sha(self) -> str:
        """构建注入的 commit sha；空（源码运行）时读本地 git HEAD，失败返回空串"""
        from . import __build_sha__

        if __build_sha__:
            return __build_sha__
        import subprocess

        try:
            r = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=os.path.dirname(os.path.abspath(__file__)),
                capture_output=True,
                text=True,
                timeout=5,
            )
        except Exception:
            return ""
        sha = r.stdout.strip() if r.returncode == 0 else ""
        return sha if re.fullmatch(r"[0-9a-f]{7,40}", sha) else ""

    # 非阻塞检查更新：新鲜缓存即返，首次/过期/force 触发后台检查返回 pending
    def check_update(self, debug=False, force=False) -> dict:
        info = updater.update_info(force=bool(debug) or bool(force))
        if debug or self._webui._update_debug:
            info["has_update"] = True
        return info

    def start_download(self, url: str) -> bool:
        return updater.start_download(url)

    def get_download_progress(self) -> dict:
        return updater.get_download_progress()

    def run_downloaded_installer(self) -> bool:
        path = updater.last_downloaded_path()
        ok = updater.run_downloaded_installer()
        if ok:
            self._webui._schedule_quit(path)
        return ok

    def rerun_installer(self) -> bool:
        """重新运行已下载的安装包（启动失败后不必重新下载）"""
        path = updater.last_downloaded_path()
        if not path:
            return False
        ok = updater.run_installer(path)
        if ok:
            self._webui._schedule_quit(path)
        return ok

    def download_update(self, url: str) -> dict:
        path = updater.download_release(url)
        if not path:
            return {"ok": False, "error": "download failed"}
        ok = updater.run_installer(path)
        return {"ok": ok, "error": "" if ok else "run installer failed"}

    def get_sync_progress(self) -> dict:
        return sync_module.get_sync_progress()

    def sync_push(self, delete_remote: bool = None) -> dict:
        try:
            self._webui.ensure_local_thumbs()
            r = sync_module.push(delete_remote=delete_remote)
            r["ok"] = True
            return r
        except Exception as e:
            return {
                "ok": False,
                "error": str(e),
                "failed_files": sync_module.get_sync_progress().get("failed_items", []),
            }
        finally:
            _sync_status_invalidate()

    def sync_pull(self, remove_local: bool = None) -> dict:
        try:
            r = sync_module.pull(remove_local=remove_local)
            r["ok"] = True
            # 刷新主窗口数据
            try:
                if len(webview.windows) > 0:
                    webview.windows[0].evaluate_js(
                        "refreshMemes();refreshTags();refreshCollections();"
                    )
            except Exception:
                pass
            return r
        except Exception as e:
            return {
                "ok": False,
                "error": str(e),
                "failed_files": sync_module.get_sync_progress().get("failed_items", []),
            }
        finally:
            _sync_status_invalidate()

    def sync_test(self) -> str:
        try:
            from .sync import sync_test as _test

            return _test()
        except Exception as e:
            return str(e)

    def delete_all_local(self) -> dict:
        """删除本地所有表情包"""
        try:
            db = get_db()
            db.delete_all()
            cache = self._cfg.cache_dir
            if cache.exists():
                for f in cache.iterdir():
                    if f.is_file():
                        f.unlink()
            thumbs = self._cfg.thumbnail_dir
            if thumbs.exists():
                for f in thumbs.iterdir():
                    if f.is_file():
                        f.unlink()
            from .manifest import build as build_manifest

            build_manifest()
            try:
                if len(webview.windows) > 0:
                    webview.windows[0].evaluate_js(
                        "refreshMemes();refreshTags();refreshCollections();"
                    )
            except Exception:
                pass
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def delete_all_cloud(self) -> dict:
        """删除云端所有表情包"""
        try:
            return sync_module.delete_all_remote()
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_remote_orphans(self, delete: bool = False) -> dict:
        """扫描云端孤儿文件；delete=True 时物理删除"""
        try:
            return sync_module.cleanup_remote_orphans(delete=delete)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def check_sync_status(self) -> dict:
        """比较本地与云端同步状态"""
        try:
            from .sync import download_index

            manifest = download_index()
            if not manifest:
                return {"ok": False, "error": "无法获取远端索引"}
            _sync_status_set_manifest(manifest)
            db = get_db()
            local_rows = db.search(keyword="", tags=None, limit=999999)
            local_count = len(local_rows)
            local_filenames = {r["filename"] for r in local_rows}
            remote_memes = manifest.get("memes", [])
            remote_count = len(remote_memes)
            remote_filenames = {m["filename"] for m in remote_memes}
            local_extra = local_filenames - remote_filenames
            local_missing = remote_filenames - local_filenames
            if not local_extra and not local_missing:
                return {
                    "ok": True,
                    "synced": True,
                    "local_count": local_count,
                    "remote_count": remote_count,
                }
            return {
                "ok": True,
                "synced": False,
                "local_count": local_count,
                "remote_count": remote_count,
                "local_extra": len(local_extra),
                "local_missing": len(local_missing),
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}


def _file_sha256(path):
    """计算文件 SHA-256"""
    import hashlib

    sha = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            sha.update(chunk)
    return sha.hexdigest()


# 感知哈希去重（pHash）：内容近似但 SHA-256 不同时，判定汉明距离阈值
_PHASH_SIMILAR_DIST = 12  # 64 位感知哈希的汉明距离阈值，≤此值视为近似
_PHASH_SYNC_BACKFILL_MAX = 5  # 缺失 phash 行数超过此值则后台异步回填，避免阻塞导入
_PHASH_CACHE = {}  # 文件路径 → (mtime, size, hash)：避免对大库重复全解码
_PHASH_CACHE_LOCK = threading.Lock()
_PHASH_BACKFILL_LOCK = threading.Lock()
_PHASH_BACKFILLING = False  # 当前是否有后台回填线程在跑（防重入）
_IMPORT_LOCK = threading.Lock()  # 串行化 _do_import 关键区，防并发导入同图重复

# 后台导入进度（文件夹/文件对话框/剪贴板等交互式多文件导入）
_IMPORT_JOB_STATE = {
    "status": "idle",  # idle|running|done|error|cancelled
    "progress": 0,
    "message": "",
    "current": "",
    "done": 0,
    "total": 0,
    "imported": 0,
    "rejected": 0,
    "skipped_dup": 0,
    "error": "",
    "token": None,  # 任务代次：旧 worker 令牌不匹配时不覆盖新任务状态
}
_IMPORT_JOB_LOCK = threading.Lock()
_IMPORT_JOB_CANCEL = False
_ALLOWED_IMPORT_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}


def _set_import_job(**kw):
    with _IMPORT_JOB_LOCK:
        _IMPORT_JOB_STATE.update(**kw)


def _set_import_job_current(my_token, **kw):
    """仅当 my_token 仍是当前任务令牌时更新状态（旧 worker 在开新任务后不再覆盖）"""
    with _IMPORT_JOB_LOCK:
        if _IMPORT_JOB_STATE.get("token") != my_token:
            return False
        _IMPORT_JOB_STATE.update(**kw)
        return True


def get_import_progress() -> dict:
    with _IMPORT_JOB_LOCK:
        return dict(_IMPORT_JOB_STATE)


def cancel_import_job():
    global _IMPORT_JOB_CANCEL
    with _IMPORT_JOB_LOCK:
        if _IMPORT_JOB_STATE["status"] == "running":
            _IMPORT_JOB_CANCEL = True
    return {"ok": True}


def _import_job_progress_cb(my_token, done, total, current):
    """_do_import 逐文件回调：更新进度（仅限当前任务令牌）；取消时返回 False 中断"""
    cancel = False
    with _IMPORT_JOB_LOCK:
        cancel = _IMPORT_JOB_CANCEL
    pct = int(done * 100 / total) if total else 100
    _set_import_job_current(
        my_token,
        progress=pct,
        done=done,
        total=total,
        current=current,
        message=f"导入中 {done}/{total}",
        status="cancelled" if cancel else "running",
    )
    return False if cancel else None


def _import_job_worker(
    webui, files, names, make_collection, folder_name, rels, my_token
):
    """后台执行交互式导入（folder/文件对话框/剪贴板），逐文件报进度"""
    global _IMPORT_JOB_CANCEL
    db = get_db()

    def cb(done, total, current):
        return _import_job_progress_cb(my_token, done, total, current)

    try:
        if _IMPORT_JOB_CANCEL:
            _set_import_job_current(my_token, status="cancelled")
            return
        r = webui._do_import(files, names, cb, rels=rels)
        ids = r.get("ids") or []
        imported_rels = r.get("imported_rels") or []
        imported = len(ids)
        rejected = r.get("rejected", 0)
        skipped_dup = r.get("skipped_dup", 0)
        with _IMPORT_JOB_LOCK:
            was_cancel = _IMPORT_JOB_CANCEL
            is_current = _IMPORT_JOB_STATE.get("token") == my_token
        if not is_current:
            # 本任务已不是当前令牌（被新任务取代），立刻返回，
            # 避免旧 worker 执行 create_collection/add_to_collection 等副作用污染新任务
            return
        if not was_cancel:
            # 正常完成：进度满格、done 为全部
            _set_import_job_current(
                my_token,
                imported=imported,
                rejected=rejected,
                skipped_dup=skipped_dup,
                progress=100,
                done=len(files),
                total=len(files),
            )
        else:
            # 取消：保留 progress_cb 已更新的实际 done/total，不强制 100%
            _set_import_job_current(
                my_token, imported=imported, rejected=rejected, skipped_dup=skipped_dup
            )
            _set_import_job_current(my_token, status="cancelled", message="导入已取消")
            return
        collection_id = None
        if make_collection and ids and folder_name:
            collection_id = db.create_collection(folder_name)
            if collection_id > 0:
                # 按原始文件夹层级归位：rel 为空→顶层分组，否则→对应子分组
                sub_ids = {}
                for mid, rel in zip(ids, imported_rels):
                    if rel and rel not in sub_ids:
                        sub_ids[rel] = db.create_collection(rel, collection_id)
                    cid = sub_ids.get(rel) if rel else collection_id
                    db.add_to_collection(mid, cid)

                build_manifest()
        _set_import_job_current(
            my_token,
            status="done",
            progress=100,
            message="导入完成",
            collection_id=collection_id,
        )
    except Exception as e:
        logger.error("import job error: %s", e)
        _set_import_job_current(
            my_token, status="error", error=str(e), message="导入失败"
        )
    finally:
        # 仅当仍是当前任务（token 匹配）时才重置取消标志；
        # 旧 worker 收尾不清新任务的取消标志，保证 token 代次隔离
        with _IMPORT_JOB_LOCK:
            if _IMPORT_JOB_STATE.get("token") == my_token:
                _IMPORT_JOB_CANCEL = False


def start_import_job(
    webui, files, names, make_collection=False, folder_name="", rels=None
):
    """启动后台导入，立即返回；前端轮询 get_import_progress()"""
    import secrets

    global _IMPORT_JOB_CANCEL
    with _IMPORT_JOB_LOCK:
        if _IMPORT_JOB_STATE["status"] == "running":
            return False
        token = secrets.token_hex(6)
        _IMPORT_JOB_CANCEL = False
        _IMPORT_JOB_STATE.update(
            token=token,
            status="running",
            progress=0,
            message="开始导入",
            current="",
            done=0,
            total=len(files),
            imported=0,
            rejected=0,
            skipped_dup=0,
            error="",
        )
    threading.Thread(
        target=_import_job_worker,
        args=(webui, files, names, make_collection, folder_name, rels, token),
        daemon=True,
    ).start()
    return True


# pHash 的一次性 DCT 基（模块加载时预计算，跨图复用）：_PHASH_DCT_COS[k][x]、
# _PHASH_DCT_NORM[k]（k=0 用 1.0，否则 sqrt(0.5)）
_PHASH_DCT_COS = [
    [math.cos((2 * x + 1) * k * math.pi / (2 * 32)) for x in range(32)]
    for k in range(8)
]
_PHASH_DCT_NORM = [1.0 if k == 0 else math.sqrt(0.5) for k in range(8)]


def _phash_path_cached(fpath):
    """带 (mtime, size) 校验的 phash 缓存，文件未变时避免重复解码"""
    try:
        st = os.stat(fpath)
        key = (st.st_mtime, st.st_size)
    except OSError:
        return 0
    with _PHASH_CACHE_LOCK:
        cached = _PHASH_CACHE.get(fpath)
        if cached and cached[0] == key:
            return cached[1]
    h = _perceptual_hash_path(fpath)
    if h:
        with _PHASH_CACHE_LOCK:
            if len(_PHASH_CACHE) >= 4096:
                _PHASH_CACHE.clear()  # 简单防膨胀：超过容量整体清空重建
            _PHASH_CACHE[fpath] = (key, h)
    return h


def _gray_pixels(img):
    """取 32x32 灰度像素列表（兼容新旧 Pillow：get_flattened_data/getdata）"""
    from PIL import Image

    small = img.convert("L").resize((32, 32), Image.LANCZOS)
    getter = getattr(small, "get_flattened_data", None)
    if getter is not None:
        return list(getter())
    return list(small.getdata())


def _perceptual_hash(img) -> int:
    """计算 PIL 图像的 64 位感知哈希（pHash，8x8 可分离 DCT）；比均值哈希判别力更强"""
    try:
        px = _gray_pixels(img)
        rows = [[0.0] * 32 for _ in range(8)]
        for k in range(8):
            ck = _PHASH_DCT_COS[k]
            for x in range(32):
                ckx = ck[x]
                row = rows[k]
                base = x * 32
                for y in range(32):
                    row[y] += px[base + y] * ckx
        dct = [[0.0] * 8 for _ in range(8)]
        for k in range(8):
            ck = _PHASH_DCT_NORM[k]
            for j in range(8):
                s = 0.0
                cl = _PHASH_DCT_COS[j]
                for y in range(32):
                    s += rows[k][y] * cl[y]
                dct[k][j] = ck * _PHASH_DCT_NORM[j] * s / 4.0
        coeffs = [dct[k][j] for k in range(8) for j in range(8)]
        median = sorted(coeffs)[len(coeffs) // 2]
        h = 0
        for i, c in enumerate(coeffs):
            if c > median:
                h |= 1 << i
        return h
    except Exception:
        return 0


def _perceptual_hash_path(path) -> int:
    """对图片文件计算感知哈希，失败返回 0（表示不可用）"""
    if not HAS_PIL:
        return 0
    try:
        with PILImage.open(path) as img:
            # 动画取首帧
            if getattr(img, "n_frames", 1) > 1:
                img.seek(0)
            return _perceptual_hash(img)
    except Exception:
        return 0


def _phash_hamming(a: int, b: int) -> int:
    """两个 64 位哈希的汉明距离"""
    return bin(a ^ b).count("1")


# 等待用户决策的相似图导入项（token → 待导入信息），避免 tmp 被清理
_PENDING_SIMILAR = {}
_PENDING_SIMILAR_LOCK = threading.Lock()
_PENDING_SIMILAR_TTL = 300  # 秒，超时自动丢弃


def _register_pending_similar(path: str, oname: str, candidates: list) -> str:
    import secrets

    token = secrets.token_hex(16)
    with _PENDING_SIMILAR_LOCK:
        _PENDING_SIMILAR[token] = {
            "path": path,
            "oname": oname,
            "candidates": candidates,
            "ts": time.time(),
        }
        # 清理过期项
        now = time.time()
        for k, v in list(_PENDING_SIMILAR.items()):
            if now - v["ts"] > _PENDING_SIMILAR_TTL:
                try:
                    os.unlink(v["path"])
                except OSError:
                    pass
                del _PENDING_SIMILAR[k]
    return token


def _pop_pending_similar(token: str) -> dict:
    with _PENDING_SIMILAR_LOCK:
        item = _PENDING_SIMILAR.pop(token, None)
        if item and time.time() - item.get("ts", 0) > _PENDING_SIMILAR_TTL:
            # 已过期：删除临时文件并视为不存在
            try:
                os.unlink(item["path"])
            except OSError:
                pass
            item = None
    return item


# 等待用户决策的超限图片导入项（token → 待导入信息），避免源临时文件被调用方清理
_PENDING_OVERLIMIT = {}
_PENDING_OVERLIMIT_LOCK = threading.Lock()
_PENDING_OVERLIMIT_TTL = 300  # 秒，超时自动丢弃


def _register_pending_overlimit(path: str, oname: str):
    """把超限文件复制到独立临时文件并登记，等待用户决定保留/取消；失败返回 None"""
    import secrets
    import shutil
    import tempfile

    ext = os.path.splitext(path)[1] or ".png"
    try:
        fd, hold = tempfile.mkstemp(prefix="ohmm_overlimit_", suffix=ext)
        os.close(fd)
        shutil.copy2(path, hold)
    except OSError:
        return None
    token = secrets.token_hex(16)
    with _PENDING_OVERLIMIT_LOCK:
        _PENDING_OVERLIMIT[token] = {
            "path": hold,
            "oname": oname,
            "ts": time.time(),
        }
        # 清理过期项
        now = time.time()
        for k, v in list(_PENDING_OVERLIMIT.items()):
            if now - v["ts"] > _PENDING_OVERLIMIT_TTL:
                try:
                    os.unlink(v["path"])
                except OSError:
                    pass
                del _PENDING_OVERLIMIT[k]
    return token


def _pop_pending_overlimit(token: str) -> dict:
    with _PENDING_OVERLIMIT_LOCK:
        item = _PENDING_OVERLIMIT.pop(token, None)
        if item and time.time() - item.get("ts", 0) > _PENDING_OVERLIMIT_TTL:
            # 已过期：删除临时文件并视为不存在
            try:
                os.unlink(item["path"])
            except OSError:
                pass
            item = None
    return item


def _iter_cache_images(cache_dir):
    """遍历缓存目录下所有在库图片的 (filename, fullpath)，跳过 thumbnails 与子目录"""
    try:
        for root, dirs, files in os.walk(str(cache_dir)):
            for d in list(dirs):
                if d == "thumbnails":
                    dirs.remove(d)
            for name in files:
                if _detect_image_ext(os.path.join(root, name)):
                    yield name, os.path.join(root, name)
    except OSError:
        return


def _build_cache_index():
    """一次性构建 库中 filename → 绝对路径 映射（供批量回填，避免逐行 walk）"""
    idx = {}
    cfg = get_config()
    for fname, fpath in _iter_cache_images(Path(str(cfg.cache_dir))):
        idx[fname] = fpath
    return idx


def _resolve_cache_file(filename, index=None):
    """根据 DB 中的 filename 定位缓存文件绝对路径（一级优先，退化用 index/遍历）"""
    if index is not None:
        return index.get(filename) or ""
    cfg = get_config()
    cache_dir = cfg.cache_dir
    direct = cache_dir / filename
    if direct.is_file():
        return str(direct)
    for _fname, fpath in _iter_cache_images(Path(str(cache_dir))):
        if _fname == filename:
            return fpath
    return ""


def _backfill_phash_background(rows, index):
    """后台线程：为 phash 为空的旧库行补算并写回 DB（不阻塞导入）"""
    global _PHASH_BACKFILLING
    db = get_db()
    try:
        for row in rows:
            fname = row.get("filename")
            fpath = index.get(fname) if index else _resolve_cache_file(fname)
            if not fpath:
                continue
            try:
                phash = _phash_path_cached(fpath)
            except Exception:
                continue
            # 无条件写入（set_perceptual_hash 内部处理 0→"0" 占位）
            db.set_perceptual_hash(row["id"], phash)
    finally:
        with _PHASH_BACKFILL_LOCK:
            _PHASH_BACKFILLING = False


def _ensure_backfill_daemon(rows, index):
    """若当前无后台回填在跑，启动一个（防重入）；已跑则跳过"""
    global _PHASH_BACKFILLING
    if not rows:
        return
    with _PHASH_BACKFILL_LOCK:
        if _PHASH_BACKFILLING:
            return
        _PHASH_BACKFILLING = True
    try:
        threading.Thread(
            target=_backfill_phash_background,
            args=(rows, index),
            daemon=True,
        ).start()
    except Exception:
        with _PHASH_BACKFILL_LOCK:
            _PHASH_BACKFILLING = False


def _find_similar_candidates(img_path):
    """基于 DB 感知哈希的全库比对：只解码新图，存量直接读 DB（微秒级）

    返回候选列表（全库比对，无截断）。phash 为空的旧库行惰性回填（算一次写回 DB）。
    """
    cfg = get_config()
    db = get_db()
    if not cfg.cache_dir or not HAS_PIL:
        return []
    target_hash = _phash_path_cached(img_path)
    if target_hash == 0:
        return []
    rows = db.get_all_phash()
    matches = []
    missing = [r for r in rows if not r.get("perceptual_hash")]
    # 缺失行少：同步回填；缺失多：后台回填，本次只比对已填的（无缺失则不遍历目录）
    if missing:
        try:
            idx = _build_cache_index()
        except Exception:
            idx = {}
        if len(missing) <= _PHASH_SYNC_BACKFILL_MAX:
            for row in missing:
                fpath = idx.get(row.get("filename")) or ""
                if fpath:
                    try:
                        ph = _phash_path_cached(fpath)
                    except Exception:
                        ph = 0
                    # 无条件写入（set_perceptual_hash 内部处理 0→"0" 占位）
                    db.set_perceptual_hash(row["id"], ph)
                    row["perceptual_hash"] = "0" if ph == 0 else hex(ph)
        else:
            _ensure_backfill_daemon(missing, idx)
    for row in rows:
        fname = row.get("filename")
        phash = row.get("perceptual_hash")
        if not phash:
            continue  # 未回填（已交给后台），本次跳过
        try:
            phash = int(phash, 16)
        except (TypeError, ValueError):
            continue
        if not phash:
            continue  # 占位 "0"（无感知内容）跳过比较
        dist = _phash_hamming(target_hash, phash)
        if dist <= _PHASH_SIMILAR_DIST:
            matches.append(
                {
                    "id": row["id"],
                    "filename": fname,
                    "name": row.get("original_name") or fname,
                    "file_hash": row.get("file_hash", ""),
                    "distance": dist,
                }
            )
    matches.sort(key=lambda x: x["distance"])
    # DB 比对为微秒级整数运算，全库比对无截断漏检
    return matches[:5]


def _prepare_image_import(path) -> dict:
    """单图导入前的去重决策：返回 hash_dup / similar / ok / rejected"""
    db = get_db()
    w = h = 0
    try:
        fsize = os.path.getsize(path)
    except OSError:
        fsize = 0
    if HAS_PIL:
        try:
            with PILImage.open(path) as img:
                w, h = img.size
        except Exception:
            pass
    if exceeds_import_limit(fsize, w, h):
        return {"status": "over_limit", "error": "文件超过大小/分辨率限制"}
    fhash = _file_sha256(path)
    row = db.get_by_hash(fhash)
    if row:
        return {
            "status": "hash_dup",
            "hash": fhash,
            "existing_id": row["id"],
        }
    candidates = _find_similar_candidates(path)
    if candidates:
        return {"status": "similar", "candidates": candidates}
    return {"status": "ok", "hash": fhash}


def _detect_image_ext(path):
    """读取文件头魔数识别真实扩展名（QQ 保存常为 .jpg，实为 png/webp 等），未知返回空串"""  # noqa: E501
    try:
        with open(path, "rb") as f:
            return adb_util._detect_ext(f.read(16))
    except OSError:
        return ""


def _try_decode_stego(gif_path):
    """实验性：检测 GIF 隐写并解码还原原图到临时文件；非隐写/失败返回 None"""
    try:
        with open(gif_path, "rb") as f:
            if b"STG3" not in f.read():
                return None
        from .gif_stego import decode as stego_decode
    except Exception as e:
        logger.warning(f"_try_decode_stego detect: {e}")
        return None
    try:
        import glob
        import tempfile
        import uuid

        base = os.path.join(tempfile.gettempdir(), f"ohmm_dec_{uuid.uuid4().hex}")
        stego_decode(gif_path, base, quiet=True)
        cands = [
            c
            for c in glob.glob(base + "*")
            if os.path.isfile(c) and os.path.getsize(c) > 0
        ]
        return cands[0] if cands else None
    except Exception as e:
        logger.warning(f"_try_decode_stego decode: {e}")
        return None


class WebUI:
    """PyWebView UI 管理器"""

    def __init__(
        self,
        update_debug: bool = False,
        silent_start: bool = False,
        init_debug: bool = False,
    ):
        self._cfg = get_config()
        self._window = None
        self._settings_window = None
        self._port = self._find_free_port()
        self._bottle_thread = None
        self._api = JsApi(self)
        self._settings_api = SettingsApi(self)
        self._visible = False
        self._started = False
        self._pending_hide = False
        # 可见状态代次：每次 show/hide/最小化都自增，用于判断热键定位期间
        # 是否发生过更新的一次显示/隐藏请求。
        self._window_state_gen = 0
        self._last_toggle_ms = 0
        self._last_tray_toggle_ms = 0
        self._window_state_lock = threading.Lock()
        self._on_hotkey_change_cb = None
        # 首屏尺寸校正只做一次（每个窗口各一份）：缺了这道闸门，后端每次
        # show 再触发 shown 都会把用户拖过的尺寸按建窗尺寸重置
        self._size_fitted = False
        self._settings_fitted_window = None
        self._settings_target_size = None
        self._update_debug = update_debug
        self._silent_start = silent_start
        self._init_debug = init_debug

    def _init_lan(self):
        from . import lan

        lan.set_confirm_callback(self._lan_confirm_cb)

    def set_on_hotkey_change(self, cb):
        self._on_hotkey_change_cb = cb

    def _lan_confirm_cb(self, device: dict):
        """LAN 设备连接确认：转到设置窗口弹窗，等待 JS 回传结果"""
        import json

        from . import lan

        win = self._settings_window
        if win is None:
            if not self._create_settings_window():
                lan.confirm_device(False)
                return
            win = self._settings_window
        try:
            self.focus_settings_window()
            js = "window.showLanDeviceConfirm && showLanDeviceConfirm(%s)" % json.dumps(
                device, ensure_ascii=False
            )
            win.evaluate_js(js)
        except Exception as e:
            # 推送失败不立即拒绝：get_status 轮询 pending_confirm 兜底展示
            logger.warning(f"lan confirm dialog push error: {e}")

    # --- 窗口控制（从任何线程调用安全）---

    def _window_dpi_scale(self) -> float:
        """返回窗口所在显示器的 DPI 缩放（1.0 = 100%）。

        pywebview 的 WinFormsWindow.move() 把入参当作**逻辑像素**并乘以
        GetDpiForWindow(hwnd)/96 再调用 SetWindowPos。这里必须用同一比例把
        GetCursorPos/GetMonitorInfo 的**物理像素**换算成逻辑像素，否则 150%
        缩放下窗口会落到光标相对屏幕原点的 1.5 倍处（125%→1.25 倍）。
        """
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        # 必须声明原型：HWND 是 64 位指针，缺省会被 ctypes 当 32 位 int 截断，
        # GetDpiForWindow 会拿到错句柄并返回 0，整条定位链路随之失效。
        user32.GetDpiForWindow.argtypes = (wintypes.HWND,)
        user32.GetDpiForWindow.restype = wintypes.UINT
        user32.GetDpiForSystem.argtypes = ()
        user32.GetDpiForSystem.restype = wintypes.UINT

        try:
            hwnd = self._window.native.Handle.ToInt64()
            dpi = user32.GetDpiForWindow(hwnd)
            if dpi:
                return dpi / 96.0
        except Exception as e:
            logger.debug("get window dpi: %s", e)
        try:
            dpi = user32.GetDpiForSystem()
            if dpi:
                return dpi / 96.0
        except Exception:
            pass
        return 1.0

    def _monitor_dpi_scale(self, monitor) -> float:
        """光标所在显示器的有效 DPI 比例（1.0 = 100%），失败回退窗口 DPI。"""
        try:
            import ctypes
            from ctypes import wintypes

            shcore = ctypes.WinDLL("shcore")
            shcore.GetDpiForMonitor.argtypes = (
                wintypes.HMONITOR,
                ctypes.c_int,
                ctypes.POINTER(wintypes.UINT),
                ctypes.POINTER(wintypes.UINT),
            )
            shcore.GetDpiForMonitor.restype = ctypes.c_long
            dpi_x = wintypes.UINT()
            dpi_y = wintypes.UINT()
            # MDT_EFFECTIVE_DPI = 0
            if (
                shcore.GetDpiForMonitor(
                    monitor, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y)
                )
                == 0
            ):
                if dpi_x.value:
                    return dpi_x.value / 96.0
        except Exception as e:
            logger.debug("get monitor dpi: %s", e)
        return self._window_dpi_scale()

    def _get_hotkey_window_position(self):
        """获取 Windows 光标所在显示器工作区内的热键窗口位置（逻辑像素）"""
        if platform.system() != "Windows":
            return None
        try:
            import ctypes
            from ctypes import wintypes

            class POINT(ctypes.Structure):
                _fields_ = (("x", wintypes.LONG), ("y", wintypes.LONG))

            class RECT(ctypes.Structure):
                _fields_ = (
                    ("left", wintypes.LONG),
                    ("top", wintypes.LONG),
                    ("right", wintypes.LONG),
                    ("bottom", wintypes.LONG),
                )

            class MONITORINFO(ctypes.Structure):
                _fields_ = (
                    ("cbSize", wintypes.DWORD),
                    ("rcMonitor", RECT),
                    ("rcWork", RECT),
                    ("dwFlags", wintypes.DWORD),
                )

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.GetCursorPos.argtypes = (ctypes.POINTER(POINT),)
            user32.GetCursorPos.restype = wintypes.BOOL
            user32.MonitorFromPoint.argtypes = (POINT, wintypes.DWORD)
            user32.MonitorFromPoint.restype = wintypes.HMONITOR
            user32.GetMonitorInfoW.argtypes = (
                wintypes.HMONITOR,
                ctypes.POINTER(MONITORINFO),
            )
            user32.GetMonitorInfoW.restype = wintypes.BOOL
            user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(RECT))
            user32.GetWindowRect.restype = wintypes.BOOL
            user32.IsIconic.argtypes = (wintypes.HWND,)
            user32.IsIconic.restype = wintypes.BOOL

            cursor = POINT()
            if not user32.GetCursorPos(ctypes.byref(cursor)):
                raise ctypes.WinError(ctypes.get_last_error())
            monitor = user32.MonitorFromPoint(cursor, 2)
            if not monitor:
                raise ctypes.WinError(ctypes.get_last_error())
            monitor_info = MONITORINFO()
            monitor_info.cbSize = ctypes.sizeof(MONITORINFO)
            if not user32.GetMonitorInfoW(monitor, ctypes.byref(monitor_info)):
                raise ctypes.WinError(ctypes.get_last_error())

            work = monitor_info.rcWork
            move_scale = self._window_dpi_scale() or 1.0
            target_scale = self._monitor_dpi_scale(monitor) or move_scale
            # 逻辑尺寸：物理矩形按 move() 的系数折算（move() 用窗口当前 DPI 做乘法）
            width = self._window.width
            height = self._window.height
            try:
                rect = RECT()
                hwnd = self._window.native.Handle.ToInt64()
                # 最小化窗口的矩形落在 -32000 附近且宽高未必为 0，必须用 IsIconic
                # 排除；否则会拿最小化尺寸做"能否完整容纳"的判断，恢复后越界。
                if user32.GetWindowRect(
                    hwnd, ctypes.byref(rect)
                ) and not user32.IsIconic(hwnd):
                    rect_w = (rect.right - rect.left) / move_scale
                    rect_h = (rect.bottom - rect.top) / move_scale
                    if rect_w > 0 and rect_h > 0:
                        width, height = rect_w, rect_h
            except Exception as e:
                logger.debug("get window rect: %s", e)
            # 容纳判断放在工作区物理坐标里做：窗口移到光标所在屏后会按那块屏的
            # DPI 重新缩放，用 target_scale 估算移动后的物理尺寸才能避免贴边越界；
            # 结果再除以 move_scale 换回 move() 需要的逻辑坐标。
            position = _find_hotkey_window_position(
                (cursor.x, cursor.y),
                (work.left, work.top, work.right, work.bottom),
                width * target_scale,
                height * target_scale,
            )
            if position is None:
                return None
            return (position[0] / move_scale, position[1] / move_scale)
        except Exception as e:
            logger.warning("hotkey window position error: %s", e)
            return None

    # 显示主窗口并清理待隐藏状态
    def show(self):
        """显示主窗口（线程安全：持锁完成状态更新 + 原生窗口操作）"""
        if self._window is None:
            return
        with self._window_state_lock:
            self._visible = True
            self._window_state_gen += 1
            self._pending_hide = False
            self._show_on_gui()
            win = self._window
        self._focus_search_async(win)

    def _show_on_gui(self):
        """必须在 _window_state_lock 内调用（状态与窗口操作原子化）"""
        win = self._window
        if win is None:
            return
        # 先撤销最小化：Show/Activate 不重置 WindowState，Win+D/显示桌面/任务栏
        # 最小化后只 show 会让窗口"以最小化状态显示"，屏幕上永远看不到内容
        try:
            shown = getattr(getattr(win, "events", None), "shown", None)
            if hasattr(win, "restore") and (shown is None or shown.is_set()):
                win.restore()
        except Exception as e:
            logger.debug("restore window: %s", e)
        # 置顶一下提升 z-order，随即复位不长期置顶；失败绝不能阻断后续 show
        try:
            win.on_top = True
            win.on_top = False
        except Exception as e:
            logger.debug("raise window z-order: %s", e)
        try:
            if callable(getattr(win, "show", None)):
                win.show()
        except Exception as e:
            logger.warning("show window error: %s", e)
        # 静默启动时首屏 shown 里不校正（隐藏窗口 resize 会把它弹出来），改在这里补
        self._fit_main_window_size()
        try:
            if callable(getattr(win, "focus", None)):
                win.focus()
        except Exception as e:
            logger.debug("focus window: %s", e)
        self._ensure_window_on_screen(win)

    # 窗口至少要有这么大的可见区域才算「在屏内」，否则移回主屏（1px 交集不算可见）
    _MIN_VISIBLE_W = 200
    _MIN_VISIBLE_H = 120
    _MIN_VISIBLE_RATIO = 0.3

    def _ensure_window_on_screen(self, win=None):
        """窗口可见区域过小时移回主屏（换显示器/RDP/DPI 后常见）"""
        win = win or self._window
        if win is None:
            return
        try:
            events = getattr(win, "events", None)
            shown = getattr(events, "shown", None)
            if shown is not None and not shown.is_set():
                return
            screens = getattr(webview, "screens", None) if HAS_WEBVIEW else None
            screens = screens() if callable(screens) else screens
            if not screens:
                return
            x, y = int(win.x), int(win.y)
            width, height = int(win.width), int(win.height)
        except Exception as e:
            logger.debug("window geometry read: %s", e)
            return
        if width <= 0 or height <= 0:
            return
        need_w = min(self._MIN_VISIBLE_W, width * self._MIN_VISIBLE_RATIO)
        need_h = min(self._MIN_VISIBLE_H, height * self._MIN_VISIBLE_RATIO)
        for screen in screens:
            sx, sy = int(screen.x), int(screen.y)
            sw, sh = int(screen.width), int(screen.height)
            visible_w = min(x + width, sx + sw) - max(x, sx)
            visible_h = min(y + height, sy + sh) - max(y, sy)
            if visible_w >= need_w and visible_h >= need_h:
                return
        primary = screens[0]
        tx = int(primary.x) + max(0, (int(primary.width) - width) // 2)
        ty = int(primary.y) + max(0, (int(primary.height) - height) // 2)
        try:
            win.move(tx, ty)
            logger.warning("window off-screen (%s,%s), moved to (%s,%s)", x, y, tx, ty)
        except Exception as e:
            logger.warning("move off-screen window failed: %s", e)

    def _focus_search_async(self, win=None):
        """搜索框聚焦放独立线程：JS 求值挂起时不占用窗口状态锁与托盘/热键线程"""
        win = win or self._window
        if win is None:
            return

        def _run():
            try:
                win.evaluate_js("focusSearch()")
            except Exception:
                pass

        threading.Thread(target=_run, daemon=True).start()

    def _on_window_shown(self):
        """首次显示：窗口可见时按目标尺寸补回边框偏差，再做屏幕外校正"""
        if self._visible:
            # 静默启动下 shown 会在隐藏期间触发，此时 resize 会把窗口弹出来
            self._fit_main_window_size()
        self._ensure_window_on_screen()

    def _fit_main_window_size(self):
        """主窗口按目标尺寸校正一次；返回尺寸是否已可信（已校正或本次成功）"""
        if self._size_fitted:
            return True
        if self._window is None:
            return False
        width, height = self._resolve_window_size()
        if self._fit_window_size(self._window, width, height):
            self._size_fitted = True
        return self._size_fitted

    def _fit_settings_window_size(self, window):
        """设置窗口按建窗尺寸校正一次；按窗口身份记住是否已校正"""
        if window is None:
            return False
        if self._settings_fitted_window is window:
            return True
        width, height = self._settings_target_size or (720, 560)
        if self._fit_window_size(window, width, height):
            self._settings_fitted_window = window
        return self._settings_fitted_window is window

    def _fit_window_size(self, window, width, height):
        """按目标尺寸 resize 一次，返回是否成功（详见 AGENTS「窗口」节的边框偏差）"""
        if window is None:
            return False
        try:
            window.resize(int(width), int(height))
            return True
        except Exception as e:
            logger.debug("window size correct: %s", e)
            return False

    def _bind_window_events(self):
        """绑定主窗口的首次显示/最小化事件（首次显示内含尺寸校正）"""
        if self._window is None:
            return
        try:
            self._window.events.shown += self._on_window_shown
            self._window.events.minimized += self._on_window_minimized
        except Exception as e:
            logger.debug("bind window events: %s", e)

    def _on_window_minimized(self):
        """系统最小化（Win+D/显示桌面）后同步可见状态，使托盘/热键一次即可还原"""
        with self._window_state_lock:
            self._visible = False
            self._window_state_gen += 1

    def hide(self):
        """隐藏主窗口（线程安全：持锁完成状态更新 + 原生窗口操作）"""
        if self._window is None:
            return
        with self._window_state_lock:
            self._visible = False
            self._window_state_gen += 1
            self._pending_hide = False
            self._hide_on_gui()

    def _hide_on_gui(self):
        """必须在 _window_state_lock 内调用（状态与窗口操作原子化）"""
        try:
            self._save_window_position()
            if callable(self._window.hide):
                self._window.hide()
        except Exception:
            pass

    def toggle(self):
        with self._window_state_lock:
            visible = self._visible
        if visible:
            self.hide()
        else:
            self.show()

    _TRAY_DEBOUNCE_S = 0.4

    def toggle_safe(self):
        """托盘切换：去抖避免左键双击先显示后立刻隐藏"""
        if not self._window:
            return
        now = time.monotonic()
        with self._window_state_lock:
            if now - self._last_tray_toggle_ms < self._TRAY_DEBOUNCE_S:
                return
            self._last_tray_toggle_ms = now
        self.toggle()

    _HOTKEY_DEBOUNCE_S = 0.25

    def _is_main_window_foreground(self):
        try:
            native = self._window.native
            system = platform.system()
            if system == "Windows":
                from ctypes import wintypes

                user32 = ctypes.WinDLL("user32", use_last_error=True)
                user32.GetForegroundWindow.argtypes = ()
                user32.GetForegroundWindow.restype = wintypes.HWND
                return user32.GetForegroundWindow() == native.Handle.ToInt64()

            if system == "Darwin":
                from AppKit import NSApplication
                from PyObjCTools import AppHelper

                def query():
                    app = NSApplication.sharedApplication()
                    return (
                        app.isActive()
                        and not app.isHidden()
                        and native.isVisible()
                        and not native.isMiniaturized()
                        and native.isKeyWindow()
                    )

                dispatch = AppHelper.callAfter
            elif system == "Linux":
                from gi.repository import GLib

                def query():
                    return native.is_visible() and native.is_active()

                dispatch = GLib.idle_add
            else:
                return False

            if threading.current_thread() is threading.main_thread():
                return bool(query())
            ready = threading.Event()
            result = [False]

            def read_on_gui():
                try:
                    result[0] = bool(query())
                except Exception as e:
                    logger.debug("main window foreground query: %s", e)
                finally:
                    ready.set()
                return False

            dispatch(read_on_gui)
            if not ready.wait(0.5):
                logger.debug("main window foreground query timed out")
                return False
            return result[0]
        except Exception as e:
            logger.debug("main window foreground query: %s", e)
            return False

    def toggle_hotkey_safe(self):
        """热键隐藏前台窗口，否则显示并激活（去抖 + 状态代次校验）"""
        if not self._window:
            return
        now = time.monotonic()
        with self._window_state_lock:
            if now - self._last_toggle_ms < self._HOTKEY_DEBOUNCE_S:
                return
            self._last_toggle_ms = now
            generation = self._window_state_gen
            was_visible = self._visible
        foreground = self._is_main_window_foreground()
        with self._window_state_lock:
            if self._window_state_gen != generation:
                return
            if foreground:
                self._visible = False
                self._window_state_gen += 1
                self._pending_hide = False
                self._hide_on_gui()
                return
        # 定位放在锁外：_get_hotkey_window_position 会读 WinForms Handle 并调
        # GetDpiForWindow，属于原生调用；持锁时若 UI 线程正需要 _window_state_lock
        # （hide/schedule_hide），会形成"worker 等 UI、UI 等锁"的死锁。
        position = None
        if not was_visible and self._cfg.get("hotkey_show_at_mouse", False):
            try:
                position = self._get_hotkey_window_position()
            except Exception:
                position = None
        with self._window_state_lock:
            # 计算期间只要发生过任何显示/隐藏（例如"显示后又隐藏"），本次热键
            # 请求即已过期，必须放弃；否则会把用户刚隐藏的窗口重新弹出来。
            if self._window_state_gen != generation:
                return
            if position is not None:
                try:
                    self._window.move(*position)
                except Exception:
                    pass
            self._visible = True
            self._window_state_gen += 1
            self._pending_hide = False
            self._show_on_gui()
            win = self._window
        # 聚焦搜索框放到锁外：evaluate_js 可能阻塞，不能占着窗口状态锁
        self._focus_search_async(win)

    def schedule_hide(self):
        if self._cfg.get("disable_auto_hide", False):
            return False
        with self._window_state_lock:
            self._pending_hide = True
        if self._window:
            self._run_on_gui(0.1, self._process_pending_hide)
        return True

    def _process_pending_hide(self):
        with self._window_state_lock:
            if not self._pending_hide:
                return
            self._visible = False
            self._window_state_gen += 1
            self._pending_hide = False
            self._hide_on_gui()

    def _run_on_gui(self, delay: float, func):
        """延时在 GUI 线程执行（pywebview Window 无 after 方法）"""
        if threading.current_thread() is threading.main_thread() and delay <= 0:
            func()
            return
        t = threading.Timer(delay, func)
        t.daemon = True
        t.start()

    def _schedule_quit(self, watch_path: str = ""):
        """等安装程序进程确认已启动后再结束当前进程（未启动则保留运行以便重试）"""

        def _force_kill():
            if watch_path and not updater.wait_installer_started(watch_path):
                logger.warning("installer not started, keep running: %s", watch_path)
                return
            time.sleep(1.5)
            if os.name == "nt":
                try:
                    import ctypes

                    ctypes.windll.kernel32.TerminateProcess(
                        ctypes.windll.kernel32.GetCurrentProcess(), 0
                    )
                except Exception:
                    pass
            os._exit(0)

        threading.Thread(target=_force_kill, daemon=True).start()

    @property
    def is_visible(self) -> bool:
        return self._visible

    # --- 缩略图 ---

    def _get_thumbnail_path(
        self, file_hash: str, filename: str, size: int = 150
    ) -> str:
        thumb_path = self._cfg.thumbnail_dir / f"{file_hash}.webp"
        if thumb_path.exists():
            return str(thumb_path)
        meme_path = self._find_meme_file(filename)
        if not meme_path or not HAS_PIL:
            return ""
        try:
            img = PILImage.open(meme_path)
            animated = (
                bool(getattr(img, "is_animated", False))
                and int(getattr(img, "n_frames", 1)) > 1
            )
            buf = io.BytesIO()
            if animated:
                # 动图逐帧生成动画 WebP；失败回退静态首帧，不留空
                try:
                    frames, durations = _animated_thumb_frames(img, size)
                    frames[0].save(
                        buf,
                        "WEBP",
                        save_all=True,
                        append_images=frames[1:],
                        duration=durations,
                        loop=img.info.get("loop", 0) or 0,
                        quality=85,
                    )
                except Exception as e:
                    logger.warning(f"animated thumb fallback {filename}: {e}")
                    buf = io.BytesIO()
                    animated = False
            if not animated:
                img.seek(0)
                img.thumbnail((size, size), PILImage.LANCZOS)
                has_alpha = img.mode in ("RGBA", "LA", "PA") or (
                    img.mode == "P" and "transparency" in img.info
                )
                if img.mode not in ("RGB", "RGBA"):
                    img = img.convert("RGBA" if has_alpha else "RGB")
                img.save(buf, "WEBP", quality=85)
            self._cfg.thumbnail_dir.mkdir(parents=True, exist_ok=True)
            # 并发请求同一缩略图时避免交错写同一文件：先写临时文件再原子替换
            fd, tmp_path = tempfile.mkstemp(
                dir=str(self._cfg.thumbnail_dir), suffix=".tmp"
            )
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(buf.getvalue())
                os.replace(tmp_path, thumb_path)
            except Exception:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
                raise
            return str(thumb_path)
        except Exception as e:
            logger.warning(f"thumb error {filename}: {e}")
            return ""

    def _thumb_is_stale(self, thumb_path, filename: str) -> bool:
        """源为动图但缩略图是静态单帧（动画版上线前的旧产物）→ 过期需重建"""
        if not HAS_PIL:
            return False
        ext = os.path.splitext(filename)[1].lower()
        if ext not in (".gif", ".webp"):
            return False
        try:
            with PILImage.open(thumb_path) as t:
                if int(getattr(t, "n_frames", 1)) > 1:
                    return False
            src = self._find_meme_file(filename)
            if not src:
                return False
            with PILImage.open(src) as s:
                return (
                    bool(getattr(s, "is_animated", False))
                    and int(getattr(s, "n_frames", 1)) > 1
                )
        except Exception:
            return False

    def ensure_local_thumbs(self) -> int:
        """云端直接使用：push/启动前预生成缺失与过期缩略图（cloud_direct 关时空操作）"""
        if not self._cfg.get("cloud_direct", False):
            return 0
        db = get_db()
        thumb_dir = self._cfg.thumbnail_dir
        generated = 0
        offset = 0
        try:
            while True:
                rows = db.get_all(offset=offset, limit=500)
                if not rows:
                    break
                for row in rows:
                    fhash = row.get("file_hash", "")
                    if not fhash:
                        continue
                    thumb = thumb_dir / f"{fhash}.webp"
                    stale = thumb.exists() and self._thumb_is_stale(
                        thumb, row["filename"]
                    )
                    if stale:
                        try:
                            thumb.unlink()
                        except OSError:
                            pass
                    if thumb.exists():
                        continue
                    if self._get_thumbnail_path(fhash, row["filename"]):
                        generated += 1
                if len(rows) < 500:
                    break
                offset += len(rows)
        except Exception as e:
            logger.warning("ensure_local_thumbs failed: %s", e)
        if generated:
            logger.info("cloud_direct: pre-generated %d thumbnails", generated)
        return generated

    def _find_meme_file(self, filename: str) -> str:
        if not _safe_serve_filename(filename):
            return ""
        cache_dir = self._cfg.cache_dir
        direct = cache_dir / filename
        if direct.exists():
            return str(direct)
        if not hasattr(self, "_file_cache"):
            self._file_cache = {}
        if filename in self._file_cache:
            cached = self._file_cache[filename]
            if os.path.exists(cached):
                return cached
        for root, _, files in os.walk(cache_dir):
            if filename in files:
                full = os.path.join(root, filename)
                self._file_cache[filename] = full
                return full
        return ""

    def _do_import(
        self,
        file_paths,
        names=None,
        progress_cb=None,
        allow_overlimit=False,
        rels=None,
        *,
        defer_manifest=False,
        fill_names=False,
    ):
        import shutil

        cfg = get_config()
        db = get_db()
        cache_dir = cfg.cache_dir
        imported = 0
        rejected = 0
        skipped_dup = 0
        imported_ids = []
        imported_rels = []
        dup_ids = []
        renamed = 0
        total = len(file_paths)
        done = 0
        stop_import = False
        for i, src in enumerate(file_paths):
            try:
                base_name = (
                    names[i]
                    if names and i < len(names)
                    else os.path.splitext(os.path.basename(src))[0]
                )
                # 隐写 GIF 无论开关与否都只入库解码还原的原图（开关仅控制复制输出）
                restored = None
                if _detect_image_ext(src) == ".gif":
                    restored = _try_decode_stego(src)
                if restored:
                    items = [(restored, base_name, None, 1)]
                else:
                    items = [(src, base_name, None, 0)]
                for path, oname, stego_of_hash, from_stego in items:
                    w = h = 0
                    try:
                        fsize = os.path.getsize(path)
                    except OSError:
                        fsize = 0
                    if HAS_PIL:
                        try:
                            with PILImage.open(path) as img:
                                w, h = img.size
                        except Exception:
                            pass
                    if not allow_overlimit and exceeds_import_limit(fsize, w, h):
                        rejected += 1
                        logger.info(
                            "import rejected (over limit): %s", os.path.basename(path)
                        )
                        continue
                    fhash = _file_sha256(path)
                    ext = _detect_image_ext(path) or os.path.splitext(path)[1] or ".png"
                    # 感知哈希计算较重（解码+DCT），放锁外避免持锁阻塞其他导入
                    src_phash = _perceptual_hash_path(path)
                    # 去重检查 + 落盘 + 入库 在同一临界区：并发导入同图时不产生重复记录
                    with _IMPORT_LOCK:
                        dup_row = db.get_by_hash(fhash)
                        if dup_row:
                            skipped_dup += 1
                            dup_ids.append(dup_row["id"])
                            previous = dup_row.get("original_name", "")
                            if (
                                fill_names
                                and oname
                                and (
                                    not previous
                                    or previous
                                    == os.path.splitext(dup_row.get("filename", ""))[0]
                                    or bool(
                                        re.fullmatch(r"[0-9a-fA-F]{32}", str(previous))
                                    )
                                )
                            ):
                                renamed += db.fill_import_name(
                                    dup_row["id"], previous, oname
                                )
                            continue
                        dst = cache_dir / f"{fhash[:16]}{ext}"
                        shutil.copy2(path, dst)
                        db.add_meme(
                            filename=dst.name,
                            file_hash=fhash,
                            width=w,
                            height=h,
                            file_size=fsize,
                            mime_type=f"image/{ext[1:]}" if ext else "image/png",
                            original_name=oname,
                            stego_of_hash=stego_of_hash,
                            from_stego=from_stego,
                            perceptual_hash=src_phash,
                        )
                        row = db.get_by_hash(fhash)
                        if row:
                            imported_ids.append(row["id"])
                            imported_rels.append(
                                rels[i] if rels and i < len(rels) else ""
                            )
                        imported += 1
                if restored:
                    try:
                        os.unlink(restored)
                    except OSError:
                        pass
            except Exception as e:
                logger.error(f"import {src}: {e}")
            finally:
                # 每个源文件无论 导入/去重跳过/拒绝/异常 都推进进度并检查取消
                done += 1
                if progress_cb:
                    try:
                        if progress_cb(done, total, os.path.basename(src)) is False:
                            stop_import = True
                    except Exception:
                        pass
            if stop_import:
                break  # 取消：progress_cb 返回 False 时中断导入
        if imported and not defer_manifest:
            build_manifest()
        logger.info(f"导入完成: {imported} 个")
        return {
            **({"renamed": renamed} if fill_names else {}),
            "ids": imported_ids,
            "imported_rels": imported_rels,
            "rejected": rejected,
            "skipped_dup": skipped_dup,
            "dup_ids": dup_ids,
        }

    def _import_with_similar_decision(self, path, oname=""):
        """单图导入决策：哈希命中提示已存在；内容近似转相似（URL 拖放与文件上传复用）"""
        try:
            prep = _prepare_image_import(path)
        except Exception as e:
            logger.error("import decision error: %s", e)
            return {"ok": False, "error": "导入失败"}
        if prep.get("status") == "ok":
            r = self._do_import([path], [oname] if oname else None)
            ids = r.get("ids") or []
            if ids:
                return {"ok": True, "id": ids[0]}
            if r.get("skipped_dup"):
                return {
                    "ok": False,
                    "duplicate": True,
                    "existing_id": (r.get("dup_ids") or [0])[0],
                    "error": "已存在相同表情包",
                }
            if r.get("rejected"):
                return {
                    "ok": False,
                    "rejected": r["rejected"],
                    "error": "文件超过大小/分辨率限制，已跳过",
                }
            return {"ok": False, "error": "导入失败"}
        if prep.get("status") == "over_limit":
            # 超限：复制到独立临时文件登记，等前端弹窗决定「保留」或「取消导入」
            token = _register_pending_overlimit(path, oname)
            if token:
                return {
                    "ok": False,
                    "over_limit": True,
                    "token": token,
                    "error": "文件超过大小/分辨率限制",
                }
            return {
                "ok": False,
                "rejected": 1,
                "error": "文件超过大小/分辨率限制，已跳过",
            }
        if prep.get("status") == "hash_dup":
            return {
                "ok": False,
                "duplicate": True,
                "existing_id": prep.get("existing_id", 0),
                "error": "已存在相同表情包",
            }
        # similar：先把文件复制到独立临时目录，避免调用方 finally 清理源文件
        import tempfile

        cands = prep.get("candidates") or []
        hold = None
        try:
            ext = os.path.splitext(path)[1] or ".png"
            fd, hold = tempfile.mkstemp(prefix="ohmm_simil_", suffix=ext)
            os.close(fd)
            import shutil

            shutil.copy2(path, hold)
        except OSError:
            if hold:
                try:
                    os.unlink(hold)
                except OSError:
                    pass
            return {"ok": False, "error": "导入失败"}
        token = _register_pending_similar(hold, oname, cands)
        return {
            "ok": False,
            "similar_pending": True,
            "token": token,
            "candidates": cands,
        }

    def ensure_import_collection(self, ids, group_name, parent_id=None):
        """把导入 ids 加入固定名分组（同名复用，不存在则建）；返回 collection_id"""
        if not ids or not group_name:
            return -1
        db = get_db()
        cid = db.create_collection(group_name, parent_id=parent_id)
        if cid > 0:
            for mid in ids:
                db.add_to_collection(mid, cid)
            from .manifest import build as build_manifest

            build_manifest()
        return cid

    def _on_hotkey_change(self, new_hotkey: str):
        if self._on_hotkey_change_cb:
            self._on_hotkey_change_cb(new_hotkey)

    # --- Bottle 路由 ---

    def _setup_bottle(self):
        app = bottle.Bottle()

        @app.hook("before_request")
        def _guard_cross_origin():
            # 仅接受本地回环 Host，阻断 DNS rebinding 与外部直连
            if not _host_allowed(bottle.request.headers.get("Host", ""), self._port):
                bottle.abort(403, "Forbidden")
            if bottle.request.method == "POST":
                origin = bottle.request.headers.get("Origin", "")
                if origin:
                    allowed = (
                        f"http://127.0.0.1:{self._port}",
                        f"http://localhost:{self._port}",
                    )
                    if origin not in allowed:
                        bottle.abort(403, "Forbidden")
                if bottle.request.headers.get("Sec-Fetch-Site", "") == "cross-site":
                    bottle.abort(403, "Forbidden")

        @app.hook("after_request")
        def _set_security_headers():
            bottle.response.headers["X-Content-Type-Options"] = "nosniff"
            bottle.response.headers["Referrer-Policy"] = "no-referrer"
            bottle.response.headers["X-Frame-Options"] = "DENY"
            if bottle.request.path.startswith("/api/"):
                bottle.response.headers["Cache-Control"] = "no-store"

        @app.route("/")
        def index():
            vue_html = HTML_DIR / "vue.html"
            # 仅当 vue.html 与构建产物都存在时才走 Vue 前端，否则回退旧 index.html
            if vue_html.exists() and (HTML_DIR / "dist" / "ohmymeme.js").exists():
                tags = get_plugin_manager().asset_tags("main")
                try:
                    html = _theme_html(
                        vue_html.read_text(encoding="utf-8"), self._cfg.get("theme")
                    )
                    html = _inject_before(html, "</body>", tags)
                    bottle.response.content_type = "text/html; charset=utf-8"
                    return html
                except OSError as e:
                    logger.warning(f"vue.html 读取失败回退静态: {e}")
                return bottle.static_file("vue.html", root=str(HTML_DIR))
            html_path = HTML_DIR / "index.html"
            if html_path.exists():
                try:
                    html = _theme_html(
                        html_path.read_text(encoding="utf-8"), self._cfg.get("theme")
                    )
                    bottle.response.content_type = "text/html; charset=utf-8"
                    return html
                except OSError as e:
                    logger.warning(f"index.html 读取失败: {e}")
                    return bottle.HTTPError(500, "页面读取失败")
            return "<h1>OhMyMeme</h1><p>index.html not found</p>"

        @app.route("/settings/")
        def settings_page():
            html_path = HTML_DIR / "settings.html"
            if html_path.exists():
                links, scripts = _split_asset_tags(
                    get_plugin_manager().asset_tags("settings")
                )
                sections = get_plugin_manager().settings_sections()
                try:
                    html = _theme_html(
                        html_path.read_text(encoding="utf-8"), self._cfg.get("theme")
                    )
                    html = _inject_before(html, "</head>", links)
                    html = _inject_after(html, "<!-- plugin-sections -->", sections)
                    # 插件脚本在 Vue 入口之后注入（defer 文档序）
                    html = _inject_before(html, "</body>", scripts)
                    bottle.response.content_type = "text/html; charset=utf-8"
                    return html
                except OSError as e:
                    logger.warning(f"settings.html 读取失败回退静态: {e}")
                return bottle.static_file("settings.html", root=str(HTML_DIR))
            return "<h1>设置</h1><p>settings.html not found</p>"

        @app.route("/api/contributors")
        def serve_contributors():
            # 代理贡献者 SVG：剥离白色背景矩形，适配深色主题；TTL 缓存 + 单飞
            # 刷新（锁内抓取），失败退避 60s 并回退旧缓存
            now = time.time()
            if _CONTRIBUTORS_CACHE["svg"] is None or now >= (
                _CONTRIBUTORS_CACHE["at"] + _CONTRIBUTORS_TTL
            ):
                with _CONTRIBUTORS_LOCK:
                    # 取锁后刷新时间并重查退避期：等待中的并发请求不再重复抓取
                    now = time.time()
                    if _CONTRIBUTORS_CACHE["svg"] is None or now >= (
                        _CONTRIBUTORS_CACHE["at"] + _CONTRIBUTORS_TTL
                    ):
                        if now < _CONTRIBUTORS_CACHE["next_retry"]:
                            if _CONTRIBUTORS_CACHE["svg"] is None:
                                bottle.response.status = 502
                                return ""
                            return _contributors_svg()
                        try:
                            from urllib.request import Request, urlopen

                            url = "https://contributor.starsfire.top/OhMyMeme/OhMyMeme"
                            req = Request(url, headers={"User-Agent": "OhMyMeme"})
                            with urlopen(req, timeout=10) as resp:
                                svg = resp.read().decode("utf-8", "replace")
                            _CONTRIBUTORS_CACHE["svg"] = svg
                            _CONTRIBUTORS_CACHE["at"] = now
                        except Exception:
                            # 失败一律退避（含无缓存冷启动），防并发请求反复触发网络重试
                            _CONTRIBUTORS_CACHE["next_retry"] = (
                                now + _CONTRIBUTORS_RETRY_INTERVAL
                            )
                            if _CONTRIBUTORS_CACHE["svg"] is None:
                                bottle.response.status = 502
                                return ""
            return _contributors_svg()

        @app.route("/api/thumb/<sha256>")
        def serve_thumb(sha256):
            if not re.fullmatch(r"[0-9a-f]{64}", sha256):
                bottle.response.status = 404
                return ""
            path = ""
            thumb_path = self._cfg.thumbnail_dir / f"{sha256}.webp"
            if thumb_path.exists():
                path = str(thumb_path)
            else:
                row = get_db().get_by_hash(sha256)
                if row:
                    path = self._get_thumbnail_path(sha256, row["filename"])
            if path:
                return bottle.static_file(
                    os.path.basename(path),
                    root=os.path.dirname(path),
                    mimetype="image/webp",
                )
            # 云缺失行缩略图：后台补拉（完成经 onCloudReady 重载），本请求先404
            try:
                if self._cfg.get("cloud_direct", False):
                    _cloud_ensure_loaded()
                    if any(it.get("sha256") == sha256 for it in _cloud_view()):
                        _enqueue_thumb_fetch(sha256)
            except Exception:
                pass
            bottle.response.status = 404
            return ""

        @app.route("/api/original/<meme_id>/<filename>")
        def serve_original(meme_id, filename):
            path = self._find_meme_file(filename)
            if path:
                ext = os.path.splitext(filename)[1].lower()
                ctype = {
                    ".png": "image/png",
                    ".jpg": "image/jpeg",
                    ".jpeg": "image/jpeg",
                    ".gif": "image/gif",
                    ".webp": "image/webp",
                }.get(ext, "application/octet-stream")
                return bottle.static_file(
                    os.path.basename(path), root=os.path.dirname(path), mimetype=ctype
                )
            bottle.response.status = 404
            return ""

        @app.route("/api/upload/", method="POST")
        def upload_memes():
            try:
                import json

                data = json.loads(bottle.request.body.read())
                files = data.get("files", []) if isinstance(data, dict) else data
                allowed = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
                paths, names = [], []
                for item in files:
                    oname = item.get("name", "")
                    b64 = item.get("data", "")
                    ext = os.path.splitext(oname)[1].lower()
                    if ext not in allowed or not b64:
                        continue
                    import base64
                    import uuid

                    raw = base64.b64decode(b64)
                    tmp = str(self._cfg.cache_dir / f"_upload_{uuid.uuid4().hex}{ext}")
                    with open(tmp, "wb") as f:
                        f.write(raw)
                    paths.append(tmp)
                    base = os.path.splitext(oname)[0]
                    names.append(base)
                if paths:
                    if len(paths) == 1:
                        # 单张上传走相似/哈希决策，能触发重复与近似检测
                        r = self._import_with_similar_decision(
                            paths[0], names[0] if names else ""
                        )
                        for p in paths:
                            try:
                                os.unlink(p)
                            except Exception:
                                pass
                        return r
                    self._do_import(paths, names)
                    for p in paths:
                        try:
                            os.unlink(p)
                        except Exception:
                            pass
                return {"ok": True}
            except Exception as e:
                logger.error(f"upload error: {e}")
                bottle.response.status = 500
                return {"ok": False, "error": str(e)}

        @app.route("/resources/<filepath:path>")
        def serve_resources(filepath):
            # 启动动画等内置资源（src/resources），防止路径穿越
            name = os.path.basename(filepath)
            if not name or name != filepath.replace("\\", "/").split("/")[-1]:
                bottle.abort(404, "Not Found")
            return bottle.static_file(name, root=str(RESOURCES_DIR))

        # 插件资产与自定义路由：须注册在兜底静态路由之前（Bottle 按注册序匹配）
        @app.route("/plugins/<plugin_id>/<relpath:path>")
        def serve_plugin_asset(plugin_id, relpath):
            resolved = get_plugin_manager().resolve_asset(plugin_id, relpath)
            if not resolved:
                bottle.abort(404, "Not Found")
            path, ctype = resolved
            return bottle.static_file(
                os.path.basename(path),
                root=os.path.dirname(path),
                mimetype=ctype or "application/octet-stream",
            )

        for _pid, _rule, _fn in get_plugin_manager().custom_routes():
            app.route(
                _rule,
                method=["GET", "POST"],
                callback=_make_plugin_route_cb(_pid, _rule, _fn),
            )

        @app.route("/<filepath:path>")
        def static_files(filepath):
            # 按扩展名强制 MIME，规避本机 .js 映射被改写成 text/plain 时
            # 叠加 nosniff 导致 Chromium 拒执行脚本；未知类型走 bottle 自动检测
            ctype = _STATIC_MIME_TYPES.get(os.path.splitext(filepath)[1].lower())
            if ctype:
                return bottle.static_file(filepath, root=str(HTML_DIR), mimetype=ctype)
            return bottle.static_file(filepath, root=str(HTML_DIR))

        # 多线程 wsgiref：默认单线程下慢请求（外网抓取/缩略图生成）会阻塞
        # 其他路由，导致设置页资源排队、JS 监听未注册期间窗口无法交互
        from socketserver import ThreadingMixIn
        from wsgiref.simple_server import WSGIServer

        class _ThreadedWSGIServer(ThreadingMixIn, WSGIServer):
            daemon_threads = True
            # wsgiref 默认 backlog=5：懒加载缩略图突发连接易被丢弃导致整行图片加载失败
            request_queue_size = 128

        bottle.run(
            app,
            host="127.0.0.1",
            port=self._port,
            quiet=True,
            server_class=_ThreadedWSGIServer,
        )

    # --- 缓存扫描 ---

    def scan_cache(self):
        """扫描本地缓存目录，将已有文件自动注册到数据库"""
        import hashlib

        cache_dir = self._cfg.cache_dir
        db = get_db()
        allowed_ext = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
        added = 0
        if not cache_dir.exists():
            logger.debug(f"scan_cache: cache dir not found {cache_dir}")
            return
        for root, _, files in os.walk(cache_dir):
            for fname in files:
                ext = os.path.splitext(fname)[1].lower()
                if ext not in allowed_ext:
                    continue
                fpath = os.path.join(root, fname)
                if "thumbnails" in fpath:
                    continue
                # 跳过由 WebP 动图自动生成的 GIF（同名 .webp 存在即为生成物）
                stem = os.path.splitext(fname)[0]
                if ext == ".gif" and os.path.isfile(os.path.join(root, stem + ".webp")):
                    continue
                if db.get_by_filename(fname):
                    continue
                try:
                    fsize = os.path.getsize(fpath)
                    w = h = 0
                    if HAS_PIL:
                        try:
                            with PILImage.open(fpath) as img:
                                w, h = img.size
                        except Exception:
                            pass
                    if exceeds_import_limit(fsize, w, h):
                        logger.info("scan_cache skip (over limit): %s", fname)
                        continue
                    sha256 = hashlib.sha256()
                    with open(fpath, "rb") as f:
                        for chunk in iter(lambda: f.read(65536), b""):
                            sha256.update(chunk)
                    fhash = sha256.hexdigest()
                    if db.get_by_hash(fhash):
                        continue
                    mime = f"image/{ext[1:]}" if ext else "image/png"
                    oname = os.path.splitext(fname)[0]
                    db.add_meme(
                        filename=fname,
                        file_hash=fhash,
                        width=w,
                        height=h,
                        file_size=fsize,
                        mime_type=mime,
                        original_name=oname,
                        perceptual_hash=_perceptual_hash_path(fpath),
                    )
                    added += 1
                except Exception as e:
                    logger.warning(f"scan_cache skip {fname}: {e}")
        if added:
            logger.info(f"缓存扫描完成: 新增 {added} 个文件")
        build_manifest()

    # --- 启动 ---

    def start(self) -> bool:
        if not HAS_WEBVIEW:
            logger.error("pywebview not installed")
            return False
        if not HAS_BOTTLE:
            logger.error("bottle not installed")
            return False

        _migrate_thumbnails(self._cfg.thumbnail_dir)
        threading.Thread(target=self.ensure_local_thumbs, daemon=True).start()

        # 启动 Bottle 服务器
        self._bottle_thread = threading.Thread(target=self._setup_bottle, daemon=True)
        self._bottle_thread.start()
        time.sleep(0.3)

        url = f"http://127.0.0.1:{self._port}/"
        wx, wy = self._saved_window_position()
        width, height = self._resolve_window_size()
        self._window = webview.create_window(
            "OhMyMeme",
            url,
            js_api=self._api,
            width=width,
            height=height,
            x=wx,
            y=wy,
            resizable=True,
            frameless=True,
            easy_drag=False,
            hidden=self._silent_start,
            background_color=(
                "#f8fafc" if self._cfg.get("theme") == "light" else "#0d0d0f"
            ),
        )
        self._visible = not self._silent_start
        # 首次显示后校正尺寸与屏幕外坐标；被系统最小化时同步可见状态
        self._bind_window_events()

        self._started = True
        # 注册 LAN 设备确认回调（窗口创建完成后）
        self._init_lan()
        # start() blocks - 在调用线程运行 GUI 循环
        gui = "gtk" if platform.system() == "Linux" else None
        webview.start(debug=False, http_server=False, gui=gui)
        return True

    def open_settings(self):
        return self._create_settings_window()

    def _create_settings_window(self):
        try:
            if self._settings_window is not None:
                self._save_settings_window_size()
                try:
                    self._settings_window.destroy()
                except Exception:
                    pass
                self._settings_window = None

            sw = int(self._cfg.get("settings_window_width", 0) or 0)
            sh = int(self._cfg.get("settings_window_height", 0) or 0)
            sw = sw if 600 <= sw <= 8000 else 720
            sh = sh if 480 <= sh <= 6000 else 560
            settings_url = f"http://127.0.0.1:{self._port}/settings/"
            sx = sy = None
            if self._window is not None:
                try:
                    mx, my = self._window.x, self._window.y
                    mw, mh = self._window.width, self._window.height
                    if mx is not None and my is not None and mw and mh:
                        sx = mx + (mw - sw) // 2
                        sy = my + (mh - sh) // 2
                except Exception:
                    sx = sy = None
            self._settings_window = webview.create_window(
                "设置 - OhMyMeme",
                settings_url,
                js_api=self._settings_api,
                width=sw,
                height=sh,
                x=sx,
                y=sy,
                resizable=True,
                frameless=True,
                easy_drag=False,
                background_color=(
                    "#f8fafc" if self._cfg.get("theme") == "light" else "#0d0d0f"
                ),
            )
            try:
                # 与主窗口同源：无边框化会吃掉一圈边框，首次显示后按目标尺寸补回
                self._settings_fitted_window = None
                self._settings_target_size = (sw, sh)
                win = self._settings_window
                win.events.shown += lambda: self._fit_settings_window_size(win)
                if win.events.shown.is_set():  # 订阅晚于显示时不会再有回调
                    self._fit_settings_window_size(win)
            except Exception as e:
                logger.debug("bind settings window events: %s", e)
            return True
        except Exception as e:
            logger.warning(f"create settings window error: {e}")
            return False

    def _save_settings_window_size(self):
        """设置窗口销毁前持久化尺寸（下次打开沿用）"""
        w = self._settings_window
        if not w:
            return
        try:
            # 同主窗口：未校正就不写尺寸（resize 会显示窗口），保留原目标尺寸
            if self._settings_fitted_window is w and w.width and w.height:
                self._cfg.set("settings_window_width", int(w.width))
                self._cfg.set("settings_window_height", int(w.height))
                self._cfg.save()
        except Exception:
            pass

    def focus_settings_window(self):
        """把设置窗口重新拉到前台（对话框关闭后恢复焦点用）"""
        win = self._settings_window
        if win is None:
            return
        try:
            win.on_top = True  # 置顶一下提升 z-order，随即复位不长期置顶
            win.on_top = False
            if callable(win.show):
                win.show()
            if callable(win.focus):
                win.focus()
        except Exception:
            pass

    def close_settings(self):
        if self._settings_window:
            self._save_settings_window_size()
            try:
                self._settings_window.destroy()
            except Exception as e:
                logger.warning(f"destroy settings error: {e}")
            self._settings_window = None
        # 关闭设置页不停止局域网服务：手机发现/传输通常在设置页关闭后进行，
        # 停服由开关关闭、恢复默认或程序退出负责（main.shutdown 兜底 lan.stop）

    def _resolve_window_size(self):
        """主窗口尺寸：插件 window 覆盖 > 持久化尺寸 > 默认 960x640"""
        try:
            overrides = get_plugin_manager().window_params()
        except Exception:
            overrides = {}

        def _norm(value, fallback, lo, hi):
            try:
                value = int(value)
            except (TypeError, ValueError):
                return fallback
            return value if lo <= value <= hi else fallback

        width = _norm(overrides.get("width"), None, 480, 8000)
        height = _norm(overrides.get("height"), None, 360, 6000)
        if width is None:
            width = _norm(self._cfg.get("window_width", 0), 960, 480, 8000)
        if height is None:
            height = _norm(self._cfg.get("window_height", 0), 640, 360, 6000)
        return width, height

    def _saved_window_position(self):
        """读取持久化窗口坐标；哨兵值交给系统摆放，负坐标合法（副屏在主屏左侧/上方）"""
        try:
            wx = int(self._cfg.get("window_x", -1))
            wy = int(self._cfg.get("window_y", -1))
        except (TypeError, ValueError):
            return None, None
        # 最小化时系统返回 -32000 之类哨兵坐标，写盘后下次启动会在屏幕外
        if not (_WINDOW_COORD_MIN < wx <= _WINDOW_COORD_MAX):
            return None, None
        if not (_WINDOW_COORD_MIN < wy <= _WINDOW_COORD_MAX):
            return None, None
        return wx, wy

    def _save_window_position(self):
        if not self._window:
            return
        try:
            # 只在尺寸已校正时写尺寸：未校正时量到的是被边框吃掉一圈的值，
            # 而这里不能顺手 resize 补回——WinForms 的 resize 走
            # SetWindowPos(..., SWP_SHOWWINDOW)，会把隐藏的窗口弹出来；
            # 保持配置里原本的目标尺寸，等窗口真正显示时再校正
            if self._size_fitted and self._window.width and self._window.height:
                self._cfg.set("window_width", int(self._window.width))
                self._cfg.set("window_height", int(self._window.height))
            wx = self._window.x
            wy = self._window.y
            # 最小化/隐藏态下拿到的哨兵坐标不写盘，否则下次启动窗口不可见
            if (
                wx is not None
                and wy is not None
                and _WINDOW_COORD_MIN < wx <= _WINDOW_COORD_MAX
                and _WINDOW_COORD_MIN < wy <= _WINDOW_COORD_MAX
            ):
                self._cfg.set("window_x", wx)
                self._cfg.set("window_y", wy)
                # 标记坐标确实写过：否则下次加载无法区分 -1 是旧哨兵还是副屏上的合法坐标
                self._cfg.set("window_pos_set", True)
            self._cfg.save()
        except Exception:
            pass

    def stop(self):
        self._save_window_position()
        if self._window:
            try:
                self._window.destroy()
            except Exception:
                pass
            self._window = None
        if self._settings_window:
            try:
                self._settings_window.destroy()
            except Exception:
                pass
            self._settings_window = None

    @staticmethod
    def _find_free_port() -> int:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        return port
