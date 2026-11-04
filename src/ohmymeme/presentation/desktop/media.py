"""桌面媒体文件解析与缩略图生成。"""

import io
import os
import tempfile
from pathlib import Path

try:
    from PIL import Image as PILImage

    HAS_PIL = True
except ImportError:
    HAS_PIL = False

from ohmymeme.core.assets import locate_in, resolve_in

from .security import safe_serve_filename


def _rel_path_for(webui, filename, meme_id=None):
    # 目录信息只从数据库来，不从 URL 或请求参数来；优先按 id 定位避免同名文件串组
    try:
        database = webui._container.db
    except AttributeError:
        return ""
    row = None
    if meme_id is not None:
        try:
            row = database.get_by_id(int(meme_id))
        except (AttributeError, TypeError, ValueError):
            row = None
        if row is not None and (row.get("filename") or "") != filename:
            row = None
    if row is None:
        try:
            row = database.get_by_filename(filename)
        except AttributeError:
            return ""
    return (row or {}).get("rel_path") or ""


def find_meme_file(webui, filename: str, meme_id=None) -> str:
    """在当前 Container 配置的缓存目录中定位媒体。"""
    if not safe_serve_filename(filename):
        return ""
    cache_dir = webui._cfg.cache_dir
    rel_path = _rel_path_for(webui, filename, meme_id)
    direct = resolve_in(cache_dir, filename, rel_path)
    if direct is not None and direct.is_file():
        return str(direct)
    if not hasattr(webui, "_file_cache"):
        webui._file_cache = {}
    cached = webui._file_cache.get((rel_path, filename))
    if cached and os.path.exists(cached):
        return cached
    found = locate_in(cache_dir, filename, rel_path)
    if found is not None:
        webui._file_cache[(rel_path, filename)] = str(found)
        return str(found)
    return ""


def forget_meme_file(webui, filename: str, meme_id=None) -> None:
    """删除文件后失效该表情所在目录的缓存条目。"""
    cache = getattr(webui, "_file_cache", None)
    if cache is None:
        return
    cache.pop((_rel_path_for(webui, filename, meme_id), filename), None)


def thumbnail_path(webui, meme_id: int, filename: str, size: int = 150) -> str:
    """返回或生成 PNG 缩略图。"""
    path = webui._cfg.thumbnail_dir / f"{meme_id}_{size}.png"
    if path.exists():
        return str(path)
    original = find_meme_file(webui, filename, meme_id)
    if not original or not HAS_PIL:
        return ""
    temp_path = None
    try:
        image = PILImage.open(original)
        image.thumbnail((size, size), PILImage.LANCZOS)
        buffer = io.BytesIO()
        image.save(buffer, "PNG")
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{path.stem}-", suffix=".tmp", dir=str(path.parent)
        )
        temp_path = Path(temp_name)
        with os.fdopen(fd, "wb") as handle:
            handle.write(buffer.getvalue())
        try:
            os.replace(temp_path, path)
        except OSError:
            # 并发请求可能已写入同一目标，只要目标存在就视为成功
            if not path.exists():
                raise
        else:
            temp_path = None
        return str(path)
    except OSError:
        return ""
    finally:
        # 生成或替换失败时只清理本次临时文件
        if temp_path is not None:
            try:
                temp_path.unlink()
            except OSError:
                pass
