"""MemeDB 统一写事务：注入 sqlite3.Error 后回滚，数据保持原状。"""

import sqlite3

import pytest

from ohmymeme.adapters.sqlite.store import MemeDB


class _RecordingConnection:
    """包装真实连接：记录提交/回滚，并在第 N 次写语句后注入失败"""

    _WRITE_KEYWORDS = ("INSERT", "UPDATE", "DELETE")

    def __init__(self, connection, fail_on_write=0):
        self._connection = connection
        self._fail_on_write = fail_on_write
        self.writes = 0
        self.commits = 0
        self.rollbacks = 0

    def execute(self, sql, parameters=()):
        cursor = self._connection.execute(sql, parameters)
        if sql.lstrip().upper().startswith(self._WRITE_KEYWORDS):
            self.writes += 1
            if self._fail_on_write and self.writes >= self._fail_on_write:
                raise sqlite3.Error("injected write failure")
        return cursor

    @property
    def in_transaction(self):
        return self._connection.in_transaction

    def executemany(self, sql, parameters):
        return self._connection.executemany(sql, parameters)

    def commit(self):
        self.commits += 1
        self._connection.commit()

    def rollback(self):
        self.rollbacks += 1
        self._connection.rollback()


def _seed_meme(db):
    return {"meme_id": db.add_meme("a.png", file_hash="hash-a")}


def _seed_tagged_meme(db):
    meme_id = db.add_meme("a.png", file_hash="hash-a")
    db.set_meme_tags(meme_id, ["old"])
    return {"meme_id": meme_id}


def _seed_membership(db):
    payload = _seed_meme(db)
    payload["collection_id"] = db.create_collection("group")
    return payload


def _seed_recent(db):
    payload = _seed_meme(db)
    db.record_use(payload["meme_id"])
    return payload


_CASES = [
    pytest.param(
        _seed_meme,
        lambda db, payload: db.update_meme(payload["meme_id"], original_name="renamed"),
        lambda db, payload: db.get_by_id(payload["meme_id"])["original_name"],
        "",
        id="update_meme",
    ),
    pytest.param(
        _seed_tagged_meme,
        lambda db, payload: db.set_meme_tags(payload["meme_id"], ["new"]),
        lambda db, payload: db.get_meme_tags(payload["meme_id"]),
        ["old"],
        id="set_meme_tags",
    ),
    pytest.param(
        _seed_meme,
        lambda db, payload: db.toggle_favorite(payload["meme_id"]),
        lambda db, payload: db.is_favorite(payload["meme_id"]),
        False,
        id="toggle_favorite",
    ),
    pytest.param(
        _seed_meme,
        lambda db, payload: db.create_collection("new-group"),
        lambda db, payload: db.collection_exists("new-group"),
        False,
        id="create_collection",
    ),
    pytest.param(
        _seed_membership,
        lambda db, payload: db.add_to_collection(
            payload["meme_id"], payload["collection_id"]
        ),
        lambda db, payload: db.meme_collection_ids(payload["meme_id"]),
        [],
        id="add_to_collection",
    ),
    pytest.param(
        _seed_recent,
        lambda db, payload: db.remove_from_recent(payload["meme_id"]),
        lambda db, payload: db.count_recent(),
        1,
        id="remove_from_recent",
    ),
]


@pytest.mark.parametrize(("seed", "invoke", "observe", "expected"), _CASES)
def test_write_failure_rolls_back_and_keeps_data(
    tmp_path, monkeypatch, seed, invoke, observe, expected
):
    db = MemeDB(tmp_path / "memes.db")
    try:
        payload = seed(db)
        recorder = _RecordingConnection(db._adapter.connection(), fail_on_write=1)
        monkeypatch.setattr(MemeDB, "_get_conn", lambda self: recorder)

        with pytest.raises(sqlite3.Error):
            invoke(db, payload)

        assert recorder.rollbacks == 1
        assert recorder.commits == 0
        assert observe(db, payload) == expected
    finally:
        db.close()


def test_write_success_commits_once_without_rollback(tmp_path, monkeypatch):
    db = MemeDB(tmp_path / "memes.db")
    try:
        payload = _seed_meme(db)
        recorder = _RecordingConnection(db._adapter.connection())
        monkeypatch.setattr(MemeDB, "_get_conn", lambda self: recorder)

        db.update_meme(payload["meme_id"], original_name="renamed")

        assert recorder.commits == 1
        assert recorder.rollbacks == 0
        assert db.get_by_id(payload["meme_id"])["original_name"] == "renamed"
    finally:
        db.close()
