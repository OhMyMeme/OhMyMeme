import io
import json
import subprocess
import threading
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from ohmymeme.adapters.plugins import isolated_runtime as isolated
from ohmymeme.adapters.plugins.runtime import process_tree


@pytest.fixture(autouse=True)
def no_real_windows_operations(monkeypatch):
    # 全部 OS 入口默认禁止；各用例只注入自己的假 API。
    monkeypatch.setattr(process_tree, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(
        process_tree, "_kernel32", Mock(side_effect=AssertionError("no OS Job API"))
    )
    monkeypatch.setattr(
        process_tree.subprocess, "Popen", Mock(side_effect=AssertionError("no spawn"))
    )
    monkeypatch.setattr(
        process_tree.subprocess, "run", Mock(side_effect=AssertionError("no taskkill"))
    )


def fake_process(pid=123456):
    # PID 故意固定，进程对象和退出状态始终独立。
    process = SimpleNamespace(
        pid=pid,
        returncode=None,
        stdin=io.BytesIO(),
        stdout=io.BytesIO(),
        stderr=io.BytesIO(),
    )
    process.poll = Mock(side_effect=lambda: process.returncode)

    def wait(timeout=None):
        if process.returncode is None:
            raise subprocess.TimeoutExpired("fake-control", timeout)
        return process.returncode

    def kill():
        process.returncode = -9

    process.wait = Mock(side_effect=wait)
    process.kill = Mock(side_effect=kill)
    return process


def fake_kernel(monkeypatch, jobs=(101, 202)):
    # ctypes 结构可真实构造，Job/进程句柄及 Win32 调用全部为桩。
    kernel = SimpleNamespace(
        CreateJobObjectW=Mock(side_effect=iter(jobs)),
        SetInformationJobObject=Mock(return_value=True),
        OpenProcess=Mock(return_value=9001),
        AssignProcessToJobObject=Mock(return_value=True),
        TerminateJobObject=Mock(return_value=True),
        QueryInformationJobObject=Mock(return_value=True),
        WaitForSingleObject=Mock(return_value=0),
        CloseHandle=Mock(return_value=True),
    )
    monkeypatch.setattr(process_tree, "_kernel32", lambda: kernel)
    return kernel


def test_same_pid_process_objects_keep_distinct_jobs_after_root_exit(monkeypatch):
    kernel = fake_kernel(monkeypatch)
    old, new = fake_process(), fake_process()
    process_tree._assign_job(old)
    old.returncode = 0
    process_tree._assign_job(new)
    kernel.CloseHandle.reset_mock()
    assert old.pid == new.pid
    assert process_tree.has_worker_job(old)
    assert process_tree.has_worker_job(new)
    process_tree.kill_tree(old, timeout=0)
    kernel.TerminateJobObject.assert_called_once_with(101, 1)
    kernel.CloseHandle.assert_called_once_with(101)
    assert not process_tree.has_worker_job(old)
    assert process_tree.has_worker_job(new)
    assert new.poll() is None
    new.kill.assert_not_called()
    process_tree.kill_tree(old, timeout=0)
    kernel.CloseHandle.assert_called_once_with(101)
    new.returncode = 0
    process_tree.kill_tree(new, timeout=0)
    assert kernel.TerminateJobObject.call_args_list == [call(101, 1), call(202, 1)]
    assert kernel.CloseHandle.call_args_list == [call(101), call(202)]
    process_tree.subprocess.run.assert_not_called()


def test_concurrent_reclaim_closes_one_job_once_without_pid_fallback(monkeypatch):
    kernel = fake_kernel(monkeypatch, jobs=(301,))
    process = fake_process()
    process_tree._assign_job(process)
    kernel.CloseHandle.reset_mock()
    entered, release = threading.Event(), threading.Event()
    barrier = threading.Barrier(3)
    outcomes = []

    def terminate(_job, _code):
        entered.set()
        assert release.wait(3)
        return True

    def reclaim():
        try:
            barrier.wait(3)
            process_tree._terminate_windows(process, 3)
            outcomes.append("closed")
        except BaseException as error:
            outcomes.append(error)

    kernel.TerminateJobObject.side_effect = terminate
    threads = [threading.Thread(target=reclaim) for _ in range(2)]
    for thread in threads:
        thread.start()
    try:
        barrier.wait(3)
        assert entered.wait(1)
        assert kernel.CloseHandle.call_count == 0
    finally:
        release.set()
        for thread in threads:
            thread.join(3)
            assert not thread.is_alive()
    assert outcomes == ["closed", "closed"]
    kernel.TerminateJobObject.assert_called_once_with(301, 1)
    kernel.CloseHandle.assert_called_once_with(301)
    # 根仍被桩报告为存活，也不能再次按此 PID 回退 taskkill。
    assert process.poll() is None
    process_tree.subprocess.run.assert_not_called()


def test_exited_process_without_job_never_taskkills_reused_pid():
    process = fake_process()
    process.returncode = 0
    process_tree.kill_tree(process, timeout=0)
    process_tree.subprocess.run.assert_not_called()
    process.kill.assert_not_called()


def test_job_query_only_accepts_explicit_own_handle_not_mock_attributes():
    unbound = Mock(pid=123456)
    other = SimpleNamespace(pid=123456, _ohmymeme_job_handle=401)
    assert not process_tree.has_worker_job(unbound)
    unbound._ohmymeme_job_handle
    assert not process_tree.has_worker_job(unbound)
    assert process_tree.has_worker_job(other)
    for invalid in (None, False, True, 0, Mock(), object()):
        unbound._ohmymeme_job_handle = invalid
        assert not process_tree.has_worker_job(unbound)
    unbound._ohmymeme_job_handle = 402
    assert process_tree.has_worker_job(unbound)
    unbound.poll.assert_not_called()
    process_tree._kernel32.assert_not_called()


def test_failed_close_keeps_own_job_recoverable_instead_of_faking_drain(monkeypatch):
    kernel = fake_kernel(monkeypatch, jobs=(501,))
    process = fake_process()
    process_tree._assign_job(process)
    process.returncode = 0
    kernel.CloseHandle.side_effect = [False, True]
    with pytest.raises(OSError, match="Job handle"):
        process_tree.kill_tree(process, timeout=0)
    assert process_tree.has_worker_job(process)
    process_tree.kill_tree(process, timeout=0)
    assert not process_tree.has_worker_job(process)
    process_tree.subprocess.run.assert_not_called()


def test_failed_accounting_keeps_job_for_retry_after_root_exit(monkeypatch):
    kernel = fake_kernel(monkeypatch, jobs=(502,))
    process = fake_process()
    process_tree._assign_job(process)
    process.returncode = 0
    kernel.CloseHandle.reset_mock()
    kernel.QueryInformationJobObject.side_effect = [True, False, True]
    with pytest.raises(OSError, match="Job accounting unavailable"):
        process_tree.kill_tree(process, timeout=0)
    assert process_tree.has_worker_job(process)
    assert not process_tree.worker_job_drained(process)
    kernel.CloseHandle.assert_not_called()
    process_tree.kill_tree(process, timeout=0)
    assert process_tree.worker_job_drained(process)
    kernel.CloseHandle.assert_called_once_with(502)
    process_tree.subprocess.run.assert_not_called()


def test_job_retry_waits_for_original_descendant_handle_after_pid_list_empties(
    monkeypatch,
):
    kernel = fake_kernel(monkeypatch, jobs=(503,))
    process = fake_process()
    process_tree._assign_job(process)
    process.returncode = 0
    kernel.CloseHandle.reset_mock()

    def query(_job, info_class, pointer, _size, _length):
        if info_class == 3:
            pointer._obj.count = 1
            pointer._obj.pids[0] = 12345
        return True

    kernel.QueryInformationJobObject.side_effect = query
    kernel.WaitForSingleObject.side_effect = [258, 0]
    with pytest.raises(OSError, match="Job process did not exit"):
        process_tree.kill_tree(process, timeout=0)
    assert process_tree.has_worker_job(process)
    kernel.CloseHandle.assert_not_called()
    process_tree.kill_tree(process, timeout=0)
    assert process_tree.worker_job_drained(process)
    assert kernel.WaitForSingleObject.call_args_list == [call(9001, 0), call(9001, 0)]
    assert [
        entry.args[1] for entry in kernel.QueryInformationJobObject.call_args_list
    ] == [3, 1]
    assert kernel.CloseHandle.call_args_list == [call(503), call(9001)]


@pytest.mark.parametrize("launcher", [False, True])
def test_sdk2_without_assigned_job_never_handshakes_and_reaps_control(
    tmp_path, monkeypatch, launcher
):
    kernel = fake_kernel(monkeypatch, jobs=(601,))
    kernel.SetInformationJobObject.return_value = False
    process = fake_process()
    popen = Mock(return_value=process)
    monkeypatch.setattr(process_tree.subprocess, "Popen", popen)
    taskkill = Mock(side_effect=lambda *_args, **_kwargs: process.kill())
    monkeypatch.setattr(process_tree.subprocess, "run", taskkill)
    monkeypatch.setattr(isolated, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(isolated.sys, "frozen", launcher, raising=False)
    (tmp_path / "runtime.json").write_text(json.dumps({"revision": "fixture"}), "utf-8")
    spec = isolated.LaunchSpec(
        ("fake-launcher" if launcher else "fake-python",),
        {},
        tmp_path,
        tmp_path,
        "fixture",
        launcher,
    )
    runtime = SimpleNamespace(root=tmp_path, resolve_descriptor=Mock(return_value=spec))
    channels = Mock(side_effect=AssertionError("must not create RPC before Job"))
    register = Mock()
    supervisor = isolated.Supervisor(runtime, channel_factory=channels)
    with pytest.raises(isolated.IsolatedRuntimeError, match="worker_job_required"):
        supervisor.start(
            "fixture.test",
            tmp_path,
            {"id": "fixture.test"},
            1,
            register_process=register,
        )
    popen.assert_called_once()
    channels.assert_not_called()
    register.assert_not_called()
    assert process.stdin.getvalue() == b""
    assert not process_tree.has_worker_job(process)
    assert process.returncode == -9
    process.kill.assert_called_once()
    kernel.CloseHandle.assert_called_once_with(601)
    assert supervisor._workers == {}


def test_assign_failure_does_not_create_job_ownership_on_another_same_pid(monkeypatch):
    kernel = fake_kernel(monkeypatch)
    old, new = fake_process(), fake_process()
    process_tree._assign_job(old)
    kernel.AssignProcessToJobObject.return_value = False
    process_tree._assign_job(new)
    assert process_tree.has_worker_job(old)
    assert not process_tree.has_worker_job(new)
    assert call(202) in kernel.CloseHandle.call_args_list
    old.returncode = 0
    process_tree.kill_tree(old, timeout=0)
    kernel.TerminateJobObject.assert_called_once_with(101, 1)


@pytest.mark.parametrize("force", [False, True])
def test_missing_job_cannot_finish_sdk2_lease_from_exited_source_root(
    tmp_path, monkeypatch, force
):
    # 仅根退出不是树级排空证明；恢复同一对象的原 Job 后才允许重试。
    kernel = fake_kernel(monkeypatch, jobs=(701,))
    process = fake_process()
    process_tree._assign_job(process)
    monkeypatch.setattr(isolated, "os", SimpleNamespace(name="nt"))
    (tmp_path / "runtime.json").write_text('{"revision":"fixture"}', "utf-8")
    spec = isolated.LaunchSpec(("fake-python",), {}, tmp_path, tmp_path, "fixture")
    runtime = SimpleNamespace(root=tmp_path, resolve_descriptor=Mock(return_value=spec))
    channel = SimpleNamespace(
        is_closed=Mock(return_value=False),
        start=Mock(),
        close=Mock(),
        call=Mock(
            return_value={
                "protocol_version": 3,
                "plugin_id": "fixture.test",
                "generation": "1",
            }
        ),
    )
    kill = Mock(wraps=process_tree.kill_tree)
    monkeypatch.setattr(process_tree, "kill_tree", kill)
    supervisor = isolated.Supervisor(
        runtime,
        spawn=Mock(return_value=process),
        channel_factory=Mock(return_value=channel),
    )
    handle = supervisor.start("fixture.test", tmp_path, {"id": "fixture.test"}, 1)
    lease = handle.process_lease()
    job = process._ohmymeme_job_handle
    del process._ohmymeme_job_handle
    process.returncode = 0
    with pytest.raises(isolated.IsolatedRuntimeError, match="worker_job_required"):
        lease.kill() if force else lease.release()
    kill.assert_not_called()
    assert lease.poll() is None
    assert not handle._disposed
    assert supervisor._workers["fixture.test"] is handle
    with pytest.raises(subprocess.TimeoutExpired):
        lease.wait(0)
    process._ohmymeme_job_handle = job
    lease.kill()
    assert lease.wait(0) == 0
    kernel.TerminateJobObject.assert_called_once_with(701, 1)
