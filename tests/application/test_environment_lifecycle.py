import io
import json
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from ohmymeme_plugin_sdk.context import PluginContext
from ohmymeme_plugin_sdk.descriptor import PYTHON_ENVIRONMENT

from ohmymeme.adapters.plugins.runtime import environment
from ohmymeme.application.operations.coordinator import (
    OperationBusyError,
    OperationCoordinator,
)
from ohmymeme.application.plugin.environments import PluginEnvironmentTasks
from ohmymeme.domain import TaskKind, TaskState


def test_installer_keeps_candidate_until_descendants_drain(tmp_path, monkeypatch):
    installer = environment.PythonEnvironments(
        tmp_path, "python", "uv", "runtime", "3.12", {}, ()
    )
    path = installer.slot("fixture.example", "1.0") / ("a" * 32)
    source = installer._build_root(path)
    source.mkdir(parents=True)
    path.mkdir()
    marker = source / "process.json"
    allow_drain = Event()
    attempts = []

    class Gate(io.BytesIO):
        def write(self, data):
            assert data == b"1"
            assert json.loads(marker.read_text("utf-8"))["state"] == "pending"
            return super().write(data)

    process = SimpleNamespace(
        pid=123456, stdin=Gate(), wait=Mock(return_value=0), poll=lambda: 0
    )
    monkeypatch.setattr(
        environment.process_tree, "spawn_worker", Mock(return_value=process)
    )
    monkeypatch.setattr(environment.process_tree, "has_worker_job", lambda _: True)

    def drain(child, timeout):
        assert child is process and child.poll() == 0
        attempts.append(timeout)
        if not allow_drain.is_set():
            raise OSError("installer descendant is still alive")

    monkeypatch.setattr(environment.process_tree, "kill_tree", drain)
    coordinator = OperationCoordinator()
    task_kind = TaskKind.CACHE_RESCAN

    def run(operation):
        with pytest.raises(
            environment.EnvironmentError, match="environment_cleanup_failed"
        ):
            installer._run(["uv"], source, path, lambda: False, operation, float("inf"))
        operation.fail("environment_cleanup_failed")

    task = coordinator.start(task_kind, run)
    failed = coordinator.wait(task_kind, 2)
    assert failed.state is TaskState.FAILED
    assert failed.inventory.processes == (task.task_id,)
    assert failed.inventory.temporary == (task.task_id,)
    assert (path / "cleanup.pending").is_file()
    assert json.loads(marker.read_text("utf-8"))["state"] == "pending"
    report = coordinator.shutdown(timeout=0)
    assert report.shutdown_blocked
    assert report.timed_out == ()
    assert report.inventory.processes == report.inventory.temporary == (task.task_id,)
    assert source.is_dir()
    allow_drain.set()
    assert not coordinator.shutdown(timeout=2).shutdown_blocked
    assert not path.exists()
    assert not source.exists()
    assert not coordinator.shutdown(0).shutdown_blocked
    assert len(attempts) == 4


@pytest.mark.parametrize(
    "current,drained", [(12, True), (100, False), (200, False), (None, False)]
)
def test_windows_pending_recovery_requires_proven_new_boot(
    tmp_path, monkeypatch, current, drained
):
    installer = environment.PythonEnvironments(
        tmp_path, "python", "uv", "runtime", "3.12", {}, ()
    )
    path = installer.slot("fixture.example", "1.0") / ("a" * 32)
    path.mkdir(parents=True)
    (path / "cleanup.pending").touch()
    build = installer._build_root(path)
    build.mkdir()
    (build / "process.json").write_text(
        json.dumps(
            dict(
                version=1,
                platform="nt",
                pid=12345,
                state="pending",
                windows_uptime_ms=100,
            )
        ),
        "utf-8",
    )
    monkeypatch.setattr(environment, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(environment, "_windows_uptime_ms", lambda: current)
    assert installer.candidate_process_drained(path) is drained
    installer.recover_candidates()
    assert (path / "cleanup.pending").is_file() is not drained
    assert build.is_dir() is not drained


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows Job accounting")
def test_native_windows_installer_drains_descendant_after_gate_exits(
    tmp_path, monkeypatch
):
    import ctypes
    from ctypes import wintypes

    installer = environment.PythonEnvironments(tmp_path, python=sys.executable)
    path = installer.slot("fixture.example", "1.0") / ("a" * 32)
    build = installer._build_root(path)
    build.mkdir(parents=True)
    pid_file = build / "descendant.pid"
    try_spawn = build / "try-spawn"
    outcome = build / "spawn-outcome"
    descendant_script = """
import subprocess, sys, time
from pathlib import Path

deadline = time.monotonic() + 5
while not Path(sys.argv[1]).exists():
    if time.monotonic() >= deadline:
        raise SystemExit(1)
    time.sleep(0.01)
try:
    subprocess.run([sys.executable, '-I', '-S', '-c', 'pass'], check=True)
except OSError:
    result = 'denied'
else:
    result = 'allowed'
outcome = Path(sys.argv[2])
temporary = outcome.with_suffix('.tmp')
temporary.write_text(result, encoding='ascii')
temporary.replace(outcome)
time.sleep(30)
"""
    root_script = (
        "import subprocess, sys; from pathlib import Path; "
        "child = subprocess.Popen([sys.executable, '-I', '-S', '-c', *sys.argv[2:]]); "
        "Path(sys.argv[1]).write_text(str(child.pid), encoding='ascii')"
    )
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    kill_tree = environment.process_tree.kill_tree
    open_job_processes = environment.process_tree._windows_job_processes
    evidence = []

    def check_admission(kernel32, job, deadline):
        try_spawn.touch()
        observation_deadline = min(deadline - 0.5, time.monotonic() + 1)
        while not outcome.exists() and time.monotonic() < observation_deadline:
            time.sleep(0.01)
        return open_job_processes(kernel32, job, deadline)

    def inspect_drain(process, timeout):
        child = None
        try:
            assert process.poll() == 0
            assert environment.process_tree.has_worker_job(process)
            child = kernel.OpenProcess(0x00100000, False, int(pid_file.read_text()))
            assert child
            # WAIT_TIMEOUT 证明根已退出时，后代仍在运行。
            evidence.append(kernel.WaitForSingleObject(child, 0))
        finally:
            try:
                kill_tree(process, timeout)
                if child:
                    evidence.append(kernel.WaitForSingleObject(child, 0))
            finally:
                if child:
                    kernel.CloseHandle(child)

    monkeypatch.setattr(environment.process_tree, "kill_tree", inspect_drain)
    monkeypatch.setattr(
        environment.process_tree, "_windows_job_processes", check_admission
    )
    installer._run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            root_script,
            pid_file,
            descendant_script,
            try_spawn,
            outcome,
        ],
        build,
        path,
        lambda: False,
        None,
        float("inf"),
    )
    assert evidence == [258, 0]
    assert outcome.read_text(encoding="ascii") == "denied"
    assert installer.candidate_process_drained(path)


@pytest.mark.parametrize(
    "error,drained",
    [(None, False), (PermissionError, False), (ProcessLookupError, True)],
)
def test_posix_pending_recovery_probes_only_saved_process_group(
    tmp_path, monkeypatch, error, drained
):
    installer = environment.PythonEnvironments(
        tmp_path, "python", "uv", "runtime", "3.12", {}, ()
    )
    path = tmp_path / ("a" * 32)
    build = installer._build_root(path)
    build.mkdir()
    (build / "process.json").write_text(
        json.dumps(dict(version=1, platform="posix", pid=12345, state="pending")),
        "utf-8",
    )
    killpg = Mock(side_effect=error)
    monkeypatch.setattr(environment, "os", SimpleNamespace(name="posix", killpg=killpg))
    assert installer.candidate_process_drained(path) is drained
    killpg.assert_called_once_with(12345, 0)


def test_sdk_environment_status_waits_for_cleanup_and_mutex_release():
    releasing_mutex = Event()
    release_mutex = Event()
    ready = Event()
    release = Event()
    cleaned = Event()
    coordinator = OperationCoordinator()
    scope = SimpleNamespace(
        descriptor={"runtime": {"environment": {}}},
        plugin_id="fixture.example",
        revision="1.0",
        cancel_requested=lambda: False,
    )
    task_package = {"active": scope.revision}

    @contextmanager
    def installer_change(_plugin):
        try:
            yield
        finally:
            releasing_mutex.set()
            assert release_mutex.wait(2)

    @contextmanager
    def change(_plugin, _reason, **_kwargs):
        yield

    def cleanup():
        ready.set()
        assert release.wait(2)
        cleaned.set()

    class EnvironmentTasks(PluginEnvironmentTasks):
        def _run(self, task_id, plugin, package, environments, requirements, operation):
            operation.register_temp(cleanup)
            super()._run(
                task_id, plugin, package, environments, requirements, operation
            )

    environments = EnvironmentTasks(
        coordinator,
        SimpleNamespace(environment_change=installer_change),
        lambda: SimpleNamespace(
            environments=lambda: SimpleNamespace(
                rollback=lambda *_: (Path("previous"), {}),
            )
        ),
        lambda _plugin: task_package,
        change,
        lambda *_: True,
    )
    ctx = PluginContext(
        "fixture",
        lambda _service, method, args, timeout: environments.call(scope, method, args),
        uses=(PYTHON_ENVIRONMENT,),
        host={"features": [PYTHON_ENVIRONMENT]},
    )
    task_id = ctx.rollback_python_environment()["task_id"]
    try:
        assert releasing_mutex.wait(1)
        assert ctx.python_install_status(task_id)["state"] == "running"
        with pytest.raises(OperationBusyError):
            ctx.rollback_python_environment()
        release_mutex.set()
        assert ready.wait(1)
        assert coordinator.query(task_id).state is TaskState.COMPLETED
        assert ctx.python_install_status(task_id)["state"] == "running"
        assert not environments.host_status(task_id)["cancellable"]
        assert ctx.cancel_python_install(task_id)["state"] == "running"
        assert not ctx.python_install_status(task_id)["cancel_requested"]
        with pytest.raises(OperationBusyError):
            ctx.rollback_python_environment()
    finally:
        release_mutex.set()
        release.set()
        coordinator.wait(task_id, 2)

    assert cleaned.is_set()
    assert ctx.python_install_status(task_id)["state"] == "completed"
    restarted = ctx.rollback_python_environment()["task_id"]
    coordinator.wait(restarted, 2)
    assert ctx.python_install_status(restarted)["state"] == "completed"


@pytest.mark.parametrize("recover", [False, True])
def test_sdk_sees_shutdown_retry_settle_only_after_success(tmp_path, recover):
    coordinator = OperationCoordinator()
    marker = tmp_path / "candidate.pending"
    marker.touch()
    attempts = 0

    def cleanup():
        nonlocal attempts
        attempts += 1
        if attempts == 1 or not recover:
            raise OSError("candidate cleanup failed")
        marker.unlink()

    class EnvironmentTasks(PluginEnvironmentTasks):
        def _run(self, task_id, plugin, package, environments, requirements, operation):
            operation.register_temp(cleanup)
            super()._run(
                task_id, plugin, package, environments, requirements, operation
            )

    @contextmanager
    def change(*_args, **_kwargs):
        yield

    scope = SimpleNamespace(
        descriptor={"runtime": {"environment": {}}},
        plugin_id="fixture.example",
        revision="1.0",
        cancel_requested=lambda: False,
    )
    tasks = EnvironmentTasks(
        coordinator,
        SimpleNamespace(environment_change=change),
        lambda: SimpleNamespace(
            environments=lambda: SimpleNamespace(
                rollback=lambda *_: (Path("previous"), {}),
            )
        ),
        lambda _: {"active": scope.revision},
        change,
        lambda *_: True,
    )
    ctx = PluginContext(
        "fixture",
        lambda _service, method, args, timeout: tasks.call(scope, method, args),
        uses=(PYTHON_ENVIRONMENT,),
        host={"features": [PYTHON_ENVIRONMENT]},
    )
    task_id = ctx.rollback_python_environment()["task_id"]
    snapshot = coordinator.wait(task_id, 2)
    assert snapshot.state is TaskState.FAILED
    assert snapshot.inventory.threads == ()
    assert ctx.python_install_status(task_id)["state"] == "running"

    report = coordinator.shutdown(timeout=2)
    status = ctx.python_install_status(task_id)
    assert attempts == 2
    assert report.shutdown_blocked is not recover
    assert marker.exists() is not recover
    if recover:
        assert report.inventory.temporary == ()
        assert status["state"] == "failed"
        assert status["error"] == "resource_cleanup_failed"
        assert not coordinator.shutdown(timeout=2).shutdown_blocked
        assert attempts == 2
    else:
        assert report.inventory.temporary == (snapshot.task_id,)
        assert status["state"] == "running"
        assert status["error"] is None


def test_shutdown_leaves_temporary_cleanup_to_the_active_worker():
    coordinator = OperationCoordinator()
    kind = TaskKind.CACHE_RESCAN
    registered = Event()
    release_worker = Event()
    cleanup = Mock()

    def run(operation):
        operation.register_temp(cleanup)
        registered.set()
        assert release_worker.wait(3)

    task = coordinator.start(kind, run)
    try:
        assert registered.wait(1)
        report = coordinator.shutdown(timeout=0.05)
        assert report.shutdown_blocked
        assert report.timed_out == (task.task_id,)
        assert report.inventory.temporary == (task.task_id,)
        cleanup.assert_not_called()
    finally:
        release_worker.set()
        coordinator.wait(kind, 2)
    assert not coordinator.shutdown(timeout=1).shutdown_blocked
    cleanup.assert_called_once_with()


def test_concurrent_shutdown_keeps_one_temporary_retry_after_deadline():
    coordinator = OperationCoordinator()
    kind = TaskKind.CACHE_RESCAN
    retry_entered = Event()
    release_retry = Event()
    attempts = []
    reports = []

    def cleanup():
        attempts.append(True)
        if len(attempts) == 1:
            raise OSError("temporary cleanup failed")
        retry_entered.set()
        assert release_retry.wait(5)

    task = coordinator.start(kind, lambda operation: operation.register_temp(cleanup))
    assert coordinator.wait(kind, 1).state is TaskState.FAILED
    owner = Thread(target=lambda: reports.append(coordinator.shutdown(timeout=0.5)))
    owner.start()
    try:
        assert retry_entered.wait(1)
        other = coordinator.shutdown(timeout=0.05)
        assert other.shutdown_blocked
        assert other.inventory.temporary == (task.task_id,)
        owner.join(2)
        assert not owner.is_alive()
        assert reports[0].shutdown_blocked
        assert reports[0].inventory.temporary == (task.task_id,)
        assert len(attempts) == 2
    finally:
        release_retry.set()
        owner.join(2)
    assert not coordinator.shutdown(timeout=2).shutdown_blocked
    assert len(attempts) == 2
