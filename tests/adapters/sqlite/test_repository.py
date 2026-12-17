import sqlite3
import threading

import pytest

from ohmymeme.adapters.sqlite.connection import register_collation
from ohmymeme.adapters.sqlite.library import MemeDbLibraryPort
from ohmymeme.adapters.sqlite.repository import (
    _V5_FINGERPRINT,
    APPLICATION_ID,
    SCHEMA_FINGERPRINT,
    SCHEMA_VERSION,
    SqliteMemeQuery,
    SqliteMemeRepository,
    UnknownDatabaseSchema,
)
from ohmymeme.adapters.sqlite.schema import ANIMATION_TRIGGER, INDEXES, SCHEMA
from ohmymeme.adapters.sqlite.store import MemeDB
from ohmymeme.ports.library import LibraryPersistenceError


def test_library_port_translates_only_sqlite_errors(tmp_path, monkeypatch):
    # 应用层只消费持久化异常契约，文件错误与其他业务异常不被误翻译。
    database = MemeDB(tmp_path / "translation.db")
    port = MemeDbLibraryPort(database)
    try:
        for error in (sqlite3.OperationalError("write failed"), OSError("file failed")):

            def fail(*_args, **_kwargs):
                raise error

            monkeypatch.setattr(database, "update_meme", fail)
            expected = (
                LibraryPersistenceError if isinstance(error, sqlite3.Error) else OSError
            )
            with pytest.raises(expected) as caught:
                port.rename_meme(1, "renamed")
            if isinstance(error, sqlite3.Error):
                assert caught.value.__cause__ is error
            else:
                assert caught.value is error
    finally:
        database.close()


def test_meme_info_preserves_fallback_and_matches_all_keyword_queries(tmp_path):
    path = tmp_path / "store.db"
    database = MemeDB(path)
    port = MemeDbLibraryPort(database)
    try:
        meme_id = database.add_meme(
            "still.image.png",
            file_hash="original",
            width=30,
            height=40,
            file_size=50,
            tags=["old"],
        )
        other = database.add_meme("unrelated.png", tags=["Outdoor"])
        hidden = database.add_meme("carrier.gif", stego_of_hash="original")
        for item in (meme_id, other, hidden):
            port.record_use(item)
        info = port.get_meme_info(meme_id)
        assert info == {
            "id": meme_id,
            "filename": "still.image.png",
            "file_hash": "original",
            "name": "still.image",
            "description": "",
            "tags": ["old"],
            "width": 30,
            "height": 40,
            "file_size": 50,
            "mime_type": "image/png",
        }
        with database.write_unit() as conn:
            conn.execute(
                "UPDATE memes SET updated_at='2001-01-01' WHERE id=?", (meme_id,)
            )
        description = "first line\nA quiet pond"
        port.save_meme_info(
            meme_id,
            "original",
            info["name"],
            description,
            [" outdoor ", "OUTDOOR", " ", "Water"],
        )
        port.save_meme_info(hidden, "", "carrier", description, ["Outdoor"])
        assert port.get_meme_info(meme_id) == {
            **info,
            "description": description,
            "tags": ["Outdoor", "Water"],
        }
        assert port.get_meme_info(999) is None
        assert database.get_by_id(meme_id)["original_name"] == ""
        assert database.get_by_id(meme_id)["updated_at"] == "2001-01-01"
        assert port.get_all_tags() == ("Outdoor", "Water")
        for keyword in ("still.image", "quiet pond", "Water"):
            assert [
                row.id
                for row in port.search(keyword, ("Outdoor",), (), False, False, 0, 10)
            ] == [meme_id]
            assert port.count(keyword, ("Outdoor",), (), False, False) == 1
            assert [row.id for row in port.get_recent(10, 0, keyword=keyword)] == [
                meme_id
            ]
            assert port.count_recent(keyword=keyword) == 1

        port.save_meme_info(meme_id, "original", "New name", "", [])
        assert database.get_by_id(meme_id)["original_name"] == "New name"
        assert database.get_by_id(meme_id)["updated_at"] != "2001-01-01"
        assert port.get_meme_info(meme_id)["description"] == ""
        assert port.count_recent(keyword="quiet pond") == 0
        assert port.count_recent(keyword="New name") == 1
    finally:
        database.close()


def test_meme_info_save_checks_identity_and_rolls_back_on_tag_failure(tmp_path):
    database = MemeDB(tmp_path / "store.db")
    port = MemeDbLibraryPort(database)
    try:
        meme_id = database.add_meme("image.png", file_hash="first", tags=["old"])
        port.save_meme_info(meme_id, "first", "Original", "Old description", ["old"])
        database.update_meme(meme_id, file_hash="replacement")
        expected = port.get_meme_info(meme_id)
        for target in (meme_id, 999):
            with pytest.raises(LibraryPersistenceError, match="meme_identity_changed"):
                port.save_meme_info(target, "first", "Changed", "Changed", [])
        with database.write_unit() as conn:
            conn.execute("""CREATE TRIGGER reject_bad_tag BEFORE INSERT ON tags
                            WHEN NEW.name='bad'
                            BEGIN SELECT RAISE(ABORT, 'bad tag'); END""")
        with pytest.raises(LibraryPersistenceError, match="bad tag"):
            port.save_meme_info(meme_id, "replacement", "Changed", "Changed", ["bad"])
        assert port.get_meme_info(meme_id) == expected
        port.delete_meme(meme_id)
        assert (
            database._get_conn()
            .execute("SELECT COUNT(*) FROM meme_descriptions")
            .fetchone()[0]
            == 0
        )
    finally:
        database.close()


@pytest.fixture
def original_v6_database(tmp_path):
    path = tmp_path / "original-v6.db"
    with sqlite3.connect(path) as connection:
        register_collation(connection)
        for statement in (*SCHEMA, *INDEXES, ANIMATION_TRIGGER):
            connection.execute(statement)
        connection.execute(f"PRAGMA application_id={APPLICATION_ID}")
        connection.execute("PRAGMA user_version=6")
        connection.execute(
            "INSERT INTO schema_meta(key,value) VALUES('fingerprint',?)",
            ("369ffd0e8a3c7a3e61703052f61a2f0ea596e7951a5bb449b0dbcbf7e85e04e0",),
        )
        connection.execute(
            "INSERT INTO memes(id, filename, file_hash) VALUES(1,'old.png','old')"
        )
        connection.execute("INSERT INTO tags(id, name) VALUES(1, 'Old tag')")
        connection.execute("INSERT INTO meme_tags(meme_id, tag_id) VALUES(1, 1)")
    connection.close()
    return path


def test_meme_info_v6_compatibility_and_backup_round_trip(
    original_v6_database, tmp_path
):
    path = original_v6_database
    old_snapshot = path.read_bytes()
    assert not SqliteMemeRepository(path).needs_legacy_migration()
    assert path.read_bytes() == old_snapshot
    old_backup = tmp_path / "old-backup.db"
    old_backup.write_bytes(old_snapshot)
    backup = tmp_path / "saved-backup.db"

    database = MemeDB(path)
    try:
        port = MemeDbLibraryPort(database)
        old_info = port.get_meme_info(1)
        assert old_info["description"] == ""
        assert old_info["tags"] == ["Old tag"]
        port.save_meme_info(1, "old", "old", "Local description", old_info["tags"])
        saved_info = port.get_meme_info(1)
        assert saved_info == {**old_info, "description": "Local description"}
        database.backup_to(str(backup))
    finally:
        database.close()

    for candidate, expected in ((old_backup, old_info), (backup, saved_info)):
        target_path = tmp_path / f"restored-{candidate.name}"
        target = MemeDB(target_path)
        try:
            target.prepare_restore_source(str(candidate))
            target.restore_from(str(candidate))
        finally:
            target.close()
        reopened = MemeDB(target_path)
        try:
            assert MemeDbLibraryPort(reopened).get_meme_info(1) == expected
            assert (
                reopened._get_conn().execute("PRAGMA user_version").fetchone()[0] == 6
            )
        finally:
            reopened.close()

    reopened = MemeDB(path)
    try:
        assert MemeDbLibraryPort(reopened).get_meme_info(1) == saved_info
    finally:
        reopened.close()


@pytest.mark.parametrize(
    ("statement", "error"),
    [
        ("UPDATE schema_meta SET value='wrong'", "fingerprint"),
        ("CREATE TABLE surprise(id INTEGER)", "unknown database tables"),
        (
            "CREATE TABLE meme_descriptions(meme_id INTEGER PRIMARY KEY, "
            "description TEXT)",
            "invalid meme_descriptions schema",
        ),
        (
            "CREATE VIEW meme_descriptions AS SELECT id FROM memes",
            "invalid meme_descriptions schema",
        ),
    ],
)
def test_v6_rejects_invalid_schema_before_writing(
    original_v6_database, statement, error
):
    with sqlite3.connect(original_v6_database) as connection:
        connection.execute(statement)
    connection.close()
    baseline = original_v6_database.read_bytes()
    with pytest.raises(UnknownDatabaseSchema, match=error):
        SqliteMemeRepository(original_v6_database).needs_legacy_migration()
    for migrate in (False, True):
        with pytest.raises(UnknownDatabaseSchema, match=error):
            SqliteMemeRepository(original_v6_database).open(migrate=migrate)
    assert original_v6_database.read_bytes() == baseline


def test_typed_query_matches_legacy_results(tmp_path):
    # Given: all relation filters plus custom collection ordering
    database_path = tmp_path / "memes.db"
    legacy = MemeDB(database_path)
    first = legacy.add_meme("first.png", tags=["shared", "first"])
    second = legacy.add_meme("second.png", tags=["shared"])
    collection = legacy.create_collection("parity")
    legacy.add_to_collection(first, collection)
    legacy.add_to_collection(second, collection)
    legacy.reorder_collection_members(collection, [second, first])
    expected = legacy.count(tags=["shared"], collection_id=collection)
    legacy.close()

    # When: the typed adapter runs the equivalent search and count
    adapter = SqliteMemeRepository(database_path)
    adapter.open()
    query = SqliteMemeQuery(tags=("shared",), collection_ids=(collection,), limit=20)
    rows = adapter.search(query)

    # Then: relation intersection, count, and member sort equal the public facade
    assert [row.id for row in rows] == [second, first]
    assert adapter.count(query) == expected
    adapter.close()


def test_migration_interruption_rolls_back_without_partial_columns(tmp_path):
    # Given: a legacy database and a connection that loses storage during migration
    database_path = tmp_path / "legacy.db"
    connection = sqlite3.connect(database_path)
    connection.execute(
        "CREATE TABLE memes (id INTEGER PRIMARY KEY, filename TEXT NOT NULL, "
        "file_hash TEXT NOT NULL DEFAULT '', original_name TEXT NOT NULL DEFAULT '', "
        "width INTEGER DEFAULT 0, height INTEGER DEFAULT 0, "
        "file_size INTEGER DEFAULT 0, "
        "mime_type TEXT DEFAULT 'image/png', created_at TEXT NOT NULL DEFAULT '', "
        "updated_at TEXT NOT NULL DEFAULT '')"
    )
    connection.commit()
    connection.close()

    class InterruptingConnection:
        def __init__(self, wrapped):
            self._wrapped = wrapped
            self._alters = 0

        def execute(self, statement, *parameters):
            if statement.startswith("ALTER TABLE"):
                self._alters += 1
                if self._alters == 2:
                    raise sqlite3.OperationalError("disk full")
            return self._wrapped.execute(statement, *parameters)

        def __getattr__(self, name):
            return getattr(self._wrapped, name)

    def connect(*args, **kwargs):
        return InterruptingConnection(sqlite3.connect(*args, **kwargs))

    # When: a migration loses storage after its first ALTER
    with pytest.raises(sqlite3.OperationalError, match="disk full"):
        SqliteMemeRepository(database_path, connect).open(migrate=True)

    # Then: the transaction leaves the original legacy table untouched
    check = sqlite3.connect(database_path)
    columns = {row[1] for row in check.execute("PRAGMA table_info(memes)").fetchall()}
    check.close()
    assert columns == {
        "id",
        "filename",
        "file_hash",
        "original_name",
        "width",
        "height",
        "file_size",
        "mime_type",
        "created_at",
        "updated_at",
    }


def test_legacy_requires_explicit_offline_migration_and_releases_failed_lease(tmp_path):
    path = tmp_path / "legacy.db"
    connection = sqlite3.connect(path)
    connection.execute(
        "CREATE TABLE memes (id INTEGER PRIMARY KEY, filename TEXT NOT NULL, "
        "file_hash TEXT NOT NULL DEFAULT '', original_name TEXT NOT NULL DEFAULT '', "
        "width INTEGER DEFAULT 0, height INTEGER DEFAULT 0, "
        "file_size INTEGER DEFAULT 0, "
        "mime_type TEXT DEFAULT 'image/png', created_at TEXT NOT NULL DEFAULT '', "
        "updated_at TEXT NOT NULL DEFAULT '')"
    )
    connection.execute("INSERT INTO memes(filename) VALUES ('old.png')")
    connection.commit()
    connection.close()
    original = path.read_bytes()

    repository = SqliteMemeRepository(path)
    with pytest.raises(UnknownDatabaseSchema, match="offline migration"):
        repository.open()
    assert path.read_bytes() == original
    repository.open(migrate=True)
    repository.close()
    database = MemeDB(path)
    try:
        assert database.get_by_filename("old.png") is not None
        assert (
            database._get_conn().execute("PRAGMA application_id").fetchone()[0]
            == APPLICATION_ID
        )
        assert (
            database._get_conn().execute("PRAGMA user_version").fetchone()[0]
            == SCHEMA_VERSION
        )
    finally:
        database.close()


def test_repository_lease_rejects_second_instance_until_close(tmp_path):
    path = tmp_path / "store.db"
    first = SqliteMemeRepository(path)
    second = SqliteMemeRepository(path)
    first.open()
    try:
        with pytest.raises(RuntimeError, match="database_in_use"):
            second.open(migrate=True)
    finally:
        first.close()
    second.open()
    second.close()


def test_close_refuses_live_thread_and_preserves_lease_until_drained(tmp_path):
    path = tmp_path / "store.db"
    repository = SqliteMemeRepository(path)
    repository.open()
    ready = threading.Event()
    release = threading.Event()

    def worker():
        repository.connection().execute("SELECT 1").fetchone()
        ready.set()
        release.wait(5)

    thread = threading.Thread(target=worker)
    thread.start()
    try:
        assert ready.wait(5)
        with pytest.raises(RuntimeError, match="not_drained"):
            repository.close()
        with pytest.raises(RuntimeError, match="database_in_use"):
            SqliteMemeRepository(path).open()
    finally:
        release.set()
        thread.join(5)
    repository.close()
    reopened = SqliteMemeRepository(path)
    reopened.open()
    reopened.close()


def test_worker_close_only_closes_own_connection(tmp_path):
    repository = SqliteMemeRepository(tmp_path / "store.db")
    repository.open()
    errors = []

    def worker():
        try:
            repository.connection().execute("SELECT 1").fetchone()
            repository.close()
        except BaseException as error:
            errors.append(error)

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(5)
    assert not thread.is_alive()
    assert not errors
    assert repository.connection().execute("SELECT 1").fetchone()[0] == 1
    repository.close()


def test_close_rejects_open_transaction(tmp_path):
    repository = SqliteMemeRepository(tmp_path / "store.db")
    repository.open()
    connection = repository.connection()
    connection.execute("BEGIN IMMEDIATE")
    with pytest.raises(RuntimeError, match="connection_active"):
        repository.close()
    connection.rollback()
    repository.close()


def test_runtime_open_refuses_pending_migration_recovery(tmp_path):
    path = tmp_path / "store.db"
    database = MemeDB(path)
    database.close()
    marker = tmp_path / ".migration-recovery.json"
    marker.write_text("{}", encoding="utf-8")
    with pytest.raises(UnknownDatabaseSchema, match="migration_recovery_required"):
        SqliteMemeRepository(path).open()
    with pytest.raises(UnknownDatabaseSchema, match="migration_recovery_required"):
        SqliteMemeRepository(path).open(migrate=True)
    marker.unlink()
    reopened = SqliteMemeRepository(path)
    reopened.open()
    reopened.close()


def test_backup_candidate_refuses_pending_migration_recovery(tmp_path):
    database = MemeDB(tmp_path / "active.db")
    candidate_dir = tmp_path / "candidate"
    candidate_dir.mkdir()
    candidate = candidate_dir / "backup.db"
    try:
        database.backup_to(str(candidate))
        (candidate_dir / ".migration-recovery.json").write_text("{}", encoding="utf-8")
        with pytest.raises(UnknownDatabaseSchema, match="migration_recovery_required"):
            database.prepare_restore_source(str(candidate))
    finally:
        database.close()


@pytest.fixture
def original_v4_database(tmp_path):
    path = tmp_path / "original-v4.db"
    connection = sqlite3.connect(path)
    try:
        register_collation(connection)
        for statement in (*SCHEMA, *INDEXES):
            if "idx_memes_page" not in statement:
                connection.execute(statement)
        connection.execute("ALTER TABLE memes DROP COLUMN animation_file_version")
        connection.execute("ALTER TABLE memes DROP COLUMN is_animated")
        connection.execute("ALTER TABLE meme_collections DROP COLUMN source_mask")
        connection.execute(f"PRAGMA application_id={APPLICATION_ID}")
        connection.execute("PRAGMA user_version=4")
        # 固定使用新增分页索引前的 HEAD 指纹。
        connection.execute(
            "INSERT INTO schema_meta(key,value) VALUES('fingerprint',?)",
            ("0f6376900a603a19c1d24bb94503f6df95e966fa9126f43bb0ea792e176d56ca",),
        )
        connection.execute("INSERT INTO memes(filename) VALUES('original.png')")
        connection.commit()
    finally:
        connection.close()
    return path


def test_original_v4_opens_and_uses_page_index(original_v4_database):
    repository = SqliteMemeRepository(original_v4_database)
    assert not repository.needs_legacy_migration()
    statements = []
    for _ in range(2):
        repository.open()
        try:
            connection = repository.connection()
            connection.set_trace_callback(statements.append)
            try:
                page = repository.search(SqliteMemeQuery(limit=1))
            finally:
                connection.set_trace_callback(None)
            assert [row.filename for row in page] == ["original.png"]
            assert (
                connection.execute("PRAGMA user_version").fetchone()[0]
                == SCHEMA_VERSION
            )
            assert (
                connection.execute("SELECT is_animated FROM memes").fetchone()[0]
                is None
            )
            plan = connection.execute(f"EXPLAIN QUERY PLAN {statements[-1]}")
            assert any("idx_memes_page" in row[3] for row in plan)
        finally:
            repository.close()


def test_original_v4_incremental_upgrade_backfills_source_mask(original_v4_database):
    connection = sqlite3.connect(original_v4_database)
    try:
        register_collation(connection)
        connection.execute(
            "INSERT INTO collections(id, name, parent_id) VALUES "
            "(1, 'Group', NULL), (2, 'Sub', 1), (3, 'Other', NULL)"
        )
        connection.execute(
            "INSERT INTO memes(id, filename, rel_path) VALUES "
            "(2, 'nested.png', 'group/sub')"
        )
        connection.execute(
            "INSERT INTO meme_collections(meme_id, collection_id, sort_order) VALUES "
            "(2, 2, 7), (2, 3, 4), (1, 3, 9)"
        )
        connection.commit()
    finally:
        connection.close()

    repository = SqliteMemeRepository(original_v4_database)
    assert not repository.needs_legacy_migration()
    repository.open()
    try:
        rows = (
            repository.connection()
            .execute(
                "SELECT meme_id, collection_id, sort_order, source_mask "
                "FROM meme_collections ORDER BY meme_id, collection_id"
            )
            .fetchall()
        )
        assert [tuple(row) for row in rows] == [
            (1, 3, 9, 2),
            (2, 2, 7, 1),
            (2, 3, 4, 2),
        ]
    finally:
        repository.close()


@pytest.fixture
def original_v5_database(tmp_path):
    path = tmp_path / "original-v5.db"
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
            "(1, 'Group', NULL), (2, 'Straße', 1), (3, 'Other', NULL)"
        )
        connection.execute(
            "INSERT INTO memes(id, filename, rel_path) VALUES "
            "(10, 'nested.png', 'group/STRASSE'), (11, 'root.png', '')"
        )
        connection.execute(
            "INSERT INTO meme_collections(meme_id, collection_id, sort_order) VALUES "
            "(10, 2, 7), (10, 1, 5), (10, 3, 3), (11, 3, 9)"
        )
        connection.commit()
    finally:
        connection.close()
    return path


def test_source_mask_defaults_and_check_constraint(tmp_path):
    database = MemeDB(tmp_path / "store.db")
    try:
        meme_id = database.add_meme("a.png")
        c1 = database.create_collection("c1")
        c2 = database.create_collection("c2")
        c3 = database.create_collection("c3")
        c4 = database.create_collection("c4")
        with database.write_unit() as conn:
            conn.execute(
                "INSERT INTO meme_collections(meme_id, collection_id) VALUES (?, ?)",
                (meme_id, c1),
            )
            conn.execute(
                "INSERT INTO meme_collections(meme_id, collection_id, source_mask) "
                "VALUES (?, ?, 1), (?, ?, 3)",
                (meme_id, c2, meme_id, c3),
            )
            rows = conn.execute(
                "SELECT collection_id, source_mask FROM meme_collections "
                "WHERE meme_id=? ORDER BY collection_id",
                (meme_id,),
            ).fetchall()
            assert [tuple(row) for row in rows] == [(c1, 2), (c2, 1), (c3, 3)]
        for invalid in (0, 4, None):
            with pytest.raises(sqlite3.IntegrityError):
                with database.write_unit() as conn:
                    conn.execute(
                        "INSERT INTO meme_collections"
                        "(meme_id, collection_id, source_mask) VALUES (?, ?, ?)",
                        (meme_id, c4, invalid),
                    )
    finally:
        database.close()


def test_original_v5_requires_migration_and_backfills_source_mask_preserving_order(
    original_v5_database,
):
    original_bytes = original_v5_database.read_bytes()
    repository = SqliteMemeRepository(original_v5_database)
    assert repository.needs_legacy_migration()
    with pytest.raises(UnknownDatabaseSchema, match="offline migration"):
        repository.open()
    assert original_v5_database.read_bytes() == original_bytes

    repository.open(migrate=True)
    try:
        conn = repository.connection()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert (
            conn.execute(
                "SELECT value FROM schema_meta WHERE key='fingerprint'"
            ).fetchone()[0]
            == SCHEMA_FINGERPRINT
        )
        rows = conn.execute(
            "SELECT meme_id, collection_id, sort_order, source_mask "
            "FROM meme_collections ORDER BY meme_id, collection_id"
        ).fetchall()
        assert [tuple(row) for row in rows] == [
            (10, 1, 5, 2),
            (10, 2, 7, 1),
            (10, 3, 3, 2),
            (11, 3, 9, 2),
        ]
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE meme_collections SET source_mask=4 "
                "WHERE meme_id=10 AND collection_id=2"
            )
        conn.execute(
            "UPDATE meme_collections SET source_mask=3 "
            "WHERE meme_id=10 AND collection_id=2"
        )
        conn.commit()
    finally:
        repository.close()

    # 再次以 migrate=True 打开已升级的 v6 库，不得覆盖已有的 source_mask=3。
    reopened = SqliteMemeRepository(original_v5_database)
    assert not reopened.needs_legacy_migration()
    reopened.open(migrate=True)
    try:
        mask = (
            reopened.connection()
            .execute(
                "SELECT source_mask FROM meme_collections "
                "WHERE meme_id=10 AND collection_id=2"
            )
            .fetchone()[0]
        )
        assert mask == 3
    finally:
        reopened.close()


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ("UPDATE schema_meta SET value='wrong'", "fingerprint"),
        (
            "ALTER TABLE meme_collections ADD COLUMN source_mask "
            "INTEGER NOT NULL DEFAULT 2",
            "columns",
        ),
        ("ALTER TABLE memes DROP COLUMN is_animated", "columns"),
        ("PRAGMA application_id=0", "identity"),
    ],
)
def test_invalid_v5_is_rejected_for_detection_and_migration(
    original_v5_database, change, error
):
    connection = sqlite3.connect(original_v5_database)
    try:
        register_collation(connection)
        connection.execute(change)
        connection.commit()
    finally:
        connection.close()
    snapshot = original_v5_database.read_bytes()
    repository = SqliteMemeRepository(original_v5_database)
    with pytest.raises(UnknownDatabaseSchema, match=error):
        repository.needs_legacy_migration()
    with pytest.raises(UnknownDatabaseSchema, match=error):
        repository.open(migrate=True)
    assert original_v5_database.read_bytes() == snapshot


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ("UPDATE schema_meta SET value='wrong'", "fingerprint"),
        ("ALTER TABLE memes ADD COLUMN unexpected TEXT", "columns"),
    ],
)
def test_invalid_v4_is_rejected_before_creating_page_index(
    original_v4_database, change, error
):
    connection = sqlite3.connect(original_v4_database)
    try:
        register_collation(connection)
        connection.execute(change)
        fingerprint = connection.execute("SELECT value FROM schema_meta").fetchone()[0]
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(UnknownDatabaseSchema, match=error):
        SqliteMemeRepository(original_v4_database).open()
    connection = sqlite3.connect(original_v4_database)
    try:
        assert (
            connection.execute("SELECT value FROM schema_meta").fetchone()[0]
            == fingerprint
        )
        assert (
            connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='idx_memes_page'"
            ).fetchone()
            is None
        )
    finally:
        connection.close()


def test_nonportable_existing_path_fails_closed_without_dropping_row(tmp_path):
    path = tmp_path / "store.db"
    database = MemeDB(path)
    meme_id = database.add_meme("valid.png")
    database.close()
    connection = sqlite3.connect(path)
    register_collation(connection)
    connection.execute("UPDATE memes SET filename='CON.png' WHERE id=?", (meme_id,))
    connection.commit()
    connection.close()
    for migrate in (False, True):
        with pytest.raises(UnknownDatabaseSchema, match="nonportable_meme_path"):
            SqliteMemeRepository(path).open(migrate=migrate)
    connection = sqlite3.connect(path)
    try:
        assert (
            connection.execute("SELECT filename FROM memes").fetchone()[0] == "CON.png"
        )
    finally:
        connection.close()


def test_portable_identity_allows_same_name_in_distinct_directories(tmp_path):
    database = MemeDB(tmp_path / "store.db")
    try:
        first = database.add_meme("Straße.png", rel_path="One")
        second = database.add_meme("STRASSE.png", rel_path="Two")
        assert first != second
        assert database.get_by_filename("strasse.png", "one")["id"] == first
        with pytest.raises(sqlite3.IntegrityError):
            database.add_meme("STRASSE.png", rel_path="one")
        assert database.create_collection("Straße") == database.create_collection(
            "STRASSE"
        )
        third = database.add_meme("É.png", rel_path="Three")
        assert database.get_by_filename("e\u0301.PNG", "three")["id"] == third
    finally:
        database.close()


def test_offline_migration_rejects_duplicate_identity_without_data_loss(tmp_path):
    path = tmp_path / "legacy.db"
    database = MemeDB(path)
    database.add_meme("Straße.png", rel_path="a")
    database.close()
    connection = sqlite3.connect(path)
    register_collation(connection)
    connection.execute("DROP INDEX idx_memes_identity")
    connection.execute("PRAGMA user_version=1")
    connection.execute(
        "INSERT INTO memes(filename, rel_path) VALUES ('STRASSE.png', 'A')"
    )
    connection.commit()
    connection.close()
    with pytest.raises(UnknownDatabaseSchema, match="duplicate_meme_identity"):
        SqliteMemeRepository(path).open(migrate=True)
    connection = sqlite3.connect(path)
    try:
        assert connection.execute("SELECT count(*) FROM memes").fetchone()[0] == 2
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
    finally:
        connection.close()


def test_offline_migration_rejects_duplicate_collection_without_data_loss(tmp_path):
    path = tmp_path / "legacy.db"
    database = MemeDB(path)
    database.create_collection("Straße")
    database.close()
    connection = sqlite3.connect(path)
    register_collation(connection)
    connection.execute("DROP INDEX idx_collections_identity")
    connection.execute("PRAGMA user_version=1")
    connection.execute("INSERT INTO collections(name) VALUES ('STRASSE')")
    connection.commit()
    connection.close()
    with pytest.raises(UnknownDatabaseSchema, match="duplicate_collection_identity"):
        SqliteMemeRepository(path).open(migrate=True)
    connection = sqlite3.connect(path)
    try:
        assert connection.execute("SELECT count(*) FROM collections").fetchone()[0] == 2
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
    finally:
        connection.close()


@pytest.mark.parametrize(
    "operation",
    [
        "add_meme",
        "delete_memes",
        "update_meme",
        "set_meme_tags",
        "add_tags_to_memes",
        "toggle_favorite",
        "create_collection",
        "mark_collection_derived",
        "add_to_collection",
        "add_memes_to_collection",
        "move_memes_to_collection",
        "remove_from_collection",
        "set_collection_members",
        "delete_all",
        "delete_collection",
        "rename_collection",
        "update_rel_path_prefix",
        "set_perceptual_hash",
        "reorder_memes",
        "reorder_collections",
        "reorder_collection_members",
        "apply_remote_metadata",
        "apply_remote_pull_metadata",
        "record_use",
        "remove_from_recent",
        "clear_recent",
    ],
)
def test_write_sites_rollback_after_statement(tmp_path, monkeypatch, operation):
    database = MemeDB(tmp_path / "store.db")
    first = database.add_meme("first.png", rel_path="old", tags=["tag"])
    second = database.add_meme("second.png")
    source = database.create_collection("source")
    target = database.create_collection("target")
    database.add_to_collection(first, source)
    database.record_use(first)
    conn = database._get_conn()
    before = tuple(conn.iterdump())

    class FailureAfterWrite:
        def execute(self, statement, *args):
            result = conn.execute(statement, *args)
            if statement.lstrip().upper().startswith(("INSERT ", "UPDATE ", "DELETE ")):
                raise RuntimeError("injected after write")
            return result

        def executemany(self, statement, args):
            conn.executemany(statement, args)
            raise RuntimeError("injected after write")

        def __getattr__(self, name):
            return getattr(conn, name)

    remote = {
        "collections": [{"name": "remote", "filenames": ["first.png"]}],
        "memes": [
            {"filename": "first.png", "sha256": "x", "name": "x", "file_size": 1}
        ],
    }
    calls = {
        "add_meme": lambda: database.add_meme("third.png"),
        "delete_memes": lambda: database.delete_memes([first]),
        "update_meme": lambda: database.update_meme(first, original_name="new"),
        "set_meme_tags": lambda: database.set_meme_tags(first, ["new"]),
        "add_tags_to_memes": lambda: database.add_tags_to_memes([first], ["new"]),
        "toggle_favorite": lambda: database.toggle_favorite(first),
        "create_collection": lambda: database.create_collection("new"),
        "mark_collection_derived": lambda: database.mark_collection_derived(source),
        "add_to_collection": lambda: database.add_to_collection(second, source),
        "add_memes_to_collection": lambda: database.add_memes_to_collection(
            [second], source
        ),
        "move_memes_to_collection": lambda: database.move_memes_to_collection(
            [first], [source], target
        ),
        "remove_from_collection": lambda: database.remove_from_collection(
            first, source
        ),
        "set_collection_members": lambda: database.set_collection_members(
            source, [second]
        ),
        "delete_all": database.delete_all,
        "delete_collection": lambda: database.delete_collection(source),
        "rename_collection": lambda: database.rename_collection(source, "new"),
        "update_rel_path_prefix": lambda: database.update_rel_path_prefix("old", "new"),
        "set_perceptual_hash": lambda: database.set_perceptual_hash(first, 123),
        "reorder_memes": lambda: database.reorder_memes([second, first]),
        "reorder_collections": lambda: database.reorder_collections([target, source]),
        "reorder_collection_members": lambda: database.reorder_collection_members(
            source, [first]
        ),
        "apply_remote_metadata": lambda: database.apply_remote_metadata(remote),
        "apply_remote_pull_metadata": lambda: database.apply_remote_pull_metadata(
            remote
        ),
        "record_use": lambda: database.record_use(second),
        "remove_from_recent": lambda: database.remove_from_recent(first),
        "clear_recent": database.clear_recent,
    }
    try:
        monkeypatch.setattr(database, "_get_conn", lambda: FailureAfterWrite())
        with pytest.raises(RuntimeError, match="injected after write"):
            calls[operation]()
        assert not conn.in_transaction
        assert tuple(conn.iterdump()) == before
    finally:
        database.close()
