import json
import sqlite3

from ohmymeme.core.adapters.sqlite.repository import SCHEMA_VERSION
from ohmymeme.core.database import MemeDB
from tools.migrate_legacy import main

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


def test_apply_refuses_legacy_journal_v1(tmp_path, capsys):
    # Given: an unfinished v1 import journal
    data_dir = _legacy_data_dir(tmp_path)
    (data_dir / ".import-recovery.json").write_text(
        json.dumps({"version": 1, "phase": "rollback"}), encoding="utf-8"
    )

    # When/Then: the tool refuses instead of silently dropping recovery state
    assert main(["--data-dir", str(data_dir), "--apply"]) == 2
    assert "journal v1" in capsys.readouterr().err
    assert _user_version(data_dir / "memes.db") == 0
    assert not list(data_dir.glob("migration-backup-*"))


def test_restore_backup_overwrites_changed_rows_and_keeps_extra_files(tmp_path):
    # Given: an applied migration and a row changed afterwards
    data_dir = _legacy_data_dir(tmp_path)
    assert main(["--data-dir", str(data_dir), "--apply"]) == 0
    backup = next(data_dir.glob("migration-backup-*"))
    (data_dir / "extra.txt").write_text("keep me", encoding="utf-8")
    connection = sqlite3.connect(data_dir / "memes.db")
    try:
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
    assert (data_dir / "extra.txt").read_text(encoding="utf-8") == "keep me"
