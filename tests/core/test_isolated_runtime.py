import hashlib
import importlib.util
import io
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from ohmymeme.adapters.plugins.isolated_runtime import (
    IsolatedRuntime,
    IsolatedRuntimeError,
    Supervisor,
)
from ohmymeme.adapters.plugins.runtime import process_tree
from ohmymeme.application.plugin.catalog import PluginCatalog


# 写入最小结构化 fixture。
def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), "utf-8")


# 构造空解释器占位文件，所有测试都禁止真正 spawn。
def fixture_runtime(tmp_path):
    root = tmp_path / "runtime"
    (root / "python" / "Lib").mkdir(parents=True)
    (root / "python" / "python.exe").write_bytes(b"mock executable")
    bootstrap = root / "executor" / "ohmymeme_plugin_sdk" / "bootstrap.py"
    bootstrap.parent.mkdir(parents=True)
    bootstrap.write_text("", "utf-8")
    write_json(
        root / "runtime.json",
        {
            "schema_version": 1,
            "executable": "python/python.exe",
            "sdk_root": "executor",
            "python_version": "3.12",
            "revision": "fixture",
            "stdlib_paths": ["python/Lib"],
        },
    )
    package = tmp_path / "plugin"
    payload = package / "payload"
    (payload / "site-packages").mkdir(parents=True)
    (payload / "site-packages" / "unknown_demo.py").write_text("", "utf-8")
    seal(payload)
    descriptor = {
        "id": "unknown.demo",
        "runtime": {"payloads": [{"tag": "py3-none-any", "root": "payload"}]},
    }
    return IsolatedRuntime(root), package, descriptor


# 为 fixture 生成真实文件摘要。
def seal(root):
    files = {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file() and path != root / "inventory.json"
    }
    write_json(root / "inventory.json", {"schema_version": 1, "files": files})


@pytest.mark.parametrize("version", ["3.0.0", "3.1.0", "3.2.0"])
@pytest.mark.parametrize("sealed", [False, True])
def test_runtime_sdk_version_qualifies_declared_plugin_range(
    tmp_path, monkeypatch, version, sealed
):
    runtime, package, descriptor = fixture_runtime(tmp_path)
    sdk = runtime.root / "executor/ohmymeme_plugin_sdk"
    (sdk / "__init__.py").write_text(
        f'__version__ = "{version}"\nraise AssertionError("must not import")\n', "utf-8"
    )
    declaration = "SDK_API_VERSION = 3\n"
    if version == "3.0.0":
        declaration += 'def host_api_matches(expression, version="3.0.0"):\n    pass\n'
    else:
        declaration += f'HOST_API_VERSION = "{version}"\n'
    (sdk / "descriptor.py").write_text(declaration, "utf-8")
    if sealed:
        seal(runtime.root)
    descriptor["engines"] = {"host_api": ">=3.0,<4"}
    descriptor["display_name"] = "Example"
    descriptor["actions"] = [{"id": "run", "execution": "task"}]
    descriptor["contributes"] = [
        {"id": "run", "point": "main.toolbar", "label": "Run", "action": "run"}
    ]
    monkeypatch.setattr(
        "ohmymeme.application.plugin.catalog.load_descriptor", lambda _: descriptor
    )
    catalog = PluginCatalog(
        {},
        SimpleNamespace(
            resolve=lambda _: {
                "version": "1.0.0",
                "active": "rev",
                "package_dir": package,
            }
        ),
        lambda: runtime,
        lambda: object(),
        lambda _: {
            "effective": True,
            "generation": 0,
            "changing": False,
            "healthy": set(),
            "failures": set(),
        },
        lambda: (),
    )
    assert runtime.status(descriptor, package)["environment_compatible"] is True
    assert catalog.status(descriptor["id"])["can_use"] is True
    descriptor["engines"]["host_api"] = ">=3.2,<4"
    status = runtime.status(descriptor, package)
    assert status["environment_compatible"] is (version == "3.2.0")
    assert status["reason"] == (
        "" if version == "3.2.0" else "runtime_sdk_incompatible"
    )
    row = catalog.status(descriptor["id"])
    assert row["can_use"] is (version == "3.2.0")
    assert bool(row["point_projection"]["points"]) is row["can_use"]
    if version != "3.2.0":
        descriptor["runtime"] = {"environment": {"code_root": "code"}}
        assert (
            runtime.status(descriptor, package)["reason"] == "runtime_sdk_incompatible"
        )


@pytest.mark.parametrize(
    "failure", ["missing", "invalid", "mismatch", "hash", "inventory", "duplicate"]
)
def test_runtime_sdk_version_invalid_fails_static_qualification(tmp_path, failure):
    runtime, package, descriptor = fixture_runtime(tmp_path)
    sdk = runtime.root / "executor/ohmymeme_plugin_sdk"
    descriptor["engines"] = {"host_api": ">=3.2,<4"}
    (sdk / "__init__.py").write_text('__version__ = "3.2.0"\n', "utf-8")
    declaration = 'SDK_API_VERSION = 3\nHOST_API_VERSION = "3.2.0"\n'
    (sdk / "descriptor.py").write_text(declaration, "utf-8")
    if failure == "missing":
        (sdk / "descriptor.py").unlink()
    elif failure == "invalid":
        (sdk / "__init__.py").write_text('__version__ = str("3.2.0")\n', "utf-8")
    elif failure == "mismatch":
        (sdk / "descriptor.py").write_text(
            declaration.replace("3.2.0", "3.1.0"), "utf-8"
        )
    elif failure == "hash":
        seal(runtime.root)
        (sdk / "descriptor.py").write_text(declaration + "# changed", "utf-8")
    elif failure == "inventory":
        path = runtime.root / "runtime.json"
        document = json.loads(path.read_text("utf-8"))
        document["provenance"] = {"kind": "locked-runtime-artifact"}
        write_json(path, document)
    else:
        (runtime.root / "inventory.json").write_text(
            '{"schema_version":1,"schema_version":1,"files":{}}', "utf-8"
        )
    assert runtime.status(descriptor, package) == {
        "environment_compatible": False,
        "runtime_health": "untested",
        "reason": "runtime_sdk_invalid",
    }


# 假进程仅模拟退出状态，不执行任何 OS 进程操作。
def fake_process():
    process = SimpleNamespace(
        stdout=io.BytesIO(),
        stdin=io.BytesIO(),
        stderr=io.BytesIO(),
        returncode=None,
        pid=123456,
    )
    process._ohmymeme_job_handle = id(process)
    process.poll = Mock(side_effect=lambda: process.returncode)

    # 模拟协作关闭成功，已退出的进程保留原返回码。
    def wait(timeout=None):
        if process.returncode is None:
            process.returncode = 0
        return process.returncode

    process.wait = Mock(side_effect=wait)
    return process


# 假整树回收保持已退出根进程的状态。
def finish_fake_process(process, **_kwargs):
    if process.returncode is None:
        process.returncode = 1


# 通用 mock 运输工厂为每次重启提供独立进程和通道。
def supervisor_fixture(tmp_path, monkeypatch):
    runtime, package, descriptor = fixture_runtime(tmp_path)
    processes = []
    channels = []

    # 记录启动参数但不执行解释器。
    def spawn(argv, _env, cwd=None):
        process = fake_process()
        process.argv = argv
        processes.append(process)
        return process

    # 仅返回与本次命令行相匹配的握手响应。
    def factory(_reader, _writer, **_kwargs):
        channel = Mock()
        channel.is_closed.return_value = False

        # 模拟四类 RPC 的基本返回。
        def call(method, params, timeout=None):
            if method == "runtime.initialize":
                return {
                    "protocol_version": 3,
                    "plugin_id": params["plugin_id"],
                    "generation": params["generation"],
                }
            return {"ok": True}

        channel.call.side_effect = call
        channel.close.side_effect = lambda _reason: setattr(
            channel.is_closed, "return_value", True
        )
        channels.append(channel)
        return channel

    kill = Mock(side_effect=finish_fake_process)
    monkeypatch.setattr(process_tree, "kill_tree", kill)
    return (
        Supervisor(runtime, spawn=spawn, channel_factory=factory),
        package,
        descriptor,
        processes,
        channels,
        kill,
    )


# 状态解析不执行解释器，并消除所有开发环境变量。
def test_process_registered_before_blocking_initialize(tmp_path, monkeypatch):
    # 握手尚未完成时协调器已经持有可终止的树级租约。
    supervisor, package, descriptor, _, channels, _ = supervisor_fixture(
        tmp_path, monkeypatch
    )
    leases = []

    def register(lease):
        # 截住首次握手，确认登记先发生。
        leases.append(lease)
        call = channels[0].call.side_effect

        def checked(method, params, timeout=None):
            assert leases[0].poll() is None
            return call(method, params, timeout=timeout)

        channels[0].call.side_effect = checked

    handle = supervisor.start(
        "unknown.demo", package, descriptor, "one", register_process=register
    )
    assert handle.lease_count == 1
    supervisor.shutdown()
    assert leases[0].poll() is not None


def test_isolated_runtime_resolves_without_spawn(tmp_path, monkeypatch):
    runtime, package, descriptor = fixture_runtime(tmp_path)
    monkeypatch.setenv("PYTHONPATH", "neighbor")
    monkeypatch.setenv("VIRTUAL_ENV", "development")
    monkeypatch.setenv("LD_LIBRARY_PATH", "host_bundle")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "must-not-inherit")
    spawn = Mock(side_effect=AssertionError("must not spawn"))
    monkeypatch.setattr(
        "ohmymeme.adapters.plugins.isolated_runtime.process_tree.spawn_worker", spawn
    )
    spec = runtime.resolve_descriptor(descriptor, package)
    assert spec.pythonargv[1:5] == ("-I", "-S", "-u", "-B")
    assert not {
        "PYTHONPATH",
        "VIRTUAL_ENV",
        "LD_LIBRARY_PATH",
        "AWS_SECRET_ACCESS_KEY",
    }.intersection(spec.env)
    assert spec.payloadroot == package / "payload"
    assert runtime.status(descriptor, package)["runtime_health"] == "untested"
    spawn.assert_not_called()


# 缺少显式 runtime 时绝不回退当前 Python。
def test_isolated_runtime_missing_has_no_fallback(tmp_path):
    runtime = IsolatedRuntime(tmp_path)
    assert runtime.status({}, tmp_path)["reason"] == "runtime_missing"


@pytest.mark.parametrize("root", ["../neighbor", "C:/host", "/host", "..\\neighbor"])
# payload 路径不能越界。
def test_isolated_runtime_rejects_escaping_payload(tmp_path, root):
    runtime, package, descriptor = fixture_runtime(tmp_path)
    descriptor["runtime"]["payloads"][0]["root"] = root
    with pytest.raises(IsolatedRuntimeError, match="unsafe_path"):
        runtime.resolve_descriptor(descriptor, package)


# 库存变化不能继续使用旧摘要。
def test_isolated_runtime_detects_mutated_payload(tmp_path):
    runtime, package, descriptor = fixture_runtime(tmp_path)
    (package / "payload" / "site-packages" / "unknown_demo.py").write_text(
        "changed", "utf-8"
    )
    with pytest.raises(IsolatedRuntimeError, match="payload_hash_mismatch"):
        runtime.resolve_descriptor(descriptor, package)


@pytest.mark.parametrize("extra", [True, False])
def test_payload_requires_exact_file_set(tmp_path, extra):
    # 新增和丢失嵌套文件都应在重新查询资格时被识别。
    runtime, package, descriptor = fixture_runtime(tmp_path)
    site = package / "payload" / "site-packages"
    runtime.resolve_descriptor(descriptor, package)
    if extra:
        (site / "extra.py").write_text("pass")
    else:
        (site / "unknown_demo.py").unlink()
    with pytest.raises(IsolatedRuntimeError, match="payload_inventory_mismatch"):
        runtime.resolve_descriptor(descriptor, package)


@pytest.mark.parametrize("location", ["site-packages", "root", "ancestor"])
def test_payload_rejects_redirected_directory(tmp_path, location):
    # 目录被替换为指向相同内容的链接时，摘要匹配也不能放行。
    runtime, package, descriptor = fixture_runtime(tmp_path)
    payload = package / "payload"
    if location == "ancestor":
        directory = package / "platform"
        directory.mkdir()
        payload.rename(directory / "payload")
        descriptor["runtime"]["payloads"][0]["root"] = "platform/payload"
    elif location == "root":
        directory = payload
    else:
        directory = payload / "site-packages"
    runtime.resolve_descriptor(descriptor, package)
    destination = tmp_path if location == "site-packages" else package
    target = directory.rename(destination / "relocated")
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/d", "/c", "mklink", "/J", directory, target], check=True
        )
    else:
        directory.symlink_to(target, target_is_directory=True)
    with pytest.raises(IsolatedRuntimeError, match="unsafe_path") as error:
        runtime.resolve_descriptor(descriptor, package)
    assert str(directory) in str(error.value)


def test_inaccessible_payload_path_is_reported(tmp_path, monkeypatch):
    # 无法检查的路径不能中断插件状态查询。
    runtime, package, descriptor = fixture_runtime(tmp_path)
    lstat = Path.lstat

    def inspect(path):
        if path == package / "payload":
            raise PermissionError
        return lstat(path)

    monkeypatch.setattr(Path, "lstat", inspect)
    assert runtime.status(descriptor, package)["reason"] == "unsafe_path"


@pytest.mark.parametrize("redirected", [False, True])
def test_payload_rejects_nonregular_inventory_before_reading(
    tmp_path, monkeypatch, redirected
):
    # 库存路径被目录或链接占用时，不尝试读取。
    runtime, package, descriptor = fixture_runtime(tmp_path)
    inventory = package / "payload" / "inventory.json"
    inventory.unlink()
    if redirected:
        if os.name == "nt":
            subprocess.run(
                ["cmd", "/d", "/c", "mklink", "/J", inventory, package / "relocated"],
                check=True,
            )
        else:
            inventory.symlink_to(package / "relocated")
    else:
        inventory.mkdir()
    read_bytes = Path.read_bytes

    def read(path):
        assert path != inventory, "must reject nonregular inventory before reading"
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", read)
    reason = "unsafe_path" if redirected else "payload_inventory_missing"
    with pytest.raises(IsolatedRuntimeError, match=reason):
        runtime.resolve_descriptor(descriptor, package)


# 可移植标签不能用来偷渡原生扩展。
def test_isolated_runtime_rejects_native_portable_payload(tmp_path):
    runtime, package, descriptor = fixture_runtime(tmp_path)
    payload = package / "payload"
    (payload / "site-packages" / "native.pyd").write_bytes(b"fixture")
    seal(payload)
    with pytest.raises(IsolatedRuntimeError, match="payload_tag_mismatch"):
        runtime.resolve_descriptor(descriptor, package)


# 环境声明不接受任意 PYTHONPATH 注入。
def test_isolated_runtime_rejects_arbitrary_environment(tmp_path):
    runtime, package, descriptor = fixture_runtime(tmp_path)
    payload = package / "payload"
    write_json(
        payload / "runtime.env.json",
        {
            "schema_version": 1,
            "env": {"PYTHONPATH": "host"},
        },
    )
    seal(payload)
    with pytest.raises(IsolatedRuntimeError, match="payload_environment_invalid"):
        runtime.resolve_descriptor(descriptor, package)


# supervisor 仅通过注入运输启动，并保留来源代次。
def test_isolated_supervisor_mock_transport(tmp_path, monkeypatch):
    runtime, package, descriptor = fixture_runtime(tmp_path)
    process = fake_process()
    channel = Mock()
    channel.is_closed.return_value = False
    shutdown_ack = []

    # 保留关闭应答时的输入状态，避免把直接断管误判为协作退出。
    def reply(method, params, timeout):
        if method == "runtime.shutdown":
            shutdown_ack.append(not process.stdin.closed)
            return {"ok": True}
        return {
            "protocol_version": 3,
            "plugin_id": "unknown.demo",
            "generation": "4",
        }

    channel.call.side_effect = reply
    factory = Mock(return_value=channel)
    spawn = Mock(return_value=process)
    kill = Mock(side_effect=finish_fake_process)
    monkeypatch.setattr(
        "ohmymeme.adapters.plugins.isolated_runtime.process_tree.kill_tree", kill
    )
    monkeypatch.setattr(
        "ohmymeme.adapters.plugins.isolated_runtime.sys.frozen", False, raising=False
    )
    request = Mock(return_value={"ok": True})
    supervisor = Supervisor(
        runtime, on_request=request, spawn=spawn, channel_factory=factory
    )
    handle = supervisor.start("unknown.demo", package, descriptor, 4)
    assert handle.generation == "4"
    assert spawn.call_args.args[0][-4:] == [
        "--plugin-id",
        "unknown.demo",
        "--generation",
        "4",
    ]
    callback = factory.call_args.kwargs["on_request"]
    assert callback("callback.call", {"task_id": "t"}) == {"ok": True}
    request.assert_called_once_with(
        "unknown.demo", "4", "callback.call", {"task_id": "t"}
    )

    # 模拟已应答但仍在等输入 EOF 的 sidecar，超时后整树回收会留下非零码。
    def wait_for_eof(timeout):
        if not process.stdin.closed:
            raise subprocess.TimeoutExpired("sidecar", timeout)
        process.returncode = 0
        return 0

    process.wait.side_effect = wait_for_eof
    supervisor.stop("unknown.demo")
    assert shutdown_ack == [True]
    assert process.returncode == 0
    kill.assert_called_once_with(process)
    channel.close.assert_called_once()
    supervisor.shutdown()


# 初始化失败不能留有活动进程句柄。
def test_isolated_supervisor_reaps_failed_initialize(tmp_path, monkeypatch):
    runtime, package, descriptor = fixture_runtime(tmp_path)
    process = fake_process()
    channel = Mock()
    channel.call.return_value = {"protocol_version": 1}
    kill = Mock(side_effect=finish_fake_process)
    monkeypatch.setattr(
        "ohmymeme.adapters.plugins.isolated_runtime.process_tree.kill_tree", kill
    )
    supervisor = Supervisor(
        runtime,
        spawn=Mock(return_value=process),
        channel_factory=Mock(return_value=channel),
    )
    with pytest.raises(IsolatedRuntimeError, match="handshake_rejected"):
        supervisor.start("unknown.demo", package, descriptor, 1)
    kill.assert_called_once_with(process)
    assert supervisor._workers == {}


# 本地库存脚本只复制明确模块，保留非发布来源标记。
def test_isolated_materialize_explicit_local_inventory(tmp_path):
    script = Path(__file__).resolve().parents[2] / "plugins/tools/payload/prototype.py"
    spec = importlib.util.spec_from_file_location("materializer_fixture", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    source = tmp_path / "installed"
    source.mkdir()
    (source / "demo.py").write_text("", "utf-8")
    (source / "neighbor.py").write_text("must not copy", "utf-8")
    inventory = tmp_path / "selection.json"
    write_json(inventory, {"schema_version": 1, "entries": ["demo.py"]})
    output = tmp_path / "out"
    result = module.materialize_payload(source, inventory, output)
    assert (output / "site-packages" / "demo.py").exists()
    assert not (output / "site-packages" / "neighbor.py").exists()
    assert result["provenance"]["release_verified"] is False
    assert "wheel provenance" in result["provenance"]["note"]


# 通用解释器物化剔除 site 与 editable，不执行输入解释器。
def test_isolated_materialize_base_runtime_without_site(tmp_path):
    script = Path(__file__).resolve().parents[2] / "plugins/tools/payload/prototype.py"
    spec = importlib.util.spec_from_file_location(
        "runtime_materializer_fixture", script
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    python = tmp_path / "base"
    (python / "Lib" / "site-packages").mkdir(parents=True)
    (python / "python.exe").write_bytes(b"must not execute")
    (python / "Lib" / "os.py").write_text("", "utf-8")
    (python / "Lib" / "site-packages" / "pollution.py").write_text("", "utf-8")
    sdk_root = tmp_path / "sdk"
    sdk_root.mkdir()
    (sdk_root / "bootstrap.py").write_text("", "utf-8")
    output = tmp_path / "runtime-out"
    result = module.materialize_runtime(
        python, sdk_root, output, "3.12", "python.exe", ["Lib"]
    )
    assert not (output / "python" / "Lib" / "site-packages").exists()
    assert result["executable"] == "python/python.exe"
    assert result["provenance"]["release_verified"] is False
    with pytest.raises(ValueError, match="destination must be new"):
        module.materialize_runtime(
            python, sdk_root, output, "3.12", "python.exe", ["Lib"]
        )


# 健康同身份启动复用；最后租约释放后第二动作正常重启。
def test_isolated_worker_reuse_and_sequential_actions(tmp_path, monkeypatch):
    supervisor, package, descriptor, processes, _channels, kill = supervisor_fixture(
        tmp_path, monkeypatch
    )
    first = supervisor.start("unknown.demo", package, descriptor, 1)
    assert supervisor.start("unknown.demo", package, descriptor, "1") is first
    assert len(processes) == 1
    lease = first.process_lease()
    assert first.lease_count == 1
    assert first.call("action.invoke", {"task_id": "first"}) == {"ok": True}
    lease.release()
    assert first.lease_count == 0
    assert lease.poll() == 0
    assert lease.wait(0) == 0
    second = supervisor.start("unknown.demo", package, descriptor, 1)
    assert second is not first
    second_lease = second.process_lease()
    assert second.call("action.invoke", {"task_id": "second"}) == {"ok": True}
    second_lease.release()
    assert len(processes) == 2
    assert kill.call_count == 2


# single 引用上限阻止另一操作获得共享进程的杀进程权限。
def test_isolated_worker_rejects_second_lease(tmp_path, monkeypatch):
    supervisor, package, descriptor, _processes, _channels, kill = supervisor_fixture(
        tmp_path, monkeypatch
    )
    handle = supervisor.start("unknown.demo", package, descriptor, 1)
    lease = handle.process_lease()
    assert supervisor.start("unknown.demo", package, descriptor, 1) is handle
    with pytest.raises(IsolatedRuntimeError, match="worker_busy"):
        handle.process_lease()
    kill.assert_not_called()
    assert lease.poll() is None
    lease.release()
    lease.release()
    lease.kill()
    assert kill.call_count == 1


# 明确拒绝 parallel 元数据，不把不安全共享伪装为支持。
def test_isolated_worker_parallel_is_fail_closed(tmp_path, monkeypatch):
    supervisor, package, descriptor, processes, _channels, _kill = supervisor_fixture(
        tmp_path, monkeypatch
    )
    descriptor["actions"] = [{"task": {"concurrency": "parallel"}}]
    status = supervisor.runtime.status(descriptor, package)
    assert status["environment_compatible"] is False
    assert status["reason"] == "parallel_not_supported"
    with pytest.raises(IsolatedRuntimeError, match="parallel_not_supported"):
        supervisor.start("unknown.demo", package, descriptor, 1)
    assert processes == []


@pytest.mark.parametrize("change", ["generation", "version", "revision", "digest"])
# 活动租约期间四种身份变更都不得杀掉原任务。
def test_isolated_worker_change_busy_preserves_active_task(
    tmp_path, monkeypatch, change
):
    supervisor, package, descriptor, _processes, _channels, kill = supervisor_fixture(
        tmp_path, monkeypatch
    )
    handle = supervisor.start("unknown.demo", package, descriptor, 1)
    lease = handle.process_lease()
    generation = 1
    if change == "generation":
        generation = 2
    elif change == "version":
        descriptor["version"] = "new"
    elif change == "revision":
        path = supervisor.runtime.root / "runtime.json"
        document = json.loads(path.read_text("utf-8"))
        document["revision"] = "new"
        write_json(path, document)
    else:
        payload = package / "payload"
        (payload / "site-packages" / "unknown_demo.py").write_text("new", "utf-8")
        seal(payload)
    with pytest.raises(IsolatedRuntimeError, match="worker_busy"):
        supervisor.start("unknown.demo", package, descriptor, generation)
    kill.assert_not_called()
    assert handle.call("action.invoke", {"task_id": "still-active"}) == {"ok": True}
    lease.release()


# 无活动所有者时可以切换代次并回收旧进程。
def test_isolated_worker_idle_generation_change(tmp_path, monkeypatch):
    supervisor, package, descriptor, processes, _channels, kill = supervisor_fixture(
        tmp_path, monkeypatch
    )
    first = supervisor.start("unknown.demo", package, descriptor, 1)
    second = supervisor.start("unknown.demo", package, descriptor, 2)
    assert second is not first
    assert first._disposed
    assert len(processes) == 2
    kill.assert_called_once_with(processes[0])
    supervisor.shutdown()


# 根进程崩溃后旧租约完成且重启；旧 cleanup 不碰新 worker。
def test_isolated_worker_dead_restart_stale_lease_is_harmless(tmp_path, monkeypatch):
    supervisor, package, descriptor, processes, _channels, kill = supervisor_fixture(
        tmp_path, monkeypatch
    )
    first = supervisor.start("unknown.demo", package, descriptor, 1)
    old_lease = first.process_lease()
    processes[0].returncode = 9
    assert old_lease.poll() is None
    with pytest.raises(subprocess.TimeoutExpired):
        old_lease.wait(0)
    second = supervisor.start("unknown.demo", package, descriptor, 1)
    assert old_lease.wait(0) == 9
    assert second is not first
    new_lease = second.process_lease()
    old_lease.release()
    old_lease.terminate()
    old_lease.kill()
    kill.assert_called_once_with(processes[0])
    assert new_lease.poll() is None
    new_lease.release()


# shutdown 强制回收各个插件的全部租约并禁止重新准入。
def test_isolated_supervisor_shutdown_finishes_all_leases(tmp_path, monkeypatch):
    supervisor, package, descriptor, processes, _channels, kill = supervisor_fixture(
        tmp_path, monkeypatch
    )
    first = supervisor.start("unknown.demo", package, descriptor, 1)
    first_lease = first.process_lease()
    other = dict(descriptor, id="another.demo")
    second = supervisor.start("another.demo", package, other, 1)
    second_lease = second.process_lease()
    supervisor.shutdown()
    assert first_lease.wait(0) == 1
    assert second_lease.wait(0) == 1
    assert kill.call_count == len(processes) == 2
    assert supervisor._workers == {}
    with pytest.raises(IsolatedRuntimeError, match="runtime_closed"):
        supervisor.start("unknown.demo", package, descriptor, 1)


# 租约强杀失败不能伪报排空，后续重试仍指向同一旧对象。
def test_isolated_lease_failed_kill_stays_active(tmp_path, monkeypatch):
    supervisor, package, descriptor, processes, _channels, kill = supervisor_fixture(
        tmp_path, monkeypatch
    )
    handle = supervisor.start("unknown.demo", package, descriptor, 1)
    lease = handle.process_lease()
    kill.side_effect = None
    with pytest.raises(subprocess.TimeoutExpired):
        lease.kill()
    assert lease.poll() is None
    with pytest.raises(subprocess.TimeoutExpired):
        lease.wait(0)
    kill.side_effect = finish_fake_process
    lease.kill()
    assert lease.wait(0) == 1
    assert handle._disposed
    assert len(processes) == 1


# 动作调用必须先登记显式进程租约。
def test_isolated_action_requires_process_lease(tmp_path, monkeypatch):
    supervisor, package, descriptor, _processes, _channels, _kill = supervisor_fixture(
        tmp_path, monkeypatch
    )
    handle = supervisor.start("unknown.demo", package, descriptor, 1)
    with pytest.raises(IsolatedRuntimeError, match="process_lease_required"):
        handle.call("action.invoke", {"task_id": "unregistered"})
    supervisor.shutdown()


# Windows 根已退出仍终止并关闭已登记 Job，不运行 taskkill。
def test_process_tree_exited_root_closes_registered_windows_job(monkeypatch):
    process = fake_process()
    process.returncode = 0
    kernel = SimpleNamespace(
        TerminateJobObject=Mock(),
        SetInformationJobObject=Mock(return_value=True),
        QueryInformationJobObject=Mock(return_value=True),
        CloseHandle=Mock(return_value=True),
    )
    monkeypatch.setattr(process_tree, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(process_tree, "_kernel32", lambda: kernel)
    process._ohmymeme_job_handle = 0x123456789
    taskkill = Mock(side_effect=AssertionError("no real taskkill"))
    monkeypatch.setattr(process_tree.subprocess, "run", taskkill)
    process_tree.kill_tree(process, timeout=0)
    kernel.TerminateJobObject.assert_called_once_with(0x123456789, 1)
    kernel.CloseHandle.assert_called_once_with(0x123456789)
    assert not process_tree.has_worker_job(process)
    taskkill.assert_not_called()


# 已证实活动计数归零时，Job 终止异常不影响回收。
def test_process_tree_windows_job_close_on_terminate_error(monkeypatch):
    process = fake_process()
    process.returncode = 0
    kernel = SimpleNamespace(
        TerminateJobObject=Mock(side_effect=OSError("injected")),
        SetInformationJobObject=Mock(return_value=True),
        QueryInformationJobObject=Mock(return_value=True),
        CloseHandle=Mock(return_value=True),
    )
    monkeypatch.setattr(process_tree, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(process_tree, "_kernel32", lambda: kernel)
    process._ohmymeme_job_handle = 91
    process_tree.kill_tree(process, timeout=0)
    kernel.CloseHandle.assert_called_once_with(91)


@pytest.mark.parametrize("already_exited", [True, False])
# POSIX 保存的进程组不依赖根 PID 存活，根退出后仍发 SIGKILL。
def test_process_tree_posix_retains_group_after_root_exit(monkeypatch, already_exited):
    process = fake_process()
    process._ohmymeme_pgid = 777
    if already_exited:
        process.returncode = 0
    fake_os = SimpleNamespace(
        name="posix",
        killpg=Mock(side_effect=[None, None, ProcessLookupError]),
        getpgid=Mock(),
    )
    monkeypatch.setattr(process_tree, "os", fake_os)
    monkeypatch.setattr(process_tree, "signal", SimpleNamespace(SIGTERM=15, SIGKILL=9))
    process_tree.kill_tree(process, timeout=0)
    assert fake_os.killpg.call_args_list == [
        call(777, 15),
        call(777, 9),
        call(777, 0),
    ]
    fake_os.getpgid.assert_not_called()
    assert not hasattr(process, "_ohmymeme_pgid")


# 失败的 Job 配置不登记句柄且关闭本次资源。
def test_process_tree_job_configuration_failure_closes_handle(monkeypatch):
    process = fake_process()
    del process._ohmymeme_job_handle
    kernel = SimpleNamespace(
        CreateJobObjectW=Mock(return_value=81),
        SetInformationJobObject=Mock(return_value=False),
        CloseHandle=Mock(),
    )
    monkeypatch.setattr(process_tree, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(process_tree, "_kernel32", lambda: kernel)
    process_tree._assign_job(process)
    kernel.CloseHandle.assert_called_once_with(81)
    assert not process_tree.has_worker_job(process)
