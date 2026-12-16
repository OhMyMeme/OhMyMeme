import hashlib
import sqlite3

import pytest

from ohmymeme.adapters.sqlite.repository import (
    SCHEMA_VERSION,
    SqliteMemeRepository,
)
from ohmymeme.adapters.sqlite.schema import INDEXES, SCHEMA, UnknownDatabaseSchema
from ohmymeme.adapters.sqlite.store import MemeDB


def old_database(path):
    db = MemeDB(path)
    db.add_meme("old.png", file_hash="old")
    db.close()
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE event_deliveries")
    conn.execute("DROP TABLE event_outbox")
    conn.execute("DROP TABLE operation_receipts")
    conn.execute("DROP TABLE plugin_trigger_state")
    conn.execute("PRAGMA user_version=2")
    conn.execute("UPDATE schema_meta SET value='v2' WHERE key='fingerprint'")
    conn.commit()
    conn.close()


def test_v2_needs_offline_migration_then_opens_with_current_schema(tmp_path):
    path = tmp_path / "memes.db"
    old_database(path)
    with pytest.raises(UnknownDatabaseSchema, match="offline migration"):
        MemeDB(path)
    repo = SqliteMemeRepository(path)
    repo.open(migrate=True)
    repo.close()
    db = MemeDB(path)
    try:
        assert db.get_by_hash("old") is not None
        version = db._get_conn().execute("PRAGMA user_version").fetchone()[0]
        assert version == SCHEMA_VERSION
    finally:
        db.close()


def test_v2_conflict_rolls_back_schema_upgrade(tmp_path):
    path = tmp_path / "memes.db"
    old_database(path)
    conn = sqlite3.connect(path)
    conn.execute("DROP INDEX idx_memes_identity")
    conn.execute("INSERT INTO memes(filename, rel_path) VALUES('OLD.png','')")
    conn.commit()
    conn.close()
    repo = SqliteMemeRepository(path)
    with pytest.raises(UnknownDatabaseSchema, match="duplicate_meme_identity"):
        repo.open(migrate=True)
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
        sql = "SELECT count(*) FROM sqlite_master WHERE name='event_outbox'"
        assert conn.execute(sql).fetchone()[0] == 0
    finally:
        conn.close()


def test_v3_requires_explicit_upgrade_and_preserves_outbox(tmp_path):
    path = tmp_path / "v3.db"
    db = MemeDB(path)
    with db.write_unit() as conn:
        conn.execute(
            "INSERT INTO event_outbox(event_id,topic,occurred_at,payload,"
            "operation_id,state) VALUES('e','import.completed',0,'{}','o','ready')"
        )
    db.close()
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE plugin_trigger_state")
    old_schema = [
        s for s in SCHEMA if "CREATE TABLE IF NOT EXISTS plugin_trigger_state" not in s
    ]
    fingerprint = hashlib.sha256(
        ("\n".join(old_schema) + "\n" + "\n".join(INDEXES)).encode("utf-8")
    ).hexdigest()
    conn.execute(
        "UPDATE schema_meta SET value=? WHERE key='fingerprint'", (fingerprint,)
    )
    conn.execute("PRAGMA user_version=3")
    conn.commit()
    conn.close()
    with pytest.raises(UnknownDatabaseSchema, match="offline migration"):
        MemeDB(path)
    repo = SqliteMemeRepository(path)
    repo.open(migrate=True)
    row = repo.connection().execute("SELECT event_id FROM event_outbox").fetchone()
    assert row[0] == "e"
    repo.close()


def test_v4_fingerprint_mismatch_fails_closed(tmp_path):
    path = tmp_path / "memes.db"
    db = MemeDB(path)
    db.close()
    conn = sqlite3.connect(path)
    conn.execute("UPDATE schema_meta SET value='bad' WHERE key='fingerprint'")
    conn.commit()
    conn.close()
    with pytest.raises(UnknownDatabaseSchema, match="fingerprint"):
        MemeDB(path)


def test_restore_candidate_upgrades_v2_to_current_schema(tmp_path):
    source = tmp_path / "old.db"
    old_database(source)
    db = MemeDB(tmp_path / "active.db")
    try:
        db.prepare_restore_source(str(source))
        conn = sqlite3.connect(source)
        try:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
            assert conn.execute("SELECT count(*) FROM event_outbox").fetchone()[0] == 0
            assert conn.execute("SELECT count(*) FROM memes").fetchone()[0] == 1
        finally:
            conn.close()
    finally:
        db.close()
