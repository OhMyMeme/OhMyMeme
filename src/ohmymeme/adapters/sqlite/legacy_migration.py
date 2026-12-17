"""图库迁移共享的数据库快照、核验和发布。"""

import hashlib
import json
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from ohmymeme.adapters.sqlite.connection import register_collation
from ohmymeme.adapters.sqlite.ownership import DatabaseLease
from ohmymeme.adapters.sqlite.repository import (
    APPLICATION_ID,
    SCHEMA_FINGERPRINT,
    SCHEMA_VERSION,
    SqliteMemeRepository,
)

logger = logging.getLogger(__name__)
_BACKUP_PREFIX = "migration-backup-"
_MANAGED_ENVIRONMENTS = "plugin-environments"
_RECOVERY = ".migration-recovery.json"
_SNAPSHOT = ".migration-snapshot.json"


def _backup_target(data_dir: Path) -> Path:
    """生成不与既有备份冲突的备份目录路径（不创建）。"""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = data_dir / f"{_BACKUP_PREFIX}{stamp}"
    suffix = 1
    while target.exists():
        target = data_dir / f"{_BACKUP_PREFIX}{stamp}-{suffix}"
        suffix += 1
    return target


def _database_state(database_path: Path) -> dict:
    """只读读取版本、表与行数，不写入或改变日志模式。"""
    # immutable 避免 SQLite 创建或修改 WAL/SHM；存在 WAL 时不能忽略已提交数据。
    wal = database_path.with_name(database_path.name + "-wal")
    if wal.exists() and wal.stat().st_size:
        raise RuntimeError("wal_present: 无法无写入地读取 WAL，请先关闭应用并处理恢复")
    connection = sqlite3.connect(
        database_path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True
    )
    register_collation(connection)
    try:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        application_id = int(connection.execute("PRAGMA application_id").fetchone()[0])
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        counts = {
            table: int(
                connection.execute(
                    'SELECT COUNT(*) FROM "' + table.replace('"', '""') + '"'
                ).fetchone()[0]
            )
            for table in tables
        }
    finally:
        connection.close()
    return {
        "user_version": version,
        "application_id": application_id,
        "tables": tables,
        "counts": counts,
    }


def _journal_versions(data_dir: Path) -> dict[str, int]:
    """读取两本 journal 的版本号，缺失或损坏时返回 -1。"""
    versions: dict[str, int] = {}
    for name in (
        ".import-recovery.json",
        ".ohmymeme-pull-recovery.json",
        ".ohmymeme-storage-recovery.json",
        ".ohmymeme-delete-recovery.json",
    ):
        path = data_dir / name
        if not path.is_file():
            continue
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            version = record.get("version", -1) if isinstance(record, dict) else -1
        except (OSError, json.JSONDecodeError):
            version = -1
        versions[name] = int(version) if isinstance(version, int) else -1
    return versions


def _convert_manifest(data_dir: Path) -> str | None:
    """把本地旧 manifest 规范化为 v5；不存在则返回 None。"""
    path = data_dir / "meme-index.json"
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    version = data.get("version")
    if version in (5, 6):
        from ohmymeme.domain.manifest import ManifestService  # noqa: PLC0415

        ManifestService().parse_data(data)
        return f"manifest 已是 v{version}"
    if version not in (2, 3, 4):
        raise ValueError(f"unsupported_manifest_version:{version}")
    memes = []
    for index, entry in enumerate(data.get("memes", [])):
        if not isinstance(entry, dict):
            raise ValueError("invalid_manifest_entry")
        memes.append(
            {
                "filename": entry["filename"],
                "name": entry.get("name", entry["filename"].rsplit(".", 1)[0]),
                "sha256": entry.get("sha256", ""),
                "file_size": entry.get("file_size", 0),
                "mtime": entry.get("mtime", ""),
                "sort_order": entry.get("sort_order", index),
                "dir": entry.get("dir", ""),
            }
        )
    normalized = {
        "version": 5,
        "memes": memes,
        "collections": data.get("collections", []),
    }
    from ohmymeme.domain.manifest import ManifestService  # noqa: PLC0415

    ManifestService().parse_data(normalized)
    temp = path.with_name(path.name + ".migrate.tmp")
    temp.write_text(
        json.dumps(normalized, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(temp, path)
    return f"manifest v{version} → v5"


def _digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _inventory(root, excluded=()):
    files, directories = {}, []
    excluded = set(excluded)
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if relative.parts[0] in excluded:
            continue
        if path.is_symlink():
            raise ValueError(f"symlink_unsupported:{path}")
        if path.is_dir():
            directories.append(relative.as_posix())
        elif path.is_file():
            files[relative.as_posix()] = _digest(path)
        else:
            raise ValueError(f"unsupported_file:{path}")
    return {"files": files, "directories": sorted(directories)}


def _atomic_bytes(path, content):
    # 同目录临时文件保证 replace 同卷；每次重试都可覆盖未完成的临时文件。
    fd, name = tempfile.mkstemp(prefix=".migration-tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        _sync_dir(path.parent)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _atomic_copy(source, target):
    fd, name = tempfile.mkstemp(prefix=".migration-tmp-", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as dest, source.open("rb") as src:
            shutil.copyfileobj(src, dest, length=1024 * 1024)
            dest.flush()
            os.fsync(dest.fileno())
        os.replace(name, target)
        _sync_dir(target.parent)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _sync_dir(path):
    if os.name == "nt":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_recovery(data_dir, backup, operation):
    record = {
        "version": 1,
        "backup": str(backup.resolve()),
        "operation": operation,
        "phase": "restoring" if operation == "restore" else "installing",
    }
    _atomic_bytes(data_dir / _RECOVERY, json.dumps(record).encode("utf-8"))


def _clear_recovery(data_dir):
    (data_dir / _RECOVERY).unlink()
    _sync_dir(data_dir)


def _snapshot(data_dir, database_path, backup):
    # 目录资产与 SQLite 快照分开复制；不复制 WAL 或共享内存。
    if (data_dir / _SNAPSHOT).exists():
        raise ValueError("reserved_snapshot_name_exists")
    backup.mkdir()
    for item in data_dir.iterdir():
        if item == backup or item.name.startswith(_BACKUP_PREFIX):
            continue
        if item.name in {
            database_path.name,
            database_path.name + "-wal",
            database_path.name + "-shm",
            database_path.name + ".lease",
            _RECOVERY,
            _SNAPSHOT,
        }:
            continue
        if item.is_symlink():
            raise ValueError(f"symlink_unsupported:{item}")
        # 托管 venv 含指向解释器的链接，图库迁移与回滚均原位保留环境。
        if item.name == _MANAGED_ENVIRONMENTS and item.is_dir():
            continue
        if item.is_dir():
            shutil.copytree(item, backup / item.name, symlinks=True)
            if any(p.is_symlink() for p in (backup / item.name).rglob("*")):
                raise ValueError(f"symlink_unsupported:{item}")
        else:
            shutil.copy2(item, backup / item.name)
    source = sqlite3.connect(database_path.resolve().as_uri() + "?mode=ro", uri=True)
    target = sqlite3.connect(backup / database_path.name)
    try:
        register_collation(source)
        register_collation(target)
        source.backup(target)
    finally:
        target.close()
        source.close()
    _check_database(backup / database_path.name)
    inventory = _inventory(backup)
    _atomic_bytes(backup / _SNAPSHOT, json.dumps(inventory, sort_keys=True).encode())
    _verify_snapshot(backup)


def _verify_snapshot(backup):
    marker = backup / _SNAPSHOT
    inventory = json.loads(marker.read_text(encoding="utf-8"))
    if (
        not isinstance(inventory, dict)
        or not isinstance(inventory.get("files"), dict)
        or not isinstance(inventory.get("directories"), list)
        or "memes.db" not in inventory["files"]
    ):
        raise ValueError("invalid_snapshot")
    if _inventory(backup, {_SNAPSHOT}) != inventory:
        raise ValueError("snapshot_mismatch")
    _check_database(backup / "memes.db")
    return inventory


def _check_database(path):
    connection = sqlite3.connect(
        path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True
    )
    register_collation(connection)
    try:
        if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("integrity_check_failed")
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("foreign_key_check_failed")
    finally:
        connection.close()


def migrate_startup_library(database_path):
    """在确认后备份并升级本地图库。"""
    _apply(database_path.parent, database_path, startup=True)


def _apply(
    data_dir: Path,
    database_path: Path,
    remote=None,
    *,
    startup=False,
    recover=None,
    migrate_config=None,
) -> int:
    """备份后在隔离目录升级并核验，再换入。"""
    with DatabaseLease(database_path):
        if startup:
            # 用户确认期间可能有离线进程更换库。禁止在这里隐式恢复或覆盖。
            if not SqliteMemeRepository(database_path).needs_legacy_migration():
                raise ValueError("图库在确认期间发生变化，请重新启动应用。")
        elif recover is not None:
            recover(data_dir)
        journals = _journal_versions(data_dir)
        if journals:
            for name, version in journals.items():
                try:
                    record = json.loads((data_dir / name).read_text(encoding="utf-8"))
                    phase = record.get("phase", record.get("stage", "unknown"))
                except (OSError, ValueError, AttributeError):
                    phase = "unknown"
                message = (
                    f"未完成 journal 阻止迁移: {data_dir / name} "
                    f"version={version} phase={phase}"
                )
                if startup:
                    raise ValueError(message)
                print(message, file=sys.stderr)
            return 2
        backup = _backup_target(data_dir)
        _snapshot(data_dir, database_path, backup)
        if startup:
            logger.info("已备份数据目录：%s", backup)
        else:
            print(f"已备份数据目录: {backup}")
        before = _database_state(backup / "memes.db")
        with tempfile.TemporaryDirectory(
            prefix="ohmymeme-migration-", dir=data_dir.parent
        ) as temp:
            candidate = Path(temp)
            shutil.copy2(backup / "memes.db", candidate / "memes.db")
            config_entries = ()
            if migrate_config is not None:
                config_entries = (
                    "config.json",
                    "plugin-data",
                    "plugins/installed.json",
                )
            for name in config_entries:
                source = backup / name
                target = candidate / name
                if source.is_dir():
                    shutil.copytree(source, target)
                elif source.is_file():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, target)
            if migrate_config is not None:
                migrate_config(candidate)
            manifest = backup / "meme-index.json"
            if manifest.exists():
                shutil.copy2(manifest, candidate / manifest.name)
                _convert_manifest(candidate)
            manifest_digest = (
                _digest(candidate / manifest.name) if manifest.exists() else None
            )
            remote_relative = None
            if remote is not None:
                try:
                    remote_relative = remote.relative_to(data_dir)
                except ValueError:
                    raise ValueError(
                        "remote_manifest_must_be_inside_data_dir"
                    ) from None
                if (
                    remote_relative == Path("meme-index.json")
                    or not (backup / remote_relative).is_file()
                ):
                    raise ValueError("invalid_remote_manifest_path")
                remote_dir = candidate / ".remote-conversion"
                remote_dir.mkdir()
                shutil.copy2(backup / remote_relative, remote_dir / "meme-index.json")
                _convert_manifest(remote_dir)
                print("远端清单已转换：请先 push 再 pull")
            repository = SqliteMemeRepository(candidate / "memes.db")
            try:
                repository.open(migrate=True)
            finally:
                repository.close()
            _check_database(candidate / "memes.db")
            after = _database_state(candidate / "memes.db")
            if any(
                after["counts"].get(k) != v
                for k, v in before["counts"].items()
                if k != "schema_meta"
            ):
                raise ValueError("row_count_mismatch")
            if (
                after["user_version"] != SCHEMA_VERSION
                or after["application_id"] != APPLICATION_ID
            ):
                raise ValueError("schema_identity_mismatch")
            con = sqlite3.connect(candidate / "memes.db")
            try:
                register_collation(con)
                row = con.execute(
                    "SELECT value FROM schema_meta WHERE key='fingerprint'"
                ).fetchone()
                if not row or row[0] != SCHEMA_FINGERPRINT:
                    raise ValueError("schema_fingerprint_mismatch")
            finally:
                con.close()
            _write_recovery(data_dir, backup, "apply")
            for suffix in ("-wal", "-shm"):
                sidecar = data_dir / ("memes.db" + suffix)
                if sidecar.exists():
                    sidecar.unlink()
            os.replace(candidate / "memes.db", database_path)
            if manifest.exists():
                os.replace(candidate / manifest.name, data_dir / manifest.name)
            for name in config_entries:
                source = candidate / name
                if source.is_file():
                    target = data_dir / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    _atomic_copy(source, target)
                elif source.is_dir():
                    for entry in sorted(source.rglob("*")):
                        target = data_dir / entry.relative_to(candidate)
                        if entry.is_dir():
                            target.mkdir(parents=True, exist_ok=True)
                        elif entry.is_file():
                            target.parent.mkdir(parents=True, exist_ok=True)
                            _atomic_copy(entry, target)
            if remote_relative is not None:
                _atomic_copy(
                    candidate / ".remote-conversion/meme-index.json",
                    data_dir / remote_relative,
                )
            _check_database(database_path)
            if _database_state(database_path) != after:
                raise ValueError("installed_database_mismatch")
            if manifest_digest is not None and manifest_digest != _digest(
                data_dir / manifest.name
            ):
                raise ValueError("installed_manifest_mismatch")
            _clear_recovery(data_dir)
        if startup:
            logger.info("图库升级完成，备份保留在 %s", backup)
        else:
            print(f"迁移完成，备份保留在 {backup}")
    return 0
