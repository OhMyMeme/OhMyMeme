import threading
import time

from ohmymeme.application.library.errors import RemoteMutationBusyError
from ohmymeme.application.operations.contracts import (
    OperationBusyError,
    OperationClosedError,
    ResourceKind,
)
from ohmymeme.domain.sync import TaskKind, TaskState


class AnimationIndex:
    _BATCH_SIZE = 32

    def __init__(self, database, assets, inspect, file_version, operations, write_gate):
        self._database = database
        self._assets = assets
        self._inspect = inspect
        self._file_version = file_version
        self._operations = operations
        self._write_gate = write_gate
        self._lock = threading.Lock()
        self._processed = 0
        self._pending = 0

    def start(self):
        # 同一时刻只运行一个补齐任务，调用线程只查询 SQLite 计数。
        with self._lock:
            task = self._operations.query(TaskKind.ANIMATION_INDEX)
            if task is None or task.state is not TaskState.RUNNING:
                try:
                    self._operations.start(TaskKind.ANIMATION_INDEX, self._run)
                except (OperationBusyError, OperationClosedError):
                    pass
                else:
                    self._processed = 0
                    self._pending = 0
        return self.status()

    def status(self):
        # remaining 包括缺失或损坏而无法识别的记录，processed 是本轮成功写入数。
        with self._lock:
            task = self._operations.query(TaskKind.ANIMATION_INDEX)
            running = task is not None and task.state is TaskState.RUNNING
            unknown = self._database.unknown_animation_count()
            return {
                "running": running,
                "remaining": max(0, unknown - self._pending) if running else unknown,
                "processed": self._processed,
            }

    def _run(self, context):
        # 退出前归还工作线程的 SQLite 连接，由既有关闭流程统一取消和排空。
        with context.lease(ResourceKind.DATABASE):
            try:
                self._scan_unknown(context)
            finally:
                self._database.close()

    def _scan_unknown(self, context):
        # 分批解码，整轮一次发布，避免每批结果改变正在浏览的分页边界。
        after_id = 0
        detected = []
        while not context.cancel_requested:
            rows = self._database.animation_rows(
                after_id, self._BATCH_SIZE, known=False
            )
            if not rows:
                if detected:
                    self._save_batch(context, detected)
                return
            after_id = rows[-1]["id"]
            for row in rows:
                if context.cancel_requested:
                    return
                path = self._assets.resolve(row["filename"], row["rel_path"])
                version = self._file_version(path)
                if version is not None:
                    animated = self._inspect(path)
                    if animated is not None:
                        detected.append((row, path, version, animated))
            with self._lock:
                self._pending = len(detected)

    def _save_batch(self, context, detected):
        # 目录切根、同步或其它写入可能发生于解码期间，提交时复核物理路径及版本。
        while not context.cancel_requested:
            try:
                with self._write_gate.mutation("library.animation_index"):
                    values = [
                        (
                            animated,
                            version,
                            row["id"],
                            row["file_hash"],
                            row["filename"],
                            row["rel_path"],
                        )
                        for row, path, version, animated in detected
                        if not context.cancel_requested
                        and path
                        == self._assets.resolve(row["filename"], row["rel_path"])
                        and version == self._file_version(path)
                    ]
                    if values and not context.cancel_requested:
                        saved = self._database.save_animation_rows(values)
                        with self._lock:
                            self._processed += saved
                            self._pending = 0
                return
            except RemoteMutationBusyError:
                time.sleep(0.05)

    def invalidate_changed(self):
        # 由已持写门的目录重扫调用，原位替换、移动及缺失文件都重新进入待识别集合。
        after_id = 0
        invalidated = 0
        while rows := self._database.animation_rows(
            after_id, self._BATCH_SIZE, known=True
        ):
            after_id = rows[-1]["id"]
            changed = []
            for row in rows:
                stored = row["animation_file_version"]
                path = self._assets.resolve(row["filename"], row["rel_path"])
                current = self._file_version(path)
                if current is None or stored != current:
                    changed.append((row["id"], stored))
            if changed:
                invalidated += self._database.invalidate_animation_rows(changed)
        return invalidated
