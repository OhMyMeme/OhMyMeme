import copy
import hashlib
import json
import shutil
import sys
import time
import zipfile
from pathlib import Path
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
from ohmymeme.application.plugin.host import ExtensionHost
from ohmymeme.application.operations.coordinator import OperationCoordinator
from ohmymeme.application.plugin.commands import CommandRegistry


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


@pytest.mark.skipif(sys.platform != "win32", reason="synthetic Windows sidecar fixture")
def test_real_worker_grants_and_event_ack(tmp_path):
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
                "uses": [],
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
  if args.get("slow"): time.sleep(3)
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
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            handle = supervisor._workers.get("test.target")
            start_lock = supervisor._start_locks.get("test.target")
            if (
                handle is not None
                and start_lock is not None
                and not start_lock.locked()
            ):
                break
            time.sleep(0.05)
        assert handle is not None and handle.process.poll() is None
        assert handle.lease_count == 0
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
        with pytest.raises(RuntimeError, match="request_timeout"):
            host.invoke("test.worker", "command", {"slow": True}, timeout=1.5)
        assert host._plugin_busy("test.target")
        running = next(
            scope
            for scope in host._tasks.values()
            if scope.plugin_id == "test.worker" and scope.active
        )
        coordinator.wait(running.task_id, 10)
        assert host.task_settled_state(running.task_id) in (
            "cancelled",
            "failed",
            "completed",
        )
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
