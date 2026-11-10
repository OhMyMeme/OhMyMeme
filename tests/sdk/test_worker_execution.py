import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

SDK = Path(__file__).resolve().parents[2] / "packages" / "plugin-sdk" / "src"
sys.path.insert(0, str(SDK))

import ohmymeme_plugin_sdk as sdk  # noqa: E402
from ohmymeme_plugin_sdk.registry import Registrar  # noqa: E402
from ohmymeme_plugin_sdk.rpc import RpcError  # noqa: E402
from ohmymeme_plugin_sdk.worker import (  # noqa: E402
    ImportBoundary,
    PluginWorker,
    WorkerContext,
)


# 构造无具体来源知识的动作声明。
def action(execution="request"):
    value = {
        "id": "echo",
        "execution": execution,
        "input_schema": {"type": "object"},
        "result_schema": {"type": "integer"},
        "uses": ["test.echo@1"],
    }
    if execution == "task":
        value["task"] = {
            "cancellable": True,
            "concurrency": "single",
            "resources": ["library.write"],
        }
    return value


# 注入冻结注册表避免在单测里加载真实插件。
def prepared(tmp_path, handler, execution="request"):
    packages = tmp_path / "payload" / "site-packages"
    packages.mkdir(parents=True)
    spec = action(execution)
    worker = PluginWorker("unknown.demo", tmp_path, tmp_path / "payload", 7)
    worker._descriptor = {"actions": [spec]}
    worker._registrar = Registrar([spec])
    worker._registrar.action("echo", handler)
    worker._registrar.freeze()
    worker.channel = SimpleNamespace(
        call=lambda *args, **kwargs: 3, notify=lambda *args: None
    )
    return worker


# request 也有独立上下文并经冻结注册表验证结果。
def test_worker_dispatch_declared_action(tmp_path):
    worker = prepared(
        tmp_path, lambda context, args: context.call("test.echo@1", "echo", args)
    )
    assert (
        worker.invoke(
            {
                "action": "echo",
                "task_id": "request-1",
                "arguments": {},
                "workspace": str(tmp_path),
            }
        )
        == 3
    )
    with pytest.raises(RpcError, match="action_unknown"):
        worker.invoke({"action": "not-declared", "task_id": "request-2"})
    assert worker._tasks == {}


# schema 错误被拒绝且失败后释放任务名和资源。
def test_worker_rejects_invalid_result_and_releases_task(tmp_path):
    worker = prepared(tmp_path, lambda _context, _args: "invalid")
    with pytest.raises(RpcError, match="action_failed"):
        worker.invoke({"action": "echo", "task_id": "bad", "workspace": str(tmp_path)})
    assert worker._tasks == {}
    assert worker.drained.is_set()


# 取消与单动作并发准入在内存线程中验证，不启动 worker 进程。
def test_worker_task_cancel_and_concurrency(tmp_path):
    started = threading.Event()
    release = threading.Event()
    outcomes = []

    # 在模拟阻塞点后观察取消事件。
    def handler(context, _args):
        started.set()
        assert release.wait(2)
        context.check_cancelled()
        return 1

    worker = prepared(tmp_path, handler, "task")

    # 捕获任务取消结果。
    def invoke():
        try:
            worker.invoke(
                {
                    "action": "echo",
                    "task_id": "active",
                    "workspace": str(tmp_path),
                }
            )
        except RpcError as error:
            outcomes.append(error.code)

    thread = threading.Thread(target=invoke)
    thread.start()
    try:
        assert started.wait(1)
        with pytest.raises(RpcError, match="task_busy"):
            worker.invoke(
                {
                    "action": "echo",
                    "task_id": "second",
                    "workspace": str(tmp_path),
                }
            )
        assert worker.cancel({"task_id": "missing"})["cancelled"] is False
        assert worker.cancel({"task_id": "active"}) == {"cancelled": True}
    finally:
        release.set()
        thread.join(2)
    assert not thread.is_alive()
    assert outcomes == ["task_cancelled"]
    assert worker.drained.is_set()


# 公共回调必须携带任务作用域且声明 uses。
def test_worker_context_scopes_callbacks(tmp_path):
    calls = []
    channel = SimpleNamespace(
        call=lambda *args, **kwargs: calls.append((args, kwargs)) or {},
        notify=lambda *args: calls.append(args),
    )
    context = WorkerContext(
        "task-1",
        channel,
        threading.Event(),
        ["test.echo@1"],
        {"workspace": str(tmp_path), "settings": {"a": 1}, "secrets": {"key": "value"}},
    )
    context.call("test.echo@1", "read", {"x": 1}, timeout=2)
    assert calls[0][0] == (
        "callback.call",
        {
            "task_id": "task-1",
            "service": "test.echo@1",
            "method": "read",
            "arguments": {"x": 1},
        },
    )
    with pytest.raises(ValueError, match="not declared"):
        context.call("other.service@1", "read", {})
    with pytest.raises(TypeError):
        context.settings["a"] = 2


# 模块边界在执行宿主或邻居模块之前拒绝。
def test_worker_import_boundary_rejects_host_and_neighbor(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed"
    neighbor = tmp_path / "neighbor"
    allowed.mkdir()
    neighbor.mkdir()
    (neighbor / "outside_demo.py").write_text(
        "raise AssertionError('executed')", "utf-8"
    )
    monkeypatch.syspath_prepend(str(neighbor))
    boundary = ImportBoundary([allowed])
    with pytest.raises(ImportError, match="host modules"):
        boundary.find_spec("ohmymeme.core")
    with pytest.raises(ImportError, match="outside isolated"):
        boundary.find_spec("outside_demo")


# 初始加载只允许磁盘描述符中声明的 payload 和已声明动作。
def test_worker_initialize_with_fake_factory(tmp_path, monkeypatch):
    payload = tmp_path / "payload"
    packages = payload / "site-packages"
    packages.mkdir(parents=True)
    module_path = packages / "fake_entry.py"
    module_path.write_text("", "utf-8")
    spec = action()
    descriptor = {
        "id": "unknown.demo",
        "actions": [spec],
        "services": [],
        "engines": {"host_api": ">=3.0,<4"},
        "runtime": {
            "entry_point": {"value": "fake_entry:create_plugin"},
            "payloads": [{"root": "payload"}],
        },
    }
    monkeypatch.setattr(sdk, "load_descriptor", lambda _root: descriptor)

    # 假插件只注册明确动作。
    def register(registrar):
        registrar.action("echo", lambda _context, _args: 1)

    module = SimpleNamespace(
        __file__=str(module_path),
        create_plugin=lambda: SimpleNamespace(register=register),
    )
    monkeypatch.setattr(
        "ohmymeme_plugin_sdk.worker.importlib.import_module", lambda _name: module
    )
    worker = PluginWorker("unknown.demo", tmp_path, payload, 7)
    params = {
        "plugin_id": "unknown.demo",
        "generation": "7",
        "protocol_version": 3,
        "host": {"host_api": "3.0", "features": []},
    }
    result = worker.initialize(params)
    assert result["actions"] == ["echo"]
    with pytest.raises(RpcError, match="invalid_state"):
        worker.initialize(params)


# bootstrap 不允许通过普通解释器调用来加载 site。
def test_worker_bootstrap_requires_isolation(tmp_path):
    from ohmymeme_plugin_sdk.bootstrap import configure

    (tmp_path / "runtime.json").write_text(
        json.dumps(
            {"schema_version": 1, "python_version": "%d.%d" % sys.version_info[:2]}
        ),
        "utf-8",
    )
    with pytest.raises(ValueError, match="requires -I -S"):
        configure(tmp_path, tmp_path)


# 只模拟文件描述符操作，证明协议保存与 stdout 重定向顺序。
def test_worker_stdout_protocol_separation_without_real_fds(monkeypatch):
    from ohmymeme_plugin_sdk import bootstrap

    operations = []
    streams = SimpleNamespace(
        stdin=SimpleNamespace(fileno=lambda: 10),
        stdout=SimpleNamespace(fileno=lambda: 11),
        stderr=SimpleNamespace(fileno=lambda: 12),
    )
    monkeypatch.setattr(bootstrap, "sys", streams)
    monkeypatch.setattr(bootstrap.os, "dup", lambda fd: fd + 100)
    monkeypatch.setattr(
        bootstrap.os, "fdopen", lambda fd, mode, buffering: (fd, mode, buffering)
    )
    monkeypatch.setattr(
        bootstrap.os, "dup2", lambda source, target: operations.append((source, target))
    )
    reader, writer = bootstrap.protocol_streams()
    assert reader == (110, "rb", 0)
    assert writer == (111, "wb", 0)
    assert operations == [(12, 11)]
    assert streams.stdout is streams.stderr


# 在导入工厂之前拒绝未实现的 parallel 生命周期语义。
def test_worker_initialize_rejects_parallel_before_import(tmp_path, monkeypatch):
    spec = action("task")
    spec["task"]["concurrency"] = "parallel"
    monkeypatch.setattr(
        sdk,
        "load_descriptor",
        lambda _root: {
            "id": "unknown.demo",
            "actions": [spec],
            "engines": {"host_api": ">=3.0,<4"},
        },
    )
    worker = PluginWorker("unknown.demo", tmp_path, tmp_path, 1)
    with pytest.raises(RpcError, match="parallel_not_supported"):
        worker.initialize(
            {
                "plugin_id": "unknown.demo",
                "generation": "1",
                "protocol_version": 3,
                "host": {"host_api": "3.0", "features": []},
            }
        )
