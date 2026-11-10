"""同步进度状态。"""

import copy
import threading
import time


def _initial_state():
    # 每个实例独占状态及其嵌套容器。
    return {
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


class SyncStatus:
    def __init__(self):
        # 每个服务实例独享进度及当前操作通知目标。
        self.state = _initial_state()
        self.lock = threading.Lock()
        self.operation = None

    def reset(self, direction, total_files, total_bytes):
        # 重置本轮状态。
        with self.lock:
            self.state = _initial_state()
            self.state.update(
                direction=direction, files_total=total_files, bytes_total=total_bytes
            )

    def update(self, **kwargs):
        # 原子更新状态字段。
        with self.lock:
            self.state.update(**kwargs)
        if self.operation is not None and "progress" in kwargs:
            self.operation.update_progress(min(1.0, max(0.0, kwargs["progress"] / 100)))

    def increment(self, files_add=0, bytes_add=0):
        # 返回更新后的文件进度，供操作上下文上报。
        with self.lock:
            self.state["files_done"] += files_add
            self.state["bytes_done"] += bytes_add
            progress = min(
                0.99, self.state["files_done"] / max(1, self.state["files_total"])
            )
        if self.operation is not None:
            self.operation.update_progress(progress)
        return progress

    def snapshot(self):
        # 快照及实时速度计算不暴露内部可变对象。
        with self.lock:
            state = copy.deepcopy(self.state)
        if state["start_time"] > 0 and state["status"] in ("uploading", "downloading"):
            elapsed = max(time.time() - state["start_time"], 0.001)
            state["speed"] = state["bytes_done"] / elapsed
            if state["bytes_total"] > 0:
                state["progress"] = min(
                    int(state["bytes_done"] * 100 / state["bytes_total"]), 99
                )
        return state
