"""文件系统实时监控适配器测试（离线、真实临时目录）。"""

import sys
import threading
import time

import pytest

pytest.importorskip("watchdog")

from ohmymeme.integrations.platform.fs_watch import (  # noqa: E402
    WatchdogFsWatcher,
    create_fs_watcher,
)

# 单次回调等待超时（秒）；跨平台监听就绪存在竞态，取值放宽
WAIT = 5.0


def _eventually(event, action):
    """重复执行 action 直到回调触发或总超时（规避监听就绪竞态）"""
    deadline = time.monotonic() + WAIT
    while True:
        action()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return event.is_set()
        if event.wait(min(0.5, remaining)):
            return True


def test_watch_root_file_change_triggers_callback(tmp_path):
    """根目录写文件应触发回调"""
    event = threading.Event()
    watcher = WatchdogFsWatcher()
    target = tmp_path / "a.txt"
    try:
        assert watcher.start(str(tmp_path), event.set) is True
        assert _eventually(event, lambda: target.write_text("x", encoding="utf-8"))
    finally:
        watcher.stop()


def test_watch_recursive_subdirectory_change_triggers_callback(tmp_path):
    """新建子目录并在其中写文件应触发回调（递归）"""
    event = threading.Event()
    watcher = WatchdogFsWatcher()
    sub = tmp_path / "sub"

    def action():
        sub.mkdir(exist_ok=True)
        (sub / "b.txt").write_text("y", encoding="utf-8")

    try:
        assert watcher.start(str(tmp_path), event.set) is True
        assert _eventually(event, action)
    finally:
        watcher.stop()


def test_stop_is_idempotent(tmp_path):
    """stop 重复调用应安全"""
    watcher = WatchdogFsWatcher()
    assert watcher.start(str(tmp_path), lambda: None) is True
    watcher.stop()
    watcher.stop()


def test_start_returns_false_when_watchdog_unavailable(tmp_path, monkeypatch):
    """watchdog 不可用时 start 返回 False"""
    # 同进程内 watchdog.observers 可能已被其它用例导入并缓存，需一并屏蔽
    monkeypatch.setitem(sys.modules, "watchdog", None)
    monkeypatch.setitem(sys.modules, "watchdog.observers", None)
    watcher = create_fs_watcher()
    assert watcher.start(str(tmp_path), lambda: None) is False
    watcher.stop()
