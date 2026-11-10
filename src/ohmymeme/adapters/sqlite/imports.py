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

    def insert_with_events(self, rows, operation_id, rejected, recipients):
        # 图库记录、receipt 与 held outbox 必须共用同一写事务。
        try:
            with self._database.write_unit() as conn:
                ids = [self._database.add_meme_in_unit(conn, **row) for row in rows]
                conn.execute(
                    "INSERT INTO operation_receipts(operation_id,kind,state) "
                    "VALUES(?, 'import', 'held')",
                    (operation_id,),
                )
                self._events.append(
                    conn,
                    operation_id,
                    "import.completed",
                    {
                        "operation_id": operation_id,
                        "imported_ids": ids,
                        "rejected": rejected,
                    },
                    recipients=recipients["import.completed"],
                )
                self._events.append(
                    conn,
                    operation_id,
                    "library.changed",
                    {"operation_id": operation_id},
                    recipients=recipients["library.changed"],
                )
                return ids
        except sqlite3.Error as error:
            raise RuntimeError("import_metadata_failed") from error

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
