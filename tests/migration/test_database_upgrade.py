import sqlite3
import sys
import threading
from contextlib import closing
from unittest.mock import Mock

import pytest
from tools.migrate_legacy import main

from ohmymeme.adapters.sqlite.connection import register_collation
from ohmymeme.adapters.sqlite.ownership import DatabaseLease
from ohmymeme.adapters.sqlite.repository import (
    _V5_FINGERPRINT,
    APPLICATION_ID,
    SCHEMA_FINGERPRINT,
    SCHEMA_VERSION,
    SqliteMemeRepository,
    UnknownDatabaseSchema,
)
from ohmymeme.adapters.sqlite.schema import ANIMATION_TRIGGER, INDEXES, SCHEMA
from ohmymeme.adapters.sqlite.store import MemeDB


def _v5_database(path):
    connection = sqlite3.connect(path)
    try:
        register_collation(connection)
        for statement in (*SCHEMA, *INDEXES, ANIMATION_TRIGGER):
            connection.execute(statement)
        connection.execute("ALTER TABLE meme_collections DROP COLUMN source_mask")
        connection.execute(f"PRAGMA application_id={APPLICATION_ID}")
        connection.execute("PRAGMA user_version=5")
        connection.execute(
            "INSERT INTO schema_meta(key,value) VALUES('fingerprint',?)",
            (_V5_FINGERPRINT,),
        )
        connection.execute(
            "INSERT INTO collections(id, name, parent_id) VALUES "
            "(1, 'Pack', NULL), (2, 'Sub', 1), (3, 'Extra', NULL)"
        )
        connection.execute(
            "INSERT INTO memes(id, filename, rel_path) VALUES "
            "(1, 'disk.png', 'Pack/Sub'), (2, 'root.png', '')"
        )
        connection.execute(
            "INSERT INTO meme_collections(meme_id, collection_id, sort_order) VALUES "
            "(1, 2, 11), (1, 3, 4), (2, 3, 8)"
        )
        connection.commit()
    finally:
        connection.close()


def _legacy_database(path):
    connection = sqlite3.connect(path)
    connection.execute(
        "CREATE TABLE memes ("
        "id INTEGER PRIMARY KEY, filename TEXT NOT NULL, "
        "file_hash TEXT NOT NULL DEFAULT '', original_name TEXT NOT NULL DEFAULT '', "
        "width INTEGER DEFAULT 0, height INTEGER DEFAULT 0, "
        "file_size INTEGER DEFAULT 0, "
        "mime_type TEXT DEFAULT 'image/png', created_at TEXT NOT NULL DEFAULT "
        "(datetime('now','localtime')), updated_at TEXT NOT NULL DEFAULT "
        "(datetime('now','localtime')))"
    )
    connection.execute("INSERT INTO memes (filename) VALUES ('legacy.png')")
    connection.commit()
    connection.close()


@pytest.fixture
def fake_startup(monkeypatch, tmp_path):
    from ohmymeme.composition import cli

    monkeypatch.setattr(sys, "argv", ["ohmymeme"])
    monkeypatch.setattr(cli, "_get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(cli, "acquire_single_instance", lambda: True)
    monkeypatch.setattr(cli.signal, "signal", Mock())
    monkeypatch.setattr(cli.logging.getLogger(), "addHandler", Mock())
    monkeypatch.setattr(cli, "confirm_library_upgrade", Mock())
    monkeypatch.setattr(cli, "show_library_upgrade_failure", Mock())
    monkeypatch.setattr(cli, "compose_app", Mock())
    return cli


def test_confirmed_startup_backs_up_legacy_database_and_can_reopen(
    tmp_path, fake_startup
):
    path = tmp_path / "memes.db"
    _legacy_database(path)
    manifest = tmp_path / "meme-index.json"
    manifest.write_text('{"version": 4, "memes": [], "collections": []}')
    config = tmp_path / "config.json"
    config.write_text('{"untouched": true}')

    def confirm():
        assert not list(tmp_path.glob("migration-backup-*"))
        with DatabaseLease(path):
            return True

    def compose(_args):
        backups = list(tmp_path.glob("migration-backup-*"))
        assert len(backups) == 1
        backup = backups[0]
        assert (backup / ".migration-snapshot.json").is_file()
        assert (backup / "config.json").read_bytes() == config.read_bytes()
        assert '"version": 4' in (backup / manifest.name).read_text(encoding="utf-8")
        assert '"version": 5' in manifest.read_text(encoding="utf-8")
        with closing(sqlite3.connect(backup / path.name)) as source:
            assert source.execute("PRAGMA user_version").fetchone() == (0,)
        with closing(MemeDB(path)) as database:
            assert database.get_by_filename("legacy.png")["filename"] == "legacy.png"
        return app

    app = Mock()
    fake_startup.confirm_library_upgrade.side_effect = confirm
    fake_startup.compose_app.side_effect = compose
    fake_startup.main()
    fake_startup.confirm_library_upgrade.assert_called_once_with()
    app.run.assert_called_once_with()
    assert config.read_text() == '{"untouched": true}'


@pytest.mark.parametrize(("answer", "status"), [(False, 0), (None, 1)])
def test_startup_without_confirmation_keeps_legacy_database(
    tmp_path, fake_startup, answer, status
):
    path = tmp_path / "memes.db"
    _legacy_database(path)
    original = path.read_bytes()
    fake_startup.confirm_library_upgrade.return_value = answer

    with pytest.raises(SystemExit) as raised:
        fake_startup.main()

    assert raised.value.code == status
    assert path.read_bytes() == original
    assert not list(tmp_path.glob("migration-backup-*"))
    fake_startup.compose_app.assert_not_called()


def test_startup_migration_failure_preserves_backup_and_exits(tmp_path, fake_startup):
    path = tmp_path / "memes.db"
    _legacy_database(path)
    original = path.read_bytes()
    (tmp_path / "meme-index.json").write_text('{"version": 99}')
    fake_startup.confirm_library_upgrade.return_value = True

    with pytest.raises(SystemExit) as raised:
        fake_startup.main()

    assert raised.value.code == 1
    assert path.read_bytes() == original
    assert len(list(tmp_path.glob("migration-backup-*"))) == 1
    with DatabaseLease(path):
        pass
    fake_startup.confirm_library_upgrade.assert_called_once_with()
    fake_startup.show_library_upgrade_failure.assert_called_once_with()
    fake_startup.compose_app.assert_not_called()


def test_startup_migration_does_not_repeat_interrupted_publish(
    tmp_path, fake_startup, monkeypatch
):
    from ohmymeme.adapters.sqlite import legacy_migration

    path = tmp_path / "memes.db"
    _legacy_database(path)
    marker = tmp_path / ".migration-recovery.json"
    replace = legacy_migration.os.replace

    def interrupt_publish(source, target):
        if target == path:
            raise OSError("simulated publish failure")
        return replace(source, target)

    monkeypatch.setattr(legacy_migration.os, "replace", interrupt_publish)
    fake_startup.confirm_library_upgrade.return_value = True
    with pytest.raises(SystemExit) as first:
        fake_startup.main()
    assert first.value.code == 1
    pending = marker.read_bytes()

    with pytest.raises(SystemExit) as raised:
        fake_startup.main()

    assert raised.value.code == 1
    assert marker.read_bytes() == pending
    assert len(list(tmp_path.glob("migration-backup-*"))) == 1
    fake_startup.confirm_library_upgrade.assert_called_once_with()
    fake_startup.compose_app.assert_not_called()


def test_current_database_starts_without_prompt(tmp_path, fake_startup):
    with closing(MemeDB(tmp_path / "memes.db")):
        pass
    fake_startup.main()
    fake_startup.confirm_library_upgrade.assert_not_called()
    fake_startup.compose_app.return_value.run.assert_called_once_with()


@pytest.mark.parametrize(("answer", "expected"), [("yes", True), ("", False)])
def test_startup_confirmation_falls_back_to_an_interactive_terminal(
    monkeypatch, capsys, answer, expected
):
    from ohmymeme.adapters.platform import system

    dialog = Mock(return_value=None)
    monkeypatch.setattr(system, "_startup_dialog", dialog)
    monkeypatch.setattr(sys, "stdin", Mock(isatty=Mock(return_value=True)))
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda: answer)

    assert system.confirm_library_upgrade() is expected
    prompt = "图库需要升级，升级前会自动备份。继续吗？"
    dialog.assert_called_once_with(prompt, confirm=True)
    assert prompt in capsys.readouterr().err


def test_startup_confirmation_honors_gui_cancellation_and_rejects_piped_input(
    monkeypatch,
):
    from ohmymeme.adapters.platform import system

    dialog = Mock(side_effect=[False, None])
    terminal_read = Mock(return_value="yes")
    monkeypatch.setattr(system, "_startup_dialog", dialog)
    monkeypatch.setattr("builtins.input", terminal_read)
    monkeypatch.setattr(sys, "stdin", Mock(isatty=Mock(return_value=False)))

    assert system.confirm_library_upgrade() is False
    assert system.confirm_library_upgrade() is None
    terminal_read.assert_not_called()


def test_startup_does_not_migrate_database_replaced_during_confirmation(
    tmp_path, fake_startup
):
    path = tmp_path / "memes.db"
    _legacy_database(path)

    def replace_with_current():
        path.unlink()
        with closing(MemeDB(path)):
            pass
        return True

    fake_startup.confirm_library_upgrade.side_effect = replace_with_current
    with pytest.raises(SystemExit) as raised:
        fake_startup.main()

    assert raised.value.code == 1
    assert not list(tmp_path.glob("migration-backup-*"))
    fake_startup.compose_app.assert_not_called()


@pytest.mark.parametrize(
    "statement",
    [
        "CREATE TABLE other (id INTEGER)",
        "CREATE TABLE memes (id INTEGER)",
        f"PRAGMA user_version={SCHEMA_VERSION + 1}",
        "PRAGMA application_id=42",
    ],
)
def test_unsupported_database_never_prompts_at_startup(
    tmp_path, fake_startup, statement
):
    path = tmp_path / "memes.db"
    if not statement.startswith("CREATE"):
        _legacy_database(path)
    with closing(sqlite3.connect(path)) as database:
        database.execute(statement)

    with pytest.raises(SystemExit) as raised:
        fake_startup.main()

    assert raised.value.code == 1
    fake_startup.confirm_library_upgrade.assert_not_called()
    fake_startup.compose_app.assert_not_called()
    assert not list(tmp_path.glob("migration-backup-*"))


def test_historical_database_when_opened_twice_then_final_schema_and_data_are_preserved(
    tmp_path,
):
    # Given: the oldest supported memes table format
    database_path = tmp_path / "memes.db"
    _legacy_database(database_path)

    # When: two current readers open the persisted database
    assert main(["--data-dir", str(tmp_path), "--apply"]) == 0
    first = MemeDB(database_path)
    first.close()
    second = MemeDB(database_path)

    # Then: the old row, WAL, final columns, and indexes remain available
    assert second.get_by_filename("legacy.png")["filename"] == "legacy.png"
    assert second._get_conn().execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert {
        row[1]
        for row in second._get_conn().execute("PRAGMA table_info(memes)").fetchall()
    } >= {"sort_order", "stego_of_hash", "from_stego"}
    assert {
        row[1]
        for row in second._get_conn().execute("PRAGMA index_list(memes)").fetchall()
    } >= {"idx_memes_hash", "idx_memes_name", "idx_memes_stego"}
    second.close()


def test_unknown_schema_when_opened_then_adapter_fails_without_resetting_user_data(
    tmp_path,
):
    # Given: an unrecognised persisted table beside a valid SQLite file
    database_path = tmp_path / "unknown.db"
    connection = sqlite3.connect(database_path)
    connection.execute("CREATE TABLE unknown_future_table (id INTEGER PRIMARY KEY)")
    connection.commit()
    connection.close()
    original = database_path.read_bytes()

    # When/Then: the adapter refuses to infer a destructive upgrade
    with pytest.raises(UnknownDatabaseSchema):
        SqliteMemeRepository(database_path).open()
    assert database_path.read_bytes() == original


def test_foreign_key_corruption_when_opened_then_adapter_fails_closed(tmp_path):
    # Given: a real final-format database with an orphaned relation
    database_path = tmp_path / "orphan.db"
    database = MemeDB(database_path)
    meme_id = database.add_meme("orphan.png")
    collection_id = database.create_collection("orphaned")
    database.add_to_collection(meme_id, collection_id)
    database.close()
    connection = sqlite3.connect(database_path)
    connection.execute("PRAGMA foreign_keys=OFF")
    register_collation(connection)
    connection.execute("DELETE FROM memes WHERE id=?", (meme_id,))
    connection.commit()
    connection.close()

    # When/Then: no implicit reset hides the broken persisted relation
    with pytest.raises(UnknownDatabaseSchema, match="foreign key"):
        SqliteMemeRepository(database_path).open()


def test_concurrent_open_after_offline_upgrade(
    tmp_path,
):
    # Given: simultaneous readers racing to open one historical database
    database_path = tmp_path / "memes.db"
    _legacy_database(database_path)
    assert main(["--data-dir", str(tmp_path), "--apply"]) == 0
    barrier = threading.Barrier(2)
    errors = []

    def open_database():
        barrier.wait()
        try:
            database = MemeDB(database_path)
            database.close()
        except (sqlite3.Error, RuntimeError) as error:
            errors.append(error)

    # When: both connections perform startup migration concurrently
    threads = (
        threading.Thread(target=open_database),
        threading.Thread(target=open_database),
    )
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    # Then: neither reader sees a partial schema or reports a misleading success
    assert all("database_in_use" in str(error) for error in errors)
    database = MemeDB(database_path)
    assert database.get_by_filename("legacy.png")["filename"] == "legacy.png"
    database.close()


def test_new_database_carries_identity_version_and_schema_fingerprint(tmp_path):
    # Given: a fresh database opened by the current code
    database_path = tmp_path / "memes.db"
    database = MemeDB(database_path)
    database.close()

    # Then: identity, version and fingerprint are persisted for the migration tool
    connection = sqlite3.connect(database_path)
    try:
        assert (
            int(connection.execute("PRAGMA user_version").fetchone()[0])
            == SCHEMA_VERSION
        )
        assert (
            int(connection.execute("PRAGMA application_id").fetchone()[0])
            == APPLICATION_ID
        )
        row = connection.execute(
            "SELECT value FROM schema_meta WHERE key='fingerprint'"
        ).fetchone()
        assert row is not None and row[0] == SCHEMA_FINGERPRINT
    finally:
        connection.close()


def test_confirmed_startup_upgrades_v5_with_backup_and_source_mask_backfill(
    tmp_path, fake_startup
):
    path = tmp_path / "memes.db"
    _v5_database(path)

    def compose(_args):
        backups = list(tmp_path.glob("migration-backup-*"))
        assert len(backups) == 1
        backup = backups[0]
        assert (backup / ".migration-snapshot.json").is_file()
        with closing(sqlite3.connect(backup / path.name)) as source:
            assert source.execute("PRAGMA user_version").fetchone() == (5,)
            cols = {
                row[1]
                for row in source.execute("PRAGMA table_info(meme_collections)")
            }
            assert "source_mask" not in cols
        with closing(MemeDB(path)) as database:
            conn = database._get_conn()
            assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
            rows = conn.execute(
                "SELECT meme_id, collection_id, sort_order, source_mask "
                "FROM meme_collections ORDER BY meme_id, collection_id"
            ).fetchall()
            assert [tuple(row) for row in rows] == [
                (1, 2, 11, 1),
                (1, 3, 4, 2),
                (2, 3, 8, 2),
            ]
        return app

    app = Mock()
    fake_startup.confirm_library_upgrade.return_value = True
    fake_startup.compose_app.side_effect = compose
    fake_startup.main()
    fake_startup.confirm_library_upgrade.assert_called_once_with()
    app.run.assert_called_once_with()


def test_v5_upgrade_and_rollback_leave_managed_environment_in_place(tmp_path):
    # venv 的解释器可以指向环境外，图库升级不复制它，恢复也不能删除它。
    from ohmymeme.adapters.sqlite.legacy_migration import migrate_startup_library

    path = tmp_path / "memes.db"
    _v5_database(path)
    env = tmp_path / "plugin-environments" / "example" / "bin"
    env.mkdir(parents=True)
    interpreter = env / "python"
    try:
        interpreter.symlink_to(sys.executable)
    except OSError:
        interpreter.write_bytes(b"python")
    migrate_startup_library(path)
    backup = next(tmp_path.glob("migration-backup-*"))
    assert not (backup / "plugin-environments").exists()
    (env / "active").write_bytes(b"keep")
    assert main(["--data-dir", str(tmp_path), "--restore-backup", str(backup)]) == 0
    assert interpreter.exists() and (env / "active").read_bytes() == b"keep"
    with closing(sqlite3.connect(path)) as source:
        assert source.execute("PRAGMA user_version").fetchone() == (5,)


def test_invalid_v5_never_prompts_at_startup(tmp_path, fake_startup):
    path = tmp_path / "memes.db"
    _v5_database(path)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("UPDATE schema_meta SET value='tampered' WHERE key='fingerprint'")
        conn.commit()
    original = path.read_bytes()

    with pytest.raises(SystemExit) as raised:
        fake_startup.main()

    assert raised.value.code == 1
    assert path.read_bytes() == original
    fake_startup.confirm_library_upgrade.assert_not_called()
    fake_startup.compose_app.assert_not_called()
    assert not list(tmp_path.glob("migration-backup-*"))


def test_newer_database_is_rejected_instead_of_downgraded(tmp_path):
    # Given: a database stamped by a newer application version
    database_path = tmp_path / "memes.db"
    MemoryDatabase = MemeDB(database_path)
    MemoryDatabase.close()
    connection = sqlite3.connect(database_path)
    connection.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
    connection.commit()
    connection.close()

    # When/Then: the current code refuses to open it rather than writing an older schema
    with pytest.raises(UnknownDatabaseSchema):
        MemeDB(database_path)
