import sqlite3


class ImportMetadata:
    def __init__(self, database, events):
        if events is not None and events.database is not database:
            raise ValueError("event_store_database_mismatch")
        self._database = database
        self._events = events

    @property
    def has_events(self):
        return self._events is not None

    def get_by_hash(self, file_hash):
        try:
            return self._database.get_by_hash(file_hash)
        except sqlite3.Error as error:
            raise RuntimeError("import_metadata_failed") from error

    def delete_meme(self, meme_id):
        try:
            self._database.delete_meme(meme_id)
        except sqlite3.Error as error:
            raise RuntimeError("import_metadata_failed") from error

    def recipients(self):
        return {
            topic: self._events.recipients(topic)
            for topic in ("import.completed", "library.changed")
        }

    def insert_one(self, values):
        try:
            return self._database.add_meme(**values)
        except sqlite3.Error as error:
            raise RuntimeError("import_metadata_failed") from error

    def collections(self):
        # 在图库写门内读取分组身份及当前名称。
        return self._database.get_collections()

    def _ensure_group(self, conn, name, parent, identity):
        # 已选身份只允许匹配当前名称和父级，新建时禁止复用同名组。
        if identity is not None:
            if not conn.execute(
                "SELECT 1 FROM collections WHERE id=? AND parent_id IS ? "
                "AND name=? COLLATE BINARY",
                (identity, parent, name),
            ).fetchone():
                raise RuntimeError("collection_changed")
            return identity
        if conn.execute(
            "SELECT 1 FROM collections WHERE parent_id IS ? "
            "AND name=? COLLATE PORTABLE_IDENTITY",
            (parent, name),
        ).fetchone():
            raise RuntimeError("collection_changed")
        return conn.execute(
            "INSERT INTO collections(name,parent_id,derived) VALUES(?,?,1)",
            (name, parent),
        ).lastrowid

    def insert_grouped(self, target, rows, members, operation_id, rejected):
        # 文件已经就位，组、图片、成员、标签和凭据只提交一次。
        recipients = self.recipients() if self.has_events else None
        try:
            with self._database.write_unit() as conn:
                main, child = target["collection_path"]
                parent = self._ensure_group(conn, main, None, target["parent_id"])
                group = self._ensure_group(conn, child, parent, target["collection_id"])
                added = {
                    row["file_hash"]: self._database.add_meme_in_unit(conn, **row)
                    for row in rows
                }
                last = conn.execute(
                    "SELECT COALESCE(MAX(sort_order),-1) FROM meme_collections "
                    "WHERE collection_id=?",
                    (group,),
                ).fetchone()[0]
                outcomes = []
                for digest, original, options in members:
                    if original is None:
                        meme_id = added[digest]
                    else:
                        meme_id = original["id"]
                        if not conn.execute(
                            "SELECT 1 FROM memes WHERE id=? AND file_hash=? "
                            "AND filename=? AND rel_path=?",
                            (
                                meme_id,
                                digest,
                                original["filename"],
                                original["rel_path"],
                            ),
                        ).fetchone():
                            raise RuntimeError("original_changed")
                    position = options.get("position", last + 1)
                    inserted = conn.execute(
                        "INSERT INTO meme_collections "
                        "(meme_id,collection_id,sort_order,source_mask) "
                        "VALUES(?,?,?,?) ON CONFLICT(meme_id,collection_id) DO NOTHING",
                        (meme_id, group, position, 1 if original is None else 2),
                    ).rowcount
                    if not inserted:
                        outcomes.append((meme_id, "already_member"))
                        continue
                    last = max(last, position)
                    status = "imported" if original is None else "linked"
                    for tag in options.get("tags", []):
                        tag = tag.strip()
                        if not tag:
                            continue
                        conn.execute(
                            "INSERT OR IGNORE INTO tags(name) VALUES(?)", (tag,)
                        )
                        conn.execute(
                            "INSERT OR IGNORE INTO meme_tags(meme_id,tag_id) "
                            "SELECT ?,id FROM tags WHERE name=?",
                            (meme_id, tag),
                        )
                    outcomes.append((meme_id, status))
                self._record_import(
                    conn, operation_id, list(added.values()), rejected, recipients
                )
                return parent, group, outcomes
        except sqlite3.Error as error:
            raise RuntimeError("import_metadata_failed") from error

    def insert_with_events(self, rows, operation_id, rejected, recipients):
        # 图库记录、receipt 与 held outbox 必须共用同一写事务。
        try:
            with self._database.write_unit() as conn:
                ids = [self._database.add_meme_in_unit(conn, **row) for row in rows]
                self._record_import(conn, operation_id, ids, rejected, recipients)
                return ids
        except sqlite3.Error as error:
            raise RuntimeError("import_metadata_failed") from error

    def _record_import(self, conn, operation_id, ids, rejected, recipients):
        # 即使未启用事件，分组批次也依赖同事务凭据判断崩溃时是否已提交。
        conn.execute(
            "INSERT INTO operation_receipts(operation_id,kind,state) "
            "VALUES(?, 'import', 'held')",
            (operation_id,),
        )
        if recipients is None:
            return
        self._events.append(
            conn,
            operation_id,
            "import.completed",
            {"operation_id": operation_id, "imported_ids": ids, "rejected": rejected},
            recipients=recipients["import.completed"],
        )
        self._events.append(
            conn,
            operation_id,
            "library.changed",
            {"operation_id": operation_id},
            recipients=recipients["library.changed"],
        )

    def receipt_exists(self, operation_id):
        try:
            with self._database.write_unit() as conn:
                return (
                    conn.execute(
                        "SELECT 1 FROM operation_receipts "
                        "WHERE operation_id=? AND kind='import'",
                        (operation_id,),
                    ).fetchone()
                    is not None
                )
        except sqlite3.Error as error:
            raise RuntimeError("import_metadata_failed") from error

    def finish(self, operation_id, committed):
        # 幂等完成或撤销事件，并清除提交凭据。
        try:
            with self._database.write_unit() as conn:
                if committed:
                    conn.execute(
                        "UPDATE event_outbox SET state='ready' "
                        "WHERE operation_id=? AND state='held'",
                        (operation_id,),
                    )
                else:
                    conn.execute(
                        "DELETE FROM event_outbox "
                        "WHERE operation_id=? AND state='held'",
                        (operation_id,),
                    )
                conn.execute(
                    "DELETE FROM operation_receipts WHERE operation_id=?",
                    (operation_id,),
                )
        except sqlite3.Error as error:
            raise RuntimeError("import_metadata_failed") from error
