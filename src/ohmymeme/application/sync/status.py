"""同步进度状态与旧模块入口兼容状态。"""

import copy
import threading
import time

# 仅旧模块入口使用的进度；容器路径使用 SyncService 自有状态。
_SYNC_DEFAULTS = {
    "status": "idle",  # idle | uploading | downloading | done | error
    "direction": "",  # upload | download
    "progress": 0,  # 0-100
    "files_done": 0,
    "files_total": 0,
    "bytes_done": 0,
    "bytes_total": 0,
    "current_file": "",
    "speed": 0,  # bytes/sec
    "start_time": 0,
    "results": None,
    "error": "",
    "failed_items": [],  # [{filename, status: error|unknown, error}]
}
_sync_state = copy.deepcopy(_SYNC_DEFAULTS)
_sync_lock = threading.Lock()


def _current_runtime():
    # 延迟导入避免 service 与 status 的模块级循环依赖。
    from .service import _runtime

    return _runtime()


def _reset_sync_state(direction, files_total, bytes_total):
    # 在同一状态锁内重置本轮计数。
    _update_sync_state(
        status="idle",
        direction=direction,
        progress=0,
        files_done=0,
        files_total=files_total,
        bytes_done=0,
        bytes_total=bytes_total,
        current_file="",
        speed=0,
        start_time=0,
        results=None,
        error="",
        failed_items=[],
    )


def _update_sync_state(**kw):
    # 写入当前实例的进度，旧入口才回退模块状态。
    state, lock = _progress_state()
    with lock:
        state.update(**kw)
    runtime = _current_runtime()
    if runtime is not None and runtime.operation is not None and "progress" in kw:
        runtime.operation.update_progress(min(1.0, max(0.0, kw["progress"] / 100)))


def _progress_state():
    # ContextVar 只负责传播所属实例，不再共享可变进度。
    runtime = _current_runtime()
    if runtime is not None and runtime.progress is not None:
        return runtime.progress, runtime.progress_lock
    return _sync_state, _sync_lock


def _increment_sync_progress(files_add=0, bytes_add=0, current_file=""):
    """原子递增进度计数器（多线程安全）"""
    state, lock = _progress_state()
    with lock:
        state["files_done"] += files_add
        state["bytes_done"] += bytes_add
        if current_file:
            state["current_file"] = current_file
        progress = min(0.99, state["files_done"] / max(1, state["files_total"]))
    runtime = _current_runtime()
    if runtime is not None and runtime.operation is not None:
        runtime.operation.update_progress(progress)


def get_sync_progress() -> dict:
    """返回当前同步进度（供 JS 轮询）"""
    state, lock = _progress_state()
    with lock:
        s = copy.deepcopy(state)
    if s["start_time"] > 0 and s["status"] in ("uploading", "downloading"):
        elapsed = max(time.time() - s["start_time"], 0.001)
        s["speed"] = s["bytes_done"] / elapsed
        if s["bytes_total"] > 0:
            s["progress"] = min(int(s["bytes_done"] * 100 / s["bytes_total"]), 99)
    return s
