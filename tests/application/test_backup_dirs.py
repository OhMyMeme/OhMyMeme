"""目录即分组（S4）备份打包与恢复的相对路径行为测试。"""

import json
import sqlite3
import zipfile

import pytest

from ohmymeme.adapters.filesystem.backup_archive import create_backup, restore_backup
from ohmymeme.adapters.sqlite.connection import register_collation
from ohmymeme.adapters.sqlite.repository import (
    _V5_FINGERPRINT,
    APPLICATION_ID,
    SCHEMA_VERSION,
    UnknownDatabaseSchema,
)
from ohmymeme.adapters.sqlite.schema import ANIMATION_TRIGGER, INDEXES, SCHEMA
from ohmymeme.adapters.sqlite.store import MemeDB


def _tick(done, total):
    # 测试用的进度回调不产生副作用
    return None


@pytest.mark.parametrize("failure", ["cancel", "database"])
def test_restore_rolls_back_new_files_and_directories_on_failure(tmp_path, failure):
    from unittest.mock import Mock

    archive_path = tmp_path / "backup.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("backup.json", json.dumps({"file_count": 1}))
        archive.writestr("db/memes.db", b"candidate")
        archive.writestr("files/group/nested/a.png", b"fixture")
    data = tmp_path / "data"
    cache = tmp_path / "cache"
    data.mkdir()
    cache.mkdir()
    database = Mock()
    database.has_any_data.return_value = False
    if failure == "database":
        database.restore_from.side_effect = ValueError("nonempty")

    def tick(done, total):
        if failure == "cancel" and done == 3:
            raise InterruptedError("cancelled")

    with pytest.raises((InterruptedError, ValueError)):
        restore_backup(archive_path, data, cache, database, tick)
    assert not (cache / "group").exists()
    assert not list(data.glob("backup-restore-*"))
    if failure == "cancel":
        database.restore_from.assert_not_called()
    else:
        database.restore_from.assert_called_once()


def _flat_archive(tmp_path, db, members, file_count=None):
    # 构造旧版扁平备份包：files/<basename>，无目录层级
    snapshot = tmp_path / "snapshot.db"
    db.backup_to(str(snapshot))
    archive_path = tmp_path / "flat.zip"
    with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_STORED) as archive:
        archive.write(snapshot, "db/memes.db")
        archive.writestr(
            "backup.json",
            json.dumps(
                {
                    "app_version": "0.0.0",
                    "created_at": "2020-01-01 00:00:00",
                    "file_count": len(members) if file_count is None else file_count,
                }
            ),
        )
        for name, data in members.items():
            archive.writestr("files/" + name, data)
    return archive_path


def _environment(tmp_path, name):
    # 准备空的恢复环境：缓存根、数据目录与空库
    cache = tmp_path / (name + "-cache")
    cache.mkdir()
    data_dir = tmp_path / (name + "-data")
    data_dir.mkdir()
    return cache, data_dir, MemeDB(tmp_path / (name + ".db"))


def test_backup_packs_and_restores_nested_relative_paths(tmp_path):
    # Given: a cache whose files live in nested relative directories
    cache = tmp_path / "cache"
    (cache / "分组" / "sub").mkdir(parents=True)
    (cache / "分组" / "sub" / "x.png").write_bytes(b"nested")
    (cache / "root.png").write_bytes(b"root")
    (cache / "thumbnails").mkdir()
    (cache / "thumbnails" / "t.png").write_bytes(b"thumb")
    staged = cache / f".delete-{'a' * 32}.tmp" / "nested" / "staged.png"
    staged.parent.mkdir(parents=True)
    staged.write_bytes(b"staged")

    source = MemeDB(tmp_path / "source.db")
    try:
        source.add_meme("x.png", file_hash="h1", rel_path="分组/sub")
        source.add_meme("root.png", file_hash="h2")
        result = create_backup(
            tmp_path / "backups", tmp_path / "source-data", cache, source, _tick
        )
    finally:
        source.close()

    # Then: the archive mirrors the relative layout and skips thumbnails
    assert result["ok"] is True
    assert result["file_count"] == 2
    archive_path = tmp_path / "backups" / result["path"]
    with zipfile.ZipFile(archive_path) as archive:
        names = set(archive.namelist())
    assert "files/分组/sub/x.png" in names
    assert "files/root.png" in names
    assert not any("thumbnails" in name for name in names)

    # When: restoring into an empty environment
    target_cache, target_data, target = _environment(tmp_path, "target")
    try:
        restored = restore_backup(
            archive_path, target_data, target_cache, target, _tick
        )

        # Then: files land in the same subdirectories and the DB keeps rel_path
        assert restored == {"ok": True, "file_count": 2}
        assert (target_cache / "分组" / "sub" / "x.png").read_bytes() == b"nested"
        assert (target_cache / "root.png").read_bytes() == b"root"
        assert not (target_cache / "x.png").exists()
        assert target.get_by_filename("x.png")["rel_path"] == "分组/sub"
    finally:
        target.close()


def test_restore_accepts_legacy_flat_archive(tmp_path):
    # Given: an old flat backup with files at the cache root
    source = MemeDB(tmp_path / "legacy.db")
    try:
        source.add_meme("legacy.png", file_hash="h")
        archive_path = _flat_archive(tmp_path, source, {"legacy.png": b"legacy"})
    finally:
        source.close()

    target_cache, target_data, target = _environment(tmp_path, "target")
    try:
        # When: the legacy archive is restored
        restored = restore_backup(
            archive_path, target_data, target_cache, target, _tick
        )

        # Then: the missing directory is treated as the cache root
        assert restored == {"ok": True, "file_count": 1}
        assert (target_cache / "legacy.png").read_bytes() == b"legacy"
        assert target.get_by_filename("legacy.png")["rel_path"] == ""
    finally:
        target.close()


@pytest.mark.parametrize(
    "member",
    [
        "../evil.png",
        "a/../../evil.png",
        "..",
        ".hidden/x.png",
        "a/",
        "/evil.png",
        "C:/evil.png",
    ],
)
def test_restore_rejects_unsafe_relative_entries(tmp_path, member):
    # Given: an archive whose member escapes or breaks the relative layout
    source = MemeDB(tmp_path / "source.db")
    try:
        source.add_meme("safe.png", file_hash="h")
        archive_path = _flat_archive(tmp_path, source, {member: b"evil"})
    finally:
        source.close()

    target_cache, target_data, target = _environment(tmp_path, "target")
    try:
        # When: restore validates the member name
        with pytest.raises(ValueError):
            restore_backup(archive_path, target_data, target_cache, target, _tick)

        # Then: nothing is written inside or outside the cache root
        assert list(target_cache.rglob("*")) == []
        assert not (tmp_path / "evil.png").exists()
    finally:
        target.close()


def test_backup_entry_validation_rejects_unsafe_shapes():
    # zipfile 在 Windows 上会把写入名中的反斜杠归一化，故直接校验拆解函数
    from ohmymeme.adapters.filesystem.backup_archive import _backup_entry_parts

    assert _backup_entry_parts("files/a\\b.png") is None
    assert _backup_entry_parts("files/../x.png") is None
    assert _backup_entry_parts("files/") is None
    assert _backup_entry_parts("other/x.png") is None
    assert _backup_entry_parts("files/x.png") == ("", "x.png")
    assert _backup_entry_parts("files/a/b/x.png") == ("a/b", "x.png")


def test_restore_rejects_file_count_mismatch(tmp_path):
    # Given: a manifest claiming more files than the archive carries
    source = MemeDB(tmp_path / "source.db")
    try:
        source.add_meme("one.png", file_hash="h")
        archive_path = _flat_archive(
            tmp_path, source, {"one.png": b"one"}, file_count=2
        )
    finally:
        source.close()

    target_cache, target_data, target = _environment(tmp_path, "target")
    try:
        # When/Then: the count check fails before any media is written
        with pytest.raises(ValueError, match="备份文件数量不符"):
            restore_backup(archive_path, target_data, target_cache, target, _tick)
        assert list(target_cache.rglob("*")) == []
    finally:
        target.close()


def _v5_backup_archive(tmp_path, *, fingerprint=_V5_FINGERPRINT):
    db_path = tmp_path / "v5-source.db"
    conn = sqlite3.connect(db_path)
    try:
        register_collation(conn)
        for statement in (*SCHEMA, *INDEXES, ANIMATION_TRIGGER):
            conn.execute(statement)
        conn.execute("ALTER TABLE meme_collections DROP COLUMN source_mask")
        conn.execute(f"PRAGMA application_id={APPLICATION_ID}")
        conn.execute("PRAGMA user_version=5")
        conn.execute(
            "INSERT INTO schema_meta(key,value) VALUES('fingerprint',?)",
            (fingerprint,),
        )
        conn.execute(
            "INSERT INTO collections(id, name, parent_id) VALUES "
            "(1, 'Group', NULL), (2, 'Sub', 1), (3, 'Other', NULL)"
        )
        conn.execute(
            "INSERT INTO memes(id, filename, file_hash, rel_path) VALUES "
            "(1, 'nested.png', 'h1', 'Group/Sub'), (2, 'root.png', 'h2', '')"
        )
        conn.execute(
            "INSERT INTO meme_collections(meme_id, collection_id, sort_order) VALUES "
            "(1, 2, 10), (1, 3, 20), (2, 3, 5)"
        )
        conn.commit()
    finally:
        conn.close()
    archive_path = tmp_path / "v5-backup.zip"
    with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_STORED) as archive:
        archive.write(db_path, "db/memes.db")
        archive.writestr(
            "backup.json",
            json.dumps(
                {
                    "app_version": "0.8.2",
                    "created_at": "2026-12-16 00:00:00",
                    "file_count": 2,
                }
            ),
        )
        archive.writestr("files/Group/Sub/nested.png", b"nested")
        archive.writestr("files/root.png", b"root")
    return archive_path


def test_restore_accepts_v5_backup_and_backfills_source_mask(tmp_path):
    archive_path = _v5_backup_archive(tmp_path)
    target_cache, target_data, target = _environment(tmp_path, "target")
    try:
        restored = restore_backup(
            archive_path, target_data, target_cache, target, _tick
        )
        assert restored == {"ok": True, "file_count": 2}
        assert (target_cache / "Group" / "Sub" / "nested.png").read_bytes() == b"nested"
        assert (target_cache / "root.png").read_bytes() == b"root"
        conn = target._get_conn()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        rows = conn.execute(
            "SELECT meme_id, collection_id, sort_order, source_mask "
            "FROM meme_collections ORDER BY meme_id, collection_id"
        ).fetchall()
        assert [tuple(row) for row in rows] == [
            (1, 2, 10, 1),
            (1, 3, 20, 2),
            (2, 3, 5, 2),
        ]
    finally:
        target.close()


def test_restore_preserves_v6_source_mask_values_including_dual_source(tmp_path):
    cache = tmp_path / "source-cache"
    (cache / "Pack").mkdir(parents=True)
    (cache / "Pack" / "a.png").write_bytes(b"a")
    source = MemeDB(tmp_path / "source.db")
    try:
        meme_id = source.add_meme("a.png", file_hash="h1", rel_path="Pack")
        c_pack = source.create_collection("Pack")
        c_other = source.create_collection("Other")
        c_disk = source.create_collection("Disk")
        with source.write_unit() as conn:
            conn.execute(
                "INSERT INTO meme_collections"
                "(meme_id, collection_id, sort_order, source_mask) VALUES "
                "(?, ?, 7, 3), (?, ?, 2, 2), (?, ?, 9, 1)",
                (meme_id, c_pack, meme_id, c_other, meme_id, c_disk),
            )
        result = create_backup(
            tmp_path / "backups", tmp_path / "source-data", cache, source, _tick
        )
    finally:
        source.close()

    archive_path = tmp_path / "backups" / result["path"]
    target_cache, target_data, target = _environment(tmp_path, "target")
    try:
        assert restore_backup(archive_path, target_data, target_cache, target, _tick)[
            "ok"
        ]
        rows = (
            target._get_conn()
            .execute(
                "SELECT collection_id, sort_order, source_mask FROM meme_collections "
                "WHERE meme_id=? ORDER BY collection_id",
                (meme_id,),
            )
            .fetchall()
        )
        assert [tuple(row) for row in rows] == [
            (c_pack, 7, 3),
            (c_other, 2, 2),
            (c_disk, 9, 1),
        ]
    finally:
        target.close()


def test_restore_rejects_tampered_v5_backup_without_writing_files(tmp_path):
    archive_path = _v5_backup_archive(tmp_path, fingerprint="tampered")
    target_cache, target_data, target = _environment(tmp_path, "target")
    try:
        with pytest.raises(UnknownDatabaseSchema, match="fingerprint"):
            restore_backup(archive_path, target_data, target_cache, target, _tick)
        assert list(target_cache.rglob("*")) == []
    finally:
        target.close()


def test_restore_rejects_non_empty_database_without_writing(tmp_path):
    # Given: a valid archive and a database that already holds data
    source = MemeDB(tmp_path / "source.db")
    try:
        source.add_meme("dup.png", file_hash="h")
        archive_path = _flat_archive(tmp_path, source, {"dup.png": b"dup"})
    finally:
        source.close()

    target_cache, target_data, target = _environment(tmp_path, "target")
    try:
        target.add_meme("existing.png", file_hash="x")

        # When/Then: only an empty database may be restored
        with pytest.raises(ValueError, match="只能恢复到空库"):
            restore_backup(archive_path, target_data, target_cache, target, _tick)
        assert list(target_cache.rglob("*")) == []
    finally:
        target.close()
