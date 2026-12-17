"""目录即分组：应用内成员变更对应的文件移动与目录维护。"""

import logging
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from ohmymeme.adapters.filesystem.assets import (
    AssetPaths,
    is_safe_dir,
    is_safe_filename,
    locate_in,
    resolve_in,
)
from ohmymeme.adapters.filesystem.delete_journal import DeleteJournal
from ohmymeme.domain.paths import collection_rel_path
from ohmymeme.ports.library import LibraryMemeRow, LibraryPersistenceError

logger = logging.getLogger(__name__)

# 目标重名时依次尝试的哈希前缀长度
_HASH_PREFIX_LENGTHS = (24, 32)


def _target_dir(cache_dir, rel):
    # 相对目录对应的绝对路径，非法相对路径返回 None
    if not is_safe_dir(rel):
        return None
    root = Path(cache_dir)
    return root / rel if rel else root


def _inside(root: Path, path: Path) -> bool:
    # 候选路径必须位于缓存根内，防止越界写入
    try:
        return _inside_resolved_root(root.resolve(), path)
    except (OSError, RuntimeError):
        return False


def _inside_resolved_root(root, path):
    # 批量移动复用已解析的根，仍逐次复核候选路径。
    try:
        path.resolve().relative_to(root)
        return True
    except (OSError, RuntimeError, ValueError):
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
            if not os.path.lexists(directory / candidate):
                return candidate
    index = 1
    while True:
        candidate = f"{stem}-{index}{ext}"
        if not os.path.lexists(directory / candidate):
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


def move_meme_file(
    cache_dir, db, meme_id, target_rel, *, restore_filename=None
) -> str | None:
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
    try:
        root = Path(cache_dir).resolve()
        source = _move_source(cache_dir, root, filename, current_rel)
        if current_rel == target_rel and (
            restore_filename is None or restore_filename == filename
        ):
            return None
        error = _ensure_move_directory(root, directory)
        if error is not None:
            return error
        destination = _move_into_directory(
            root,
            directory,
            source,
            filename,
            row.get("file_hash") or "",
            restore_filename,
        )
    except LibraryPersistenceError as error:
        return str(error)
    except OSError:
        return "文件移动失败"
    if destination is None:
        return None
    try:
        db.update_meme(meme_id, filename=destination.name, rel_path=target_rel)
    except (OSError, sqlite3.Error):
        _restore_move(root, destination, source)
        return "数据库写入失败"
    return None


def _move_source(cache_dir, root, filename, rel):
    # 旧库保留直连和递归回退，搬动前检查实际文件路径。
    source = locate_in(cache_dir, filename, rel)
    if source is None:
        raise LibraryPersistenceError("源文件不存在")
    if not _inside_resolved_root(root, source):
        raise LibraryPersistenceError("源文件越出存储目录")
    return source


def _ensure_move_directory(root, directory):
    # 在创建前后检查目录，避免经现有链接在存储根外创建父目录。
    if not _inside_resolved_root(root, directory):
        return "目录越出存储目录"
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        return "无法创建分组目录"
    if not _inside_resolved_root(root, directory):
        return "目录越出存储目录"
    return None


def _move_into_directory(
    root, directory, source, filename, file_hash, restore_filename=None
):
    # 共用重名策略，已就绪的目标目录无需为每张图片再次创建。
    if not _inside_resolved_root(root, directory):
        raise LibraryPersistenceError("目录越出存储目录")
    target_name = filename if restore_filename is None else restore_filename
    if not is_safe_filename(target_name):
        raise LibraryPersistenceError("文件名不安全")
    destination = directory / target_name
    if os.path.lexists(destination):
        if _same_file(destination, source):
            return None
        if restore_filename is not None:
            raise LibraryPersistenceError("原文件位置已被占用")
        target_name = _unique_name(directory, filename, file_hash)
        if not is_safe_filename(target_name):
            raise LibraryPersistenceError("文件名不安全")
        destination = directory / target_name
    os.replace(source, destination)
    return destination


def _restore_move(root, source, destination):
    # 使用实际原路径恢复，保留外部新建的文件及目录边界。
    try:
        if (
            not _inside_resolved_root(root, source.parent)
            or not _inside_resolved_root(root, destination.parent)
            or os.path.lexists(destination)
        ):
            raise OSError("原文件位置不安全或已被占用")
        os.replace(source, destination)
        return True
    except OSError:
        logger.warning("移动回滚失败: %s -> %s", source, destination, exc_info=True)
        return False


@dataclass(frozen=True, slots=True)
class _CollectionMove:
    row: LibraryMemeRow
    source: Path
    destination: Path
    target_rel: str
    preserve_updated_at: bool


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


class FolderMover:
    """把分组操作映射为 cache_dir 内的文件与目录移动。"""

    def __init__(self, cache_dir, db, cleanup=None) -> None:
        self._cleanup = cleanup
        self._assets = cache_dir if isinstance(cache_dir, AssetPaths) else None
        self._root = None if self._assets is not None else Path(cache_dir)
        self._db = db

    @property
    def _cache_dir(self):
        # 应用实例共享 assets；独立调用仍支持显式固定根。
        return self._assets.cache_dir if self._assets is not None else self._root

    def collection_rel_path(self, collection_id) -> str:
        return collection_rel_path(self._db.get_collections(), collection_id)

    def delete_leaf(self, collection_id, rebuild):
        # 移到上一级目录后一次提交归属，清单发布后再移除日志。
        return self._delete(collection_id, rebuild)

    def delete_members(self, collection_id, meme_ids, rebuild):
        # 仅删除本组直接成员，整批共享一个恢复日志。
        return self._delete(collection_id, rebuild, meme_ids)

    def _delete(self, collection_id, rebuild, meme_ids=None):
        # 由调用方持写租约，提交异常后按数据库实际身份判断方向。
        assets = self._assets or AssetPaths(self._cache_dir.parent, self._cache_dir)
        journal = DeleteJournal(assets, self._db, rebuild, self._cleanup)
        record = None
        try:
            if meme_ids is None:
                record = journal.prepare_collection(
                    collection_id, self.collection_rel_path(collection_id), keep=True
                )
            else:
                record = journal.prepare_members(collection_id, meme_ids)
            journal.stage(record)
            journal.commit_collection(record)
        except (OSError, RuntimeError, sqlite3.Error):
            logger.exception("删除分组失败")
            if record is None:
                return False
        try:
            return journal.recover()
        except (OSError, RuntimeError, sqlite3.Error):
            logger.exception("恢复分组删除失败")
            return False

    def rename_duplicate(self, filename, meme_id, rel_path, file_hash) -> bool:
        # 原位改名和数据库更新成对执行，失败尽力回滚。
        source = resolve_in(self._cache_dir, filename, rel_path)
        if source is None or not source.is_file():
            return False
        try:
            target_name = _duplicate_target_name(
                source.parent, filename, file_hash, meme_id
            )
            destination = source.parent / target_name
            os.replace(source, destination)
        except OSError:
            return False
        try:
            self._db.update_meme(meme_id, filename=target_name)
        except (OSError, sqlite3.Error):
            try:
                os.replace(destination, source)
            except OSError:
                logger.warning("重名收敛回滚失败: %s", destination)
            return False
        return True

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
            return _ensure_move_directory(self._cache_dir.resolve(), directory)
        except (OSError, RuntimeError):
            return "无法创建分组目录"

    def move_meme(self, meme_id, rel, *, restore_filename=None) -> str | None:
        return move_meme_file(
            self._cache_dir, self._db, meme_id, rel, restore_filename=restore_filename
        )

    def move_memes(self, meme_ids, rel) -> dict:
        return move_memes(self._cache_dir, self._db, meme_ids, rel)

    def move_collection_batch(
        self, rows, rel, *, on_failure, preserve_updated_at=False
    ):
        # 暂移一批原图，锁外完成文件 I/O 后才提交路径。
        cache_dir = self._cache_dir
        directory = _target_dir(cache_dir, rel)
        if directory is None:
            raise LibraryPersistenceError("collection_directory_unavailable")
        root = cache_dir.resolve()
        moves = []
        committed = 0
        try:
            for row in rows:
                if not is_safe_filename(row.filename):
                    raise LibraryPersistenceError("文件名不安全")
                source = _move_source(cache_dir, root, row.filename, row.rel_path)
                if row.rel_path == rel:
                    continue
                destination = _move_into_directory(
                    root, directory, source, row.filename, row.file_hash
                )
                if destination is None:
                    destination = directory / row.filename
                    if source != destination:
                        raise LibraryPersistenceError("collection_move_same_file")
                moves.append(
                    _CollectionMove(row, source, destination, rel, preserve_updated_at)
                )
                # 重名改名后无法按旧文件名找回，先登记新位置再移动下一张。
                if destination.name != row.filename:
                    self._commit_collection_paths(moves[committed:])
                    committed = len(moves)
            if committed < len(moves):
                self._commit_collection_paths(moves[committed:])
        except Exception as error:
            on_failure()
            for move in reversed(moves[committed:]):
                if move.source == move.destination or _restore_move(
                    root, move.destination, move.source
                ):
                    continue
                # 保留外部文件，补记无法归位且仍在目标目录的原图。
                try:
                    if move.destination.is_file() and _inside_resolved_root(
                        root, move.destination
                    ):
                        self._commit_collection_paths([move])
                except (OSError, sqlite3.Error):
                    logger.exception("批量分组原图位置补记失败: id=%s", move.row.id)
            self.rollback_collection_batch(moves[:committed])
            if isinstance(error, (OSError, sqlite3.Error)):
                raise LibraryPersistenceError("collection_move_failed") from error
            raise
        return moves

    def _commit_collection_paths(self, moves, *, reverse=False):
        # 只更新仍指向预期位置的图库记录。
        paths = []
        for move in moves:
            previous = (move.row.filename, move.row.rel_path)
            current = (move.destination.name, move.target_rel)
            if reverse:
                previous, current = current, previous
            paths.append((*current, move.row.id, *previous))
        self._db.update_meme_paths(
            paths, preserve_updated_at=moves[0].preserve_updated_at
        )

    def rollback_collection_batch(self, moves):
        # 只为已成功恢复的原图回写路径，提交异常时尽量复原已提交位置。
        if not moves:
            return
        try:
            root = self._cache_dir.resolve()
        except (OSError, RuntimeError):
            logger.exception("批量分组回滚无法解析存储根目录")
            return
        restored = [
            move
            for move in reversed(moves)
            if move.source == move.destination
            or _restore_move(root, move.destination, move.source)
        ]
        if not restored:
            return
        try:
            self._commit_collection_paths(restored, reverse=True)
        except (OSError, sqlite3.Error):
            logger.exception("批量分组原路径写回失败")
            for move in reversed(restored):
                if move.source != move.destination:
                    _restore_move(root, move.source, move.destination)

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
        if not _inside(self._cache_dir, directory):
            return "目录越出存储目录"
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
