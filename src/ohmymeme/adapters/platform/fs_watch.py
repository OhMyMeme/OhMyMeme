"""文件系统实时监控 - 基于 watchdog 的目录监听适配器"""

import logging
import os
import threading
from pathlib import Path

from ohmymeme.domain.paths import is_delete_stage

logger = logging.getLogger(__name__)

# stop/join 兜底超时（秒），监听线程异常时不阻塞主流程过久
_JOIN_TIMEOUT = 5.0


def _make_handler(root, on_change):
    """惰性导入 watchdog 并构造把任意事件转发给 on_change 的处理器"""
    from watchdog.events import FileSystemEventHandler

    root = Path(os.path.abspath(root))

    def affects_cache(path, root_modified):
        # 暂存区可能已经移除，按事件路径判断，无需访问磁盘。
        if not path:
            return False
        try:
            relative = Path(os.path.abspath(os.fsdecode(path))).relative_to(root)
        except ValueError:
            return True
        if not relative.parts:
            # 部分后端在子项增删后额外派发根目录修改事件。
            return not root_modified
        return not is_delete_stage(relative.parts[0])

    class _ChangeHandler(FileSystemEventHandler):
        """把所有文件系统事件粗粒度转发给回调"""

        def on_any_event(self, event):
            """任一事件都触发一次回调（不做 debounce，交给消费方）"""
            try:
                root_modified = event.is_directory and event.event_type == "modified"
                if affects_cache(event.src_path, root_modified) or affects_cache(
                    event.dest_path, root_modified
                ):
                    on_change()
            except Exception as e:
                logger.warning("文件系统变化回调异常: %s", e)

    return _ChangeHandler()


def _stop_observer(observer):
    """停止单个 observer 并在超时内 join，异常一律吞掉"""
    try:
        observer.stop()
    except Exception:
        pass
    try:
        observer.join(_JOIN_TIMEOUT)
    except Exception:
        pass


class WatchdogFsWatcher:
    """watchdog 实现的文件系统监听器"""

    def __init__(self):
        self._observer = None
        self._lock = threading.Lock()

    def start(self, root, on_change):
        """递归监听 root，任一事件触发 on_change；不可用或调度失败返回 False"""
        # 重复 start 先停掉旧监听，避免叠加多个 observer
        self.stop()

        observer = None
        try:
            from watchdog.observers import Observer

            observer = Observer()
            observer.schedule(_make_handler(root, on_change), str(root), recursive=True)
            observer.daemon = True
            observer.start()
        except Exception as e:
            logger.warning("文件系统监听启动失败（忽略）: %s", e)
            if observer is not None:
                _stop_observer(observer)
            return False

        with self._lock:
            self._observer = observer
        return True

    def stop(self):
        """停止监听并回收线程；幂等，不阻塞主流程过久"""
        with self._lock:
            observer = self._observer
            self._observer = None
        if observer is not None:
            _stop_observer(observer)


def create_fs_watcher():
    """创建文件系统监听器（供后续消费方注入使用）"""
    return WatchdogFsWatcher()
