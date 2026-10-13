"""同步差异、安全文件名和远端路径规划。"""

import logging
import os
import tempfile
from pathlib import Path

from ohmymeme.app.manifest_service import ManifestService, ManifestValidationError
from ohmymeme.core.assets import is_safe_dir, is_safe_filename
from ohmymeme.core.config import get_config
from ohmymeme.core.database import get_db
from ohmymeme.core.manifest import INDEX_FILENAME

from .backends import SyncError

REMOTE_INDEX = INDEX_FILENAME
REMOTE_MEME_DIR = "memes"

logger = logging.getLogger(__name__)


def _chunk_list(lst, n):
    """将列表均匀分成 n 个块"""
    if n < 1 or not lst:
        return [lst] if lst else []
    k, m = divmod(len(lst), n)
    return [lst[i * k + min(i, m) : (i + 1) * k + min(i + 1, m)] for i in range(n)]


def _remote_root(cfg) -> str:
    """返回远端根路径：FTP→ftp_path，WebDAV→webdav_path，对象存储→空"""
    st = cfg.get("sync_type", "")
    if st in ("ftp", "ftps"):
        provider, key, default = "sync.ftp", "ftp_path", "/"
    elif st == "webdav":
        provider, key, default = "sync.webdav", "webdav_path", ""
    else:
        return ""
    getter = getattr(cfg, "get_plugin_value", None)
    if callable(getter):
        return getter(provider, "path", key, default=default)
    return cfg.get(key, default)


def _safe_remote_fname(name: str) -> bool:
    """校验远端 manifest 中的文件名，拒绝路径穿越与绝对路径"""
    return is_safe_filename(name)


def _safe_remote_dir(name: str) -> bool:
    """校验远端 manifest 中的目录串，拒绝越界、绝对路径与非法段"""
    return is_safe_dir(name)


def _fetch_remote_memes(bk, remote_root, config=None):
    """下载远端 manifest 并返回 {filename: entry} 字典（无 manifest 返回 {}）"""
    cfg = config or get_config()
    remote_path = remote_root.rstrip("/") + "/" + REMOTE_INDEX
    if not bk.file_exists(remote_path):
        return {}
    fd, tmp_name = tempfile.mkstemp(
        prefix=".remote-index-", suffix=".json", dir=str(cfg.data_dir)
    )
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        if not bk.download_file(remote_path, tmp):
            raise SyncError("远端 manifest 下载失败")
        raw_bytes = tmp.read_bytes()
        rdata = ManifestService().parse_json(raw_bytes, strict_hash=True).to_data()
        return {
            m["filename"]: m
            for m in rdata.get("memes", [])
            if _safe_remote_fname(m.get("filename", ""))
            and _safe_remote_dir(m.get("dir", ""))
        }
    except SyncError:
        raise
    except (ManifestValidationError, OSError, UnicodeDecodeError) as e:
        raise SyncError("远端 manifest 解析失败: %s" % e)
    finally:
        if tmp.exists():
            tmp.unlink()


def _collection_members(entries, path=(), depth=0, output=None):
    """递归收集 collections 树中每个文件名的分组路径与层级"""
    if output is None:
        output = []
    if not isinstance(entries, list):
        return output
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str):
            continue
        current = path + (name,)
        current_depth = depth + 1
        filenames = entry.get("filenames", [])
        if isinstance(filenames, list):
            for filename in filenames:
                output.append((filename, current, current_depth))
        _collection_members(entry.get("children", []), current, current_depth, output)
    return output


def _remote_dir_map(remote_data: dict) -> dict:
    """解析 pull 落盘目录：meme.dir 优先，缺省按分组深度推导，同名取最深路径"""
    dirs = {}
    depths = {}
    declared = set()
    for entry in remote_data.get("memes", []):
        if not isinstance(entry, dict):
            continue
        filename = entry.get("filename", "")
        if not _safe_remote_fname(filename):
            continue
        value = entry.get("dir", "")
        if value and _safe_remote_dir(value):
            dirs[filename] = value
            depths[filename] = len(value.split("/"))
            declared.add(filename)
    for filename, path, depth in _collection_members(
        remote_data.get("collections", [])
    ):
        if not _safe_remote_fname(filename) or filename in declared:
            continue
        candidate = "/".join(path)
        if not _safe_remote_dir(candidate):
            continue
        if depth <= depths.get(filename, 0):
            continue
        dirs[filename] = candidate
        depths[filename] = depth
    return dirs


def _with_remote_dirs(data: dict) -> dict:
    """为 pull 数据补齐每个 meme 的落盘目录，供提交阶段按目录落盘"""
    dirs = _remote_dir_map(data)
    memes = [
        {**entry, "dir": dirs.get(entry.get("filename", ""), "")}
        for entry in data.get("memes", [])
        if isinstance(entry, dict)
    ]
    return {**data, "memes": memes}


def _apply_remote_collections(remote_data: dict, db=None):
    # 并集创建远端分组；成员按最深分组唯一归属，同一文件名只加入层级最深的分组
    db = db or get_db()
    best = {}

    def walk(entries, parent_id, depth):
        if not isinstance(entries, list):
            return
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name")
            if not isinstance(name, str):
                continue
            collection_id = db.create_collection(name, parent_id)
            if collection_id < 0:
                continue
            current_depth = depth + 1
            filenames = entry.get("filenames", [])
            if isinstance(filenames, list):
                for filename in filenames:
                    if not _safe_remote_fname(filename):
                        continue
                    current = best.get(filename)
                    if current is None or current_depth > current[0]:
                        best[filename] = (current_depth, collection_id)
            walk(entry.get("children", []), collection_id, current_depth)

    walk(remote_data.get("collections", []), None, 0)
    for filename, (_depth, collection_id) in best.items():
        row = db.get_by_filename(filename)
        if row:
            db.add_to_collection(row["id"], collection_id)


def _apply_remote_order(remote_data: dict, db=None):
    """按远端 manifest 的 memes 顺序更新本地 sort_order，保留云端排序"""
    db = db or get_db()
    ordered_ids = []
    for m in remote_data.get("memes", []):
        if not isinstance(m, dict):
            continue
        fname = m.get("filename", "")
        if not _safe_remote_fname(fname):
            continue
        row = db.get_by_filename(fname)
        if row:
            ordered_ids.append(row["id"])
    if ordered_ids:
        db.reorder_memes(ordered_ids)


def _apply_remote_metadata(remote_data: dict, db=None):
    projection = ManifestService().parse_data(remote_data, strict_hash=True)
    (db or get_db()).apply_remote_metadata(projection.to_data())


def _apply_remote_pull_metadata(remote_data: dict, db=None):
    projection = ManifestService().parse_data(remote_data, strict_hash=True)
    (db or get_db()).apply_remote_pull_metadata(projection.to_data())


def list_remote_orphans(bk, remote_root, config=None) -> list:
    """返回远端 memes/ 中真实存在但 manifest 未记录的孤儿文件名。

    后端不支持 list_files 或目录不可枚举时返回 []（降级，不影响主同步）。
    """
    remote_path = remote_root.rstrip("/") + "/" + REMOTE_MEME_DIR
    try:
        remote_files = bk.list_files(remote_path)
    except NotImplementedError:
        return []
    except Exception as e:
        logger.warning("list_files %s failed: %s", remote_path, e)
        return []
    try:
        remote_memes = _fetch_remote_memes(bk, remote_root, config)
    except Exception as e:
        logger.warning("list_remote_orphans fetch manifest failed: %s", e)
        return []
    return [fname for fname in remote_files if fname not in remote_memes]
