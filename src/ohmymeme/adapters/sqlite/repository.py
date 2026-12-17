"""保持历史 OhMyMeme SQLite 格式的类型化查询适配器。"""

import hashlib
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ohmymeme.domain.paths import is_safe_dir, is_safe_filename
from ohmymeme.ports.library import LibraryQueryOptions

from .connection import configure, connect, register_collation, transaction
from .ownership import DatabaseLease
from .schema import (
    ANIMATION_COLUMNS,
    ANIMATION_TRIGGER,
    FINAL_COLUMNS,
    INDEXES,
    MEME_DESCRIPTIONS_SCHEMA,
    MIGRATIONS,
    PAGE_INDEX,
    SCHEMA,
    TABLES,
    UnknownDatabaseSchema,
)

_MIGRATION_ATTEMPTS = 5
_MIGRATION_RETRY_SECONDS = 0.05

# 库身份与 schema 指纹：迁移工具和运行期用它判断新旧，0 一律视为旧库
APPLICATION_ID = 0x4F4D4D31
SCHEMA_VERSION = 6
_V4_FINGERPRINT = "0f6376900a603a19c1d24bb94503f6df95e966fa9126f43bb0ea792e176d56ca"
_V5_FINGERPRINT = "7915a28b33eb2552bed1d1a8a0850de64076c57b8561ac19a732ee0544697fcb"
SCHEMA_FINGERPRINT = hashlib.sha256(
    ("\n".join((*SCHEMA, *INDEXES, ANIMATION_TRIGGER))).encode("utf-8")
).hexdigest()
_SCHEMA_FINGERPRINTS = {
    4: _V4_FINGERPRINT,
    5: _V5_FINGERPRINT,
    SCHEMA_VERSION: SCHEMA_FINGERPRINT,
}

_GALLERY_FLAGS = {
    "animated": "m.is_animated",
    "favorite": "EXISTS(SELECT 1 FROM favorites f WHERE f.meme_id = m.id)",
    "tagged": "EXISTS(SELECT 1 FROM meme_tags mt WHERE mt.meme_id = m.id)",
    "grouped": "EXISTS(SELECT 1 FROM meme_collections mc WHERE mc.meme_id = m.id)",
}
_GALLERY_SORTS = {
    "time": "m.created_at",
    "name": (
        "COALESCE(NULLIF(m.original_name, ''), m.filename) COLLATE PORTABLE_IDENTITY"
    ),
    "size": "m.file_size",
}
_GALLERY_DIRECTIONS = {"asc": "ASC", "desc": "DESC"}
_GALLERY_FORMAT = """CASE
    WHEN lower(m.filename) LIKE '%.gif' THEN 'gif'
    WHEN lower(m.filename) LIKE '%.webp' THEN 'webp'
    WHEN lower(m.filename) LIKE '%.png' THEN 'png'
    WHEN lower(m.filename) LIKE '%.jpg' OR lower(m.filename) LIKE '%.jpeg' THEN 'jpeg'
    ELSE 'other'
END"""


@dataclass(frozen=True, slots=True)
class SqliteMemeQuery:
    keyword: str = ""
    tags: tuple[str, ...] = ()
    collection_ids: tuple[int, ...] = ()
    favorite_only: bool = False
    uncategorized_only: bool = False
    offset: int = 0
    limit: int = 100
    include_favorite: bool = False
    recent_only: bool = False
    options: LibraryQueryOptions | None = None


@dataclass(frozen=True, slots=True)
class MemeRecord:
    id: int
    filename: str
    file_hash: str
    original_name: str
    width: int
    height: int
    file_size: int
    mime_type: str
    sort_order: int
    stego_of_hash: str | None
    from_stego: int
    perceptual_hash: str | None
    created_at: str
    updated_at: str
    rel_path: str
    favorited: bool | None = None
    is_animated: bool | None = None

    def legacy_row(self) -> dict[str, int | str | None]:
        row = {
            "id": self.id,
            "filename": self.filename,
            "file_hash": self.file_hash,
            "original_name": self.original_name,
            "width": self.width,
            "height": self.height,
            "file_size": self.file_size,
            "mime_type": self.mime_type,
            "sort_order": self.sort_order,
            "stego_of_hash": self.stego_of_hash,
            "from_stego": self.from_stego,
            "perceptual_hash": self.perceptual_hash,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "rel_path": self.rel_path,
        }
        if self.favorited is not None:
            row["favorited"] = int(self.favorited)
        if self.is_animated is not None:
            row["is_animated"] = int(self.is_animated)
        return row


class SqliteMemeRepository:
    """为每个线程持有连接，并在首次访问时完成兼容升级。"""

    def __init__(
        self,
        database_path: Path,
        connection_factory: Callable[..., sqlite3.Connection] = connect,
    ) -> None:
        self._database_path = database_path
        self._connection_factory = connection_factory
        self._local = threading.local()
        self._opened = False
        self._lease = DatabaseLease(database_path)
        self._connections = {}
        self._connections_lock = threading.RLock()
        self._owner = None

    def open(self, *, migrate: bool = False) -> None:
        self._database_path.parent.mkdir(parents=True, exist_ok=True)
        self._lease.acquire()
        try:
            self._owner = threading.current_thread()
            if (self._database_path.parent / ".migration-recovery.json").exists():
                raise UnknownDatabaseSchema("migration_recovery_required")
            self._open_locked(migrate)
        except BaseException:
            self.close()
            raise

    def _open_locked(self, migrate: bool) -> None:
        connection = self.connection()
        tables, legacy, incremental = self._read_database_format(connection)
        if legacy and not migrate:
            raise UnknownDatabaseSchema("database requires offline migration")
        for attempt in range(_MIGRATION_ATTEMPTS):
            try:
                configure(connection)
                if migrate or not tables or incremental:
                    self._upgrade(connection)
                else:
                    connection.execute(PAGE_INDEX)
                    connection.execute(ANIMATION_TRIGGER)
                    self._ensure_meme_descriptions(connection)
                self._opened = True
                return
            except sqlite3.OperationalError as error:
                connection.rollback()
                if not self._is_locked(error) or attempt == _MIGRATION_ATTEMPTS - 1:
                    raise
                time.sleep(_MIGRATION_RETRY_SECONDS * (attempt + 1))
            except sqlite3.Error:
                connection.rollback()
                raise

    def _read_database_format(self, connection: sqlite3.Connection):
        # 先排除未知表、较新版本和其他应用的数据库。
        self._assert_known_tables(connection)
        self._assert_supported_version(connection)
        tables = self._table_names(connection)
        application_id = int(connection.execute("PRAGMA application_id").fetchone()[0])
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if application_id not in (0, APPLICATION_ID):
            raise UnknownDatabaseSchema("database application identity mismatch")
        if not tables and version:
            raise UnknownDatabaseSchema("empty database has unexpected identity")
        incremental = application_id == APPLICATION_ID and version == 4
        # 已标记的发行库及备份候选均先核验列集和指纹，再写入。
        if incremental or version in (5, SCHEMA_VERSION):
            if application_id != APPLICATION_ID:
                raise UnknownDatabaseSchema("database application identity mismatch")
            self._verify_schema(connection, version)
            self._verify_fingerprint(connection, _SCHEMA_FINGERPRINTS[version])
            self._verify_portable_paths(connection)
        legacy = bool(tables) and (
            application_id != APPLICATION_ID or version not in (4, SCHEMA_VERSION)
        )
        return tables, legacy, incremental

    def needs_legacy_migration(self) -> bool:
        """只读识别受支持的旧库，调用方负责数据库租约。"""
        if (self._database_path.parent / ".migration-recovery.json").exists():
            raise UnknownDatabaseSchema("migration_recovery_required")
        if not self._database_path.exists():
            return False
        connection = sqlite3.connect(
            self._database_path.resolve().as_uri() + "?mode=ro", uri=True
        )
        try:
            register_collation(connection)
            _, legacy, _ = self._read_database_format(connection)
            if legacy:
                self._verify_legacy_columns(connection)
            return legacy
        finally:
            connection.close()

    def _verify_legacy_columns(self, connection: sqlite3.Connection) -> None:
        # 旧库至少有图库表，已有表只能缺少历史升级会补出的列。
        tables = self._table_names(connection)
        if "memes" not in tables:
            raise UnknownDatabaseSchema("legacy database has no memes table")
        for table in tables - {"meme_descriptions"}:
            expected = FINAL_COLUMNS[table]
            optional = {column for owner, column, _ in MIGRATIONS if owner == table}
            columns = {
                row[1] for row in connection.execute(f"PRAGMA table_info({table})")
            }
            if not expected - optional <= columns <= expected:
                raise UnknownDatabaseSchema(f"unknown legacy database columns: {table}")

    def connection(self) -> sqlite3.Connection:
        with self._connections_lock:
            connection = getattr(self._local, "connection", None)
            if connection is None:
                if self._owner is None:
                    raise RuntimeError("database_not_open")
                connection = self._connection_factory(str(self._database_path))
                connection.row_factory = sqlite3.Row
                try:
                    register_collation(connection)
                    if self._opened:
                        configure(connection)
                except BaseException:
                    connection.close()
                    raise
                self._local.connection = connection
                self._connections[threading.current_thread()] = connection
            return connection

    def close(self) -> None:
        with self._connections_lock:
            current = threading.current_thread()
            if self._owner is None:
                return
            if current is not self._owner:
                connection = self._connections.get(current)
                if connection is not None:
                    if connection.in_transaction:
                        raise RuntimeError("database_connection_active")
                    connection.close()
                    self._connections.pop(current)
                    self._local.connection = None
                return
            if any(
                thread is not current and thread.is_alive()
                for thread in self._connections
            ):
                raise RuntimeError("database_connections_not_drained")
            if any(
                connection.in_transaction for connection in self._connections.values()
            ):
                raise RuntimeError("database_connection_active")
            for thread, connection in list(self._connections.items()):
                if thread is not current:
                    connection.close()
                    del self._connections[thread]
            connection = self._connections.get(current)
            if connection is not None:
                if self._opened:
                    connection.execute("PRAGMA journal_size_limit=0")
                    result = connection.execute(
                        "PRAGMA wal_checkpoint(TRUNCATE)"
                    ).fetchone()
                    if result is not None and result[0]:
                        raise RuntimeError("database_checkpoint_busy")
                connection.close()
                self._connections.pop(current)
                self._local.connection = None
            self._opened = False
            self._owner = None
            self._lease.release()

    def search(self, query: SqliteMemeQuery) -> tuple[MemeRecord, ...]:
        return tuple(
            self._record(row, query.include_favorite) for row in self.search_rows(query)
        )

    def search_rows(self, query: SqliteMemeQuery):
        # 最近使用的兼容接口仍返回原始列及其 SQLite 值。
        where, parameters = self._where(query)
        fields = "m.*"
        if query.include_favorite:
            fields += f", {_GALLERY_FLAGS['favorite']} AS favorited"
        source = self._query_source(query)
        order = self._order(query, parameters)
        statement = (
            f"SELECT {fields} FROM {source} WHERE {' AND '.join(where)} "
            f"ORDER BY {order} LIMIT ? OFFSET ?"
        )
        parameters.extend((query.limit, query.offset))
        return self.connection().execute(statement, parameters)

    def count(self, query: SqliteMemeQuery) -> int:
        where, parameters = self._where(query)
        source = self._query_source(query)
        statement = f"SELECT COUNT(*) FROM {source} WHERE " + " AND ".join(where)
        row = self.connection().execute(statement, parameters).fetchone()
        return int(row[0]) if row is not None else 0

    @staticmethod
    def _query_source(query):
        # 最近使用在列表和计数中使用相同的关联。
        if query.recent_only:
            return "memes m JOIN recent_uses r ON r.meme_id = m.id"
        return "memes m"

    @staticmethod
    def _order(query, parameters):
        # 优先项依次生效，参数顺序与 SQL 中的占位符一致。
        if query.recent_only:
            return "r.used_at DESC, r.meme_id DESC"

        fields = []
        options = query.options
        if options is not None:
            for field, value in options.priorities:
                flag = _GALLERY_FLAGS[field]
                if field == "animated":
                    fields.append(
                        f"CASE WHEN {flag} IS NULL THEN 2 "
                        f"WHEN {flag} = ? THEN 0 ELSE 1 END"
                    )
                else:
                    fields.append(f"({flag} = ?) DESC")
                parameters.append(int(value))
            if options.mode != "custom":
                column = _GALLERY_SORTS[options.mode]
                direction = _GALLERY_DIRECTIONS[options.direction]
                return ", ".join([*fields, f"{column} {direction}", "m.id ASC"])

        if query.collection_ids:
            fields.append(
                "(SELECT mc.sort_order FROM meme_collections mc "
                "WHERE mc.meme_id = m.id AND mc.collection_id = ?) ASC"
            )
            parameters.append(query.collection_ids[0])
        else:
            fields.append("m.sort_order ASC")
        return ", ".join([*fields, "m.updated_at DESC", "m.id ASC"])

    def _upgrade(self, connection: sqlite3.Connection) -> None:
        with transaction(connection):
            for statement in SCHEMA:
                connection.execute(statement)
            for table, column, definition in MIGRATIONS:
                added = self._add_column(connection, table, column, definition)
                if added and column == "source_mask":
                    self._backfill_sources(connection)
            self._verify_portable_paths(connection)
            self._verify_identity_conflicts(connection)
            for statement in INDEXES:
                connection.execute(statement)
            self._verify_schema(connection)
            connection.execute(PAGE_INDEX)
            connection.execute(ANIMATION_TRIGGER)
            self._ensure_meme_descriptions(connection)
            self._stamp_schema(connection)

    @staticmethod
    def _ensure_meme_descriptions(connection: sqlite3.Connection) -> None:
        # 旧 v6 库仅补建空描述表，现有数据随 SQLite 整库备份。
        connection.execute(
            MEME_DESCRIPTIONS_SCHEMA.replace(
                "CREATE TABLE", "CREATE TABLE IF NOT EXISTS", 1
            )
        )

    @staticmethod
    def _backfill_sources(connection):
        # 旧关系默认显式，仅从根可达且与物理路径一致的成员标记为磁盘来源。
        connection.execute("""WITH RECURSIVE paths(id, directory) AS (
                SELECT id, name FROM collections WHERE parent_id IS NULL
                UNION ALL
                SELECT c.id, p.directory || '/' || c.name
                FROM collections c JOIN paths p ON p.id=c.parent_id
            )
            UPDATE meme_collections SET source_mask=1
            WHERE (meme_id, collection_id) IN (
                SELECT m.id, p.id FROM paths p
                JOIN memes m ON m.rel_path=p.directory COLLATE PORTABLE_IDENTITY
            )""")

    @staticmethod
    def reset_restored_events(connection: sqlite3.Connection) -> None:
        """恢复备份后作废旧投递租约，保留确认记录与事件身份。"""
        with transaction(connection):
            connection.execute(
                "UPDATE event_deliveries SET state='pending',token=NULL,deadline=NULL "
                "WHERE state!='acked'"
            )
            connection.execute(
                "UPDATE operation_receipts SET state='interrupted_pending' "
                "WHERE kind LIKE 'sync.%' AND state='running'"
            )

    @staticmethod
    def _verify_identity_conflicts(connection: sqlite3.Connection) -> None:
        duplicate = connection.execute(
            "SELECT 1 FROM memes GROUP BY filename COLLATE PORTABLE_IDENTITY, "
            "rel_path COLLATE PORTABLE_IDENTITY HAVING COUNT(*) > 1 LIMIT 1"
        ).fetchone()
        if duplicate:
            raise UnknownDatabaseSchema("duplicate_meme_identity")
        duplicate = connection.execute(
            "SELECT 1 FROM collections GROUP BY name COLLATE PORTABLE_IDENTITY, "
            "parent_id HAVING COUNT(*) > 1 LIMIT 1"
        ).fetchone()
        if duplicate:
            raise UnknownDatabaseSchema("duplicate_collection_identity")

    @staticmethod
    def _verify_portable_paths(connection: sqlite3.Connection) -> None:
        for row in connection.execute("SELECT id, filename, rel_path FROM memes"):
            if not is_safe_filename(row[1]) or not is_safe_dir(row[2]):
                raise UnknownDatabaseSchema(f"nonportable_meme_path: {row[0]}")
        for row in connection.execute("SELECT id, name FROM collections"):
            if not is_safe_filename(row[1]):
                raise UnknownDatabaseSchema(f"nonportable_collection_name: {row[0]}")

    @staticmethod
    def _assert_supported_version(connection: sqlite3.Connection) -> None:
        # 新代码只认自己或更旧的版本；更新的库必须交给迁移工具或更新版本客户端
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if version > SCHEMA_VERSION:
            raise UnknownDatabaseSchema(
                f"database schema version {version} is newer than {SCHEMA_VERSION}"
            )

    @staticmethod
    def _stamp_schema(connection: sqlite3.Connection) -> None:
        # 版本号只做快速路径，指纹才是迁移与恢复的主判据
        connection.execute(f"PRAGMA application_id={APPLICATION_ID}")
        connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        connection.execute(
            "INSERT INTO schema_meta(key, value) VALUES('fingerprint', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (SCHEMA_FINGERPRINT,),
        )

    @staticmethod
    def _is_locked(error: sqlite3.OperationalError) -> bool:
        return "locked" in str(error).lower()

    @staticmethod
    def _add_column(
        connection: sqlite3.Connection, table: str, column: str, definition: str
    ) -> bool:
        try:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            return True
        except sqlite3.OperationalError as error:
            if "duplicate column name" not in str(error).lower():
                raise
            return False

    def _assert_known_tables(self, connection: sqlite3.Connection) -> None:
        unknown = self._table_names(connection) - TABLES - {"meme_descriptions"}
        if unknown:
            raise UnknownDatabaseSchema(f"unknown database tables: {sorted(unknown)}")
        row = connection.execute(
            "SELECT sql FROM sqlite_schema "
            "WHERE name='meme_descriptions' COLLATE NOCASE"
        ).fetchone()
        if row is not None and row[0] != MEME_DESCRIPTIONS_SCHEMA:
            raise UnknownDatabaseSchema("invalid meme_descriptions schema")

    @staticmethod
    def _verify_fingerprint(connection, expected):
        # 已发布版本的指纹不能通过重写版本号补齐。
        row = connection.execute(
            "SELECT value FROM schema_meta WHERE key='fingerprint'"
        ).fetchone()
        if row is None or row[0] != expected:
            raise UnknownDatabaseSchema("database schema fingerprint mismatch")

    def _verify_schema(
        self, connection: sqlite3.Connection, version=SCHEMA_VERSION
    ) -> None:
        tables = self._table_names(connection)
        if version == SCHEMA_VERSION:
            tables = tables - {"meme_descriptions"}
        if tables != TABLES:
            raise UnknownDatabaseSchema(
                "database table set does not match final schema"
            )
        for table, expected in FINAL_COLUMNS.items():
            if version == 4 and table == "memes":
                expected = expected - {column for _, column, _ in ANIMATION_COLUMNS}
            if version in (4, 5) and table == "meme_collections":
                expected = expected - {"source_mask"}
            columns = frozenset(
                row[1] for row in connection.execute(f"PRAGMA table_info({table})")
            )
            if columns != expected:
                raise UnknownDatabaseSchema(
                    f"columns do not match final schema: {table}"
                )
        if tuple(connection.execute("PRAGMA foreign_key_check")):
            raise UnknownDatabaseSchema("foreign key corruption detected")

    @staticmethod
    def _table_names(connection: sqlite3.Connection) -> frozenset[str]:
        statement = (
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'"
        )
        return frozenset(row[0] for row in connection.execute(statement))

    @staticmethod
    def _record(row: sqlite3.Row, include_favorite: bool = False) -> MemeRecord:
        return MemeRecord(
            int(row["id"]),
            str(row["filename"]),
            str(row["file_hash"]),
            str(row["original_name"]),
            int(row["width"]),
            int(row["height"]),
            int(row["file_size"]),
            str(row["mime_type"]),
            int(row["sort_order"]),
            row["stego_of_hash"],
            int(row["from_stego"]),
            row["perceptual_hash"],
            str(row["created_at"]),
            str(row["updated_at"]),
            str(row["rel_path"]),
            bool(row["favorited"]) if include_favorite else None,
            None if row["is_animated"] is None else bool(row["is_animated"]),
        )

    @staticmethod
    def _where(query: SqliteMemeQuery) -> tuple[list[str], list[int | str]]:
        # 浏览与计数使用同样的搜索、作用域和图库筛选交集。
        where = ["COALESCE(m.stego_of_hash, '') = ''"]
        parameters: list[int | str] = []
        if query.keyword:
            where.append(
                "(m.filename LIKE ? OR m.original_name LIKE ? OR "
                "m.id IN (SELECT meme_id FROM meme_descriptions "
                "WHERE description LIKE ?) OR "
                "m.id IN (SELECT mt.meme_id FROM meme_tags mt "
                "JOIN tags t ON t.id = mt.tag_id WHERE t.name LIKE ?))"
            )
            keyword = f"%{query.keyword}%"
            parameters.extend((keyword, keyword, keyword, keyword))
        if query.tags:
            placeholders = ",".join("?" for _ in query.tags)
            where.append(
                "m.id IN (SELECT mt.meme_id FROM meme_tags mt "
                f"JOIN tags t ON t.id = mt.tag_id WHERE t.name IN ({placeholders}) "
                "GROUP BY mt.meme_id HAVING COUNT(DISTINCT t.id) = ?)"
            )
            parameters.extend(query.tags)
            parameters.append(len(query.tags))
        if query.collection_ids:
            placeholders = ",".join("?" for _ in query.collection_ids)
            where.append(
                "m.id IN (SELECT meme_id FROM meme_collections "
                f"WHERE collection_id IN ({placeholders}))"
            )
            parameters.extend(query.collection_ids)
        if query.favorite_only:
            where.append("m.id IN (SELECT meme_id FROM favorites)")
        if query.uncategorized_only:
            where.append(f"NOT {_GALLERY_FLAGS['grouped']}")
        if (options := query.options) is not None:
            for field in ("animated", "favorite", "tagged"):
                value = getattr(options, field)
                if value is not None:
                    where.append(f"{_GALLERY_FLAGS[field]} = ?")
                    parameters.append(int(value))
            if options.formats:
                placeholders = ",".join("?" for _ in options.formats)
                where.append(f"{_GALLERY_FORMAT} IN ({placeholders})")
                parameters.extend(options.formats)
        return where, parameters
