# pyright: basic

import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.application.library.watch import FolderWatch


class _ManualTimer:
    # 手动触发的 timer，不启动真实计时线程。
    def __init__(self, interval, callback):
        # 保存退避延时和回调以便精确断言。
        self.interval = interval
        self.callback = callback
        self.cancelled = False

    def start(self):
        # 测试由 fire 显式推进时钟。
        pass

    def cancel(self):
        # 停止后模拟 timer 不再执行。
        self.cancelled = True

    def fire(self):
        # 只触发尚未取消的计时器。
        if not self.cancelled:
            self.callback()


def test_container_injects_watcher_factory_and_webui_starts_it(tmp_path, monkeypatch):
    from ohmymeme.adapters.platform import fs_watch
    from ohmymeme.composition.container import Container
    from ohmymeme.presentation.desktop.window_manager import WebUI

    factory = Mock()
    monkeypatch.setattr(fs_watch, "create_fs_watcher", factory)
    container = Container.__new__(Container)
    container.assets = SimpleNamespace(cache_dir=tmp_path)
    watch = container.create_folder_watch(Mock())
    assert watch._watcher_factory is factory

    created = Mock()
    webui = SimpleNamespace(
        _folder_watch=None,
        _container=SimpleNamespace(create_folder_watch=Mock(return_value=created)),
        _folder_watch_job=Mock(),
    )
    WebUI._start_folder_watch(webui)
    webui._container.create_folder_watch.assert_called_once_with(
        webui._folder_watch_job
    )
    created.start.assert_called_once_with()


def test_busy_job_retries_without_another_event(tmp_path, monkeypatch):
    # mutation busy 后没有新 FS 事件，也会由复用 timer 的退避补跑。
    from ohmymeme.application.library.errors import RemoteMutationBusyError

    monkeypatch.setattr(
        "ohmymeme.application.library.watch.threading.Timer", _ManualTimer
    )
    job = Mock(side_effect=[RemoteMutationBusyError("library-state"), None])
    watch = FolderWatch(tmp_path, job, Mock())
    watch._running = True
    watch._run_job()
    timer = watch._debounce_timer
    assert timer is not None
    assert timer.interval >= 1
    assert job.call_count == 1
    timer.fire()
    assert watch._wake.is_set()
    watch._wake.clear()
    watch._run_job()
    assert job.call_count == 2
    assert watch._retry_delay == 0
    assert watch._debounce_timer is None
    watch.stop()


def test_publish_failure_retries_without_new_fs_event(tmp_path, monkeypatch):
    # manifest_pending 与 watcher 退避组合，发布失败无需新事件即可恢复。
    from ohmymeme.adapters.filesystem.folder_scan import FolderScanner
    from ohmymeme.application.library.folders import FolderSyncService

    monkeypatch.setattr(
        "ohmymeme.application.library.watch.threading.Timer", _ManualTimer
    )
    publish = Mock(side_effect=[OSError("manifest failed"), None])
    from contextlib import nullcontext

    folders = FolderSyncService(
        SimpleNamespace(cache_dir=tmp_path), Mock(), FolderScanner(), publish,
        mutation_coordinator=SimpleNamespace(mutation=lambda _name: nullcontext(None)),
    )
    folders._rebuild = Mock(side_effect=[{"renamed": 1}, {}])
    watch = FolderWatch(tmp_path, folders.rebuild, Mock())
    watch._running = True
    watch._run_job()
    assert folders._manifest_pending
    watch._debounce_timer.fire()
    watch._wake.clear()
    watch._run_job()
    assert publish.call_count == 2
    assert not folders._manifest_pending
    watch.stop()


def test_failed_job_backoff_is_capped_and_warning_is_not_repeated(
    tmp_path, monkeypatch, caplog
):
    # 永久错误不会忙循环刷 warning，重试延时始终封顶 60 秒。
    monkeypatch.setattr(
        "ohmymeme.application.library.watch.threading.Timer", _ManualTimer
    )
    watch = FolderWatch(tmp_path, Mock(side_effect=OSError("offline")), Mock())
    watch._running = True
    intervals = []
    for _ in range(10):
        watch._run_job()
        timer = watch._debounce_timer
        intervals.append(timer.interval)
        timer.fire()
        watch._wake.clear()
    assert intervals == sorted(intervals)
    assert intervals[-1] == 60
    assert (
        sum(
            "目录监控任务失败" in record.message and record.levelname == "WARNING"
            for record in caplog.records
        )
        == 1
    )
    watch.stop()


def test_stop_cancels_retry_and_late_failure_does_not_reschedule(tmp_path, monkeypatch):
    # stop 取消重试 timer；job 中途 stop 后的异常也不能重新调度。
    monkeypatch.setattr(
        "ohmymeme.application.library.watch.threading.Timer", _ManualTimer
    )
    job = Mock(side_effect=OSError("offline"))
    watch = FolderWatch(tmp_path, job, Mock())
    watch._running = True
    watch._run_job()
    timer = watch._debounce_timer
    watch.stop()
    assert timer.cancelled
    timer.fire()
    watch._run_job()
    assert job.call_count == 1
    assert watch._debounce_timer is None

    def stopped_job():
        # 模拟 job 停止自身后才冒出异常。
        watch.stop()
        raise OSError("late failure")

    watch._job = stopped_job
    watch._stopping = False
    watch._running = True
    watch._wake.clear()
    watch._run_job()
    assert watch._debounce_timer is None


def test_webui_watch_failure_propagates_for_retry():
    # WebUI 不吞掉管线异常，交给 FolderWatch 统一节流与重试。
    from ohmymeme.presentation.desktop.window_manager import WebUI

    webui = object.__new__(WebUI)
    webui._container = SimpleNamespace(
        folders=SimpleNamespace(scan_and_rebuild=Mock(side_effect=OSError("publish")))
    )
    with pytest.raises(OSError, match="publish"):
        webui._folder_watch_job()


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


def test_timer_start_failure_allows_next_file_burst(tmp_path, monkeypatch):
    # 首轮交给现有工作线程，后续事件仍能创建新定时器。
    monkeypatch.setattr(threading, "Timer", _ManualTimer)
    monkeypatch.setattr(_ManualTimer, "start", Mock(side_effect=[RuntimeError(), None]))
    watch = FolderWatch(tmp_path, Mock(), Mock())
    watch.notify()
    assert watch._wake.is_set()
    assert watch._debounce_timer is None
    watch.notify()
    assert watch._debounce_timer is not None


def test_batch_moves_delay_one_timer_until_last_event(tmp_path, monkeypatch):
    # 一批图片只用一个初始定时器，最后一次移动后仍保留完整去抖窗口。
    clock = Mock(return_value=10)
    monkeypatch.setattr("ohmymeme.application.library.watch.monotonic", clock)
    monkeypatch.setattr(threading, "Timer", _ManualTimer)
    watch = FolderWatch(tmp_path, Mock(), Mock())
    watch.notify()
    first = watch._debounce_timer
    clock.return_value = 11
    for _ in range(419):
        watch.notify()
    assert watch._debounce_timer is first
    clock.return_value = 11.5
    first.fire()
    assert not watch._wake.is_set()
    assert watch._debounce_timer.interval == 1
    clock.return_value = 12.5
    watch._debounce_timer.fire()
    assert watch._wake.is_set()
    assert watch._debounce_timer is None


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
    # WebUI 只委托容器已装配的扫描重建管线，不传入旁路扫描器。
    from ohmymeme.presentation.desktop.window_manager import WebUI

    calls = []
    webui = object.__new__(WebUI)

    def pipeline():
        calls.append("pipeline")
        return 0, {}

    webui._container = SimpleNamespace(
        folders=SimpleNamespace(scan_and_rebuild=pipeline)
    )

    # When: 调用重扫
    result = WebUI.rescan_cache(webui)

    # 返回形状保持 bool，扫描与写门归管线所有。
    assert result is True
    assert calls == ["pipeline"]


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
    webui._floating = Mock()
    webui._scan_cache_root = Mock()
    webui._container = SimpleNamespace(
        folders=SimpleNamespace(scan_and_rebuild=Mock(return_value=(2, {})))
    )

    # When: 监控任务执行一次
    WebUI._folder_watch_job(webui)

    # Then: 仍然刷新前端，新表情立即可见
    assert adapter.calls == ["refreshMemes();refreshCollections();refreshTags();"]
    webui._floating.refresh.assert_called_once_with()


def test_folder_watch_job_skips_refresh_without_changes():
    # Given: 新增为 0 且重建汇总为空
    from ohmymeme.presentation.desktop.window_manager import WebUI

    webui = object.__new__(WebUI)
    adapter = _FakeAdapter()
    webui._pywebview = adapter
    webui._floating = Mock()
    webui._scan_cache_root = Mock()
    webui._container = SimpleNamespace(
        folders=SimpleNamespace(scan_and_rebuild=Mock(return_value=(0, {})))
    )

    # When: 监控任务执行一次
    WebUI._folder_watch_job(webui)

    # Then: 不做无意义刷新
    assert adapter.calls == []
    webui._floating.refresh.assert_not_called()
