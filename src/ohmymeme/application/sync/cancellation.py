"""同步操作共享的协作式取消与单调时钟截止时间。"""

import threading
import time

from .backends import SyncError


class CancellationToken:
    # 取消信号只通知执行者停止，不代表工作线程已经排空。
    def __init__(self, operation=None, deadline=None):
        self._event = threading.Event()
        self._operation = operation
        self._deadline = deadline

    def cancel(self):
        # 所有相位共享停止信号，不在这里释放任何资源。
        self._event.set()

    def phase(self, timeout):
        # 子相位只能缩短总截止时间，不能重新延长上层预算。
        if timeout <= 0:
            raise ValueError("phase timeout must be positive")
        deadline = time.monotonic() + timeout
        if self._deadline is not None:
            deadline = min(deadline, self._deadline)
        child = type(self)(self._operation, deadline)
        child._event = self._event
        return child

    @property
    def cancelled(self):
        return self._event.is_set() or bool(
            self._operation and self._operation.cancel_requested
        )

    @property
    def expired(self):
        return self._deadline is not None and time.monotonic() >= self._deadline

    def check(self):
        if self.cancelled:
            raise SyncError("同步已取消")
        if self.expired:
            raise SyncError("同步操作超时")
