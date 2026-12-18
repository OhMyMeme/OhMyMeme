"""SQLite元数据管理 - 零依赖"""

import json
import sqlite3
import threading
from contextlib import contextmanager
from functools import lru_cache
from os.path import splitext
from pathlib import Path
from typing import List, Optional, Set, Tuple

from ohmymeme.domain.collation import identity_key, natural_key
from ohmymeme.domain.paths import collection_rel_path, is_safe_dir, is_safe_filename

from .connection import register_collation, transaction
from .repository import SqliteMemeQuery, SqliteMemeRepository

_lazy_pinyin = None

# 备份恢复候选库预校验所需的表与列（backup.prepare_restore_source 使用）
_RESTORE_REQUIRED_TABLES = (
    "memes",
    "tags",
    "meme_tags",
    "collections",
    "meme_collections",
    "favorites",
    "recent_uses",
)
# 恢复候选库必需的外键定义：(子表列, 父表, 父表列, ON DELETE 行为)，
# 缺失会导致恢复后级联删除失效、产生孤儿记录
_RESTORE_REQUIRED_FOREIGN_KEYS = {
    "meme_tags": {
        ("meme_id", "memes", "id", "CASCADE"),
        ("tag_id", "tags", "id", "CASCADE"),
    },
    "meme_collections": {
        ("meme_id", "memes", "id", "CASCADE"),
        ("collection_id", "collections", "id", "CASCADE"),
    },
    "favorites": {("meme_id", "memes", "id", "CASCADE")},
    "recent_uses": {("meme_id", "memes", "id", "CASCADE")},
    "collections": {("parent_id", "collections", "id", "CASCADE")},
}
_RESTORE_REQUIRED_COLUMNS = {
    "memes": {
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
    },
    "tags": {"id", "name"},
    "meme_tags": {"meme_id", "tag_id"},
    "collections": {"id", "name", "parent_id", "sort_order", "derived"},
    "meme_collections": {"meme_id", "collection_id", "sort_order", "source_mask"},
    "favorites": {"meme_id", "added_at"},
    "recent_uses": {"meme_id", "used_at"},
}


def _pinyin_parts(text):
    # 惰性解析 pypinyin，缺失时按原串返回，保持与历史排序一致的降级
    global _lazy_pinyin
    if _lazy_pinyin is None:
        try:
            from pypinyin import lazy_pinyin as _lp

            _lazy_pinyin = _lp
        except Exception:
            _lazy_pinyin = False
    if _lazy_pinyin:
        return _lazy_pinyin(text)
    return [text]


# 名称自然排序键：数字段按整数（1,2,10），其余段按拼音（pypinyin 缺失时退回原串小写）
@lru_cache(maxsize=20_000)
def _name_sort_key(name):
    return natural_key(name, _pinyin_parts)


class MemeDB:
    """SQLite元数据存储，线程安全"""

    def __init__(self, db_path: Path):
        self._db_path = db_path
        self._local = threading.local()
        self._lock = threading.Lock()
        self._adapter = SqliteMemeRepository(self._db_path)
        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        return self._adapter.connection()

    @contextmanager
    def _write_transaction(self):
        """当前线程连接的写事务：正常提交，异常回滚后重抛"""
        with transaction(self._get_conn()) as conn:
            previous = getattr(self._local, "write_connection", None)
            self._local.write_connection = conn
            try:
                yield conn
            finally:
                self._local.write_connection = previous

    @contextmanager
    def write_unit(self):
        """同一连接和写锁内组合元数据与事件写入。"""
        if getattr(self._local, "write_connection", None) is not None:
            raise RuntimeError("nested_write_unit")
        with self._lock, self._write_transaction() as conn:
            yield conn

    def add_meme_in_unit(self, conn, **values):
        """在已持有的写事务中添加表情，不再次取得写锁。"""
        if (
            conn is not getattr(self._local, "write_connection", None)
            or not conn.in_transaction
        ):
            raise ValueError("active_write_unit_required")
        filename = values["filename"]
        rel_path = values.get("rel_path", "") or ""
        if not is_safe_filename(filename) or not is_safe_dir(rel_path):
            raise ValueError("nonportable_meme_path")
        perceptual_hash = values.get("perceptual_hash")
        ph_hex = (
            hex(perceptual_hash)
            if perceptual_hash
            else ("0" if perceptual_hash == 0 else None)
        )
        cur = conn.execute(
            """INSERT INTO memes
               (filename, file_hash, width, height, file_size, mime_type,
                 original_name, stego_of_hash, from_stego, perceptual_hash, rel_path,
                 is_animated, animation_file_version)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                filename,
                values.get("file_hash", ""),
                values.get("width", 0),
                values.get("height", 0),
                values.get("file_size", 0),
                values.get("mime_type", "image/png"),
                values.get("original_name", ""),
                values.get("stego_of_hash"),
                values.get("from_stego", 0),
                ph_hex,
                rel_path,
                values.get("is_animated"),
                values.get("animation_file_version"),
            ),
        )
        meme_id = cur.lastrowid
        if values.get("tags"):
            self._set_tags(conn, meme_id, values["tags"])
        return meme_id

    def _migrate(self, conn: sqlite3.Connection):
        """对给定连接补齐 schema 与迁移列（候选备份库与恢复后的活动库共用）"""
        self._adapter._upgrade(conn)

    def _init_db(self):
        self._adapter.open()

    def close(self):
        self._adapter.close()

    def animation_rows(self, after_id, limit, *, known):
        # 按主键游标遍历，跳过本轮无法读取的记录也能继续处理后续条目。
        state = "IS NOT NULL" if known else "IS NULL"
        return (
            self._get_conn()
            .execute(
                "SELECT id, filename, rel_path, file_hash, animation_file_version "
                f"FROM memes WHERE id>? AND is_animated {state} ORDER BY id LIMIT ?",
                (after_id, limit),
            )
            .fetchall()
        )

    def unknown_animation_count(self):
        # SQLite 内计数，轮询状态时无需打开图片。
        return (
            self._get_conn()
            .execute("SELECT COUNT(*) FROM memes WHERE is_animated IS NULL")
            .fetchone()[0]
        )

    def save_animation_rows(self, rows):
        # 仅更新仍对应同一图片版本的未知记录，不改排序时间和其它元数据。
        with self.write_unit() as conn:
            cursor = conn.executemany(
                "UPDATE memes SET is_animated=?, animation_file_version=? "
                "WHERE id=? AND file_hash=? AND filename=? AND rel_path=? "
                "AND is_animated IS NULL",
                rows,
            )
            return cursor.rowcount

    def invalidate_animation_rows(self, rows=None):
        # 重扫按已核验的版本失效，切换存储根则撤销全部旧结果。
        with self.write_unit() as conn:
            statement = "UPDATE memes SET is_animated=NULL, animation_file_version=NULL"
            if rows is None:
                cursor = conn.execute(statement + " WHERE is_animated IS NOT NULL")
            else:
                cursor = conn.executemany(
                    statement + " WHERE id=? AND animation_file_version IS ?", rows
                )
            return cursor.rowcount

    def backup_to(self, path: str):
        """WAL 一致快照：经 sqlite backup API 把当前库导出到目标文件"""
        with self._lock:
            dest = sqlite3.connect(path)
            try:
                self._get_conn().backup(dest)
                dest.commit()
            finally:
                dest.close()

    def has_any_data(self) -> bool:
        """是否存在任何业务数据（memes/分组/标签/收藏，含 stego 载体行）

        供备份恢复的空库判定。
        """
        conn = self._get_conn()
        for tbl in ("memes", "collections", "tags", "favorites"):
            if conn.execute(f"SELECT 1 FROM {tbl} LIMIT 1").fetchone():
                return True
        return False

    def prepare_restore_source(self, path: str):
        """候选备份库预校验：integrity_check + 全部表/必需列存在性 + 隔离连接上
        预迁移 + 孤儿外键检查。

        在 staging 文件的独立连接上操作，不触碰活动库；失败抛 ValueError。
        """
        conn = sqlite3.connect(path)
        register_collation(conn)
        # Row 按列名取值：foreign_key_list 的 on_delete 列序存在版本歧义
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            if not row or row[0] != "ok":
                raise ValueError(f"integrity_check: {row[0] if row else 'unknown'}")
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            missing_tables = [t for t in _RESTORE_REQUIRED_TABLES if t not in tables]
            if missing_tables:
                raise ValueError("缺少必需的数据表: " + ", ".join(missing_tables))
            conn.close()
            candidate = SqliteMemeRepository(Path(path))
            try:
                candidate.open(migrate=True)
            finally:
                candidate.close()
            conn = sqlite3.connect(path)
            register_collation(conn)
            conn.row_factory = sqlite3.Row
            for tbl, cols in _RESTORE_REQUIRED_COLUMNS.items():
                have = {
                    r[1] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()
                }
                missing_cols = cols - have
                if missing_cols:
                    raise ValueError(
                        f"表 {tbl} 缺少必需列: " + ", ".join(sorted(missing_cols))
                    )
            # 外键定义必须存在且带 ON DELETE CASCADE（缺失则级联删除失效）
            for tbl, required in _RESTORE_REQUIRED_FOREIGN_KEYS.items():
                actual = set()
                for r in conn.execute(f"PRAGMA foreign_key_list({tbl})").fetchall():
                    parent = r["table"]
                    col_from = r["from"]
                    col_to = r["to"]
                    on_delete = r["on_delete"]
                    if col_to is None:  # 隐式引用父表主键
                        pk = [
                            c[1]
                            for c in conn.execute(
                                f"PRAGMA table_info({parent})"
                            ).fetchall()
                            if c[5] > 0
                        ]
                        col_to = pk[0] if pk else None
                    actual.add((col_from, parent, col_to, on_delete))
                missing_fks = required - actual
                if missing_fks:
                    raise ValueError(f"表 {tbl} 缺少必需的外键定义")
            fk_issues = conn.execute("PRAGMA foreign_key_check").fetchall()
            if fk_issues:
                raise ValueError(f"存在 {len(fk_issues)} 条孤儿外键记录")
            SqliteMemeRepository.reset_restored_events(conn)
        finally:
            conn.close()

    def restore_from(self, path: str):
        """用备份库原子替换当前库内容（backup API，绕过 SQL 层），并补齐旧版本缺失列

        获取 _lock 后、替换前复查空库：所有 MemeDB 写入（含未走 _IMPORT_LOCK 的
        rescan）都在同一把锁上串行，检查与替换因此原子，绕过前置检查的竞态窗口
        不可能得手；非空时抛 ValueError 交由 restore_backup 回滚缓存文件。
        """
        with self._lock:
            if self.has_any_data():
                raise ValueError("恢复期间检测到新数据写入，已中止")
            src = sqlite3.connect(path)
            try:
                src.backup(self._get_conn())
            finally:
                src.close()
            conn = self._get_conn()
            self._migrate(conn)
            conn.execute("PRAGMA journal_mode=WAL")

    # --- 增删改 ---

    def add_meme(
        self,
        filename: str,
        file_hash: str = "",
        width: int = 0,
        height: int = 0,
        file_size: int = 0,
        mime_type: str = "image/png",
        original_name: str = "",
        tags: List[str] = None,
        stego_of_hash: str = None,
        from_stego: int = 0,
        perceptual_hash: int = None,
        rel_path: str = "",
        is_animated: bool | None = None,
        animation_file_version: str | None = None,
    ) -> int:
        if not is_safe_filename(filename) or not is_safe_dir(rel_path or ""):
            raise ValueError("nonportable_meme_path")
        if getattr(self._local, "write_connection", None) is not None:
            raise RuntimeError("use_add_meme_in_unit")
        with self._lock, self._write_transaction() as conn:
            return self.add_meme_in_unit(
                conn,
                filename=filename,
                file_hash=file_hash,
                width=width,
                height=height,
                file_size=file_size,
                mime_type=mime_type,
                original_name=original_name,
                tags=tags,
                stego_of_hash=stego_of_hash,
                from_stego=from_stego,
                perceptual_hash=perceptual_hash,
                rel_path=rel_path,
                is_animated=is_animated,
                animation_file_version=animation_file_version,
            )

    def collection_tree_ids(self, directory):
        # 目录是归属真源，精确匹配路径段，分组名中的 % 和 _ 均为普通字符。
        prefix = identity_key(directory) + "/"
        for (rel,) in self._get_conn().execute("SELECT DISTINCT rel_path FROM memes"):
            if (identity_key(rel) + "/").startswith(prefix) and not (
                rel + "/"
            ).startswith(directory + "/"):
                raise RuntimeError("collection_changed")
        rows = self._get_conn().execute(
            "SELECT id FROM memes WHERE rel_path = ? OR instr(rel_path, ?) = 1 "
            "ORDER BY id",
            (directory, directory + "/"),
        )
        return [row[0] for row in rows]

    def deletion_scope(self, collection_id, directory, selected=None):
        # 按分组身份展开子树，同时纳入物理目录内和仅在树中引用的图片。
        groups = self.get_collections()
        if not directory or collection_rel_path(groups, collection_id) != directory:
            raise RuntimeError("collection_changed")
        conn = self._get_conn()
        scope = [collection_id]
        if selected is None:
            scope = [
                row[0]
                for row in conn.execute(
                    "WITH RECURSIVE tree(id) AS (SELECT ? UNION SELECT c.id "
                    "FROM collections c JOIN tree t ON c.parent_id=t.id) "
                    "SELECT id FROM tree ORDER BY id",
                    (collection_id,),
                )
            ]
            ids = set(self.collection_tree_ids(directory))
            for start in range(0, len(scope), 900):
                batch = scope[start : start + 900]
                marks = ",".join("?" for _ in batch)
                ids.update(
                    row[0]
                    for row in conn.execute(
                        "SELECT meme_id FROM meme_collections "
                        f"WHERE collection_id IN ({marks})",
                        batch,
                    )
                )
        else:
            ids = set(selected)
            if not ids or min(ids) <= 0:
                raise RuntimeError("collection_changed")
        entries = self.deletion_entries(sorted(ids))
        if len(entries) != len(ids) or (
            selected is not None
            and any(
                collection_id not in entry["refs"]
                or (
                    identity_key(entry["dir"]) == identity_key(directory)
                    and entry["dir"] != directory
                )
                for entry in entries
            )
        ):
            raise RuntimeError("collection_changed")
        involved = set(scope)
        for entry in entries:
            involved.update(entry["refs"])
        paths = {str(cid): collection_rel_path(groups, cid) for cid in sorted(involved)}
        return {"groups": scope, "paths": paths, "entries": entries}

    def deletion_entries(self, ids):
        # 分批读取物理身份与全部引用，用于提交复核和中断恢复。
        rows = self.get_by_ids(ids)
        refs = {mid: [] for mid in ids}
        for start in range(0, len(ids), 900):
            batch = ids[start : start + 900]
            marks = ",".join("?" for _ in batch)
            for mid, cid in self._get_conn().execute(
                "SELECT meme_id, collection_id FROM meme_collections "
                f"WHERE meme_id IN ({marks}) ORDER BY collection_id",
                batch,
            ):
                refs[mid].append(cid)
        return [
            {
                "id": mid,
                "filename": rows[mid]["filename"],
                "dir": rows[mid]["rel_path"],
                "file_hash": rows[mid]["file_hash"],
                "refs": refs[mid],
            }
            for mid in ids
            if mid in rows
        ]

    def delete_collection_tree(
        self, collection_id, directory, scope, moves, selected=None
    ):
        # 在同一事务内复核完整范围，只删除范围内失去最后引用的原图。
        with self._lock, self._write_transaction() as conn:
            if self.deletion_scope(collection_id, directory, selected) != scope:
                raise RuntimeError("collection_changed")
            destinations = [(m["destination"], m["to_dir"]) for m in moves]
            unique_dests = {
                (identity_key(name), identity_key(rel)) for name, rel in destinations
            }
            if len(unique_dests) != len(destinations) or self.any_meme_path_occupied(
                destinations
            ):
                raise RuntimeError("collection_changed")
            removed = set(scope["groups"])
            transfers = {m["id"]: m for m in moves}
            if len(transfers) != len(moves):
                raise RuntimeError("collection_changed")
            used = set()
            for entry in scope["entries"]:
                mid, rel = entry["id"], entry["dir"]
                if rel != directory and (
                    selected is not None or not rel.startswith(directory + "/")
                ):
                    continue
                outside = set(entry["refs"]) - removed
                if outside:
                    move = transfers.get(mid)
                    target_cid = move.get("to_collection") if move else None
                    if target_cid is None and move is not None:
                        target_cid = next(
                            (
                                cid
                                for cid in sorted(outside)
                                if scope["paths"][str(cid)] == move["to_dir"]
                            ),
                            None,
                        )
                    if (
                        not move
                        or target_cid not in outside
                        or scope["paths"][str(target_cid)] != move["to_dir"]
                    ):
                        raise RuntimeError("collection_changed")
                    used.add(mid)
                    updated = conn.execute(
                        "UPDATE memes SET rel_path=?, filename=? "
                        "WHERE id=? AND rel_path=? AND filename=?",
                        (
                            move["to_dir"],
                            move["destination"],
                            mid,
                            rel,
                            entry["filename"],
                        ),
                    )
                    if updated.rowcount != 1:
                        raise RuntimeError("collection_changed")
                    marked = conn.execute(
                        "UPDATE meme_collections SET source_mask = source_mask | 1 "
                        "WHERE meme_id=? AND collection_id=?",
                        (mid, target_cid),
                    )
                    if marked.rowcount != 1:
                        raise RuntimeError("collection_changed")
                else:
                    if not conn.execute(
                        "DELETE FROM memes WHERE id=?", (mid,)
                    ).rowcount:
                        raise RuntimeError("collection_changed")
            if used != set(transfers):
                raise RuntimeError("collection_changed")
            if selected is not None:
                conn.executemany(
                    "DELETE FROM meme_collections WHERE collection_id=? AND meme_id=?",
                    [(collection_id, mid) for mid in selected],
                )
            elif not conn.execute(
                "DELETE FROM collections WHERE id=?", (collection_id,)
            ).rowcount:
                raise RuntimeError("collection_changed")
            self._prune_orphan_tags(conn)

    def delete_memes(self, meme_ids: List[int]):
        """批量删除表情（单锁单事务），一次性清理孤儿标签"""
        if not meme_ids:
            return
        with self._lock, self._write_transaction() as conn:
            for start in range(0, len(meme_ids), 900):
                batch = meme_ids[start : start + 900]
                placeholders = ",".join("?" for _ in batch)
                conn.execute(f"DELETE FROM memes WHERE id IN ({placeholders})", batch)
            self._prune_orphan_tags(conn)

    def delete_meme(self, meme_id: int):
        self.delete_memes([meme_id])

    def delete_pull_meme(self, meme_id, filename, file_hash, rel_path):
        # 下载清理在同一条语句里校验原行并删除，防止复核后行被更新。
        with self._lock, self._write_transaction() as conn:
            removed = conn.execute(
                "DELETE FROM memes WHERE id=? AND filename=? COLLATE BINARY "
                "AND file_hash=? COLLATE BINARY AND rel_path=? COLLATE BINARY",
                (meme_id, filename, file_hash, rel_path),
            ).rowcount
            if removed:
                self._prune_orphan_tags(conn)
            return removed == 1

    def update_meme(self, meme_id: int, **kwargs):
        if "filename" in kwargs and not is_safe_filename(kwargs["filename"]):
            raise ValueError("nonportable_meme_path")
        if "rel_path" in kwargs and not is_safe_dir(kwargs["rel_path"]):
            raise ValueError("nonportable_meme_path")
        allowed = {
            "filename",
            "file_hash",
            "width",
            "height",
            "file_size",
            "mime_type",
            "original_name",
            "stego_of_hash",
            "from_stego",
            "rel_path",
            # perceptual_hash 不在此列：写统一走 set_perceptual_hash（hex 序列化）
        }
        sets = []
        vals = []
        for k, v in kwargs.items():
            if k in allowed:
                sets.append(f"{k}=?")
                vals.append(v)
        if not sets:
            return
        sets.append("updated_at=datetime('now','localtime')")
        with self._lock, self._write_transaction() as conn:
            conn.execute(
                f"UPDATE memes SET {', '.join(sets)} WHERE id=?", (*vals, meme_id)
            )

    def update_meme_paths(self, paths, *, preserve_updated_at=False):
        # 调用方在锁外搬文件，只提交仍匹配原位置的整批路径。
        for filename, rel_path, *_ in paths:
            if not is_safe_filename(filename) or not is_safe_dir(rel_path):
                raise sqlite3.IntegrityError("nonportable_meme_path")
        updated_at = (
            "" if preserve_updated_at else ", updated_at=datetime('now','localtime')"
        )
        with self._lock, self._write_transaction() as conn:
            updated = conn.executemany(
                f"UPDATE memes SET filename=?, rel_path=?{updated_at} "
                "WHERE id=? AND filename=? COLLATE BINARY "
                "AND rel_path=? COLLATE BINARY",
                paths,
            ).rowcount
            if updated != len(paths):
                raise sqlite3.IntegrityError("meme_paths_changed")

    # 单条语句读取同一快照，分组过滤只展开指定子树。
    def query_memes_metadata(
        self,
        *,
        ids=None,
        after_id=0,
        limit=50,
        missing_description=False,
        untagged=False,
        collection_id=None,
        exclude_collection_ids=(),
    ):
        clauses = ["COALESCE(m.stego_of_hash, '') = ''"]
        params = []
        if ids is None:
            clauses.append("m.id > ?")
            params.append(after_id)
        else:
            unique = list(dict.fromkeys(ids))
            clauses.append("m.id IN (" + ",".join("?" * len(unique)) + ")")
            params.extend(unique)
        if missing_description:
            clauses.append(
                "NOT EXISTS (SELECT 1 FROM meme_descriptions d "
                "WHERE d.meme_id=m.id AND TRIM(d.description) != '')"
            )
        if untagged:
            clauses.append(
                "NOT EXISTS (SELECT 1 FROM meme_tags mt WHERE mt.meme_id=m.id)"
            )
        for roots, operator in (
            ([collection_id] if collection_id else [], "IN"),
            (exclude_collection_ids, "NOT IN"),
        ):
            if roots:
                marks = ",".join("?" * len(roots))
                clauses.append(f"""m.id {operator} (
                    WITH RECURSIVE subtree(id) AS (
                        SELECT id FROM collections WHERE id IN ({marks})
                        UNION SELECT c.id FROM collections c
                        JOIN subtree s ON c.parent_id=s.id
                    ) SELECT meme_id FROM meme_collections
                    WHERE collection_id IN subtree
                )""")
                params.extend(roots)
        rows = (
            self._get_conn()
            .execute(
                f"""
            SELECT m.id, m.filename, m.file_hash, m.original_name,
                COALESCE(d.description, '') AS description,
                COALESCE(m.width,0) AS width, COALESCE(m.height,0) AS height,
                COALESCE(m.file_size,0) AS file_size,
                COALESCE(m.mime_type,'') AS mime_type,
                m.is_animated, COALESCE(m.updated_at,'') AS updated_at,
                (SELECT json_group_array(name) FROM (
                    SELECT t.name FROM meme_tags mt JOIN tags t ON t.id=mt.tag_id
                    WHERE mt.meme_id=m.id ORDER BY mt.tag_id)) AS tags,
                (SELECT json_group_array(collection_id) FROM (
                    SELECT collection_id FROM meme_collections WHERE meme_id=m.id
                    ORDER BY collection_id)) AS collection_ids
            FROM memes m LEFT JOIN meme_descriptions d ON d.meme_id=m.id
            WHERE {' AND '.join(clauses)} ORDER BY m.id LIMIT ?
        """,
                (*params, limit + 1 if ids is None else len(ids)),
            )
            .fetchall()
        )
        more = ids is None and len(rows) > limit
        items = []
        for row in rows[:limit] if more else rows:
            item = dict(row)
            item["name"] = item.pop("original_name") or splitext(item["filename"])[0]
            for field in ("tags", "collection_ids"):
                item[field] = json.loads(item[field])
            animated = item["is_animated"]
            item["is_animated"] = (
                bool(animated)
                if animated is not None
                else (
                    item["mime_type"].lower() == "image/gif"
                    or item["filename"].lower().endswith(".gif")
                )
            )
            items.append(item)
        return {
            "items": items,
            "has_more": more,
            "next_after_id": items[-1]["id"] if more else None,
        }

    # 同批补丁按顺序应用，单项校验失败不写入任何字段。
    def patch_memes_metadata(self, items, *, on_rename=None):
        results = []
        renamed = tags_changed = False
        with self.write_unit() as conn:
            for patch in items:
                key = patch["meme_id"]
                result = {"meme_id": key, "status": "missing"}
                results.append(result)
                row = conn.execute(
                    """SELECT filename, file_hash, original_name FROM memes
                    WHERE id=? AND COALESCE(stego_of_hash, '') = ''""",
                    (key,),
                ).fetchone()
                if row is None:
                    continue
                if row["file_hash"] != patch["expected_file_hash"]:
                    result["status"] = "conflict"
                    continue
                record = conn.execute(
                    "SELECT description FROM meme_descriptions WHERE meme_id=?", (key,)
                ).fetchone()
                old = description = record[0] if record else ""
                if patch.get("description") is not None:
                    text = patch["description"].strip()
                    mode = patch.get("description_mode", "if_empty")
                    if mode == "replace" or not old.strip():
                        description = text
                    elif mode == "append" and text not in old:
                        description = old + "\n" + text
                    if len(description) > 4000:
                        result.update(status="rejected", reason="description_too_long")
                        continue
                current = {tag.casefold(): tag for tag in self.get_meme_tags(key)}
                tags = current.copy()
                for tag in patch.get("remove_tags", []):
                    tags.pop(tag.strip().casefold(), None)
                for tag in patch.get("add_tags", []):
                    tags.setdefault(tag.strip().casefold(), tag.strip())
                if len(tags) > 64:
                    result.update(status="rejected", reason="too_many_tags")
                    continue
                original = row["original_name"] or ""
                name = (patch.get("name") or "").strip()
                rename = bool(
                    name
                    and name != original
                    and (not original.strip() or patch.get("name_mode") == "replace")
                )
                if not rename and description == old and tags.keys() == current.keys():
                    result["status"] = "unchanged"
                    continue
                if description != old:
                    self._set_description(conn, key, description)
                if tags.keys() != current.keys():
                    self._set_tags(conn, key, list(tags.values()), prune=False)
                    tags_changed = True
                conn.execute(
                    "UPDATE memes SET original_name=?, "
                    "updated_at=datetime('now','localtime') WHERE id=?",
                    (name if rename else row["original_name"], key),
                )
                renamed |= rename
                result["status"] = "updated"
            if tags_changed:
                self._prune_orphan_tags(conn)
            if renamed and on_rename is not None:
                on_rename()
        return results, renamed

    def get_meme_info(self, meme_id):
        # 一条查询读取主记录、描述和标签，避免并发保存产生混合快照。
        rows = (
            self._get_conn()
            .execute(
                """SELECT m.id, m.filename, m.file_hash, m.original_name,
                      m.width, m.height, m.file_size, m.mime_type,
                      COALESCE(d.description, '') AS description, t.name AS tag
               FROM memes m
               LEFT JOIN meme_descriptions d ON d.meme_id=m.id
               LEFT JOIN meme_tags mt ON mt.meme_id=m.id
               LEFT JOIN tags t ON t.id=mt.tag_id
               WHERE m.id=? ORDER BY mt.tag_id""",
                (meme_id,),
            )
            .fetchall()
        )
        if not rows:
            return None
        row = rows[0]
        return {
            "id": row["id"],
            "filename": row["filename"],
            "file_hash": row["file_hash"],
            "name": row["original_name"] or splitext(row["filename"])[0],
            "description": row["description"],
            "tags": [row["tag"] for row in rows if row["tag"] is not None],
            "width": row["width"] or 0,
            "height": row["height"] or 0,
            "file_size": row["file_size"] or 0,
            "mime_type": row["mime_type"] or "",
        }

    def save_meme_info(self, meme_id, file_hash, name, description, tags):
        # 在写事务内复核图片版本，并保留仅显示用的回退名称。
        with self.write_unit() as conn:
            row = conn.execute(
                "SELECT filename, original_name FROM memes WHERE id=? AND file_hash=?",
                (meme_id, file_hash),
            ).fetchone()
            if row is None:
                raise sqlite3.IntegrityError("meme_identity_changed")
            if name != (row["original_name"] or splitext(row["filename"])[0]):
                conn.execute(
                    "UPDATE memes SET original_name=?, "
                    "updated_at=datetime('now','localtime') "
                    "WHERE id=?",
                    (name, meme_id),
                )
            self._set_description(conn, meme_id, description)
            self._set_tags(conn, meme_id, tags)

    # 空描述不保留占位记录。
    def _set_description(self, conn, meme_id, description):
        if description:
            conn.execute(
                "INSERT INTO meme_descriptions(meme_id, description) VALUES (?, ?) "
                "ON CONFLICT(meme_id) DO UPDATE "
                "SET description=excluded.description",
                (meme_id, description),
            )
        else:
            conn.execute("DELETE FROM meme_descriptions WHERE meme_id=?", (meme_id,))

    # --- 标签 ---

    def _prune_orphan_tags(self, conn):
        """清理无任何表情使用的孤儿标签"""
        conn.execute(
            "DELETE FROM tags WHERE id NOT IN (SELECT DISTINCT tag_id FROM meme_tags)"
        )

    def _set_tags(self, conn, meme_id: int, tags: List[str], *, prune=True):
        conn.execute("DELETE FROM meme_tags WHERE meme_id=?", (meme_id,))
        for tag in tags:
            tag = tag.strip()
            if not tag:
                continue
            # INSERT OR IGNORE 后 lastrowid 不可靠（已有tag时返回上次真实插入的rowid）
            conn.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (tag,))
            row = conn.execute("SELECT id FROM tags WHERE name=?", (tag,)).fetchone()
            if row is None:
                continue
            tag_id = row[0]
            conn.execute(
                "INSERT OR IGNORE INTO meme_tags (meme_id, tag_id) VALUES (?, ?)",
                (meme_id, tag_id),
            )
        if prune:
            self._prune_orphan_tags(conn)

    def set_meme_tags(self, meme_id: int, tags: List[str]):
        with self._lock, self._write_transaction() as conn:
            self._set_tags(conn, meme_id, tags)

    def get_meme_tags(self, meme_id: int) -> List[str]:
        conn = self._get_conn()
        rows = conn.execute(
            """SELECT t.name FROM tags t
               JOIN meme_tags mt ON mt.tag_id = t.id
               WHERE mt.meme_id = ?""",
            (meme_id,),
        ).fetchall()
        return [r[0] for r in rows]

    def get_all_tags(self) -> List[str]:
        conn = self._get_conn()
        return [
            r[0] for r in conn.execute("SELECT name FROM tags ORDER BY name").fetchall()
        ]

    def _existing_meme_ids(self, conn, ids: List[int]) -> List[int]:
        """过滤出实际存在的表情 id（外键开启时对缺失 id 写子表会整批失败）"""
        placeholders = ",".join("?" for _ in ids)
        return [
            r[0]
            for r in conn.execute(
                f"SELECT id FROM memes WHERE id IN ({placeholders})", ids
            ).fetchall()
        ]

    def add_tags_to_memes(self, meme_ids: List[int], tags: List[str]) -> int:
        """批量合并追加标签（不清空各表情已有标签），返回实际存在的表情数"""
        names = [t.strip() for t in (tags or []) if t.strip()]
        ids = list(dict.fromkeys(int(x) for x in (meme_ids or [])))
        if not names or not ids:
            return 0
        with self._lock:
            conn = self._get_conn()
            with self._write_transaction():
                valid_ids = self._existing_meme_ids(conn, ids)
                if not valid_ids:
                    return 0
                for tag in names:
                    # INSERT OR IGNORE 后 lastrowid 不可靠（同 _set_tags）
                    conn.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (tag,))
                    row = conn.execute(
                        "SELECT id FROM tags WHERE name=?", (tag,)
                    ).fetchone()
                    if row is None:
                        continue
                    for mid in valid_ids:
                        conn.execute(
                            "INSERT OR IGNORE INTO meme_tags "
                            "(meme_id, tag_id) VALUES (?, ?)",
                            (mid, row[0]),
                        )
                return len(valid_ids)

    # --- 收藏 ---

    def toggle_favorite(self, meme_id: int) -> bool:
        with self._lock, self._write_transaction() as conn:
            row = conn.execute(
                "SELECT 1 FROM favorites WHERE meme_id=?", (meme_id,)
            ).fetchone()
            if row:
                conn.execute("DELETE FROM favorites WHERE meme_id=?", (meme_id,))
                fav = False
            else:
                conn.execute(
                    "INSERT OR IGNORE INTO favorites (meme_id) VALUES (?)", (meme_id,)
                )
                fav = True
            return fav

    def is_favorite(self, meme_id: int) -> bool:
        conn = self._get_conn()
        return (
            conn.execute(
                "SELECT 1 FROM favorites WHERE meme_id=?", (meme_id,)
            ).fetchone()
            is not None
        )

    # --- 收藏集 ---

    def create_collection(
        self, name: str, parent_id: int = None, derived: int = 0
    ) -> int:
        """创建分组；同名(parent_id)已存在则直接返回其 id（不产生重复空分组）"""
        if not is_safe_filename(name):
            raise ValueError("nonportable_collection_name")
        with self._lock, self._write_transaction() as conn:
            if parent_id is not None:
                row = conn.execute(
                    "SELECT id FROM collections WHERE name=? "
                    "COLLATE PORTABLE_IDENTITY AND parent_id=?",
                    (name, parent_id),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT id FROM collections WHERE name=? "
                    "COLLATE PORTABLE_IDENTITY AND parent_id IS NULL",
                    (name,),
                ).fetchone()
            if row:
                return row[0]
            if parent_id is not None:
                conn.execute(
                    "INSERT INTO collections (name, parent_id, derived) "
                    "VALUES (?, ?, ?)",
                    (name, parent_id, 1 if derived else 0),
                )
            else:
                conn.execute(
                    "INSERT INTO collections (name, derived) VALUES (?, ?)",
                    (name, 1 if derived else 0),
                )
            created = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        return created

    def mark_collection_derived(self, collection_id: int, derived: int = 1):
        """标记/取消目录派生分组（派生分组豁免空分组删除）"""
        with self._lock, self._write_transaction() as conn:
            conn.execute(
                "UPDATE collections SET derived=? WHERE id=?",
                (1 if derived else 0, collection_id),
            )

    def derived_collection_ids(self) -> Set[int]:
        """返回全部目录派生分组 id"""
        conn = self._get_conn()
        return {
            row[0] for row in conn.execute("SELECT id FROM collections WHERE derived=1")
        }

    def add_to_collection(self, meme_id: int, collection_id: int):
        # 物理目录成员随磁盘变化，跨目录引用独立保留并追加到组尾。
        with self._lock, self._write_transaction() as conn:
            directory = collection_rel_path(self.get_collections(), collection_id)
            self._append_collection_members(conn, [meme_id], collection_id, directory)

    def _append_collection_members(self, conn, meme_ids, collection_id, directory):
        # 已有关系保留原顺序和来源，新成员按传入次序追加。
        start = conn.execute(
            "SELECT COALESCE(MAX(sort_order), -1)+1 FROM meme_collections "
            "WHERE collection_id=?",
            (collection_id,),
        ).fetchone()[0]
        added = 0
        for mid in meme_ids:
            added += conn.execute(
                "INSERT OR IGNORE INTO meme_collections "
                "(meme_id, collection_id, sort_order, source_mask) "
                "VALUES (?, ?, ?, CASE WHEN (SELECT rel_path FROM memes WHERE id=?) "
                "= ? COLLATE PORTABLE_IDENTITY THEN 1 ELSE 2 END)",
                (mid, collection_id, start + added, mid, directory),
            ).rowcount
        return added

    def collection_add_candidates(self, meme_ids, collection_id):
        # 一次取每批的图片位置和归属，按请求顺序返回尚未加入目标的图片。
        for row, _ in self.collection_candidates(meme_ids, collection_id):
            yield row

    def collection_candidates(
        self, meme_ids, collection_id, *, include_memberships=False
    ):
        # 每批读取图片及其直接成员关系。复制只查询尚未加入目标的图片。
        conn = self._get_conn()
        for start in range(0, len(meme_ids), 900):
            batch = meme_ids[start : start + 900]
            placeholders = ",".join("?" for _ in batch)
            if include_memberships:
                rows = conn.execute(
                    "SELECT m.*, mc.collection_id, mc.sort_order AS member_order, "
                    "mc.source_mask FROM memes m LEFT JOIN meme_collections mc "
                    f"ON mc.meme_id=m.id WHERE m.id IN ({placeholders})",
                    batch,
                )
                by_id = {}
                for row in rows:
                    if row["id"] not in by_id:
                        by_id[row["id"]] = (dict(row), {})
                    if row["collection_id"] is not None:
                        by_id[row["id"]][1][row["collection_id"]] = (
                            row["member_order"],
                            row["source_mask"],
                        )
            else:
                rows = conn.execute(
                    "SELECT m.*, EXISTS (SELECT 1 FROM meme_collections "
                    "WHERE meme_id=m.id) AS has_collection FROM memes m "
                    f"WHERE m.id IN ({placeholders}) AND NOT EXISTS ("
                    "SELECT 1 FROM meme_collections "
                    "WHERE meme_id=m.id AND collection_id=?)",
                    (*batch, collection_id),
                )
                by_id = {row["id"]: (dict(row), None) for row in rows}
            for mid in batch:
                if mid in by_id:
                    yield by_id[mid]

    def change_collection_memberships(self, collection_id, removals, memberships):
        # 新成员按输入顺序追加，已有成员和补偿记录使用明确的顺序与来源位。
        with self._lock, self._write_transaction() as conn:
            if removals:
                removed = conn.executemany(
                    "DELETE FROM meme_collections WHERE meme_id=? AND collection_id=?",
                    removals,
                ).rowcount
                if removed != len(removals):
                    raise sqlite3.IntegrityError("collection_members_changed")

            next_order = None
            updates = []
            for meme_id, group_id, order, mask in memberships:
                if order is None:
                    if next_order is None:
                        next_order = conn.execute(
                            "SELECT COALESCE(MAX(sort_order), -1)+1 "
                            "FROM meme_collections WHERE collection_id=?",
                            (collection_id,),
                        ).fetchone()[0]
                    order = next_order
                    next_order += 1
                updates.append((meme_id, group_id, order, mask))
            conn.executemany(
                "INSERT INTO meme_collections "
                "(meme_id, collection_id, sort_order, source_mask) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(meme_id, collection_id) DO UPDATE "
                "SET sort_order=excluded.sort_order, source_mask=excluded.source_mask",
                updates,
            )

    def add_memes_to_collection(
        self,
        meme_ids: List[int],
        collection_id: int,
        *,
        directory=None,
        require_all=False,
    ) -> int:
        """批量加入分组（追加语义，单事务），返回实际新增的关联数（重复加入不计）"""
        ids = list(dict.fromkeys(int(x) for x in (meme_ids or [])))
        if not ids:
            return 0
        with self._lock:
            conn = self._get_conn()
            with self._write_transaction():
                valid_ids = set()
                for start in range(0, len(ids), 900):
                    valid_ids.update(
                        self._existing_meme_ids(conn, ids[start : start + 900])
                    )
                if require_all and len(valid_ids) != len(ids):
                    raise sqlite3.IntegrityError("collection_members_changed")
                if not valid_ids:
                    return 0
                if (
                    conn.execute(
                        "SELECT 1 FROM collections WHERE id=?", (collection_id,)
                    ).fetchone()
                    is None
                ):
                    raise ValueError(f"collection {collection_id} not found")
                if directory is None:
                    directory = collection_rel_path(
                        self.get_collections(), collection_id
                    )
                added = self._append_collection_members(
                    conn,
                    (mid for mid in ids if mid in valid_ids),
                    collection_id,
                    directory,
                )
                if require_all and added != len(ids):
                    raise sqlite3.IntegrityError("collection_members_changed")
                return added

    def move_memes_to_collection(
        self, meme_ids: List[int], from_ids: List[int], to_id: int
    ) -> int:
        """批量把实际属于 from_ids（源分组子树）成员的表情移入 to_id（单事务）

        返回实际新增的目标关联数（已在目标分组的重复关联不计）；
        不属于源子树的表情不受删除或移动影响
        """
        ids = list(dict.fromkeys(int(x) for x in (meme_ids or [])))
        froms = list(dict.fromkeys(int(x) for x in (from_ids or [])))
        if not ids or not froms:
            return 0
        with self._lock:
            conn = self._get_conn()
            with self._write_transaction():
                valid_ids = self._existing_meme_ids(conn, ids)
                if not valid_ids:
                    return 0
                if (
                    conn.execute(
                        "SELECT 1 FROM collections WHERE id=?", (to_id,)
                    ).fetchone()
                    is None
                ):
                    raise ValueError(f"collection {to_id} not found")
                # 仅纳入实际属于源子树的成员
                ph_from = ",".join("?" for _ in froms)
                ph_mid = ",".join("?" for _ in valid_ids)
                member_rows = conn.execute(
                    f"SELECT DISTINCT meme_id FROM meme_collections "
                    f"WHERE collection_id IN ({ph_from}) AND meme_id IN ({ph_mid})",
                    [*froms, *valid_ids],
                ).fetchall()
                members = [r[0] for r in member_rows]
                if not members:
                    return 0
                ph_members = ",".join("?" for _ in members)
                conn.execute(
                    f"DELETE FROM meme_collections WHERE collection_id IN ({ph_from}) "
                    f"AND meme_id IN ({ph_members})",
                    [*froms, *members],
                )
                moved = 0
                for mid in members:
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO meme_collections "
                        "(meme_id, collection_id) VALUES (?, ?)",
                        (mid, to_id),
                    )
                    moved += max(cur.rowcount, 0)
                # 级联清理源子树内变空的分组：只删无成员且无子分组的叶子空组，
                # 逐层迭代直到无删除（支持子组先空、父组后空）；仅限 from_ids 范围，
                # 子树外分组不受影响
                while True:
                    deleted = conn.execute(
                        f"DELETE FROM collections WHERE id IN ({ph_from}) "
                        "AND id NOT IN ("
                        "SELECT DISTINCT collection_id FROM meme_collections) "
                        "AND id NOT IN ("
                        "SELECT DISTINCT parent_id FROM collections "
                        "WHERE parent_id IS NOT NULL)",
                        froms,
                    ).rowcount
                    if deleted == 0:
                        break
                return moved

    def collection_exists(self, name: str, parent_id: int = None) -> bool:
        """检查同名分组是否已存在"""
        conn = self._get_conn()
        if parent_id is not None:
            row = conn.execute(
                "SELECT 1 FROM collections WHERE name=? "
                "COLLATE PORTABLE_IDENTITY AND parent_id=?",
                (name, parent_id),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT 1 FROM collections WHERE name=? "
                "COLLATE PORTABLE_IDENTITY AND parent_id IS NULL",
                (name,),
            ).fetchone()
        return row is not None

    def remove_from_collection(self, meme_id: int, collection_id: int):
        with self._lock, self._write_transaction() as conn:
            conn.execute(
                "DELETE FROM meme_collections WHERE meme_id=? AND collection_id=?",
                (meme_id, collection_id),
            )

    def set_collection_members(self, collection_id: int, meme_ids: List[int]):
        """按新顺序写入，保留既有成员的来源。"""
        with self._lock:
            conn = self._get_conn()
            with self._write_transaction():
                directory = collection_rel_path(self.get_collections(), collection_id)
                sources = dict(
                    conn.execute(
                        "SELECT meme_id, source_mask FROM meme_collections "
                        "WHERE collection_id=?",
                        (collection_id,),
                    )
                )
                conn.execute(
                    "DELETE FROM meme_collections WHERE collection_id=?",
                    (collection_id,),
                )
                for i, mid in enumerate(meme_ids or []):
                    conn.execute(
                        "INSERT OR IGNORE INTO meme_collections "
                        "(meme_id, collection_id, sort_order, source_mask) "
                        "VALUES (?, ?, ?, COALESCE(?, CASE WHEN "
                        "(SELECT rel_path FROM memes WHERE id=?) "
                        "= ? COLLATE PORTABLE_IDENTITY THEN 1 ELSE 2 END))",
                        (mid, collection_id, i, sources.get(mid), mid, directory),
                    )

    def sync_disk_collection_members(
        self, collection_id: int, meme_ids
    ) -> Tuple[int, int]:
        """按磁盘命中增量维护分组的位1来源，保留显式关系与已有顺序"""
        disk_ids = list(dict.fromkeys(int(mid) for mid in (meme_ids or ())))
        disk_set = set(disk_ids)
        with self._lock:
            conn = self._get_conn()
            rows = conn.execute(
                "SELECT meme_id, sort_order, source_mask FROM meme_collections "
                "WHERE collection_id=?",
                (collection_id,),
            ).fetchall()
            existing = {row[0]: (row[1], row[2]) for row in rows}
            to_delete = [
                mid
                for mid, (_order, mask) in existing.items()
                if (mask & 1) and mid not in disk_set and (mask & ~1) == 0
            ]
            to_downgrade = [
                mid
                for mid, (_order, mask) in existing.items()
                if (mask & 1) and mid not in disk_set and (mask & ~1) != 0
            ]
            to_upgrade = [
                mid
                for mid in disk_ids
                if mid in existing and not (existing[mid][1] & 1)
            ]
            to_insert = [mid for mid in disk_ids if mid not in existing]
            if not (to_delete or to_downgrade or to_upgrade or to_insert):
                return (0, 0)
            with self._write_transaction():
                valid_insert = []
                if to_insert:
                    valid_set = set()
                    for start in range(0, len(to_insert), 900):
                        batch = to_insert[start : start + 900]
                        valid_set.update(self._existing_meme_ids(conn, batch))
                    valid_insert = [mid for mid in to_insert if mid in valid_set]
                if not (to_delete or to_downgrade or to_upgrade or valid_insert):
                    return (0, 0)
                if to_delete:
                    conn.executemany(
                        "DELETE FROM meme_collections "
                        "WHERE collection_id=? AND meme_id=?",
                        [(collection_id, mid) for mid in to_delete],
                    )
                if to_downgrade:
                    conn.executemany(
                        "UPDATE meme_collections SET source_mask = source_mask & ~1 "
                        "WHERE collection_id=? AND meme_id=?",
                        [(collection_id, mid) for mid in to_downgrade],
                    )
                if to_upgrade:
                    conn.executemany(
                        "UPDATE meme_collections SET source_mask = source_mask | 1 "
                        "WHERE collection_id=? AND meme_id=?",
                        [(collection_id, mid) for mid in to_upgrade],
                    )
                if valid_insert:
                    deleted_set = set(to_delete)
                    next_order = (
                        max(
                            (
                                order
                                for mid, (order, _mask) in existing.items()
                                if mid not in deleted_set and order is not None
                            ),
                            default=-1,
                        )
                        + 1
                    )
                    conn.executemany(
                        "INSERT INTO meme_collections "
                        "(meme_id, collection_id, sort_order, source_mask) "
                        "VALUES (?, ?, ?, 1)",
                        [
                            (mid, collection_id, next_order + offset)
                            for offset, mid in enumerate(valid_insert)
                        ],
                    )
                return (len(valid_insert), len(to_delete))

    def get_collections(self) -> List[Tuple[int, str, int, int]]:
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT id, name, parent_id, sort_order FROM collections "
            "ORDER BY sort_order ASC"
        ).fetchall()
        # 自然排序回退：sort_order 相同（未拖拽）时数字按数值、中文按拼音
        return [
            (r[0], r[1], r[2], r[3])
            for r in sorted(rows, key=lambda r: (r[3], _name_sort_key(r[1])))
        ]

    def get_child_collections(self, parent_id: int) -> List[dict]:
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT id, name, sort_order FROM collections WHERE parent_id=? "
            "ORDER BY sort_order ASC",
            (parent_id,),
        ).fetchall()
        return [
            {"id": r[0], "name": r[1]}
            for r in sorted(rows, key=lambda r: (r[2], _name_sort_key(r[1])))
        ]

    def get_collection_depth(self, cid: int) -> int:
        depth = 0
        cur = cid
        conn = self._get_conn()
        while cur is not None:
            row = conn.execute(
                "SELECT parent_id FROM collections WHERE id=?", (cur,)
            ).fetchone()
            if row is None or row[0] is None:
                break
            cur = row[0]
            depth += 1
        return depth

    def delete_all(self):
        """删除所有表情包及相关数据"""
        with self._lock:
            conn = self._get_conn()
            with self._write_transaction():
                conn.execute("DELETE FROM favorites")
                conn.execute("DELETE FROM meme_collections")
                conn.execute("DELETE FROM meme_tags")
                conn.execute("DELETE FROM memes")
                conn.execute("DELETE FROM collections")
                conn.execute("DELETE FROM tags")

    def delete_collection(self, collection_id: int):
        with self._lock:
            conn = self._get_conn()
            with self._write_transaction():
                conn.execute(
                    "DELETE FROM meme_collections WHERE collection_id=?",
                    (collection_id,),
                )
                conn.execute("DELETE FROM collections WHERE id=?", (collection_id,))

    def directory_filenames(self, rel):
        # 缺失原图的记录仍占用目标路径。
        return {
            identity_key(row[0])
            for row in self._get_conn().execute(
                "SELECT filename FROM memes WHERE rel_path=? COLLATE PORTABLE_IDENTITY",
                (rel,),
            )
        }

    def delete_leaf_collection_and_reassign_members(
        self, collection_id, rel, entries, moves=(), scope=None
    ):
        # 文件已移动，路径、成员归属和分组记录在同一事务中提交。
        with self._lock, self._write_transaction() as conn:
            groups = self.get_collections()
            if (
                not rel
                or collection_rel_path(groups, collection_id) != rel
                or self.get_child_collections(collection_id)
                or self.collection_tree_ids(rel) != [entry["id"] for entry in entries]
                or (
                    scope is not None
                    and self.deletion_scope(collection_id, rel) != scope
                )
            ):
                raise RuntimeError("collection_changed")
            parent = next(row[2] for row in groups if row[0] == collection_id)
            occupied = self.directory_filenames(rel.rpartition("/")[0])
            for move in (*entries, *moves):
                key = identity_key(move["destination"])
                if key in occupied:
                    raise RuntimeError("collection_changed")
                occupied.add(key)
            for entry in entries:
                item = entry["id"]
                updated = conn.execute(
                    "UPDATE memes SET rel_path=?, filename=? "
                    "WHERE id=? AND rel_path=? AND filename=?",
                    (
                        rel.rpartition("/")[0],
                        entry["destination"],
                        item,
                        rel,
                        entry["filename"],
                    ),
                )
                if updated.rowcount != 1:
                    raise RuntimeError("collection_changed")
            if parent is not None:
                # 移入父组新增物理成员写 1，已有父组成员保留排序并按物理迁入补位 1。
                physical_ids = {entry["id"] for entry in entries}
                ordered = [
                    row[0]
                    for row in conn.execute(
                        "SELECT meme_id FROM meme_collections "
                        "WHERE collection_id=? ORDER BY sort_order ASC, meme_id ASC",
                        (collection_id,),
                    )
                ]
                seen_ordered = set(ordered)
                for entry in (scope or {"entries": entries})["entries"]:
                    if entry["id"] not in seen_ordered:
                        ordered.append(entry["id"])
                        seen_ordered.add(entry["id"])
                existing = {
                    row[0]
                    for row in conn.execute(
                        "SELECT meme_id FROM meme_collections WHERE collection_id=?",
                        (parent,),
                    )
                }
                last = conn.execute(
                    "SELECT COALESCE(MAX(sort_order), -1) FROM meme_collections "
                    "WHERE collection_id=?",
                    (parent,),
                ).fetchone()[0]
                for mid in ordered:
                    if mid in existing:
                        if mid in physical_ids:
                            conn.execute(
                                "UPDATE meme_collections "
                                "SET source_mask = source_mask | 1 "
                                "WHERE meme_id=? AND collection_id=?",
                                (mid, parent),
                            )
                    else:
                        last += 1
                        mask = 1 if mid in physical_ids else 2
                        conn.execute(
                            "INSERT INTO meme_collections "
                            "(meme_id, collection_id, sort_order, source_mask) "
                            "VALUES (?, ?, ?, ?)",
                            (mid, parent, last, mask),
                        )
                        existing.add(mid)
            conn.execute("DELETE FROM collections WHERE id=?", (collection_id,))

    def rename_collection(self, collection_id: int, new_name: str):
        if not is_safe_filename(new_name):
            raise ValueError("nonportable_collection_name")
        with self._lock, self._write_transaction() as conn:
            conn.execute(
                "UPDATE collections SET name=? WHERE id=?", (new_name, collection_id)
            )

    # --- 搜索 ---

    def search(
        self,
        keyword: str = "",
        tags: List[str] = None,
        collection_id: int = None,
        favorite_only: bool = False,
        uncategorized_only: bool = False,
        offset: int = 0,
        limit: int = 100,
        *,
        include_favorite: bool = False,
        options=None,
    ) -> List[dict]:
        collection_ids = (
            tuple(collection_id)
            if isinstance(collection_id, list)
            else (() if collection_id is None else (collection_id,))
        )
        query = SqliteMemeQuery(
            keyword=keyword,
            tags=tuple(tags or ()),
            collection_ids=collection_ids,
            favorite_only=favorite_only,
            uncategorized_only=uncategorized_only,
            offset=offset,
            limit=limit,
            include_favorite=include_favorite,
            options=options,
        )
        return [record.legacy_row() for record in self._adapter.search(query)]

    def count(
        self,
        keyword: str = "",
        tags: List[str] = None,
        collection_id: int = None,
        favorite_only: bool = False,
        uncategorized_only: bool = False,
        *,
        options=None,
    ) -> int:
        collection_ids = (
            tuple(collection_id)
            if isinstance(collection_id, list)
            else (() if collection_id is None else (collection_id,))
        )
        return self._adapter.count(
            SqliteMemeQuery(
                keyword=keyword,
                tags=tuple(tags or ()),
                collection_ids=collection_ids,
                favorite_only=favorite_only,
                uncategorized_only=uncategorized_only,
                options=options,
            )
        )

    def get_by_hash(self, file_hash: str) -> Optional[dict]:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM memes WHERE file_hash=? LIMIT 1", (file_hash,)
        ).fetchone()
        return dict(row) if row else None

    def get_by_stego_of(self, file_hash: str) -> Optional[dict]:
        """查找携带指定原图哈希的隐写 GIF 表情"""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM memes WHERE stego_of_hash=? LIMIT 1", (file_hash,)
        ).fetchone()
        return dict(row) if row else None

    def get_by_id(self, meme_id: int) -> Optional[dict]:
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM memes WHERE id=?", (meme_id,)).fetchone()
        return dict(row) if row else None

    def get_by_ids(self, meme_ids):
        # 分块读取删除日志所需的身份，兼容 SQLite 较低的参数上限。
        conn = self._get_conn()
        rows = {}
        for start in range(0, len(meme_ids), 900):
            batch = meme_ids[start : start + 900]
            placeholders = ",".join("?" for _ in batch)
            records = conn.execute(
                f"SELECT * FROM memes WHERE id IN ({placeholders})", batch
            )
            rows.update((row["id"], dict(row)) for row in records)
        return rows

    def any_meme_path_occupied(self, paths):
        # 忽略 ID 检测路径是否已被另一条记录占用，保留可移植路径比较规则。
        conn = self._get_conn()
        for start in range(0, len(paths), 450):
            batch = paths[start : start + 450]
            placeholders = ",".join("(?, ?)" for _ in batch)
            parameters = [part for path in batch for part in path]
            occupied = conn.execute(
                f"WITH paths(filename, directory) AS (VALUES {placeholders}) "
                "SELECT 1 FROM paths JOIN memes "
                "ON memes.filename = paths.filename COLLATE PORTABLE_IDENTITY "
                "AND memes.rel_path = paths.directory COLLATE PORTABLE_IDENTITY "
                "LIMIT 1",
                parameters,
            ).fetchone()
            if occupied is not None:
                return True
        return False

    def get_by_filename(self, filename: str, rel_path: str = None) -> Optional[dict]:
        conn = self._get_conn()
        if rel_path is None:
            row = conn.execute(
                "SELECT * FROM memes WHERE filename=? "
                "COLLATE PORTABLE_IDENTITY LIMIT 1",
                (filename,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM memes WHERE filename=? COLLATE PORTABLE_IDENTITY "
                "AND rel_path=? COLLATE PORTABLE_IDENTITY LIMIT 1",
                (filename, rel_path),
            ).fetchone()
        return dict(row) if row else None

    def get_all(self, offset: int = 0, limit: int = 100) -> List[dict]:
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM memes ORDER BY sort_order ASC, updated_at DESC, id ASC "
            "LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        return [dict(r) for r in rows]

    def meme_locations(self) -> List[Tuple[int, str, str]]:
        """返回全部表情的 (id, filename, rel_path)，按 id 升序供目录重建器对齐"""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT id, filename, rel_path FROM memes ORDER BY id ASC"
        ).fetchall()
        return [(r[0], r[1], r[2] or "") for r in rows]

    def duplicate_filenames(self) -> List[Tuple[str, List[Tuple[int, str, str]]]]:
        """返回同名多行的 (filename, [(id, rel_path, file_hash)])，按 id 升序"""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT filename, id, rel_path, file_hash FROM memes "
            "WHERE filename IN (SELECT filename FROM memes GROUP BY filename "
            "HAVING COUNT(*) > 1) ORDER BY id ASC"
        ).fetchall()
        grouped: dict = {}
        for filename, meme_id, rel_path, file_hash in rows:
            grouped.setdefault(filename, []).append(
                (meme_id, rel_path or "", file_hash or "")
            )
        return list(grouped.items())

    def meme_memberships(self) -> List[Tuple[int, int, int]]:
        """返回全部 (meme_id, collection_id, rowid)，供旧多对多按最早加入收敛"""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT meme_id, collection_id, rowid FROM meme_collections "
            "ORDER BY rowid ASC"
        ).fetchall()
        return [(r[0], r[1], r[2]) for r in rows]

    def meme_collection_ids(self, meme_id: int) -> List[int]:
        """返回某表情关联的全部分组 id，供唯一归属收敛"""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT collection_id FROM meme_collections WHERE meme_id=?", (meme_id,)
        ).fetchall()
        return [r[0] for r in rows]

    def update_rel_path_prefix(self, old_prefix: str, new_prefix: str):
        """目录改名后把 rel_path 等于/以 old_prefix 为前缀的行改写为新前缀"""
        with self._lock, self._write_transaction() as conn:
            rows = conn.execute("SELECT id, rel_path FROM memes").fetchall()
            marker = old_prefix + "/"
            updates = []
            for meme_id, rel_path in rows:
                current = rel_path or ""
                if current == old_prefix:
                    updates.append((new_prefix, meme_id))
                elif current.startswith(marker):
                    updates.append((new_prefix + current[len(old_prefix) :], meme_id))
            if updates:
                conn.executemany("UPDATE memes SET rel_path=? WHERE id=?", updates)

    def get_all_phash(self) -> List[dict]:
        """返回所有可见 meme 的感知哈希快照，供全库相似度比对（排除隐写载体）"""
        with self._lock:
            conn = self._get_conn()
            rows = conn.execute(
                "SELECT id, filename, original_name, perceptual_hash, stego_of_hash "
                "FROM memes WHERE (stego_of_hash IS NULL OR stego_of_hash = '') "
                "ORDER BY sort_order ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def set_perceptual_hash(self, meme_id: int, phash: int):
        """写入/更新某 meme 的感知哈希（hex 文本存储，惰性回填用）"""
        if phash:
            ph_hex = hex(phash)
        elif phash == 0:
            ph_hex = "0"  # 已计算但无感知内容：占位，避免反复回填
        else:
            ph_hex = None
        with self._lock, self._write_transaction() as conn:
            conn.execute(
                "UPDATE memes SET perceptual_hash=? WHERE id=?", (ph_hex, meme_id)
            )

    def reorder_memes(self, meme_ids: List[int]):
        # 部分 id 置换：保留有效 id 在原全序中的槽位，按请求顺序回填并整域规范编号
        requested = list(dict.fromkeys(meme_ids))
        if not requested:
            return
        with self._lock:
            conn = self._get_conn()
            with self._write_transaction():
                rows = conn.execute(
                    "SELECT id FROM memes "
                    "ORDER BY sort_order ASC, updated_at DESC, id ASC"
                ).fetchall()
                current = [row[0] for row in rows]
                existing = set(current)
                requested = [mid for mid in requested if mid in existing]
                if not requested:
                    return
                selected = set(requested)
                slots = [i for i, mid in enumerate(current) if mid in selected]
                for i, mid in zip(slots, requested):
                    current[i] = mid
                conn.executemany(
                    "UPDATE memes SET sort_order=? WHERE id=?",
                    ((i, mid) for i, mid in enumerate(current)),
                )

    def reorder_collections(self, collection_ids: List[int]):
        with self._lock, self._write_transaction() as conn:
            for i, cid in enumerate(collection_ids):
                conn.execute("UPDATE collections SET sort_order=? WHERE id=?", (i, cid))

    def reorder_collection_members(self, collection_id: int, meme_ids: List[int]):
        # 分组直接成员的部分 id 置换：槽位回填后整域规范编号，不影响其他分组
        requested = list(dict.fromkeys(meme_ids))
        if not requested:
            return
        with self._lock:
            conn = self._get_conn()
            with self._write_transaction():
                rows = conn.execute(
                    "SELECT mc.meme_id FROM meme_collections AS mc "
                    "JOIN memes AS m ON m.id = mc.meme_id "
                    "WHERE mc.collection_id = ? "
                    "ORDER BY mc.sort_order ASC, m.updated_at DESC, m.id ASC",
                    (collection_id,),
                ).fetchall()
                current = [row[0] for row in rows]
                existing = set(current)
                requested = [mid for mid in requested if mid in existing]
                if not requested:
                    return
                selected = set(requested)
                slots = [i for i, mid in enumerate(current) if mid in selected]
                for i, mid in zip(slots, requested):
                    current[i] = mid
                conn.executemany(
                    "UPDATE meme_collections SET sort_order=? "
                    "WHERE meme_id=? AND collection_id=?",
                    ((i, mid, collection_id) for i, mid in enumerate(current)),
                )

    @staticmethod
    def _merged_order(current, requested):
        # 远端只重排命中的槽位，新增成员补在末尾。
        selected = dict.fromkeys(requested)
        pending = iter(selected)
        merged = [next(pending) if item in selected else item for item in current]
        merged.extend(pending)
        return merged

    def apply_remote_metadata(self, remote_data: dict, register_memes: bool = False):
        """原子应用远端分组与全局排序"""
        with self._lock:
            conn = self._get_conn()
            with self._write_transaction():
                # 旧端无法区分原图目录和额外成员，必须在修改顺序前拒绝。
                if remote_data.get("version") == 5:
                    groups = self.get_collections()
                    paths = {}
                    for cid, directory in conn.execute(
                        "SELECT DISTINCT mc.collection_id, m.rel_path "
                        "FROM meme_collections mc JOIN memes m ON m.id=mc.meme_id"
                    ):
                        if cid not in paths:
                            paths[cid] = identity_key(collection_rel_path(groups, cid))
                        if not directory or identity_key(directory) != paths[cid]:
                            raise ValueError("对端不支持多分组，已阻止覆盖本地分组关系")
                if register_memes:
                    for meme in remote_data.get("memes", []):
                        existing = conn.execute(
                            "SELECT id FROM memes WHERE filename=? "
                            "COLLATE PORTABLE_IDENTITY",
                            (meme["filename"],),
                        ).fetchone()
                        values = (
                            meme["sha256"],
                            meme["name"],
                            meme["file_size"],
                            meme["filename"],
                        )
                        if existing is None:
                            conn.execute(
                                "INSERT INTO memes (filename, file_hash, "
                                "original_name, file_size) VALUES (?, ?, ?, ?)",
                                (
                                    meme["filename"],
                                    meme["sha256"],
                                    meme["name"],
                                    meme["file_size"],
                                ),
                            )
                        else:
                            conn.execute(
                                "UPDATE memes SET file_hash=?, original_name=?, "
                                "file_size=?, updated_at=datetime('now','localtime') "
                                "WHERE filename=? COLLATE PORTABLE_IDENTITY",
                                values,
                            )

                local = {}
                current = []
                for mid, filename, directory in conn.execute(
                    "SELECT id, filename, rel_path FROM memes "
                    "ORDER BY sort_order, updated_at DESC, id"
                ):
                    current.append(mid)
                    local.setdefault(
                        identity_key(filename), (mid, identity_key(directory))
                    )
                requested = []
                directories = {}
                for meme in remote_data.get("memes", []):
                    key = identity_key(meme.get("filename", ""))
                    if key in local:
                        requested.append(local[key][0])
                    if remote_data.get("version") == 5 and "dir" in meme:
                        directories[key] = identity_key(meme["dir"])

                siblings = {}
                for cid, name, parent, _ in self.get_collections():
                    siblings.setdefault(parent, {})[identity_key(name)] = cid

                def apply_groups(collections, parent=None, prefix=()):
                    # 同级分组独立合并，目录归属只取本地实际路径。
                    existing = siblings.get(parent, {})
                    ordered = []
                    for group in collections:
                        name = group["name"]
                        path = (*prefix, name)
                        directory = identity_key("/".join(path))
                        cid = existing.get(identity_key(name))
                        if cid is None:
                            cid = conn.execute(
                                "INSERT INTO collections (name, parent_id) "
                                "VALUES (?, ?)",
                                (name, parent),
                            ).lastrowid
                        ordered.append(cid)
                        sources = {}
                        for filename in group["filenames"]:
                            key = identity_key(filename)
                            if key not in local or (
                                key in directories and directories[key] != directory
                            ):
                                continue
                            mid, actual = local[key]
                            sources[mid] = 1 if actual == directory else 2
                        if sources:
                            self._merge_remote_members(conn, cid, sources)
                        apply_groups(group.get("children", []), cid, path)
                    if ordered:
                        conn.executemany(
                            "UPDATE collections SET sort_order=? WHERE id=?",
                            enumerate(self._merged_order(existing.values(), ordered)),
                        )

                apply_groups(remote_data.get("collections", []))
                if requested:
                    conn.executemany(
                        "UPDATE memes SET sort_order=? WHERE id=?",
                        enumerate(self._merged_order(current, requested)),
                    )

    def _merge_remote_members(self, conn, cid, sources):
        # 合并来源位，保留未在本次清单出现的直接成员。
        current = [
            row[0]
            for row in conn.execute(
                "SELECT mc.meme_id FROM meme_collections mc "
                "JOIN memes m ON m.id=mc.meme_id WHERE mc.collection_id=? "
                "ORDER BY mc.sort_order, m.updated_at DESC, m.id",
                (cid,),
            )
        ]
        for order, mid in enumerate(self._merged_order(current, sources)):
            if mid in sources:
                conn.execute(
                    "INSERT INTO meme_collections "
                    "(meme_id, collection_id, sort_order, source_mask) "
                    "VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(meme_id, collection_id) DO UPDATE SET "
                    "sort_order=excluded.sort_order, "
                    "source_mask=source_mask | excluded.source_mask",
                    (mid, cid, order, sources[mid]),
                )
            else:
                conn.execute(
                    "UPDATE meme_collections SET sort_order=? "
                    "WHERE meme_id=? AND collection_id=?",
                    (order, mid, cid),
                )

    def apply_remote_pull_metadata(self, remote_data: dict):
        # 同一事务提交物理位置和各组独立顺序。
        groups, members = self._pull_metadata_plan(remote_data)
        with self._lock:
            conn = self._get_conn()
            with self._write_transaction():
                group_ids = {}
                for path, (order, derived) in groups.items():
                    parent_id = group_ids.get(path[:-1])
                    row = conn.execute(
                        "SELECT id FROM collections WHERE name=? "
                        "COLLATE PORTABLE_IDENTITY "
                        "AND parent_id IS ? ORDER BY id",
                        (path[-1], parent_id),
                    ).fetchone()
                    if row is None:
                        cursor = conn.execute(
                            "INSERT INTO collections "
                            "(name, parent_id, sort_order, derived) "
                            "VALUES (?, ?, ?, ?)",
                            (path[-1], parent_id, order, int(derived)),
                        )
                        group_ids[path] = cursor.lastrowid
                    else:
                        group_ids[path] = row[0]
                        conn.execute(
                            "UPDATE collections SET sort_order=?, "
                            "derived=MAX(derived, ?) WHERE id=?",
                            (order, int(derived), row[0]),
                        )
                for order, meme in enumerate(remote_data.get("memes", [])):
                    rows = conn.execute(
                        "SELECT id FROM memes WHERE filename=? "
                        "COLLATE PORTABLE_IDENTITY ORDER BY id",
                        (meme["filename"],),
                    ).fetchall()
                    if len(rows) > 1:
                        raise sqlite3.IntegrityError("ambiguous_pull_filename")
                    values = (
                        meme["sha256"],
                        meme["name"],
                        meme["file_size"],
                        meme.get("dir", ""),
                        order,
                    )
                    if rows:
                        meme_id = rows[0][0]
                        conn.execute(
                            "UPDATE memes SET file_hash=?, original_name=?, "
                            "file_size=?, rel_path=?, sort_order=?, filename=?, "
                            "updated_at=datetime('now','localtime') WHERE id=?",
                            (*values, meme["filename"], meme_id),
                        )
                    else:
                        cursor = conn.execute(
                            "INSERT INTO memes (file_hash, original_name, file_size, "
                            "rel_path, sort_order, filename) VALUES (?, ?, ?, ?, ?, ?)",
                            (*values, meme["filename"]),
                        )
                        meme_id = cursor.lastrowid
                    conn.execute(
                        "DELETE FROM meme_collections WHERE meme_id=?", (meme_id,)
                    )
                    for path, member_order, source in members[meme["filename"]]:
                        conn.execute(
                            "INSERT INTO meme_collections "
                            "(meme_id, collection_id, sort_order, source_mask) "
                            "VALUES (?, ?, ?, ?)",
                            (meme_id, group_ids[path], member_order, source),
                        )

    @staticmethod
    def _pull_metadata_plan(remote_data):
        # v5 的父组可重复列出子组成员。v6 每个分组独立声明直接成员。
        groups = {}
        orders = {}
        canonical = {}

        def walk(collections, parent=()):
            # 按远端树顺序登记分组，父节点始终先于子节点
            for order, collection in enumerate(collections):
                path = (*parent, collection["name"])
                canonical[tuple(map(identity_key, path))] = path
                groups[path] = (order, False)
                for member_order, filename in enumerate(collection["filenames"]):
                    by_group = orders.setdefault(identity_key(filename), {})
                    by_group.setdefault(path, member_order)
                walk(collection.get("children", []), path)

        walk(remote_data.get("collections", []))
        members = {}
        for order, meme in enumerate(remote_data.get("memes", [])):
            directory = meme.get("dir", "")
            path = ()
            for segment in directory.split("/") if directory else ():
                prefix = (*path, segment)
                path = prefix = canonical.setdefault(
                    tuple(map(identity_key, prefix)), prefix
                )
                existing = groups.get(prefix)
                if existing is None:
                    sibling_orders = [
                        value[0]
                        for key, value in groups.items()
                        if key[:-1] == prefix[:-1]
                    ]
                    groups[prefix] = (max(sibling_orders, default=-1) + 1, True)
                else:
                    groups[prefix] = (existing[0], True)
            declared = orders.get(identity_key(meme["filename"]), {})
            entries = []
            if path:
                entries.append((path, declared.get(path, order), 1))
            if remote_data.get("version") == 6:
                entries.extend(
                    (group, pos, 2) for group, pos in declared.items() if group != path
                )
            members[meme["filename"]] = entries
        return groups, members

    def pull_metadata_matches(self, remote_data, *, require_spelling=False):
        # 在同一只读快照中核验期望状态；这是状态证据而非精确事务 receipt
        groups, members = self._pull_metadata_plan(remote_data)
        with self._lock:
            conn = self._get_conn()
            conn.execute("SAVEPOINT pull_metadata_check")
            try:
                group_ids = {}
                for path, (order, derived) in groups.items():
                    parent_id = group_ids.get(path[:-1])
                    row = conn.execute(
                        "SELECT id, sort_order, derived FROM collections "
                        "WHERE name=? COLLATE PORTABLE_IDENTITY "
                        "AND parent_id IS ? ORDER BY id",
                        (path[-1], parent_id),
                    ).fetchone()
                    if row is None or row[1] != order or (derived and not row[2]):
                        return False
                    group_ids[path] = row[0]
                for order, meme in enumerate(remote_data.get("memes", [])):
                    rows = conn.execute(
                        "SELECT id, file_hash, rel_path, sort_order, original_name, "
                        "file_size, filename FROM memes WHERE filename=? "
                        "COLLATE PORTABLE_IDENTITY",
                        (meme["filename"],),
                    ).fetchall()
                    expected = (
                        meme["sha256"],
                        meme.get("dir", ""),
                        order,
                        meme["name"],
                        meme["file_size"],
                    )
                    if len(rows) != 1 or tuple(rows[0])[1:-1] != expected:
                        return False
                    if require_spelling and rows[0][-1] != meme["filename"]:
                        return False
                    actual = conn.execute(
                        "SELECT collection_id, sort_order, source_mask "
                        "FROM meme_collections WHERE meme_id=?",
                        (rows[0][0],),
                    ).fetchall()
                    expected_members = {
                        (group_ids[path], member_order, source)
                        for path, member_order, source in members[meme["filename"]]
                    }
                    if {tuple(row) for row in actual} != expected_members:
                        return False
                return True
            finally:
                conn.execute("RELEASE SAVEPOINT pull_metadata_check")

    def record_use(self, meme_id: int):
        with self._lock, self._write_transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO recent_uses (meme_id, used_at) "
                "VALUES (?, datetime('now','localtime'))",
                (meme_id,),
            )

    def remove_from_recent(self, meme_id: int):
        with self._lock, self._write_transaction() as conn:
            conn.execute("DELETE FROM recent_uses WHERE meme_id=?", (meme_id,))

    def clear_recent(self):
        with self._lock, self._write_transaction() as conn:
            conn.execute("DELETE FROM recent_uses")

    def get_recent(
        self,
        limit: int = 50,
        offset: int = 0,
        *,
        include_favorite: bool = False,
        keyword="",
        tags=(),
        options=None,
    ) -> List[dict]:
        """按最近使用时间分页查询表情（used_at 相同时以 meme_id 稳定排序）"""
        query = SqliteMemeQuery(
            keyword=keyword,
            tags=tuple(tags),
            offset=offset,
            limit=limit,
            include_favorite=include_favorite,
            recent_only=True,
            options=options,
        )
        return [dict(row) for row in self._adapter.search_rows(query)]

    def count_recent(self, *, keyword="", tags=(), options=None) -> int:
        """统计最近使用表情总数"""
        return self._adapter.count(
            SqliteMemeQuery(
                keyword=keyword, tags=tuple(tags), recent_only=True, options=options
            )
        )
