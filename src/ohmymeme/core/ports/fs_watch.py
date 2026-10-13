"""文件系统变化监听端口。"""

from collections.abc import Callable
from typing import Protocol


class FsWatcherPort(Protocol):
    """粗粒度的文件系统变化通知端口。

    实现只需在监听到变化时至少回调一次 ``on_change``，允许重复、合并与延迟
    （各平台的监听语义不同）。消费者必须自行重扫目录确认实际状态：事件可能
    丢失或溢出，重扫是唯一可靠的兜底。回调在监听线程上执行，禁止在回调里做
    长事务或阻塞操作。
    """

    def start(self, root: str, on_change: Callable[[], None]) -> bool: ...

    def stop(self) -> None: ...
