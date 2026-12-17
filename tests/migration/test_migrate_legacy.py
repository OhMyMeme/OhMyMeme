import base64
import hashlib
import json
import sqlite3
import subprocess
import sys
import zipfile

import pytest
from tools import migrate_legacy
from tools.migrate_legacy import main

from ohmymeme.adapters.sqlite.legacy_migration import _snapshot
from ohmymeme.adapters.sqlite.ownership import DatabaseLease
from ohmymeme.adapters.sqlite.repository import SCHEMA_VERSION
from ohmymeme.adapters.sqlite.store import MemeDB

_LEGACY_MEMES = (
    "CREATE TABLE memes ("
    "id INTEGER PRIMARY KEY, filename TEXT NOT NULL, "
    "file_hash TEXT NOT NULL DEFAULT '', original_name TEXT NOT NULL DEFAULT '', "
    "width INTEGER DEFAULT 0, height INTEGER DEFAULT 0, file_size INTEGER DEFAULT 0, "
    "mime_type TEXT DEFAULT 'image/png', created_at TEXT NOT NULL DEFAULT "
    "(datetime('now','localtime')), updated_at TEXT NOT NULL DEFAULT "
    "(datetime('now','localtime')))"
)


def _legacy_data_dir(tmp_path):
    """造一个只有 memes 表、user_version=0 的旧数据目录。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    connection = sqlite3.connect(data_dir / "memes.db")
    try:
        connection.execute(_LEGACY_MEMES)
        connection.execute("INSERT INTO memes (filename) VALUES ('legacy.png')")
        connection.commit()
    finally:
        connection.close()
    (data_dir / "config.json").write_text(
        json.dumps({"show_uncategorized": True}), encoding="utf-8"
    )
    return data_dir


def _user_version(database_path):
    connection = sqlite3.connect(database_path)
    try:
        return int(connection.execute("PRAGMA user_version").fetchone()[0])
    finally:
        connection.close()


def test_dry_run_refuses_wal_without_touching_any_files(tmp_path):
    data_dir = _legacy_data_dir(tmp_path)
    wal = data_dir / "memes.db-wal"
    wal.write_bytes(b"unprocessed WAL")
    before = {path.name: path.read_bytes() for path in data_dir.iterdir()}
    assert main(["--data-dir", str(data_dir)]) != 0
    assert {path.name: path.read_bytes() for path in data_dir.iterdir()} == before


def test_apply_rejects_held_database_lease(tmp_path):
    data_dir = _legacy_data_dir(tmp_path)
    with DatabaseLease(data_dir / "memes.db"):
        assert main(["--data-dir", str(data_dir), "--apply"]) != 0
    assert not list(data_dir.glob("migration-backup-*"))


def test_apply_twice_preserves_data(tmp_path):
    data_dir = _legacy_data_dir(tmp_path)
    assert main(["--data-dir", str(data_dir), "--apply"]) == 0
    assert main(["--data-dir", str(data_dir), "--apply"]) == 0
    connection = sqlite3.connect(data_dir / "memes.db")
    try:
        assert connection.execute("SELECT filename FROM memes").fetchall() == [
            ("legacy.png",)
        ]
    finally:
        connection.close()


def test_snapshot_and_restore_modern_collation_database(tmp_path):
    data_dir = _legacy_data_dir(tmp_path)
    assert main(["--data-dir", str(data_dir), "--apply"]) == 0
    modern_backup = data_dir / "migration-backup-modern"
    with DatabaseLease(data_dir / "memes.db"):
        _snapshot(data_dir, data_dir / "memes.db", modern_backup)
    migrate_legacy._verify_snapshot(modern_backup)
    assert (
        main(["--data-dir", str(data_dir), "--restore-backup", str(modern_backup)]) == 0
    )
    assert _user_version(data_dir / "memes.db") == SCHEMA_VERSION


@pytest.mark.parametrize("mode", ["restore", "resume_restore", "rollback"])
def test_restore_invalidates_delivery_but_migration_rollback_preserves_it(
    tmp_path, mode
):
    # 用户恢复会重投未确认项；迁移失败回滚仍精确保留旧状态。
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db = MemeDB(data_dir / "memes.db")
    with db.write_unit() as connection:
        for event_id in ("pending-event", "acked-event"):
            connection.execute(
                "INSERT INTO event_outbox(event_id,topic,occurred_at,payload,"
                "operation_id,state) VALUES(?, 'library.changed', 0, '{}', 'op', 'ready')",
                (event_id,),
            )
        connection.execute(
            "INSERT INTO event_deliveries(event_id,plugin_id,state,token,deadline) "
            "VALUES('pending-event','fixture','inflight','old-token',9999999999)"
        )
        connection.execute(
            "INSERT INTO event_deliveries(event_id,plugin_id,state,acked_token) "
            "VALUES('acked-event','fixture','acked','confirmed-token')"
        )
        connection.execute(
            "INSERT INTO operation_receipts VALUES('op','sync.push','running')"
        )
    db.close()
    backup = data_dir / "migration-backup-events"
    with DatabaseLease(data_dir / "memes.db"):
        _snapshot(data_dir, data_dir / "memes.db", backup)
    if mode == "restore":
        assert main(["--data-dir", str(data_dir), "--restore-backup", str(backup)]) == 0
    else:
        with DatabaseLease(data_dir / "memes.db"):
            operation = "apply" if mode == "rollback" else "restore"
            migrate_legacy._write_recovery(data_dir, backup, operation)
            migrate_legacy._resume_recovery(data_dir)
    with sqlite3.connect(data_dir / "memes.db") as connection:
        pending = connection.execute(
            "SELECT state,token,deadline FROM event_deliveries WHERE event_id='pending-event'"
        ).fetchone()
        acked = connection.execute(
            "SELECT state,acked_token FROM event_deliveries WHERE event_id='acked-event'"
        ).fetchone()
        receipt = connection.execute("SELECT state FROM operation_receipts").fetchone()[
            0
        ]
    assert acked == ("acked", "confirmed-token")
    if mode == "rollback":
        assert pending == ("inflight", "old-token", 9999999999)
        assert receipt == "running"
    else:
        assert pending == ("pending", None, None)
        assert receipt == "interrupted_pending"


def test_snapshot_includes_empty_dirs_and_rejects_missing_and_extra(tmp_path):
    data_dir = _legacy_data_dir(tmp_path)
    (data_dir / "cache" / "empty").mkdir(parents=True)
    assert main(["--data-dir", str(data_dir), "--apply"]) == 0
    backup = next(data_dir.glob("migration-backup-*"))
    (backup / "cache" / "empty").rmdir()
    with pytest.raises(ValueError, match="snapshot_mismatch"):
        migrate_legacy._verify_snapshot(backup)
    (backup / "cache" / "empty").mkdir()
    (backup / "extra").mkdir()
    with pytest.raises(ValueError, match="snapshot_mismatch"):
        migrate_legacy._verify_snapshot(backup)


def test_lease_conflict_in_subprocess(tmp_path):
    data_dir = _legacy_data_dir(tmp_path)
    with DatabaseLease(data_dir / "memes.db"):
        result = subprocess.run(
            [
                sys.executable,
                str(migrate_legacy.__file__),
                "--data-dir",
                str(data_dir),
                "--apply",
            ],
            capture_output=True,
            text=True,
        )
    assert result.returncode != 0
    assert "database_in_use" in result.stderr
    assert not list(data_dir.glob("migration-backup-*"))


def test_snapshot_captures_live_wal_commits(tmp_path):
    data_dir = _legacy_data_dir(tmp_path)
    connection = sqlite3.connect(data_dir / "memes.db")
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA wal_autocheckpoint=0")
        connection.execute("INSERT INTO memes (filename) VALUES ('wal.png')")
        connection.commit()
        backup = data_dir / "migration-backup-test"
        _snapshot(data_dir, data_dir / "memes.db", backup)
        copy = sqlite3.connect(backup / "memes.db")
        try:
            assert copy.execute("SELECT COUNT(*) FROM memes").fetchone()[0] == 2
        finally:
            copy.close()
    finally:
        connection.close()


def test_interrupted_apply_and_repeated_interrupted_restore(tmp_path, monkeypatch):
    data_dir = _legacy_data_dir(tmp_path)
    real_replace = migrate_legacy.os.replace

    def interrupt_install(src, dst):
        if str(dst).endswith("memes.db") and "ohmymeme-migration-" in str(src):
            raise OSError("install interrupted")
        return real_replace(src, dst)

    monkeypatch.setattr(migrate_legacy.os, "replace", interrupt_install)
    assert main(["--data-dir", str(data_dir), "--apply"]) == 1
    marker = data_dir / ".migration-recovery.json"
    assert marker.exists()
    backup = next(data_dir.glob("migration-backup-*"))

    def interrupt_restore(src, dst):
        if str(dst).endswith("memes.db") and ".migration-tmp-" in str(src):
            raise OSError("restore interrupted")
        return real_replace(src, dst)

    monkeypatch.setattr(migrate_legacy.os, "replace", interrupt_restore)
    assert main(["--data-dir", str(data_dir), "--restore-backup", str(backup)]) == 1
    assert marker.exists()
    monkeypatch.setattr(migrate_legacy.os, "replace", real_replace)
    assert main(["--data-dir", str(data_dir), "--restore-backup", str(backup)]) == 0
    assert not marker.exists()
    assert _user_version(data_dir / "memes.db") == 0


def test_restore_interrupted_twice_can_resume(tmp_path, monkeypatch):
    data_dir = _legacy_data_dir(tmp_path)
    (data_dir / "empty").mkdir()
    assert main(["--data-dir", str(data_dir), "--apply"]) == 0
    backup = next(data_dir.glob("migration-backup-*"))
    (data_dir / "extra").write_text("new", encoding="utf-8")
    real_copy = migrate_legacy._atomic_copy

    def interrupted(source, target):
        if target.name == "config.json":
            raise OSError("restore interrupted")
        return real_copy(source, target)

    monkeypatch.setattr(migrate_legacy, "_atomic_copy", interrupted)
    for _ in range(2):
        assert main(["--data-dir", str(data_dir), "--restore-backup", str(backup)]) == 1
        assert (data_dir / ".migration-recovery.json").exists()
    monkeypatch.setattr(migrate_legacy, "_atomic_copy", real_copy)
    assert main(["--data-dir", str(data_dir), "--restore-backup", str(backup)]) == 0
    assert (data_dir / "empty").is_dir()
    assert not (data_dir / "extra").exists()
    assert not (data_dir / ".migration-recovery.json").exists()


def test_offline_xor_reencryption():
    from ohmymeme.adapters.security import secret_box as crypto

    pytest.importorskip("cryptography")
    salt = b"0123456789abcdef"
    key = base64.urlsafe_b64encode(
        hashlib.pbkdf2_hmac("sha256", b"fixture-machine", salt, 600000)
    )
    old = base64.b64encode(
        salt + bytes(c ^ key[i % len(key)] for i, c in enumerate(b"fixture secret"))
    ).decode()
    new = migrate_legacy.reencrypt_legacy_xor(old, "fixture-machine")
    assert crypto.decrypt_data(new, "fixture-machine") == "fixture secret"
    with pytest.raises(ValueError):
        migrate_legacy.reencrypt_legacy_xor(new, "fixture-machine")


def test_apply_migrates_real_config_and_plugin_secret(tmp_path):
    from ohmymeme.adapters.security.secret_box import decrypt_data

    data_dir = _legacy_data_dir(tmp_path)
    machine = migrate_legacy._machine_id()
    salt = b"0123456789abcdef"
    key = base64.urlsafe_b64encode(
        hashlib.pbkdf2_hmac("sha256", machine.encode(), salt, 600000)
    )
    secret = b"fixture secret"
    old = base64.b64encode(
        salt + bytes(c ^ key[i % len(key)] for i, c in enumerate(secret))
    ).decode()
    raw = {
        "s3_secret_key": old,
        "future_option": {"x": 1},
        "sync_connection": {
            "plugin_id": "missing",
            "service_id": "store",
            "arguments": {},
        },
    }
    (data_dir / "config.json").write_text(json.dumps(raw), encoding="utf-8")
    assert main(["--data-dir", str(data_dir), "--apply"]) == 0
    config = json.loads((data_dir / "config.json").read_text(encoding="utf-8"))
    assert config["sync_connection"] is None
    assert config["archived_settings"]["future_option"] == {"x": 1}
    values = json.loads(
        (data_dir / "plugin-data/sync.s3/settings.json").read_text(encoding="utf-8")
    )["values"]
    assert json.loads(decrypt_data(values["secret_key"]["$secret"])) == "fixture secret"
    assert (
        json.loads(
            (data_dir / "plugin-data/legacy/config.v1.json").read_text(encoding="utf-8")
        )
        == raw
    )
    assert main(["--data-dir", str(data_dir), "--apply"]) == 0
    assert json.loads(decrypt_data(values["secret_key"]["$secret"])) == "fixture secret"


def test_remote_manifest_local_copy_and_flat_backup(tmp_path):
    data_dir = _legacy_data_dir(tmp_path)
    remote = data_dir / "remote.json"
    remote.write_text(
        json.dumps({"version": 3, "memes": [], "collections": []}), encoding="utf-8"
    )
    source = tmp_path / "old.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("backup.json", json.dumps({"file_count": 1}))
        archive.write(data_dir / "memes.db", "db/memes.db")
        archive.writestr("files/legacy.png", b"synthetic")
    output = tmp_path / "converted.zip"
    assert (
        main(
            [
                "--data-dir",
                str(data_dir),
                "--apply",
                "--legacy-backup",
                str(source),
                "--output",
                str(output),
            ]
        )
        == 0
    )
    with zipfile.ZipFile(output) as archive:
        assert archive.read("files/legacy.png") == b"synthetic"
    assert (
        main(["--data-dir", str(data_dir), "--apply", "--remote-manifest", str(remote)])
        == 0
    )
    assert json.loads(remote.read_text(encoding="utf-8"))["version"] == 5


def test_apply_backs_up_original_files_and_upgrades_the_database(tmp_path):
    # Given: a legacy data directory with a config file
    data_dir = _legacy_data_dir(tmp_path)

    # When: the migration runs with --apply
    assert main(["--data-dir", str(data_dir), "--apply"]) == 0

    # Then: the original files survive in one backup and the database is upgraded
    backups = sorted(data_dir.glob("migration-backup-*"))
    assert len(backups) == 1
    assert backups[0].is_dir()
    assert (backups[0] / "memes.db").is_file()
    assert (backups[0] / "config.json").is_file()
    assert _user_version(data_dir / "memes.db") == SCHEMA_VERSION

    database = MemeDB(data_dir / "memes.db")
    try:
        assert database.get_by_filename("legacy.png")["filename"] == "legacy.png"
    finally:
        database.close()


def test_dry_run_reports_the_plan_without_touching_the_database(tmp_path, capsys):
    # Given: a legacy database whose bytes must stay untouched
    data_dir = _legacy_data_dir(tmp_path)
    database_path = data_dir / "memes.db"
    original = database_path.read_bytes()

    # When: the default mode runs
    assert main(["--data-dir", str(data_dir)]) == 0

    # Then: nothing is written and the report names the backup target
    output = capsys.readouterr().out
    assert "dry-run" in output
    assert "user_version: 0" in output
    assert "备份目标" in output
    assert database_path.read_bytes() == original
    assert not list(data_dir.glob("migration-backup-*"))


def test_apply_converts_a_legacy_manifest_to_v5(tmp_path):
    # Given: a v3 local manifest beside the legacy database
    data_dir = _legacy_data_dir(tmp_path)
    (data_dir / "meme-index.json").write_text(
        json.dumps(
            {
                "version": 3,
                "memes": [
                    {
                        "filename": "legacy.png",
                        "name": "legacy",
                        "sha256": "a" * 64,
                        "file_size": 1,
                        "mtime": "1",
                        "sort_order": 0,
                    }
                ],
                "collections": [],
            }
        ),
        encoding="utf-8",
    )

    # When: the migration runs
    assert main(["--data-dir", str(data_dir), "--apply"]) == 0

    # Then: the manifest is written as v5 with an explicit root directory
    manifest = json.loads((data_dir / "meme-index.json").read_text(encoding="utf-8"))
    assert manifest["version"] == 5
    assert manifest["memes"][0]["dir"] == ""
    assert manifest["memes"][0]["sort_order"] == 0


def test_convert_manifest_accepts_v5_and_v6_without_rewriting(tmp_path, monkeypatch):
    from ohmymeme.adapters.sqlite.legacy_migration import _convert_manifest
    from ohmymeme.domain.manifest import ManifestService

    v5_dir = tmp_path / "v5"
    v5_dir.mkdir()
    v5_path = v5_dir / "meme-index.json"
    v5_raw = json.dumps({"version": 5, "memes": [], "collections": []})
    v5_path.write_text(v5_raw, encoding="utf-8")
    assert _convert_manifest(v5_dir) == "manifest 已是 v5"
    assert v5_path.read_text(encoding="utf-8") == v5_raw

    v6_dir = tmp_path / "v6"
    v6_dir.mkdir()
    v6_path = v6_dir / "meme-index.json"
    v6_raw = json.dumps({"version": 6, "memes": [], "collections": []})
    v6_path.write_text(v6_raw, encoding="utf-8")
    seen = []

    def accept_v6(self, data):
        seen.append(data)
        return None

    monkeypatch.setattr(ManifestService, "parse_data", accept_v6)
    assert _convert_manifest(v6_dir) == "manifest 已是 v6"
    assert seen == [{"version": 6, "memes": [], "collections": []}]
    assert v6_path.read_text(encoding="utf-8") == v6_raw

    bad_dir = tmp_path / "bad"
    bad_dir.mkdir()
    (bad_dir / "meme-index.json").write_text('{"version": 7}', encoding="utf-8")
    with pytest.raises(ValueError, match="unsupported_manifest_version:7"):
        _convert_manifest(bad_dir)


def test_apply_refuses_legacy_journal_v1(tmp_path, capsys):
    # Given: an unfinished v1 import journal
    data_dir = _legacy_data_dir(tmp_path)
    (data_dir / ".import-recovery.json").write_text(
        json.dumps({"version": 1, "phase": "rollback"}), encoding="utf-8"
    )

    # When/Then: the tool refuses instead of silently dropping recovery state
    assert main(["--data-dir", str(data_dir), "--apply"]) == 2
    assert "journal" in capsys.readouterr().err
    assert _user_version(data_dir / "memes.db") == 0
    assert not list(data_dir.glob("migration-backup-*"))


def test_restore_backup_overwrites_changed_rows_and_removes_extra_files(tmp_path):
    # Given: an applied migration and a row changed afterwards
    data_dir = _legacy_data_dir(tmp_path)
    assert main(["--data-dir", str(data_dir), "--apply"]) == 0
    backup = next(data_dir.glob("migration-backup-*"))
    (data_dir / "extra.txt").write_text("keep me", encoding="utf-8")
    connection = sqlite3.connect(data_dir / "memes.db")
    try:
        from ohmymeme.adapters.sqlite.connection import register_collation

        register_collation(connection)
        connection.execute("UPDATE memes SET filename='changed.png'")
        connection.commit()
    finally:
        connection.close()

    # When: the backup is restored over the data directory
    assert main(["--data-dir", str(data_dir), "--restore-backup", str(backup)]) == 0

    # Then: the original row is back and unrelated files are not deleted
    connection = sqlite3.connect(data_dir / "memes.db")
    try:
        assert connection.execute("SELECT filename FROM memes").fetchone()[0] == (
            "legacy.png"
        )
    finally:
        connection.close()
    assert _user_version(data_dir / "memes.db") == 0
    assert not (data_dir / "extra.txt").exists()
    assert backup.is_dir()
