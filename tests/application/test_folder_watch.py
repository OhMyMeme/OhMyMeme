# pyright: basic

import threading
import time

from ohmymeme.app.folder_watch import FolderWatch


class _FakeWatcher:
    """记录 start/stop 调用并可按需返回启动失败的假监听器。"""

    def __init__(self, started=True):
        self.started = started
        self.root = None
        self.on_change = None
        self.stop_calls = 0

    def start(self, root, on_change):
        self.root = root
        self.on_change = on_change
        return self.started

    def stop(self):
        self.stop_calls += 1


def _wait_until(predicate, timeout=2.0, interval=0.01):
    # 轮询等待条件成立，超时返回最终判定
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def test_debounce_merges_burst_into_single_job(tmp_path):
    # Given: 一个记录调用次数的 job 与 0.1 秒去抖窗口的协调器
    calls = []
    watch = FolderWatch(
        tmp_path,
        lambda: calls.append(1),
        watcher_factory=lambda: _FakeWatcher(True),
        debounce=0.1,
    )
    watch.start()
    try:
        # When: 短窗内连续通知多次
        for _ in range(5):
            watch.notify()
        # Then: 只执行一次 job
        assert _wait_until(lambda: len(calls) == 1)
        time.sleep(0.3)
        assert calls == [1]
    finally:
        watch.stop()


def test_events_during_job_run_are_not_dropped(tmp_path):
    # Given: 一个受控阻塞的 job，便于在运行期再次通知
    started = threading.Event()
    release = threading.Event()
    calls = []

    def job():
        calls.append(1)
        started.set()
        release.wait(2.0)

    watch = FolderWatch(
        tmp_path,
        job,
        watcher_factory=lambda: _FakeWatcher(True),
        debounce=0.05,
    )
    watch.start()
    try:
        watch.notify()
        assert _wait_until(started.is_set)
        # When: job 运行期间再次通知
        watch.notify()
        assert len(calls) == 1
        release.set()
        # Then: 本轮结束后补跑一轮，事件不丢
        assert _wait_until(lambda: len(calls) == 2)
    finally:
        release.set()
        watch.stop()


def test_stop_is_idempotent_and_halts_scheduling(tmp_path):
    # Given: 已启动的协调器
    calls = []
    watcher = _FakeWatcher(True)
    watch = FolderWatch(
        tmp_path,
        lambda: calls.append(1),
        watcher_factory=lambda: watcher,
        debounce=0.05,
    )
    watch.start()
    thread = watch._thread
    # When: 连续停止两次
    watch.stop()
    watch.stop()
    # Then: 监听只停一次、工作线程已退出
    assert watcher.stop_calls == 1
    assert thread is not None and not thread.is_alive()
    # Then: stop 后 notify 不再调度 job
    watch.notify()
    time.sleep(0.2)
    assert calls == []


def test_unavailable_watcher_enables_fallback(tmp_path):
    # Given: 启动失败的监听器与 0.05 秒兜底间隔
    calls = []
    watch = FolderWatch(
        tmp_path,
        lambda: calls.append(1),
        watcher_factory=lambda: _FakeWatcher(False),
        debounce=0.05,
        fallback_interval=0.05,
    )
    # When: 启动
    assert watch.start() is False
    try:
        # Then: 无事件也反复执行 job
        assert _wait_until(lambda: len(calls) >= 2)
    finally:
        watch.stop()


def test_available_watcher_skips_fallback(tmp_path):
    # Given: 启动成功的监听器与极短兜底间隔
    calls = []
    watch = FolderWatch(
        tmp_path,
        lambda: calls.append(1),
        watcher_factory=lambda: _FakeWatcher(True),
        debounce=0.05,
        fallback_interval=0.05,
    )
    # When: 启动
    assert watch.start() is True
    try:
        time.sleep(0.25)
        # Then: 未启用兜底，无事件时不执行 job
        assert calls == []
        assert watch._fallback_timer is None
    finally:
        watch.stop()


def test_rescan_cache_triggers_folder_rebuild():
    # Given: 绕过重量级构造的 WebUI 实例，记录 scan 与重建调用
    from ohmymeme.presentation.desktop.window_manager import WebUI

    calls = []
    webui = object.__new__(WebUI)
    webui.scan_cache = lambda: calls.append("scan")
    webui._rebuild_folder_grouping = lambda: calls.append("rebuild") or {}

    # When: 调用重扫
    result = WebUI.rescan_cache(webui)

    # Then: 先扫描再重建，返回形状保持 bool
    assert result is True
    assert calls == ["scan", "rebuild"]


class _FakeAdapter:
    """记录 evaluate_main 脚本的假 pywebview 边界。"""

    def __init__(self):
        self.calls = []

    def evaluate_main(self, script):
        self.calls.append(script)


def test_folder_watch_job_refreshes_when_only_new_files_added():
    # Given: 扫描报出新增文件而重建汇总为空（新文件落在根目录）
    from ohmymeme.presentation.desktop.window_manager import WebUI

    webui = object.__new__(WebUI)
    adapter = _FakeAdapter()
    webui._pywebview = adapter
    webui.scan_cache = lambda: 2
    webui._rebuild_folder_grouping = lambda: {}

    # When: 监控任务执行一次
    WebUI._folder_watch_job(webui)

    # Then: 仍然刷新前端，新表情立即可见
    assert adapter.calls == ["refreshMemes();refreshTags();refreshCollections();"]


def test_folder_watch_job_skips_refresh_without_changes():
    # Given: 新增为 0 且重建汇总为空
    from ohmymeme.presentation.desktop.window_manager import WebUI

    webui = object.__new__(WebUI)
    adapter = _FakeAdapter()
    webui._pywebview = adapter
    webui.scan_cache = lambda: 0
    webui._rebuild_folder_grouping = lambda: {}

    # When: 监控任务执行一次
    WebUI._folder_watch_job(webui)

    # Then: 不做无意义刷新
    assert adapter.calls == []
