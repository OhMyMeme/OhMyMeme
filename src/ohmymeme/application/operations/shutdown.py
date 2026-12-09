"""Deterministic task resource inventory and child process shutdown helpers."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from time import monotonic

from ohmymeme.domain import TaskId, TaskState

from .contracts import ChildProcessPort, ResourceInventory, ShutdownReport
from .runtime import OperationRecord

type ProcessBatch = tuple[OperationRecord, tuple[ChildProcessPort, ...]]


def register_process(
    record: OperationRecord, process: ChildProcessPort, shutdown_requested: bool
) -> tuple[ProcessBatch, ...]:
    if all(item is not process for item in record.processes) and all(
        item is not process for item in record.draining_processes
    ):
        record.processes.append(process)
    return take_processes((record,)) if shutdown_requested else ()


def take_processes(records: tuple[OperationRecord, ...]) -> tuple[ProcessBatch, ...]:
    batches: list[ProcessBatch] = []
    for record in records:
        if record.draining_processes or not record.processes:
            continue
        processes = tuple(record.processes)
        record.processes.clear()
        record.draining_processes.extend(processes)
        batches.append((record, processes))
    return tuple(batches)


def finish_process_drain(
    record: OperationRecord,
    processes: tuple[ChildProcessPort, ...],
    forced: bool,
) -> None:
    record.processes.extend(
        process
        for process in record.draining_processes
        if all(exited is not process for exited in processes)
    )
    record.draining_processes.clear()
    if forced:
        record.forced_children = True


def terminate_children(
    batches: tuple[ProcessBatch, ...], child_grace: float, deadline: float
) -> tuple[TaskId, ...]:
    forced: list[TaskId] = []
    for record, processes in batches:
        forced_child = False
        for process in processes:
            try:
                if process.poll() is not None:
                    continue
                try:
                    process.terminate()
                    _ = process.wait(min(child_grace, max(0.0, deadline - monotonic())))
                except subprocess.TimeoutExpired:
                    process.kill()
                    _ = process.wait(max(0.0, deadline - monotonic()))
                    forced_child = True
            except Exception:
                # 保留未排空的租约，继续回收同批的其他进程。
                continue
        if forced_child:
            forced.append(record.task_id)
    return tuple(forced)


def resource_inventory(
    records: tuple[OperationRecord, ...], active: Callable[[OperationRecord], bool]
) -> ResourceInventory:
    return ResourceInventory(
        tuple(record.task_id for record in records if active(record)),
        tuple(
            record.task_id
            for record in records
            if record.processes or record.draining_processes
        ),
        tuple(record.task_id for record in records if record.sockets),
        tuple(record.task_id for record in records if record.temporary),
        sum(record.database_leases for record in records),
        sum(record.config_leases for record in records),
    )


def shutdown_report(
    records: tuple[OperationRecord, ...],
    timed_out: tuple[TaskId, ...],
    forced: tuple[TaskId, ...],
    inventory: ResourceInventory,
) -> ShutdownReport:
    return ShutdownReport(
        tuple(
            record.task_id for record in records if record.state is TaskState.COMPLETED
        ),
        tuple(
            record.task_id for record in records if record.state is TaskState.CANCELLED
        ),
        tuple(record.task_id for record in records if record.state is TaskState.FAILED),
        timed_out,
        forced,
        bool(
            timed_out
            or inventory.processes
            or inventory.sockets
            or inventory.temporary
            or inventory.database_leases
            or inventory.config_leases
        ),
        inventory,
    )
