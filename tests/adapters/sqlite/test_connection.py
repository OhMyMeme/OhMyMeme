import sqlite3

import pytest

from ohmymeme.adapters.sqlite.connection import (
    configure,
    connect,
    read_deadline,
    transaction,
)


def test_configure_sets_the_shared_busy_timeout_wal_and_foreign_keys(tmp_path):
    connection = connect(tmp_path / "store.db")
    try:
        configure(connection)
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.row_factory is sqlite3.Row
    finally:
        connection.close()


def test_transaction_commits_and_rolls_back_writes(tmp_path):
    connection = connect(tmp_path / "store.db")
    try:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        connection.commit()

        with transaction(connection):
            connection.execute("INSERT INTO items (name) VALUES ('kept')")

        with pytest.raises(RuntimeError):
            with transaction(connection):
                connection.execute("INSERT INTO items (name) VALUES ('dropped')")
                raise RuntimeError("boom")

        names = [row[0] for row in connection.execute("SELECT name FROM items")]
        assert names == ["kept"]
        assert not connection.in_transaction
    finally:
        connection.close()


def test_transaction_does_not_commit_an_outer_transaction(tmp_path):
    connection = connect(tmp_path / "store.db")
    try:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        connection.commit()

        connection.execute("BEGIN IMMEDIATE")
        connection.execute("INSERT INTO items (name) VALUES ('outer')")
        with transaction(connection):
            connection.execute("INSERT INTO items (name) VALUES ('inner')")
        assert connection.in_transaction
        connection.commit()

        assert connection.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 2
    finally:
        connection.close()


def test_failed_commit_rolls_back_and_connection_remains_usable(tmp_path):
    connection = connect(tmp_path / "store.db")
    try:
        configure(connection)
        connection.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
        connection.execute(
            "CREATE TABLE child (parent_id INTEGER REFERENCES parent(id) "
            "DEFERRABLE INITIALLY DEFERRED)"
        )
        with pytest.raises(sqlite3.IntegrityError):
            with transaction(connection):
                connection.execute("INSERT INTO child VALUES (1)")
        assert not connection.in_transaction
        assert connection.execute("SELECT COUNT(*) FROM child").fetchone()[0] == 0
        with transaction(connection):
            connection.execute("INSERT INTO parent VALUES (1)")
            connection.execute("INSERT INTO child VALUES (1)")
    finally:
        connection.close()


def test_read_deadline_interrupts_a_long_read_and_clears_the_handler(tmp_path):
    connection = connect(tmp_path / "store.db")
    try:
        with pytest.raises(TimeoutError):
            with read_deadline(connection, 0.01):
                connection.execute(
                    "WITH RECURSIVE c(x) AS ("
                    "VALUES(1) UNION ALL SELECT x+1 FROM c WHERE x < 3000000"
                    ") SELECT COUNT(*) FROM c"
                ).fetchone()
        assert connection.execute("SELECT 1").fetchone()[0] == 1
    finally:
        connection.close()
