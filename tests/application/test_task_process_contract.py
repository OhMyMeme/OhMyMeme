import subprocess
import sys
import threading

import pytest

from ohmymeme.application.operations.coordinator import OperationCoordinator
from ohmymeme.domain import TaskKind, TaskState


def _sleeping_child():
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])


def _terminate_if_running(process):
    if process.poll() is None:
        process.kill()
    process.wait(timeout=1)


def test_normal_worker_completion_reaps_registered_child_process():
    coordinator = OperationCoordinator()
    children = []

    def worker(context):
        child = _sleeping_child()
        children.append(child)
        context.register_process(child)

    try:
        coordinator.start(TaskKind.CACHE_RESCAN, worker)
        completed = coordinator.wait(TaskKind.CACHE_RESCAN, timeout=2)

        assert completed.state is TaskState.COMPLETED
        assert children[0].poll() is not None
        assert completed.inventory.processes == ()
    finally:
        for child in children:
            _terminate_if_running(child)


def test_shutdown_drains_child_registered_during_process_snapshot(monkeypatch):
    import ohmymeme.application.operations.coordinator as coordinator_module

    coordinator = OperationCoordinator()
    snapshot_ready = threading.Event()
    register_now = threading.Event()
    registered = threading.Event()
    release_shutdown = threading.Event()
    children = []
    reports = []
    original = coordinator_module.terminate_children

    def pause_drain(*args):
        if not snapshot_ready.is_set():
            snapshot_ready.set()
            assert release_shutdown.wait(timeout=1)
        return original(*args)

    monkeypatch.setattr(coordinator_module, "terminate_children", pause_drain)

    def worker(context):
        assert register_now.wait(timeout=1)
        child = _sleeping_child()
        children.append(child)
        context.register_process(child)
        registered.set()

    task = coordinator.start(TaskKind.CACHE_RESCAN, worker)
    shutdown_thread = threading.Thread(
        target=lambda: reports.append(coordinator.shutdown(timeout=1, child_grace=0.1))
    )

    try:
        shutdown_thread.start()
        assert snapshot_ready.wait(timeout=1)
        register_now.set()
        assert registered.wait(timeout=1)
        assert (
            coordinator.wait(TaskKind.CACHE_RESCAN, timeout=1).state
            is TaskState.CANCELLED
        )
        release_shutdown.set()
        shutdown_thread.join(timeout=2)

        assert not shutdown_thread.is_alive()
        assert children[0].poll() is not None
        assert task.task_id not in reports[0].inventory.processes
    finally:
        release_shutdown.set()
        shutdown_thread.join(timeout=1)
        for child in children:
            _terminate_if_running(child)


@pytest.mark.parametrize("natural_exit_first", [False, True])
def test_worker_cleanup_and_concurrent_shutdown_share_one_process_drain(
    monkeypatch, natural_exit_first
):
    coordinator = OperationCoordinator()
    ready = threading.Event()
    draining = threading.Event()
    finish_worker = threading.Event()
    finish_drain = threading.Event()
    cleanup_entered = threading.Event()
    cleaned = threading.Event()
    reports = []
    original_cleanup = coordinator._cleanup

    class Child:
        def __init__(self):
            self.calls = 0

        def poll(self):
            return 0 if finish_drain.is_set() else None

        def terminate(self):
            self.calls += 1
            draining.set()
            assert finish_drain.wait(2)

        def kill(self):
            raise AssertionError("termination should have drained the child")

        def wait(self, timeout):
            return self.poll()

    child = Child()

    def cleanup(record):
        cleanup_entered.set()
        original_cleanup(record)

    monkeypatch.setattr(coordinator, "_cleanup", cleanup)

    def worker(context):
        context.register_process(child)
        context.register_temp(cleaned.set)
        ready.set()
        assert finish_worker.wait(2)

    snapshot = coordinator.start(TaskKind.CACHE_RESCAN, worker)
    shutdown = threading.Thread(target=lambda: reports.append(coordinator.shutdown(2)))
    try:
        assert ready.wait(1)
        if natural_exit_first:
            finish_worker.set()
            assert draining.wait(1)
        shutdown.start()
        assert draining.wait(1)
        finish_worker.set()
        assert cleanup_entered.wait(1)
        blocked = coordinator.shutdown(0)
        assert blocked.shutdown_blocked
        assert blocked.inventory.processes == (snapshot.task_id,)
        assert blocked.inventory.temporary == (snapshot.task_id,)
        assert child.calls == 1
        assert not cleaned.is_set()
    finally:
        finish_worker.set()
        finish_drain.set()
        if shutdown.ident is not None:
            shutdown.join(3)
        coordinator.wait(TaskKind.CACHE_RESCAN, 2)

    assert len(reports) == 1
    assert not reports[0].shutdown_blocked
    assert child.calls == 1
    assert cleaned.is_set()
    assert coordinator.shutdown(0) == reports[0]
