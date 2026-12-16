"""Container-owned coordination for bounded background operations."""

# allow: SIZE_OK - one lock-protected operation state machine

from __future__ import annotations

import re
from collections.abc import Callable
from threading import Condition, Lock, Thread, current_thread
from time import monotonic
from types import MappingProxyType
from typing import Final, final

from ohmymeme.domain import TaskId, TaskKind, TaskState

from .contracts import (
    ChildProcessPort,
    OperationBusyError,
    OperationClosedError,
    OperationContextPort,
    OperationNotFoundError,
    OperationSnapshot,
    ResourceKind,
    ShutdownReport,
    SocketPort,
    parse_task_kind,
)
from .contracts import UnsupportedTaskKindError as UnsupportedTaskKindError
from .runtime import (
    OperationContext,
    OperationRecord,
    apply_progress,
    is_active,
    lease_count,
)
from .shutdown import (
    ProcessBatch,
    finish_process_drain,
    register_process,
    resource_inventory,
    shutdown_report,
    take_processes,
    terminate_children,
)

SHUTDOWN_DEADLINE_SECONDS: Final = 15.0
CHILD_TERMINATE_GRACE_SECONDS: Final = 2.0
_MUTEX_GROUPS: Final = MappingProxyType(
    {
        TaskKind.SYNC_PUSH: "sync",
        TaskKind.SYNC_PULL: "sync",
        TaskKind.SYNC_CLEANUP: "sync",
        TaskKind.SYNC_DELETE_ALL: "sync",
        TaskKind.SYNC_UPLOAD_INDEX: "sync",
        TaskKind.UPDATE_CHECK: "update",
        TaskKind.UPDATE_DOWNLOAD: "update",
        TaskKind.CACHE_RESCAN: "library",
        TaskKind.BACKUP_CREATE: "library",
        TaskKind.BACKUP_RESTORE: "library",
        TaskKind.ANIMATION_INDEX: "library.animation_index",
    }
)


@final
class OperationCoordinator:
    """Own one in-process task set and close it without unsafe thread termination."""

    def __init__(self, on_leases_released: Callable[[], None] | None = None) -> None:
        self._lock = Lock()
        self._changed = Condition(self._lock)
        self._records: dict[TaskKind | str, OperationRecord] = {}
        self._sequence = 0
        self._accepting = True
        self._shutdown_requested = False
        self._shutdown_deadline: float | None = None
        self._child_grace = CHILD_TERMINATE_GRACE_SECONDS
        self._on_leases_released = on_leases_released
        self._cleanup_retrying: set[TaskKind | str] = set()
        self._pinned: set[TaskKind | str] = set()

    def start(
        self,
        task_kind: TaskKind | str,
        worker: Callable[[OperationContextPort], None],
        *,
        group: str | None = None,
        pin: bool = False,
    ) -> OperationSnapshot:
        # 插件按声明资源组准入，内建任务保留既有分组和幂等语义。
        kind = parse_task_kind(task_kind)
        if isinstance(kind, TaskKind):
            if group is not None:
                raise ValueError("builtin_task_group_override")
            group = _MUTEX_GROUPS[kind]
        elif group is None:
            group = kind
        elif not re.fullmatch(
            r"[a-z][a-z0-9._-]*(?::[A-Za-z0-9][A-Za-z0-9._-]*)*", group
        ):
            raise ValueError("invalid_operation_group")
        with self._lock:
            if not self._accepting:
                raise OperationClosedError()
            current = self._records.get(kind)
            if current is not None and is_active(current):
                return self._snapshot(current)
            for record in self._records.values():
                if record.group == group and not self._settled(record):
                    raise OperationBusyError(group)
            self._sequence += 1
            record = OperationRecord(TaskId(f"{kind}:{self._sequence}"), kind, group)
            record.state = TaskState.RUNNING
            record.thread = Thread(
                target=self._run, args=(record, worker), daemon=False
            )
            self._records[kind] = record
            if pin:
                self._pinned.add(kind)
            record.thread.start()
            return self._snapshot(record)

    def query(self, task_kind: TaskKind | str) -> OperationSnapshot | None:
        kind = parse_task_kind(task_kind)
        with self._lock:
            record = self._records.get(kind)
            return self._snapshot(record) if record is not None else None

    def settled_state(self, task_kind: TaskKind | str):
        # 终态快照早于 finally 清理；必须同时检查线程及全部资源。
        kind = parse_task_kind(task_kind)
        with self._lock:
            record = self._records.get(kind)
            if record is None:
                raise OperationNotFoundError(kind)
            if not self._settled(record):
                return None
            return str(record.state)

    def query_settled(self, task_kind: TaskKind | str) -> OperationSnapshot | None:
        # 在同一次加锁内读取清理完成的终态。
        kind = parse_task_kind(task_kind)
        with self._lock:
            record = self._records.get(kind)
            if record is not None and self._settled(record):
                return self._snapshot(record)
            return None

    def _settled(self, record: OperationRecord) -> bool:
        return not (
            is_active(record)
            or record.kind in self._cleanup_retrying
            or record.processes
            or record.draining_processes
            or record.sockets
            or record.temporary
            or record.database_leases
            or record.config_leases
        )

    def prune_plugin_records(self, retain: int = 256) -> tuple[str, ...]:
        # 仅回收完全退出且资源已排空的插件任务；内建任务和运行中任务保留。
        if retain < 0:
            raise ValueError("invalid_retention")
        with self._lock:
            completed = [
                (kind, record)
                for kind, record in self._records.items()
                if not isinstance(kind, TaskKind)
                and kind not in self._pinned
                and self._settled(record)
            ]
            by_plugin: dict[str, list[tuple[str, OperationRecord]]] = {}
            for kind, record in completed:
                plugin_id = kind.split(":", 3)[1]
                by_plugin.setdefault(plugin_id, []).append((kind, record))
            removed = [
                item
                for rows in by_plugin.values()
                for item in rows[: max(0, len(rows) - retain)]
            ]
            for kind, _record in removed:
                del self._records[kind]
            return tuple(kind for kind, _record in removed)

    def unpin(self, task_kind: TaskKind | str):
        # 调用方确认消费已排空的结果后才允许正常淘汰。
        kind = parse_task_kind(task_kind)
        with self._lock:
            self._pinned.discard(kind)

    def cancel(self, task_kind: TaskKind | str) -> OperationSnapshot | None:
        kind = parse_task_kind(task_kind)
        with self._lock:
            record = self._records.get(kind)
            if record is None:
                return None
            if record.state is TaskState.RUNNING:
                record.cancel.set()
            return self._snapshot(record)

    def shutdown_deadline(self) -> float | None:
        with self._lock:
            return self._shutdown_deadline

    def wait(self, task_kind: TaskKind | str, timeout: float) -> OperationSnapshot:
        kind = parse_task_kind(task_kind)
        with self._lock:
            record = self._records.get(kind)
            if record is None:
                raise OperationNotFoundError(kind)
            thread = record.thread
        if thread is not None and thread is not current_thread():
            thread.join(timeout)
        with self._lock:
            return self._snapshot(record)

    def shutdown(
        self,
        timeout: float = SHUTDOWN_DEADLINE_SECONDS,
        child_grace: float = CHILD_TERMINATE_GRACE_SECONDS,
    ) -> ShutdownReport:
        deadline = monotonic() + max(timeout, 0.0)
        with self._lock:
            self._accepting = False
            self._shutdown_requested = True
            if self._shutdown_deadline is None:
                self._shutdown_deadline = deadline
                self._child_grace = child_grace
            records = tuple(self._records.values())
            for record in records:
                if is_active(record):
                    record.cancel.set()
            batches = take_processes(records)
        self._drain_processes(batches, child_grace, deadline)
        for record in records:
            thread = record.thread
            if (
                thread is not None
                and thread is not current_thread()
                and thread.is_alive()
            ):
                thread.join(max(0.0, deadline - monotonic()))
        with self._changed:
            _ = self._changed.wait_for(
                lambda: not any(record.draining_processes for record in records),
                timeout=max(0.0, deadline - monotonic()),
            )
            for record in records:
                if monotonic() >= deadline:
                    break
                if (
                    is_active(record)
                    or record.processes
                    or record.draining_processes
                    or not record.temporary
                    or record.kind in self._cleanup_retrying
                ):
                    continue
                self._cleanup_retrying.add(record.kind)
                retry = Thread(
                    target=self._retry_shutdown_temporaries,
                    args=(record, deadline),
                    daemon=True,
                )
                try:
                    retry.start()
                except RuntimeError:
                    self._cleanup_retrying.discard(record.kind)
            _ = self._changed.wait_for(
                lambda: not any(
                    record.kind in self._cleanup_retrying for record in records
                ),
                timeout=max(0.0, deadline - monotonic()),
            )
            timed_out = tuple(
                record.task_id
                for record in records
                if record.thread is not None
                and record.thread is not current_thread()
                and record.thread.is_alive()
            )
            return shutdown_report(
                records,
                timed_out,
                tuple(record.task_id for record in records if record.forced_children),
                resource_inventory(records, is_active),
            )

    def _run(
        self,
        record: OperationRecord,
        worker: Callable[[OperationContextPort], None],
    ) -> None:
        try:
            worker(OperationContext(self, record))
        except BaseException as error:
            with self._lock:
                if record.state is TaskState.RUNNING:
                    record.state = TaskState.FAILED
                    record.error = f"{type(error).__name__}: {error}"
            raise
        else:
            with self._lock:
                if record.state is TaskState.RUNNING:
                    record.state = (
                        TaskState.CANCELLED
                        if record.cancel.is_set()
                        else TaskState.COMPLETED
                    )
        finally:
            self._cleanup(record)

    def update_progress(self, record: OperationRecord, progress: float) -> None:
        with self._lock:
            apply_progress(record, progress)

    def mark_failed(self, record: OperationRecord, error: str) -> None:
        with self._lock:
            if record.state is TaskState.RUNNING:
                record.state = TaskState.FAILED
                record.error = error

    def acquire_lease(self, record: OperationRecord, resource: ResourceKind) -> None:
        with self._lock:
            match resource:
                case ResourceKind.DATABASE:
                    record.database_leases += 1
                case ResourceKind.CONFIG:
                    record.config_leases += 1
                case _:
                    return

    def release_lease(self, record: OperationRecord, resource: ResourceKind) -> None:
        callback: Callable[[], None] | None = None
        with self._lock:
            match resource:
                case ResourceKind.DATABASE:
                    record.database_leases -= 1
                case ResourceKind.CONFIG:
                    record.config_leases -= 1
                case _:
                    return
            if self._shutdown_requested and lease_count(self._records.values()) == 0:
                callback = self._on_leases_released
        if callback is not None:
            callback()

    def register_process(
        self, record: OperationRecord, process: ChildProcessPort
    ) -> None:
        with self._lock:
            batches = register_process(record, process, self._shutdown_requested)
            deadline = self._shutdown_deadline
            child_grace = self._child_grace
        if batches:
            self._drain_processes(batches, child_grace, deadline or monotonic())

    def register_socket(self, record: OperationRecord, socket: SocketPort) -> None:
        with self._lock:
            record.sockets.append(socket)

    def register_temp(
        self, record: OperationRecord, cleanup: Callable[[], None]
    ) -> None:
        with self._lock:
            record.temporary.append(cleanup)

    def _cleanup(self, record: OperationRecord) -> None:
        with self._changed:
            _ = self._changed.wait_for(lambda: not record.draining_processes)
            batches = take_processes((record,))
        deadline = monotonic() + CHILD_TERMINATE_GRACE_SECONDS
        self._drain_processes(batches, CHILD_TERMINATE_GRACE_SECONDS, deadline)
        with self._lock:
            if record.processes or record.draining_processes:
                record.state = TaskState.FAILED
                record.error = "resource_cleanup_failed"
                return
            sockets = tuple(record.sockets)
            temporary = tuple(record.temporary)
        failed = False
        for resource in sockets:
            try:
                resource.close()
            except Exception:
                failed = True
            else:
                with self._lock:
                    record.sockets.remove(resource)
        temporary_failed = self._cleanup_temporaries(record, temporary)
        with self._lock:
            if failed or temporary_failed:
                record.state = TaskState.FAILED
                record.error = "resource_cleanup_failed"

    def _cleanup_temporaries(
        self,
        record: OperationRecord,
        temporary: tuple[Callable[[], None], ...],
        deadline: float | None = None,
    ) -> bool:
        failed = False
        for cleanup in temporary:
            if deadline is not None and monotonic() >= deadline:
                break
            try:
                cleanup()
            except Exception:
                failed = True
            else:
                with self._lock:
                    record.temporary.remove(cleanup)
        return failed

    def _retry_shutdown_temporaries(
        self, record: OperationRecord, deadline: float
    ) -> None:
        # 任意清理回调都可能阻塞。关停只等待到原 deadline，期间保留领取与清单。
        try:
            with self._lock:
                temporary = tuple(record.temporary)
            failed = self._cleanup_temporaries(record, temporary, deadline)
            if failed:
                with self._lock:
                    record.state = TaskState.FAILED
                    record.error = "resource_cleanup_failed"
        finally:
            self._finish_cleanup_retry(record)

    def _finish_cleanup_retry(self, record: OperationRecord) -> None:
        with self._changed:
            self._cleanup_retrying.discard(record.kind)
            self._changed.notify_all()

    def retry_cleanup(self, task_kind: TaskKind | str) -> bool:
        # 显式重试保留下来的资源，不与存活线程或另一重试并发。
        kind = parse_task_kind(task_kind)
        with self._lock:
            record = self._records.get(kind)
            if record is None:
                raise OperationNotFoundError(kind)
            if is_active(record) or kind in self._cleanup_retrying:
                return False
            self._cleanup_retrying.add(kind)
        try:
            self._cleanup(record)
            with self._lock:
                return not (
                    record.processes
                    or record.draining_processes
                    or record.sockets
                    or record.temporary
                    or record.database_leases
                    or record.config_leases
                )
        finally:
            self._finish_cleanup_retry(record)

    def _drain_processes(
        self, batches: tuple[ProcessBatch, ...], child_grace: float, deadline: float
    ) -> None:
        forced: tuple[TaskId, ...] = ()
        try:
            forced = terminate_children(batches, child_grace, deadline)
        finally:
            for process_record, processes in batches:
                exited: list[ChildProcessPort] = []
                for process in processes:
                    try:
                        if process.poll() is not None:
                            exited.append(process)
                    except Exception:
                        continue
                with self._changed:
                    finish_process_drain(
                        process_record, tuple(exited), process_record.task_id in forced
                    )
                    self._changed.notify_all()

    def _snapshot(self, record: OperationRecord) -> OperationSnapshot:
        return OperationSnapshot(
            record.task_id,
            record.kind,
            record.state,
            record.progress,
            record.error,
            record.cancel.is_set(),
            resource_inventory((record,), is_active),
        )
