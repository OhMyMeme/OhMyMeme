"""SQLite 最终模式和历史列升级定义。"""

import sqlite3

ANIMATION_COLUMNS = (
    ("memes", "is_animated", "INTEGER CHECK (is_animated IN (0, 1))"),
    ("memes", "animation_file_version", "TEXT"),
)
ANIMATION_TRIGGER = """CREATE TRIGGER IF NOT EXISTS invalidate_meme_animation
    AFTER UPDATE OF file_hash ON memes WHEN OLD.file_hash IS NOT NEW.file_hash
    BEGIN
        UPDATE memes SET is_animated=NULL, animation_file_version=NULL WHERE id=NEW.id;
    END"""

# v6 的本机扩展表有独立结构校验，既有图库的核心指纹保持有效。
MEME_DESCRIPTIONS_SCHEMA = """CREATE TABLE meme_descriptions (
    meme_id INTEGER PRIMARY KEY REFERENCES memes(id) ON DELETE CASCADE,
    description TEXT NOT NULL
)"""


class UnknownDatabaseSchema(sqlite3.DatabaseError):
    """持久化格式不属于当前或支持的历史数据库。"""


TABLES = frozenset(
    {
        "memes",
        "tags",
        "meme_tags",
        "collections",
        "meme_collections",
        "favorites",
        "recent_uses",
        "schema_meta",
        "event_outbox",
        "event_deliveries",
        "operation_receipts",
        "plugin_trigger_state",
    }
)
FINAL_COLUMNS = {
    "memes": frozenset(
        {
            "id",
            "filename",
            "file_hash",
            "original_name",
            "width",
            "height",
            "file_size",
            "mime_type",
            "sort_order",
            "stego_of_hash",
            "from_stego",
            "perceptual_hash",
            "rel_path",
            "created_at",
            "updated_at",
            "is_animated",
            "animation_file_version",
        }
    ),
    "tags": frozenset({"id", "name"}),
    "meme_tags": frozenset({"meme_id", "tag_id"}),
    "collections": frozenset({"id", "name", "parent_id", "sort_order", "derived"}),
    "meme_collections": frozenset(
        {"meme_id", "collection_id", "sort_order", "source_mask"}
    ),
    "favorites": frozenset({"meme_id", "added_at"}),
    "recent_uses": frozenset({"meme_id", "used_at"}),
    "schema_meta": frozenset({"key", "value"}),
    "event_outbox": frozenset(
        {
            "seq",
            "event_id",
            "topic",
            "occurred_at",
            "payload",
            "operation_id",
            "state",
        }
    ),
    "event_deliveries": frozenset(
        {
            "event_id",
            "plugin_id",
            "state",
            "token",
            "deadline",
            "attempts",
            "acked_token",
        }
    ),
    "operation_receipts": frozenset({"operation_id", "kind", "state"}),
    "plugin_trigger_state": frozenset(
        {
            "plugin_id",
            "trigger_id",
            "kind",
            "action",
            "topic",
            "interval_seconds",
            "next_due",
            "failures",
            "disabled",
        }
    ),
}
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS memes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        filename TEXT NOT NULL,
        file_hash TEXT NOT NULL DEFAULT '',
        original_name TEXT NOT NULL DEFAULT '',
        width INTEGER DEFAULT 0, height INTEGER DEFAULT 0, file_size INTEGER DEFAULT 0,
        mime_type TEXT DEFAULT 'image/png', sort_order INTEGER DEFAULT 0,
        stego_of_hash TEXT DEFAULT NULL, from_stego INTEGER DEFAULT 0,
        perceptual_hash TEXT DEFAULT NULL,
        rel_path TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        is_animated INTEGER CHECK (is_animated IN (0, 1)),
        animation_file_version TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS tags (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE
    )""",
    """CREATE TABLE IF NOT EXISTS meme_tags (
        meme_id INTEGER NOT NULL REFERENCES memes(id) ON DELETE CASCADE,
        tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
        PRIMARY KEY (meme_id, tag_id)
    )""",
    """CREATE TABLE IF NOT EXISTS collections (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL COLLATE NOCASE,
        parent_id INTEGER DEFAULT NULL REFERENCES collections(id) ON DELETE CASCADE,
        sort_order INTEGER DEFAULT 0, derived INTEGER DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS meme_collections (
        meme_id INTEGER NOT NULL REFERENCES memes(id) ON DELETE CASCADE,
        collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
        sort_order INTEGER DEFAULT 0,
        source_mask INTEGER NOT NULL DEFAULT 2 CHECK (source_mask IN (1,2,3)),
        PRIMARY KEY (meme_id, collection_id)
    )""",
    """CREATE TABLE IF NOT EXISTS favorites (
        meme_id INTEGER PRIMARY KEY REFERENCES memes(id) ON DELETE CASCADE,
        added_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
    )""",
    """CREATE TABLE IF NOT EXISTS recent_uses (
        meme_id INTEGER NOT NULL REFERENCES memes(id) ON DELETE CASCADE,
        used_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        PRIMARY KEY (meme_id)
    )""",
    """CREATE TABLE IF NOT EXISTS schema_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS event_outbox (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL UNIQUE,
        topic TEXT NOT NULL, occurred_at REAL NOT NULL, payload TEXT NOT NULL,
        operation_id TEXT NOT NULL, state TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS event_deliveries (
        event_id TEXT NOT NULL REFERENCES event_outbox(event_id) ON DELETE CASCADE,
        plugin_id TEXT NOT NULL, state TEXT NOT NULL, token TEXT, deadline REAL,
        attempts INTEGER NOT NULL DEFAULT 0, acked_token TEXT,
        PRIMARY KEY(event_id, plugin_id)
    )""",
    """CREATE TABLE IF NOT EXISTS operation_receipts (
        operation_id TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS plugin_trigger_state (
        plugin_id TEXT NOT NULL, trigger_id TEXT NOT NULL, kind TEXT NOT NULL,
        action TEXT NOT NULL, topic TEXT, interval_seconds INTEGER,
        next_due REAL, failures INTEGER NOT NULL DEFAULT 0,
        disabled INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(plugin_id, trigger_id)
    )""",
)
MIGRATIONS = (
    ("memes", "sort_order", "INTEGER DEFAULT 0"),
    ("memes", "stego_of_hash", "TEXT DEFAULT NULL"),
    ("memes", "from_stego", "INTEGER DEFAULT 0"),
    ("memes", "perceptual_hash", "TEXT DEFAULT NULL"),
    ("memes", "rel_path", "TEXT NOT NULL DEFAULT ''"),
    (
        "collections",
        "parent_id",
        "INTEGER DEFAULT NULL REFERENCES collections(id) ON DELETE CASCADE",
    ),
    ("collections", "sort_order", "INTEGER DEFAULT 0"),
    ("collections", "derived", "INTEGER DEFAULT 0"),
    ("meme_collections", "sort_order", "INTEGER DEFAULT 0"),
    *ANIMATION_COLUMNS,
    (
        "meme_collections",
        "source_mask",
        "INTEGER NOT NULL DEFAULT 2 CHECK (source_mask IN (1,2,3))",
    ),
)
INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_memes_hash ON memes(file_hash)",
    "CREATE INDEX IF NOT EXISTS idx_memes_name ON memes(filename)",
    "CREATE INDEX IF NOT EXISTS idx_recent_uses_at ON recent_uses(used_at)",
    "CREATE INDEX IF NOT EXISTS idx_memes_stego ON memes(stego_of_hash)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_memes_identity "
    "ON memes(filename COLLATE PORTABLE_IDENTITY, rel_path COLLATE PORTABLE_IDENTITY)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_collections_identity "
    "ON collections(name COLLATE PORTABLE_IDENTITY, COALESCE(parent_id, -1))",
    "CREATE INDEX IF NOT EXISTS idx_event_delivery_pending "
    "ON event_deliveries(plugin_id, state)",
    "CREATE INDEX IF NOT EXISTS idx_event_outbox_operation "
    "ON event_outbox(operation_id)",
)

# 分页索引可以补建，v4 的持久化指纹不包含它。
PAGE_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_memes_page "
    "ON memes(sort_order ASC, updated_at DESC, id ASC) "
    "WHERE COALESCE(stego_of_hash, '') = ''"
)
