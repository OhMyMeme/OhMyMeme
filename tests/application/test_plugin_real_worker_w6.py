import copy
import hashlib
import io
import json
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from ohmymeme.adapters.config_store import Config
from ohmymeme.adapters.filesystem.plugin_workspace import FilesystemPluginWorkspaces
from ohmymeme.adapters.plugins.github_source import GithubSource
from ohmymeme.adapters.plugins.isolated_runtime import (
    IsolatedRuntime,
    Supervisor,
    payload_digest,
)
from ohmymeme.adapters.plugins.package_store import PackageStore
from ohmymeme.adapters.plugins.permissions import PermissionStore
from ohmymeme.adapters.plugins.service_files import PluginFiles
from ohmymeme.adapters.plugins.settings_store import PluginSettingsStore
from ohmymeme.adapters.plugins.storage import StorageService
from ohmymeme.application.operations.coordinator import OperationCoordinator
from ohmymeme.application.plugin.commands import CommandRegistry
from ohmymeme.application.plugin.host import ExtensionHost


def _host(config, *args, **kwargs):
    return ExtensionHost(
        config,
        *args,
        packages=PackageStore(config.data_dir),
        settings=PluginSettingsStore(config.data_dir),
        permissions=PermissionStore(config.data_dir),
        storage_factory=StorageService,
        workspace_factory=FilesystemPluginWorkspaces(config.data_dir),
        service_files=PluginFiles(),
        **kwargs,
    )


def _windows_runtime(tmp_path):
    # 建立独立 sidecar：复制当前锁定解释器及标准库，不使用宿主 site-packages。
    base = Path(sys.base_prefix)
    runtime = tmp_path / "runtime"
    python = runtime / "python"
    python.mkdir(parents=True)
    for file in base.glob("*.dll"):
        shutil.copy2(file, python / file.name)
    shutil.copy2(base / "python.exe", python / "python.exe")
    shutil.copytree(
        base / "Lib",
        python / "Lib",
        ignore=shutil.ignore_patterns(
            "site-packages", "__pycache__", "test", "tests", "*.pyc"
        ),
    )
    shutil.copytree(
        base / "DLLs", python / "DLLs", ignore=shutil.ignore_patterns("__pycache__")
    )
    sdk = (
        Path(__file__).resolve().parents[2]
        / "packages/plugin-sdk/src/ohmymeme_plugin_sdk"
    )
    shutil.copytree(
        sdk,
        runtime / "sdk/ohmymeme_plugin_sdk",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    (runtime / "runtime.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "executable": "python/python.exe",
                "sdk_root": "sdk",
                "python_version": f"{sys.version_info.major}.{sys.version_info.minor}",
                "revision": "synthetic",
                "stdlib_paths": ["python/Lib", "python/DLLs"],
            }
        ),
        encoding="utf-8",
    )
    return runtime


def _synthetic_wheel(name, version):
    info = f"{name}-{version}.dist-info"
    files = {
        f"{name}.py": f"VERSION = {version!r}\n",
        f"{name}.pth": "import sys; print('synthetic startup output')\n",
        f"{info}/METADATA": (
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
        ),
        f"{info}/WHEEL": (
            "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
        ),
    }
    record = f"{info}/RECORD"
    files[record] = "".join(f"{path},,\n" for path in [*files, record])
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return output.getvalue()


def _managed_zip(tmp_path, plugin_id, version):
    dependency = f"code/wheels/synthetic_deps-{version}-py3-none-any.whl"
    extra = "wheels/synthetic_extra-1.0-py3-none-any.whl"
    service = "python.environment@1"
    descriptor = {
        "schema_version": 3,
        "id": plugin_id,
        "version": "1.0.0",
        "display_name": plugin_id,
        "engines": {"host_api": ">=3.0,<4"},
        "permissions": {"background": {"tasks": 1}},
        "resources": [{"id": "extra-wheel", "path": extra}],
        "runtime": {
            "entry_point": {"group": "ohmymeme.plugins.v3", "name": plugin_id,
                            "value": "synthetic_plugin:create_plugin"},
            "environment": {"code_root": "code", "requirements": ["./" + dependency]},
        },
        "actions": [
            {
                "id": "run", "execution": "request", "uses": [service],
                "input_schema": {"type": "object"}, "result_schema": {"type": "object"},
            },
            {
                "id": "hold", "execution": "task", "uses": [service],
                "input_schema": {"type": "object"}, "result_schema": {"type": "object"},
                "task": {"cancellable": True, "concurrency": "single", "resources": []},
            },
        ],
    }
    module = """
import os
import sys
import time
from synthetic_deps import VERSION

class Plugin:
    def register(self, registrar):
        registrar.action('run', self.run)
        registrar.action('hold', self.hold)

    def hold(self, ctx, args):
        ctx.report(ctx.rollback_python_environment())
        while not (ctx.workspace / 'release').exists():
            ctx.check_cancelled()
            time.sleep(.025)
        return {'prefix': sys.prefix}

    def run(self, ctx, args):
        if args.get('crash'):
            os._exit(23)
        if args.get('error'):
            raise ValueError('synthetic operation error')
        if args.get('rollback'):
            return ctx.rollback_python_environment()
        if args.get('install'):
            return ctx.install_python([args['install']])
        try:
            from synthetic_extra import VERSION as extra
        except ImportError:
            extra = None
        return {'base': VERSION, 'extra': extra, 'prefix': sys.prefix}

def create_plugin():
    return Plugin()
"""
    root = tmp_path / plugin_id
    (root / dependency).parent.mkdir(parents=True)
    (root / extra).parent.mkdir()
    (root / "plugin.json").write_text(json.dumps(descriptor), "utf-8")
    (root / "code/synthetic_plugin.py").write_text(module, "utf-8")
    (root / dependency).write_bytes(_synthetic_wheel("synthetic_deps", version))
    (root / extra).write_bytes(_synthetic_wheel("synthetic_extra", "1.0"))
    cli = Path(__file__).resolve().parents[2] / "plugins/tools/build.py"
    result = subprocess.run(
        [
            sys.executable, str(cli), "package", "--plugin-root", str(root),
            "--target", "py3-none-any", "--out", str(tmp_path / "packages"),
        ],
        capture_output=True, encoding="utf-8", timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    path = Path(report["path"])
    assert report["release_verified"] is False
    with zipfile.ZipFile(path) as archive:
        assert archive.read("plugin.json")
        assert {dependency, extra} <= set(archive.namelist())
    return path, "./" + extra


@pytest.mark.skipif(sys.platform != "win32", reason="synthetic Windows sidecar fixture")
def test_managed_environments_offline_install_switch_rollback_and_crash(tmp_path):
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("local uv fixture unavailable")
    runtime_root = _windows_runtime(tmp_path)
    shutil.copy2(uv, runtime_root / "uv.exe")
    document_path = runtime_root / "runtime.json"
    document = json.loads(document_path.read_text("utf-8"))
    document["managed_environment"] = {
        "python": "python/python.exe", "uv": "uv.exe", "offline": True,
    }
    document_path.write_text(json.dumps(document), "utf-8")
    coordinator = OperationCoordinator()
    runtime = IsolatedRuntime(runtime_root, tmp_path / "environments")
    host = _host(
        Config(tmp_path / "config.json", tmp_path / "data"), coordinator, lambda: None,
        runtime=runtime,
        github_source_factory=GithubSource,
        validate_payload=payload_digest,
    )
    supervisor = Supervisor(
        runtime,
        on_request=lambda plugin, gen, method, params: host.worker_call(
            plugin, method, params, gen
        ),
        on_notification=lambda plugin, gen, method, params: host.worker_notify(
            plugin, method, params, gen
        ),
    )
    host.attach_executor(supervisor, runtime)
    host.bind_confirm_permissions(lambda *_: True)
    host.services.bind_dialog(lambda *_: {"approved": True})

    def invoke(plugin_id, **arguments):
        return host.invoke(plugin_id, "run", arguments)

    def settle(result):
        task_id = result["task_id"]
        coordinator.wait(task_id, 45)
        return host.get_task(task_id)

    try:
        package, extra = _managed_zip(tmp_path, "test.managed", "1.0")
        other, _ = _managed_zip(tmp_path, "test.other", "2.0")
        first = host.install_zip(package)
        host.install_zip(other)
        assert host.status(first["id"])["can_use"]
        assert not supervisor._workers

        try:
            initial = invoke(first["id"])
        except RuntimeError as error:
            pytest.fail(f"{error}. {host.worker_logs(first['id'])}")
        assert initial["base"] == "1.0" and initial["extra"] is None
        assert invoke("test.other")["base"] == "2.0"
        failed = settle(invoke(first["id"], install="./missing-1.0-py3-none-any.whl"))
        assert failed["error"] == "environment_install_failed", failed
        assert invoke(first["id"]) == initial
        success = settle(invoke(first["id"], install=extra))
        assert success["state"] == "completed", success
        upgraded = invoke(first["id"])
        assert upgraded["base"] == "1.0" and upgraded["extra"] == "1.0"
        assert upgraded["prefix"] != initial["prefix"]
        assert invoke("test.other")["extra"] is None

        old_task = host.start_task(first["id"], "hold", {})["task_id"]
        deadline = time.monotonic() + 15
        install_task = None
        try:
            while time.monotonic() < deadline:
                old_snapshot = host.get_task(old_task)
                install_task = old_snapshot["progress"].get("task_id")
                if install_task and host.get_task(install_task)["progress"] == {
                    "phase": "waiting_for_worker"
                } and host.status(first["id"])["reason"] == "plugin_changing":
                    break
                time.sleep(.025)
            else:
                pytest.fail(f"candidate did not wait for old worker: {old_snapshot}")
            assert host.status(first["id"])["reason"] == "plugin_changing"
            assert invoke("test.other")["base"] == "2.0"
            assert host.cancel_task(install_task)["cancel_requested"]
            assert settle({"task_id": install_task})["state"] == "cancelled"
        finally:
            (host._tasks[old_task].workspace / "release").touch()
            coordinator.wait(old_task, 15)
        assert host.get_task(old_task)["result"]["prefix"] == upgraded["prefix"]
        assert invoke(first["id"]) == upgraded

        rollback = settle(invoke(first["id"], rollback=True))
        assert rollback["state"] == "completed", rollback
        assert invoke(first["id"]) == initial
        with pytest.raises(RuntimeError, match="RpcError"):
            invoke(first["id"], error=True)
        with pytest.raises(RuntimeError, match="worker_exited"):
            invoke(first["id"], crash=True)
        assert host.status(first["id"])["runtime_health"] == "failed"
        assert invoke(first["id"]) == initial
        assert not supervisor._workers
        assert host.uninstall(first["id"])
        assert not (tmp_path / "environments" / first["id"]).exists()
        assert invoke("test.other")["base"] == "2.0"
    finally:
        coordinator.shutdown(timeout=10)
        host.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="synthetic Windows sidecar fixture")
def test_real_worker_grants_and_event_ack(tmp_path, monkeypatch):
    runtime = _windows_runtime(tmp_path)
    module = b"""import threading
ready = threading.Event()
class Plugin:
 def register(self, r):
  r.action("run", self.run)
  r.action("command", self.command)
  r.action("conflict", self.command)
  r.event("library.changed", self.event)
 def event(self, event):
  if event["payload"].get("fail"): raise ValueError("fail")
  ready.set()
 def command(self, ctx, args):
  method = args.pop("_command", "echo")
  try: return ctx.command("test.target:" + method, args)
  except Exception as error: return {"error": str(error)}
 def run(self, ctx, args):
  ctx.report({"grants": ctx.host["grants"], "features": ctx.host["features"],
              "points": ctx.host["points"]})
  while not ready.wait(.05):
   ctx.check_cancelled()
   if (ctx.workspace / "probe").exists():
    try: ctx.call("config@1", "read", {})
    except Exception: ctx.report({"callback_denied": True})
    break
  return {"grants": ctx.host["grants"]}
def create_plugin(): return Plugin()
"""
    descriptor = {
        "schema_version": 3,
        "id": "test.worker",
        "version": "1.0.0",
        "display_name": "Synthetic",
        "engines": {"host_api": ">=3.0,<4"},
        "permissions": {
            "library": ["read", "write"],
            "events": ["library.changed"],
            "background": {"tasks": 1},
        },
        "extension_dependencies": [{"id": "test.target", "version": ">=1.0,<2"}],
        "runtime": {
            "entry_point": {
                "group": "ohmymeme.plugins.v3",
                "name": "test.worker",
                "value": "fixture_worker:create_plugin",
            },
            "payloads": [{"tag": "py3-none-any", "root": "payload"}],
        },
        "settings": {
            "version": 1,
            "schema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        "actions": [
            {
                "id": "run",
                "execution": "task",
                "input_schema": {"type": "object"},
                "result_schema": {"type": "object"},
                "uses": ["config@1"],
                "task": {"cancellable": True, "concurrency": "single", "resources": []},
            },
            {
                "id": "command",
                "execution": "request",
                "input_schema": {"type": "object"},
                "result_schema": {"type": "object"},
                "uses": [],
            },
            {
                "id": "conflict",
                "execution": "task",
                "input_schema": {"type": "object"},
                "result_schema": {"type": "object"},
                "uses": [],
                "task": {
                    "cancellable": True,
                    "concurrency": "single",
                    "resources": ["library.write"],
                },
            },
        ],
        "triggers": [
            {
                "id": "event",
                "type": "event",
                "event": "library.changed",
                "action": "run",
            }
        ],
        "services": [],
        "contributes": [],
        "resources": [],
        "migrations": [],
    }
    package = tmp_path / "plugin.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("plugin.json", json.dumps(descriptor))
        archive.writestr("payload/site-packages/fixture_worker.py", module)
        archive.writestr(
            "payload/inventory.json",
            json.dumps(
                {
                    "schema_version": 1,
                    "files": {
                        "site-packages/fixture_worker.py": hashlib.sha256(
                            module
                        ).hexdigest()
                    },
                }
            ),
        )
    coordinator = OperationCoordinator()
    host = _host(
        Config(tmp_path / "config.json", tmp_path / "data"),
        coordinator,
        lambda: None,
        runtime=IsolatedRuntime(runtime),
        github_source_factory=GithubSource,
        validate_payload=payload_digest,
    )
    supervisor = Supervisor(
        host.runtime,
        on_request=lambda plugin, gen, method, params: host.worker_call(
            plugin, method, params, gen
        ),
        on_notification=lambda plugin, gen, method, params: host.worker_notify(
            plugin, method, params, gen
        ),
    )
    host.attach_executor(supervisor, host.runtime)
    acks = []
    host.bind_event_store(SimpleNamespace(ack=lambda *args: acks.append(args) or True))
    try:
        with pytest.raises(ValueError, match="permission_required"):
            host.install_zip(package)
        host.bind_confirm_permissions(lambda *_: True)
        host.install_zip(package)
        other = copy.deepcopy(descriptor)
        other["id"] = "test.target"
        other["activation"] = "on_startup"
        other["runtime"]["entry_point"] = {
            "group": "ohmymeme.plugins.v3",
            "name": "test.target",
            "value": "target_fixture:create_plugin",
        }
        other["permissions"] = {"background": {"tasks": 1}, "library": ["write"]}
        other["extension_dependencies"] = []
        other["triggers"] = []
        other["actions"] = [
            {
                "id": "echo",
                "execution": "request",
                "input_schema": {"type": "object"},
                "result_schema": {"type": "object"},
                "uses": ["config@1"],
            },
            {
                "id": "work",
                "execution": "task",
                "input_schema": {"type": "object"},
                "result_schema": {"type": "object"},
                "uses": [],
                "task": {
                    "cancellable": True,
                    "concurrency": "single",
                    "resources": ["library.write"],
                },
            },
        ]
        other["contributes"] = [
            {
                "id": "commands",
                "point": "main.toolbar",
                "label": "Commands",
                "action": "echo",
                "commands": [
                    {"id": "echo", "action": "echo"},
                    {"id": "work", "action": "work"},
                ],
            }
        ]
        target_module = b"""import time
class Plugin:
 def register(self, r):
  r.action("echo", self.echo)
  r.action("work", self.work)
 def echo(self, ctx, args):
  if args.get("cycle"):
   try: return ctx.command("test.worker:again", {})
   except Exception as error: return {"cycle_error": str(error)}
  if args.get("slow"): ctx.call("config@1", "read", {"wait_for_test": True})
  return args
 def work(self, ctx, args):
  time.sleep(2)
  return args
def create_plugin(): return Plugin()
"""
        target_package = tmp_path / "target.zip"
        with zipfile.ZipFile(target_package, "w") as archive:
            archive.writestr("plugin.json", json.dumps(other))
            archive.writestr("payload/site-packages/target_fixture.py", target_module)
            archive.writestr(
                "payload/inventory.json",
                json.dumps(
                    {
                        "schema_version": 1,
                        "files": {
                            "site-packages/target_fixture.py": hashlib.sha256(
                                target_module
                            ).hexdigest()
                        },
                    }
                ),
            )
        host.install_zip(target_package)
        host.attach_executor(supervisor, host.runtime)
        assert not supervisor._workers
        disabled = host.invoke("test.worker", "command", {"value": "disabled"})
        assert "unsupported" in disabled["error"]
        host.config.set("experimental_commands", True)
        registry = CommandRegistry(
            host.command_snapshot,
            host.authorize_command,
            host.invoke_command_target,
            enabled=True,
        )
        host.bind_command_registry(registry)
        assert host.invoke("test.worker", "command", {"value": "cross-worker"}) == {
            "value": "cross-worker"
        }
        assert not supervisor._workers
        cycle = host.invoke("test.worker", "command", {"cycle": True})
        assert "command_cycle" in cycle["cycle_error"]
        child = host.invoke(
            "test.worker", "command", {"_command": "work", "value": "child"}
        )
        assert child["plugin_id"] == "test.target"
        busy = host.invoke("test.worker", "command", {"value": "busy"})
        assert "plugin_busy" in busy["error"]
        coordinator.wait(child["task_id"], 10)
        assert host.get_task(child["task_id"])["result"] == {"value": "child"}
        conflict = host.start_task("test.worker", "conflict", {"_command": "work"})
        coordinator.wait(conflict["task_id"], 10)
        assert "busy" in host.get_task(conflict["task_id"])["result"]["error"]
        original_snapshot = registry.snapshot

        def wrong_version(plugin_id):
            snapshot = original_snapshot(plugin_id)
            if plugin_id == "test.target":
                snapshot["version"] = "5.0.0"
            return snapshot

        registry.snapshot = wrong_version
        mismatch = host.invoke("test.worker", "command", {})
        assert "command_dependency_unsatisfied" in mismatch["error"]
        registry.snapshot = original_snapshot
        original_invoke = registry.invoke_target

        def replace_generation(*args, **kwargs):
            host._generations["test.target"] += 1
            try:
                return original_invoke(*args, **kwargs)
            finally:
                host._generations["test.target"] -= 1

        registry.invoke_target = replace_generation
        stale = host.invoke("test.worker", "command", {})
        assert "stale_generation" in stale["error"]
        registry.invoke_target = original_invoke
        host.revoke_permissions("test.target")
        revoked = host.invoke("test.worker", "command", {})
        assert "permission_denied" in revoked["error"]
        spec, _, current = host.descriptor("test.target")
        host.permissions.authorize("test.target", spec["active"], current)
        entered_target = Event()
        release_target = Event()
        caller_ids, target_ids = [], []
        dispatch = host.services.dispatch

        def hold_target(plugin_id, descriptor, scope, service, method, args):
            if (plugin_id, service, method, args) == (
                "test.target",
                "config@1",
                "read",
                {"wait_for_test": True},
            ):
                target_ids.append(scope.task_id)
                entered_target.set()
                assert release_target.wait(20), "target callback was not released"
                return {}
            return dispatch(plugin_id, descriptor, scope, service, method, args)

        def expire_caller(task_id, _timeout):
            # 只推进外层等待，冷启动与目标命令准入仍走真实 worker。
            assert entered_target.wait(20), "target did not enter its callback"
            caller_ids.append(task_id)
            return coordinator.wait(task_id, 0)

        with monkeypatch.context() as patch:
            patch.setattr(host.services, "dispatch", hold_target)
            patch.setattr(host.invoker, "wait", expire_caller)
            try:
                with pytest.raises(RuntimeError, match="request_timeout"):
                    host.invoke("test.worker", "command", {"slow": True})
                with host._lock:
                    assert host._plugin_busy("test.target")
                    assert host._tasks[caller_ids[0]].active
                    assert host._tasks[target_ids[0]].callbacks == 1
                assert coordinator.query(caller_ids[0]).cancel_requested
            finally:
                release_target.set()

        coordinator.wait(caller_ids[0], 10)
        coordinator.wait(target_ids[0], 10)
        assert host.task_settled_state(caller_ids[0]) in (
            "cancelled",
            "failed",
            "completed",
        )
        assert host.task_settled_state(target_ids[0]) == "completed"
        assert not host._plugin_busy("test.target")
        task = host.start_task("test.worker", "run", {})
        deadline = time.monotonic() + 20
        while (
            time.monotonic() < deadline
            and not host.get_task(task["task_id"])["progress"]
        ):
            time.sleep(0.05)
        assert "library.read" in host.get_task(task["task_id"])["progress"]["grants"]
        progress = host.get_task(task["task_id"])["progress"]
        assert "events@1" in progress["features"]
        assert "x-commands" in progress["features"]
        assert progress["points"]
        failed = {
            "event_id": "failed",
            "token": "old",
            "topic": "library.changed",
            "occurred_at": 1,
            "payload": {"fail": True},
        }
        assert host.pump_claimed_event("test.worker", failed)
        time.sleep(0.3)
        assert not acks
        assert not host.acknowledge_event(
            "test.worker", 0, {"event_id": "failed", "token": "wrong"}
        )
        assert not host.acknowledge_event(
            "test.worker", -1, {"event_id": "failed", "token": "old"}
        )
        generation = host._generations.get("test.worker", 0)
        host._generations["test.worker"] = generation + 1
        assert not host.acknowledge_event(
            "test.worker", generation, {"event_id": "failed", "token": "old"}
        )
        host._generations["test.worker"] = generation
        success = {**failed, "event_id": "ok", "token": "new", "payload": {}}
        assert host.pump_claimed_event("test.worker", success)
        coordinator.wait(task["task_id"], 10)
        assert ("test.worker", "ok", "new") in acks
        assert host.get_task(task["task_id"])["state"] == "completed"
        second = host.start_task("test.worker", "run", {})
        deadline = time.monotonic() + 20
        while (
            time.monotonic() < deadline
            and not host.get_task(second["task_id"])["progress"]
        ):
            time.sleep(0.05)
        host.revoke_permissions("test.worker")
        (host._tasks[second["task_id"]].workspace / "probe").write_text("probe")
        coordinator.wait(second["task_id"], 10)
        assert host.get_task(second["task_id"])["progress"] == {"callback_denied": True}
    finally:
        coordinator.shutdown()
        host.shutdown()
