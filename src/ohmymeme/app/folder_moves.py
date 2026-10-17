"""目录即分组：应用内成员变更对应的文件移动与目录维护。"""

import logging
import os
import sqlite3
from pathlib import Path

from ohmymeme.core.assets import (
    AssetPaths,
    is_safe_dir,
    is_safe_filename,
    locate_in,
    resolve_in,
)

logger = logging.getLogger(__name__)

# 与 scan_cache 一致：缩略图目录不作为分组目录
RESERVED_DIR_NAME = "thumbnails"

# 目标重名时依次尝试的哈希前缀长度
_HASH_PREFIX_LENGTHS = (24, 32)


def is_valid_group_name(name) -> bool:
    # 分组名必须能直接作为单段目录名：单段、非空、非保留目录且内容合法
    return (
        isinstance(name, str)
        and bool(name)
        and "/" not in name
        and name != RESERVED_DIR_NAME
        and is_safe_dir(name)
    )


def collection_rel_path(db, collection_id) -> str:
    # 按 name+parent 链拼出分组目录相对路径，根为 ""
    names = {}
    parents = {}
    for cid, name, parent_id, _ in db.get_collections():
        names[cid] = name
        parents[cid] = parent_id
    parts = []
    current = collection_id
    seen = set()
    while current is not None and current in names and current not in seen:
        seen.add(current)
        parts.append(names[current])
        current = parents.get(current)
    return "/".join(reversed(parts))


def _target_dir(cache_dir, rel):
    # 相对目录对应的绝对路径，非法相对路径返回 None
    if not is_safe_dir(rel):
        return None
    root = Path(cache_dir)
    return root / rel if rel else root


def _inside(root: Path, path: Path) -> bool:
    # 候选路径必须位于缓存根内，防止越界写入
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def _same_file(first: Path, second: Path) -> bool:
    # 两个路径是否指向同一文件
    try:
        return os.path.samefile(first, second)
    except OSError:
        return False


def _unique_name(directory: Path, filename: str, file_hash: str) -> str:
    # 目标重名时依次用更长的哈希前缀，仍冲突则追加递增后缀
    stem, ext = os.path.splitext(filename)
    if file_hash:
        lengths = (*_HASH_PREFIX_LENGTHS, len(file_hash))
        for length in lengths:
            candidate = f"{file_hash[:length]}{ext}"
            if candidate == filename or not is_safe_filename(candidate):
                continue
            if not (directory / candidate).exists():
                return candidate
    index = 1
    while True:
        candidate = f"{stem}-{index}{ext}"
        if not (directory / candidate).exists():
            return candidate
        index += 1


def _duplicate_target_name(directory, filename, file_hash, meme_id) -> str:
    # 同目录唯一名：有哈希走 24/32/全量前缀，无哈希用 id，仍冲突追加递增后缀
    if file_hash:
        return _unique_name(directory, filename, file_hash)
    stem, ext = os.path.splitext(filename)
    base = f"{stem}-{meme_id}"
    index = 0
    while True:
        candidate = f"{base}{ext}" if index == 0 else f"{base}-{index}{ext}"
        if not (directory / candidate).exists():
            return candidate
        index += 1


def converge_duplicate_names(cache_dir, db) -> dict:
    # 重复 basename 收敛：每组保留最小 id 的行，其余行在原目录改名并同步 DB
    renamed = 0
    skipped = 0
    for filename, entries in db.duplicate_filenames():
        if len(entries) < 2:
            continue
        for meme_id, rel_path, file_hash in entries[1:]:
            source = resolve_in(cache_dir, filename, rel_path)
            if source is None or not source.is_file():
                skipped += 1
                continue
            try:
                target_name = _duplicate_target_name(
                    source.parent, filename, file_hash, meme_id
                )
                destination = source.parent / target_name
                os.replace(source, destination)
            except OSError:
                skipped += 1
                continue
            try:
                db.update_meme(meme_id, filename=target_name)
            except (OSError, sqlite3.Error):
                try:
                    os.replace(destination, source)
                except OSError:
                    logger.warning("重名收敛回滚失败: %s", destination)
                skipped += 1
                continue
            renamed += 1
    if renamed or skipped:
        logger.info("重名文件收敛完成: 重命名 %d 个，跳过 %d 个", renamed, skipped)
    return {"renamed": renamed, "skipped": skipped}


def move_meme_file(cache_dir, db, meme_id, target_rel) -> str | None:
    # 把单个表情文件移动到目标目录并同步 DB，成功返回 None，失败返回中文错误
    directory = _target_dir(cache_dir, target_rel)
    if directory is None:
        return "目录名不合法"
    row = db.get_by_id(meme_id)
    if row is None:
        return "表情不存在"
    filename = row.get("filename") or ""
    if not is_safe_filename(filename):
        return "文件名不安全"
    current_rel = row.get("rel_path") or ""
    root = Path(cache_dir)
    source = locate_in(cache_dir, filename, current_rel)
    if source is None:
        return "源文件不存在"
    if not _inside(root, source):
        return "源文件越出存储目录"
    if current_rel == target_rel:
        return None
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        return "无法创建分组目录"
    if not _inside(root, directory):
        return "目录越出存储目录"
    target_name = filename
    destination = directory / target_name
    if destination.exists() and not _same_file(destination, source):
        target_name = _unique_name(directory, filename, row.get("file_hash") or "")
        destination = directory / target_name
    if _same_file(destination, source):
        return None
    try:
        os.replace(source, destination)
    except OSError:
        return "文件移动失败"
    try:
        db.update_meme(meme_id, filename=target_name, rel_path=target_rel)
    except (OSError, sqlite3.Error):
        try:
            os.replace(destination, source)
        except OSError:
            logger.warning("移动回滚失败: %s -> %s", destination, source)
        return "数据库写入失败"
    return None


def move_memes(cache_dir, db, meme_ids, target_rel) -> dict:
    # 批量把多个文件移动到同一目录，单个失败不中断，返回 {moved, failed}
    moved = 0
    failed = []
    for meme_id in meme_ids:
        if move_meme_file(cache_dir, db, meme_id, target_rel) is None:
            moved += 1
        else:
            failed.append(meme_id)
    return {"moved": moved, "failed": failed}


def converge_memberships(cache_dir, db) -> dict:
    # 旧多对多一次性收敛为唯一归属：按最小 rowid（最早加入）保留，其余关系丢弃
    grouped: dict[int, list[tuple[int, int]]] = {}
    for meme_id, collection_id, rowid in db.meme_memberships():
        grouped.setdefault(meme_id, []).append((rowid, collection_id))
    kept = 0
    moved = 0
    removed = 0
    failed = 0
    for meme_id, entries in grouped.items():
        if len(entries) < 2:
            continue
        entries.sort(key=lambda item: item[0])
        keep_id = entries[0][1]
        target_rel = collection_rel_path(db, keep_id)
        if move_meme_file(cache_dir, db, meme_id, target_rel) is not None:
            failed += 1
            continue
        for _, collection_id in entries[1:]:
            try:
                db.remove_from_collection(meme_id, collection_id)
            except (OSError, sqlite3.Error):
                failed += 1
                continue
            removed += 1
        kept += 1
        moved += 1
    if kept or removed or failed:
        logger.info(
            "多对多成员收敛完成: 保留 %d 个归属，移动 %d 个文件，"
            "删除 %d 条多余关系，失败 %d 条",
            kept,
            moved,
            removed,
            failed,
        )
    return {"kept": kept, "moved": moved, "removed": removed, "failed": failed}


class FolderMover:
    """把分组操作映射为 cache_dir 内的文件与目录移动。"""

    def __init__(self, cache_dir, db) -> None:
        self._assets = cache_dir if isinstance(cache_dir, AssetPaths) else None
        self._root = None if self._assets is not None else Path(cache_dir)
        self._db = db

    @property
    def _cache_dir(self):
        # 应用实例共享 assets；独立调用仍支持显式固定根。
        return self._assets.cache_dir if self._assets is not None else self._root

    def collection_rel_path(self, collection_id) -> str:
        return collection_rel_path(self._db, collection_id)

    def parent_rel_path(self, collection_id) -> str:
        # 分组的父目录相对路径（顶层分组为根）
        rel = self.collection_rel_path(collection_id)
        return rel.rsplit("/", 1)[0] if "/" in rel else ""

    def dir_exists(self, rel) -> bool:
        directory = _target_dir(self._cache_dir, rel)
        return directory is not None and directory.is_dir()

    def ensure_dir(self, rel) -> str | None:
        # 确保目录存在（含父路径），返回错误信息或 None
        directory = _target_dir(self._cache_dir, rel)
        if directory is None:
            return "目录名不合法"
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError:
            return "无法创建分组目录"
        if not _inside(self._cache_dir, directory):
            return "目录越出存储目录"
        return None

    def move_meme(self, meme_id, rel) -> str | None:
        return move_meme_file(self._cache_dir, self._db, meme_id, rel)

    def move_memes(self, meme_ids, rel) -> dict:
        return move_memes(self._cache_dir, self._db, meme_ids, rel)

    def rename_dir(self, old_rel, new_rel) -> str | None:
        # 目录原子改名（目录内文件随之移动）
        old_dir = _target_dir(self._cache_dir, old_rel)
        new_dir = _target_dir(self._cache_dir, new_rel)
        if old_dir is None or new_dir is None:
            return "目录名不合法"
        if not _inside(self._cache_dir, new_dir):
            return "目录越出存储目录"
        if not old_dir.is_dir():
            return "源目录不存在"
        if new_dir.exists():
            return "目标目录已存在"
        try:
            new_dir.parent.mkdir(parents=True, exist_ok=True)
            os.replace(old_dir, new_dir)
        except OSError:
            return "目录改名失败"
        return None

    def remove_dir(self, rel) -> str | None:
        # 仅在目录为空时删除（含子目录或非空则失败）
        directory = _target_dir(self._cache_dir, rel)
        if directory is None:
            return "目录名不合法"
        if not directory.is_dir():
            return None
        try:
            directory.rmdir()
        except OSError:
            return "目录非空或无法删除"
        return None

    def other_collections(self, meme_id, keep_id) -> list:
        # 该表情关联的其它分组 id，供唯一归属收敛
        return [
            collection_id
            for collection_id in self._db.meme_collection_ids(meme_id)
            if collection_id != keep_id
        ]

    def update_rel_path_prefix(self, old_prefix, new_prefix) -> None:
        # 目录改名后同步该子树全部 rel_path 前缀
        self._db.update_rel_path_prefix(old_prefix, new_prefix)
