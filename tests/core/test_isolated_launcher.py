import hashlib
import io
import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.adapters.plugins import isolated_runtime as isolated


@pytest.fixture
# 只创建占位字节与空 SDK，不编译或启动任何可执行文件。
def launcher_runtime(tmp_path, monkeypatch):
    root = tmp_path / "运行时 with spaces"
    (root / "python" / "Lib").mkdir(parents=True)
    (root / "python" / "python.exe").write_bytes(b"mock CPython")
    sdk = root / "sdk" / "ohmymeme_plugin_sdk"
    sdk.mkdir(parents=True)
    (sdk / "bootstrap.py").write_text("", encoding="utf-8")
    launcher = root / "native launcher.exe"
    launcher.write_bytes(b"mock native launcher, not a PE executable")
    document = {
        "schema_version": 1,
        "executable": "python/python.exe",
        "sdk_root": "sdk",
        "python_version": "3.12",
        "revision": "mock-launcher-1",
        "stdlib_paths": ["python/Lib"],
        "launcher": launcher.name,
        "launcher_sha256": hashlib.sha256(launcher.read_bytes()).hexdigest(),
    }
    package = tmp_path / "插件 package"
    payload = package / "payload"
    (payload / "site-packages").mkdir(parents=True)
    (payload / "inventory.json").write_text(
        json.dumps({"schema_version": 1, "files": {}}), encoding="utf-8"
    )
    descriptor = {
        "id": "unknown.demo",
        "version": "1.0.0",
        "runtime": {"payloads": [{"tag": "py3-none-any", "root": "payload"}]},
    }
    monkeypatch.setattr(
        isolated,
        "os",
        SimpleNamespace(name="nt", environ=os.environ, scandir=os.scandir),
    )
    monkeypatch.setattr(isolated.platform, "machine", lambda: "AMD64")
    monkeypatch.setattr(isolated.sys, "frozen", False, raising=False)
    monkeypatch.setattr(
        isolated.subprocess, "Popen", Mock(side_effect=AssertionError("no real spawn"))
    )
    return isolated.IsolatedRuntime(root), package, descriptor, document


# 把每个用例的 runtime 文档写到隔离目录。
def resolve(fixture):
    runtime, package, descriptor, document = fixture
    (runtime.root / "runtime.json").write_text(json.dumps(document), encoding="utf-8")
    return runtime.resolve_descriptor(descriptor, package)


@pytest.mark.parametrize("frozen", [False, True])
# 源码和冻结场景都使用显式分隔符，不自行拼接或转义 argv。
def test_launcher_argv_and_lazy_status(launcher_runtime, monkeypatch, frozen):
    runtime, package, descriptor, _ = launcher_runtime
    monkeypatch.setattr(isolated.sys, "frozen", frozen)
    spec = resolve(launcher_runtime)
    assert spec.launcher is True
    assert spec.pythonargv[:3] == (
        str(runtime.root / "native launcher.exe"),
        "--",
        str(runtime.root / "python" / "python.exe"),
    )
    assert spec.pythonargv[3:10] == (
        "-I",
        "-S",
        "-u",
        "-B",
        "-X",
        "utf8",
        str(runtime.root / "sdk" / "ohmymeme_plugin_sdk" / "bootstrap.py"),
    )
    assert runtime.status(descriptor, package)["runtime_health"] == "untested"
    isolated.subprocess.Popen.assert_not_called()


@pytest.mark.parametrize("frozen", [False, True])
# 源码可生成直接 CPython argv，真正启动仍须有本进程对象的 Job。
def test_missing_launcher_source_only(launcher_runtime, monkeypatch, frozen):
    document = launcher_runtime[3]
    document.pop("launcher")
    document.pop("launcher_sha256")
    monkeypatch.setattr(isolated.sys, "frozen", frozen)
    if frozen:
        with pytest.raises(
            isolated.IsolatedRuntimeError, match="frozen_launcher_required"
        ):
            resolve(launcher_runtime)
    else:
        spec = resolve(launcher_runtime)
        assert spec.launcher is False
        assert spec.pythonargv[1] == "-I"


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"launcher": "../outside.exe"}, "unsafe_path"),
        ({"launcher": "C:/host.exe"}, "unsafe_path"),
        ({"launcher": "native\\launcher.exe"}, "unsafe_path"),
        ({"launcher": None}, "unsafe_path"),
        ({"launcher": "missing.exe"}, "launcher_missing"),
        ({"launcher_sha256": None}, "launcher_invalid"),
        ({"launcher_sha256": "not a hash"}, "launcher_invalid"),
        ({"launcher_sha256": "0" * 64}, "launcher_hash_mismatch"),
    ],
)
# 声明无效时源码也不可悄悄绕过 launcher。
def test_bad_launcher_no_fallback(launcher_runtime, changes, reason):
    launcher_runtime[3].update(changes)
    with pytest.raises(isolated.IsolatedRuntimeError, match=reason):
        resolve(launcher_runtime)


# 单独提供摘要不能视为可省略路径的 launcher。
def test_orphan_launcher_hash(launcher_runtime):
    launcher_runtime[3].pop("launcher")
    with pytest.raises(isolated.IsolatedRuntimeError, match="launcher_invalid"):
        resolve(launcher_runtime)


# 校验采用实际文件内容，不信任此前状态缓存。
def test_mutated_launcher(launcher_runtime):
    resolve(launcher_runtime)
    runtime = launcher_runtime[0]
    (runtime.root / "native launcher.exe").write_bytes(b"mutated")
    with pytest.raises(isolated.IsolatedRuntimeError, match="launcher_hash_mismatch"):
        resolve(launcher_runtime)


@pytest.mark.parametrize("registered", [False, True])
# Job 和进程租约登记后才放行，首个 RPC 必须晚于放行标记。
def test_supervisor_launcher_gate(launcher_runtime, monkeypatch, registered):
    runtime, package, descriptor, _ = launcher_runtime
    spec = resolve(launcher_runtime)
    stream = io.BytesIO()
    process = SimpleNamespace(
        pid=918273,
        stdin=stream,
        stdout=io.BytesIO(),
        stderr=io.BytesIO(),
        poll=Mock(return_value=None),
    )
    if registered:
        process._ohmymeme_job_handle = 0x123456789

    # 模拟进程树回收完成。
    def terminate(child):
        child.poll.return_value = 0

    kill = Mock(side_effect=terminate)
    monkeypatch.setattr(isolated.process_tree, "kill_tree", kill)
    spawn = Mock(return_value=process)
    lease_registered = Mock()
    channel = Mock()
    channel.is_closed.return_value = False

    # 登记时 launcher 仍应等待。
    def register_process(lease):
        assert stream.getvalue() == b""
        lease_registered(lease)

    # 在通道启动时截住后续 RPC。
    def start_channel():
        lease_registered.assert_called_once()
        assert stream.getvalue() == b"OHMYMEME-LAUNCHER-1\n"
        raise RuntimeError("mock channel boundary")

    channel.start.side_effect = start_channel
    supervisor = isolated.Supervisor(
        runtime, spawn=spawn, channel_factory=Mock(return_value=channel)
    )
    expected = "mock channel boundary" if registered else "worker_job_required"
    with pytest.raises((RuntimeError, isolated.IsolatedRuntimeError), match=expected):
        supervisor.start(
            "unknown.demo", package, descriptor, "generation-1", register_process
        )
    spawn.assert_called_once_with(
        [
            *spec.pythonargv,
            "--plugin-id",
            "unknown.demo",
            "--generation",
            "generation-1",
        ],
        spec.env,
        cwd=str(spec.cwd),
    )
    assert lease_registered.call_count == channel.start.call_count == int(registered)
    channel.call.assert_not_called()
    if not registered:
        assert stream.getvalue() == b""
    kill.assert_called_once_with(process)


# 管道写入失败必须走现有整树回收，不尝试建立 RPC 通道。
def test_gate_pipe_failure(monkeypatch):
    process = SimpleNamespace(pid=918273, stdin=Mock())
    process._ohmymeme_job_handle = 0x123456789
    process.stdin.write.side_effect = BrokenPipeError("launcher exited")
    with pytest.raises(BrokenPipeError):
        isolated._release_launcher(process)
    process.stdin.flush.assert_not_called()


def test_nuitka_frozen_requires_launcher_even_without_sys_frozen(tmp_path, monkeypatch):
    # Nuitka 编译标记不一定设置 sys.frozen，不能误走源码启动路径。
    import ohmymeme.adapters.plugins.isolated_runtime as runtime

    monkeypatch.setattr(runtime, "__compiled__", object(), raising=False)
    with pytest.raises(runtime.IsolatedRuntimeError, match="frozen_launcher_required"):
        runtime._windows_launcher(tmp_path, {})


def test_distribution_tags_follow_sidecar_version_not_current_python(
    tmp_path, monkeypatch
):
    # 宿主和 sidecar 的 Python 版本可以不同，下载器不得借宿主 ABI。
    import ohmymeme.adapters.plugins.isolated_runtime as runtime

    root = tmp_path / "sidecar"
    root.mkdir()
    (root / "runtime.json").write_text('{"python_version":"3.14"}', encoding="utf-8")
    tags = runtime.IsolatedRuntime(root).target_tags()
    assert tags[-1] == "py3-none-any"
    assert tags[0].startswith("cp314-cp314-")
    assert runtime.IsolatedRuntime(tmp_path / "missing").target_tags() == (
        "py3-none-any",
    )


def test_repository_tags_require_runtime_files_and_use_sidecar_abi(launcher_runtime):
    runtime, _, _, document = launcher_runtime
    with pytest.raises(isolated.IsolatedRuntimeError, match="runtime_missing"):
        runtime.repository_target_tags()
    document["python_version"] = "3.14"
    manifest = runtime.root / "runtime.json"
    manifest.write_text(json.dumps(document), encoding="utf-8")
    tags = runtime.repository_target_tags()
    assert tags == runtime.target_tags()
    assert tags[0].startswith("cp314-cp314-")
    manifest.write_text(json.dumps({**document, "target_tag": "cp314-cp314-win32"}))
    with pytest.raises(isolated.IsolatedRuntimeError, match="runtime target mismatch"):
        runtime.repository_target_tags()
    manifest.write_text(json.dumps(document), encoding="utf-8")
    (runtime.root / document["executable"]).unlink()
    with pytest.raises(isolated.IsolatedRuntimeError, match="runtime_missing"):
        runtime.repository_target_tags()
    manifest.write_text("{", encoding="utf-8")
    with pytest.raises(isolated.IsolatedRuntimeError, match="runtime_invalid"):
        runtime.repository_target_tags()
    isolated.subprocess.Popen.assert_not_called()
