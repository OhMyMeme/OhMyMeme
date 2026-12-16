"""宿主本地备份与恢复；不依赖桌面、插件或远端同步。"""

import json
import os
import shutil
import stat
import tempfile
import time
import uuid
import zipfile
from pathlib import Path

from ohmymeme import __version__
from ohmymeme.adapters.filesystem.assets import (
    is_safe_dir,
    is_safe_filename,
    resolve_in,
)
from ohmymeme.domain.paths import is_delete_stage
from ohmymeme.ports.backup import InvalidBackupPackage

BACKUP_PREFIX = "OhMyMeme-backup-"


def _is_backup_name(name):
    # 列表、恢复和删除使用同一备份文件名规则。
    return (
        is_safe_filename(name)
        and name.startswith(BACKUP_PREFIX)
        and name.endswith(".zip")
    )


def validate_backup_dir(path, cache_dir):
    # 避免备份与图片目录互相包含。
    target, cache = Path(path).resolve(), Path(cache_dir).resolve()
    if target == cache or target in cache.parents or cache in target.parents:
        raise ValueError("备份目录不能与图片目录相同或互为嵌套")
    return target


def _backup_entry_parts(name):
    # 校验备份成员名并拆出 POSIX 相对目录与文件名，非法返回 None
    if not name.startswith("files/") or name == "files/":
        return None
    segments = name[6:].split("/")
    if any(segment == "" for segment in segments):
        return None
    filename = segments[-1]
    directory = "/".join(segments[:-1])
    if not is_safe_filename(filename) or not is_safe_dir(directory):
        return None
    return directory, filename


def _staging_path(files_dir, directory, filename):
    # 在 staging 中按备份的相对目录重建同一层级，避免不同目录的同名文件互相覆盖
    return files_dir / directory / filename if directory else files_dir / filename


def _create_relative_dirs(root, directory, created):
    # 逐段创建相对目录并记录本次新建项，失败时按逆序回收
    segments = Path(directory).parts if directory else ()
    current = root
    for segment in segments:
        current = current / segment
        if not current.exists():
            current.mkdir()
            created.append(current)


def create_backup(directory, data_dir, cache_dir, database, tick):
    # 使用 SQLite backup 一致快照和未压缩 ZIP，完成后原子发布。
    directory = validate_backup_dir(directory, cache_dir)
    directory.mkdir(parents=True, exist_ok=True)
    name = (
        BACKUP_PREFIX
        + time.strftime("%Y%m%d-%H%M%S")
        + "-"
        + uuid.uuid4().hex[:8]
        + ".zip"
    )
    final = directory / name
    root = Path(cache_dir)
    files = []
    for current, subdirs, names in root.walk():
        subdirs[:] = [
            name
            for name in subdirs
            if name != "thumbnails" and (current != root or not is_delete_stage(name))
        ]
        for filename in names:
            path = current / filename
            if (
                filename != "thumbnails"
                and not filename.startswith(".")
                and path.is_file()
            ):
                files.append(path)
    entries = [(path.relative_to(root).as_posix(), path) for path in files]
    # 同名守卫改为相对路径去重：目录化后相对路径才是唯一身份，重复属防御性异常
    if len({relative for relative, _ in entries}) != len(entries):
        raise ValueError("缓存存在重复相对路径，无法生成完整备份")
    with tempfile.TemporaryDirectory(prefix=".backup-", dir=directory) as workspace:
        database_path = Path(workspace) / "memes.db"
        archive_path = Path(workspace) / "backup.zip"
        database.backup_to(str(database_path))
        total = len(files) + 3
        with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_STORED) as archive:
            archive.write(database_path, "db/memes.db")
            tick(1, total)
            manifest = Path(data_dir) / "meme-index.json"
            if manifest.is_file():
                archive.write(manifest, "meme-index.json")
            tick(2, total)
            archive.writestr(
                "backup.json",
                json.dumps(
                    {
                        "app_version": __version__,
                        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "file_count": len(files),
                    }
                ),
            )
            tick(3, total)
            for index, (relative, path) in enumerate(sorted(entries), 4):
                archive.write(path, "files/" + relative)
                tick(index, total)
        os.replace(archive_path, final)
    return {
        "ok": True,
        "path": name,
        "file_count": len(files),
        "size": final.stat().st_size,
    }


def restore_backup(path, data_dir, cache_dir, database, tick):
    # 候选库先校验，文件冲突不覆盖，失败只清理本次新副本。
    if database.has_any_data():
        raise ValueError("只能恢复到空库")
    added = []
    new_dirs = []
    with tempfile.TemporaryDirectory(
        prefix="backup-restore-", dir=data_dir
    ) as workspace:
        staging = Path(workspace)
        files_dir = staging / "files"
        files_dir.mkdir()
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            names = archive.namelist()
            if len(names) > 100000 or len(set(names)) != len(names):
                raise ValueError("备份成员重复或数量超限")
            if (
                any(
                    entry.file_size > 64 * 1024 * 1024
                    or entry.compress_type
                    not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                    for entry in entries
                )
                or sum(entry.file_size for entry in entries) > 20 * 1024**3
            ):
                raise ValueError("备份包大小或压缩格式不受支持")
            info = json.loads(archive.read("backup.json"))
            files = [
                name for name in names if name.startswith("files/") and name != "files/"
            ]
            if (
                type(info.get("file_count")) is not int
                or len(files) != info["file_count"]
            ):
                raise ValueError("备份文件数量不符")
            # 逐条校验相对路径：旧版扁平包（files/x.png）的相对目录视为根
            parsed = {}
            for name in files:
                parts = _backup_entry_parts(name)
                if parts is None:
                    raise ValueError("备份文件名或目录无效")
                parsed[name] = parts
            candidate = staging / "memes.db"
            with archive.open("db/memes.db") as source, candidate.open("wb") as target:
                shutil.copyfileobj(source, target)
            database.prepare_restore_source(str(candidate))
            total = max(1, len(files) * 2 + 2)
            tick(1, total)
            for index, name in enumerate(files, 2):
                directory, filename = parsed[name]
                target_path = _staging_path(files_dir, directory, filename)
                target_path.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(name) as source, target_path.open("wb") as target:
                    shutil.copyfileobj(source, target)
                tick(index, total)
        try:
            cache_root = Path(cache_dir)
            for index, name in enumerate(files, len(files) + 2):
                directory, filename = parsed[name]
                source = _staging_path(files_dir, directory, filename)
                destination = resolve_in(cache_dir, filename, directory) or (
                    cache_root / directory / filename
                )
                if destination.exists():
                    if destination.read_bytes() != source.read_bytes():
                        raise ValueError("恢复目标存在不同内容的同名文件")
                else:
                    _create_relative_dirs(cache_root, directory, new_dirs)
                    shutil.copyfile(source, destination)
                    added.append(destination)
                tick(index, total)
            database.restore_from(str(candidate))
        except Exception:
            for destination in added:
                destination.unlink(missing_ok=True)
            for created in reversed(new_dirs):
                try:
                    created.rmdir()
                except OSError:
                    pass
            raise
    return {"ok": True, "file_count": len(files)}


class BackupArchive:
    # 所有归档与目录 I/O 集中在文件系统适配器。
    def directory(self, custom, data_dir):
        return Path(custom or Path(data_dir) / "backups")

    def list(self, directory):
        # 只列出备份目录内匹配命名规则的普通文件。
        files = []
        for path in directory.glob(BACKUP_PREFIX + "*.zip"):
            if not _is_backup_name(path.name):
                continue
            try:
                metadata = path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(metadata.st_mode):
                files.append(
                    {
                        "name": path.name,
                        "size": metadata.st_size,
                        "mtime": metadata.st_mtime,
                    }
                )
        return sorted(files, key=lambda row: row["mtime"], reverse=True)

    def resolve_listed(self, directory, name):
        # 按 basename 在当前备份目录定位普通文件。
        if not _is_backup_name(name):
            raise ValueError("备份文件名无效")
        path = directory.resolve() / name
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError("备份文件无效")
        return path

    def prepare_directory(self, path, cache_dir):
        directory = validate_backup_dir(path, cache_dir)
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=directory):
            pass
        return directory

    def delete(self, directory, name):
        if not _is_backup_name(name):
            return {"ok": False, "error": "备份文件名无效"}
        (directory / name).unlink()
        return {"ok": True}

    def create(self, directory, data_dir, cache_dir, database, tick):
        return create_backup(directory, data_dir, cache_dir, database, tick)

    def restore(self, path, data_dir, cache_dir, database, tick):
        try:
            return restore_backup(path, data_dir, cache_dir, database, tick)
        except zipfile.BadZipFile as error:
            raise InvalidBackupPackage("invalid_package") from error
