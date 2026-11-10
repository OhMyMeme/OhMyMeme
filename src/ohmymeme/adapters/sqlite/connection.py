"""SQLite 连接、PRAGMA 配置、写事务与只读截止时间。"""

import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from ohmymeme.domain.collation import identity_compare

_PROGRESS_HANDLER_STEPS = 1000


def connect(database_path: Path | str) -> sqlite3.Connection:
    """按统一参数打开连接，结果行按列名访问。"""
    connection = sqlite3.connect(
        str(database_path), timeout=5.0, check_same_thread=False
    )
    connection.row_factory = sqlite3.Row
    return connection


def configure(connection: sqlite3.Connection) -> None:
    """每条连接都需设置的等待、日志模式和级联约束。"""
    connection.execute("PRAGMA busy_timeout=5000")
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA foreign_keys=ON")


def register_collation(connection: sqlite3.Connection) -> None:
    connection.create_collation("PORTABLE_IDENTITY", identity_compare)


@contextmanager
def transaction(connection: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """顶层写事务：无活动事务时 BEGIN IMMEDIATE，退出提交或回滚。

    已处于外层事务时不重复 BEGIN，也不替外层提交/回滚，避免把调用方的事务提前结束。
    """
    owned = not connection.in_transaction
    if owned:
        connection.execute("BEGIN IMMEDIATE")
    try:
        yield connection
        if owned:
            connection.commit()
    except BaseException:
        if owned and connection.in_transaction:
            connection.rollback()
        raise


@contextmanager
def read_deadline(
    connection: sqlite3.Connection, seconds: float
) -> Iterator[sqlite3.Connection]:
    """给当前连接的长读设截止时间，超时抛出 TimeoutError。

    只在测试或明确的长读保护路径使用，不作为全局策略；退出时清除进度回调。
    """
    if seconds <= 0:
        raise ValueError("read deadline must be positive")
    deadline = time.monotonic() + seconds
    expired = False

    def _progress() -> int:
        nonlocal expired
        if time.monotonic() >= deadline:
            expired = True
            return 1
        return 0

    handler: Callable[[], int] = _progress
    connection.set_progress_handler(handler, _PROGRESS_HANDLER_STEPS)
    try:
        yield connection
    except sqlite3.OperationalError as error:
        if expired:
            raise TimeoutError(f"read deadline of {seconds}s exceeded") from error
        raise
    finally:
        connection.set_progress_handler(None, 0)
