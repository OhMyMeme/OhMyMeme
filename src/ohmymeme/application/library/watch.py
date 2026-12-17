"""通过注入的监听器将目录事件协调成去抖、串行与兜底重建。"""

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from time import monotonic

from ohmymeme.ports.fs_watch import FsWatcherPort

logger = logging.getLogger(__name__)

# stop() 唤醒工作线程后的 join 兜底超时（秒）
_JOIN_TIMEOUT = 5.0


class FolderWatch:
    """把文件系统变化事件去抖、串行地转换成一次重建任务。

    - notify() 由监听线程调用：去抖窗口内的多次事件合并为一次调度。
    - 单工作线程串行执行 job；job 运行期间的新事件在本轮结束后补跑一轮，不丢事件。
    - start() 启动监听；监听不可用时启用低频兜底重扫。
    - stop() 停监听、停兜底并回收工作线程，幂等；stop 后 notify 不再调度。
    """

    def __init__(
        self,
        cache_dir: Path | str,
        job: Callable[[], None],
        watcher_factory: Callable[[], FsWatcherPort],
        debounce: float = 1.5,
        fallback_interval: float = 60.0,
    ) -> None:
        self._cache_dir = Path(cache_dir)
        self._job = job
        self._watcher_factory = watcher_factory
        self._debounce = debounce
        self._fallback_interval = fallback_interval
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._watcher = None
        self._thread = None
        self._debounce_timer = None
        self._event_deadline = None
        self._fallback_timer = None
        self._running = False
        self._stopping = False
        self._retry_delay = 0.0

    def start(self) -> bool:
        """启动监听与工作线程；监听不可用时启用兜底。重复调用幂等"""
        with self._lock:
            if self._running:
                return True
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError("目录监控任务尚未排空")
            self._running = True
            self._stopping = False
            self._wake.clear()
            thread = threading.Thread(target=self._worker, daemon=True)
            self._thread = thread
        thread.start()
        started = self._start_watcher()
        if started:
            logger.info("目录实时监控已启动: %s", self._cache_dir)
        else:
            logger.warning("目录实时监控不可用，改用兜底重扫: %s", self._cache_dir)
            self._start_fallback()
        return started

    def stop(self) -> bool:
        """停监听、停兜底并回收工作线程；幂等，stop 后不再调度"""
        with self._lock:
            self._stopping = True
            self._running = False
            watcher = self._watcher
            self._watcher = None
            debounce_timer = self._debounce_timer
            self._debounce_timer = None
            self._event_deadline = None
            fallback_timer = self._fallback_timer
            self._fallback_timer = None
            thread = self._thread
        if debounce_timer is not None:
            debounce_timer.cancel()
        if fallback_timer is not None:
            fallback_timer.cancel()
        if watcher is not None:
            try:
                watcher.stop()
            except Exception as e:
                logger.warning("停止目录监控失败（忽略）: %s", e)
        self._wake.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(_JOIN_TIMEOUT)
        drained = thread is None or not thread.is_alive()
        if drained:
            with self._lock:
                if self._thread is thread:
                    self._thread = None
        return drained

    def rebind(self, cache_dir):
        # 仅已停止并排空的监听器可以切根，不与旧任务重叠。
        with self._lock:
            if self._running or (self._thread is not None and self._thread.is_alive()):
                raise RuntimeError("目录监控任务尚未排空")
            self._cache_dir = Path(cache_dir)

    def notify(self) -> None:
        """监听回调：去抖合并窗口内的多次事件为一次任务调度"""
        with self._lock:
            if self._stopping:
                return
            # 连续搬图只延后截止时间，避免每个文件事件都创建定时线程。
            pending = self._event_deadline is not None
            self._event_deadline = monotonic() + self._debounce
            if pending:
                return
            if self._debounce_timer is not None:
                self._debounce_timer.cancel()
            self._schedule_debounce(self._debounce)
        logger.debug("目录变化已排入去抖队列")

    def _schedule_debounce(self, delay):
        # 在锁内登记定时器，已取消的回调不能清除新一轮调度。
        timer = threading.Timer(delay, lambda: self._on_debounce(timer))
        timer.daemon = True
        self._debounce_timer = timer
        try:
            timer.start()
        except RuntimeError:
            # 线程资源不足时交给已有工作线程，失败退避不能立即自旋。
            self._debounce_timer = None
            if self._event_deadline is not None:
                self._event_deadline = None
                self._wake.set()
            logger.warning("目录监控定时器启动失败", exc_info=True)

    def _on_debounce(self, timer) -> None:
        # 有新事件时只补等剩余时间，退避重试按原定时间唤醒。
        with self._lock:
            if self._stopping or self._debounce_timer is not timer:
                return
            if self._event_deadline is not None:
                remaining = self._event_deadline - monotonic()
                if remaining > 0:
                    self._schedule_debounce(remaining)
                    return
                self._event_deadline = None
            self._debounce_timer = None
            self._wake.set()

    def _start_watcher(self) -> bool:
        # 创建并启动监听器；异常一律视为不可用
        try:
            watcher = self._watcher_factory()
            started = bool(watcher.start(str(self._cache_dir), self.notify))
        except Exception as e:
            logger.warning("目录监控启动异常（忽略）: %s", e)
            return False
        if not started:
            return False
        with self._lock:
            self._watcher = watcher
        return True

    def _start_fallback(self) -> None:
        # 无实时监听时按固定间隔唤醒工作线程，覆盖无事件环境
        with self._lock:
            if self._stopping:
                return
            timer = threading.Timer(self._fallback_interval, self._on_fallback)
            timer.daemon = True
            self._fallback_timer = timer
            timer.start()
        logger.info("目录兜底重扫已启用，间隔 %.0f 秒", self._fallback_interval)

    def _on_fallback(self) -> None:
        # 兜底到点：唤醒工作线程执行任务并重排下一次
        with self._lock:
            self._fallback_timer = None
            if self._stopping:
                return
        self._wake.set()
        self._start_fallback()

    def _worker(self) -> None:
        # 单工作线程：等待唤醒后串行执行任务，运行期间的新事件在本轮后补跑
        while True:
            self._wake.wait()
            with self._lock:
                if self._stopping:
                    return
                self._wake.clear()
            self._run_job()

    def _run_job(self) -> None:
        # 失败复用去抖 timer 做封顶退避；持续失败仅首次告警。
        with self._lock:
            if self._stopping:
                return
        try:
            self._job()
            with self._lock:
                self._retry_delay = 0.0
            logger.debug("目录监控任务执行完成")
        except Exception as e:
            with self._lock:
                first_failure = not self._retry_delay
                self._retry_delay = min(
                    60.0, self._retry_delay * 2 or max(1.0, self._debounce)
                )
                if (
                    self._running
                    and not self._stopping
                    and self._debounce_timer is None
                    and not self._wake.is_set()
                ):
                    self._schedule_debounce(self._retry_delay)
            log = logger.warning if first_failure else logger.debug
            log("目录监控任务失败（退避后重试）: %s", e)
