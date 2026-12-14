import threading
from contextlib import contextmanager
from functools import partial
from types import SimpleNamespace

import pytest

from ohmymeme.adapters.plugins.path_grants import PathGrantStore
from ohmymeme.adapters.plugins.permissions import PermissionStore
from ohmymeme.adapters.plugins.service_files import PluginFiles
from ohmymeme.adapters.plugins.storage import StorageService
from ohmymeme.application.plugin.callbacks import PluginCallbacks
from ohmymeme.application.plugin.commands import CommandRegistry
from ohmymeme.application.plugin.host import ExtensionHost, _AuthorizedServiceHandle
from ohmymeme.application.plugin.install import PluginInstaller
from ohmymeme.application.plugin.services.host import HostServices as _HostServices

HostServices = partial(
    _HostServices, storage_factory=StorageService, service_files=PluginFiles()
)


def callbacks_for(host):
    return PluginCallbacks(
        host._changed,
        host._tasks.get,
        lambda task_id: (
            host._service_owners[task_id].scope
            if task_id in host._service_owners
            else None
        ),
        lambda plugin_id: host._generations.get(plugin_id, 0),
        host.permissions,
        host.services,
        lambda *_: False,
        lambda: None,
        lambda _: False,
        lambda: host.on_library_changed,
    )


@pytest.mark.parametrize("outcome", ["approved", "declined", "revoked", "generation"])
def test_interaction_confirmation_rechecks_without_holding_lock(tmp_path, outcome):
    host = object.__new__(ExtensionHost)
    host._lock = threading.RLock()
    host._pending_interactions = set()
    host._generations = {"test.plugin": 1}
    host.permissions = PermissionStore(tmp_path)
    host.permissions.bind_confirm(lambda *_: True)
    descriptor = {"permissions": {"ui": ["dialog"]}}
    action = {
        "id": "choose",
        "execution": "request",
        "interaction": "native_confirm",
        "uses": ["dialog@1"],
        "input_schema": {"type": "object"},
    }
    host.permissions.authorize("test.plugin", "revision", descriptor)

    def admit(plugin, _action):
        host.permissions.require(plugin, "revision", descriptor, action["uses"])
        return {"active": "revision"}, tmp_path, descriptor, action

    host._admit = admit
    host._plugin_busy = lambda _: False
    host._start_admitted = lambda *args, **kwargs: {"started": True}
    entered, release = threading.Event(), threading.Event()

    def confirm(plugin, action_id):
        assert (plugin, action_id) == ("test.plugin", "choose")
        entered.set()
        assert release.wait(5)
        return outcome != "declined"

    host.bind_user_gesture_check(confirm)
    result = []

    def invoke():
        try:
            result.append(host._start("test.plugin", "choose", {}, "request"))
        except ValueError as error:
            result.append(str(error))

    thread = threading.Thread(target=invoke)
    thread.start()
    try:
        assert entered.wait(2)
        with host._lock:
            assert host._pending_interactions == {"test.plugin"}
            if outcome == "revoked":
                host.permissions.revoke("test.plugin")
            if outcome == "generation":
                host._generations["test.plugin"] += 1
        with pytest.raises(ValueError, match="confirmation_pending"):
            host._start("test.plugin", "choose", {}, "request")
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert not host._pending_interactions
    if outcome == "approved":
        assert result == [{"started": True}]
    else:
        assert result == [
            {
                "declined": "user_gesture_required",
                "revoked": "permission_denied:grant",
                "generation": "stale_generation",
            }[outcome]
        ]


def test_notify_rate_window_is_per_plugin_and_expires():
    now = [100.0]
    service = HostServices(lambda: None, None, clock=lambda: now[0])
    calls = []
    service.bind_notify(lambda *args: calls.append(args) or {"ok": True})
    scope = SimpleNamespace(
        active=True,
        cancel_requested=lambda: False,
        operation=SimpleNamespace(cancel_requested=False),
        action={"uses": ["notify@1"]},
    )
    args = {"title": "title", "message": "message"}
    for _ in range(5):
        service.dispatch("first", {}, scope, "notify@1", "show", args)
    with pytest.raises(ValueError, match="notify_rate_limited"):
        service.dispatch("first", {}, scope, "notify@1", "show", args)
    service.dispatch("second", {}, scope, "notify@1", "show", args)
    now[0] += 60
    service.dispatch("first", {}, scope, "notify@1", "show", args)
    assert len(calls) == 7


def test_install_requires_confirmation_before_commit(tmp_path, monkeypatch):
    payload = tmp_path / "payload"
    (payload / "site-packages").mkdir(parents=True)
    descriptor = {
        "display_name": "测试工具",
        "version": "1.2.0",
        "permissions": {"ui": ["dialog"]},
        "runtime": {"payloads": [{"tag": "py3-none-any", "root": "payload"}]},
    }
    prepared = SimpleNamespace(
        plugin_id="test.plugin",
        revision="one",
        descriptor=descriptor,
        package_dir=tmp_path,
    )

    @contextmanager
    def prepare(_):
        yield prepared

    @contextmanager
    def change(*_):
        yield

    committed = []
    packages = SimpleNamespace(
        prepare_zip=prepare, commit=lambda *args, **kwargs: committed.append(True)
    )
    permissions = PermissionStore(tmp_path)
    installer = PluginInstaller(
        None,
        packages,
        lambda: None,
        change,
        permissions,
        lambda *_: None,
        lambda _: None,
    )
    with pytest.raises(ValueError, match="permission_required"):
        installer.install_zip("ignored")
    assert not committed
    calls = []
    permissions.bind_confirm(lambda *args: calls.append(args) or True)
    installer.install_zip("ignored")
    assert calls == [("test.plugin", {"ui": ["dialog"]}, "测试工具", "1.2.0")]
    assert committed == [True]


def test_permissions_persist_reuse_change_and_revoke(tmp_path):
    descriptor = {"permissions": {"library": ["read"], "ui": ["dialog"]}}
    store = PermissionStore(tmp_path)
    with pytest.raises(ValueError, match="permission_required"):
        store.authorize("test.plugin", "one", descriptor)
    calls = []
    store.bind_confirm(lambda *args: calls.append(args) or True)
    store.authorize("test.plugin", "one", descriptor)
    restored = PermissionStore(tmp_path)
    assert restored.grants("test.plugin", "one", descriptor) == [
        "dialog",
        "library.read",
    ]
    restored.authorize("test.plugin", "two", descriptor)
    assert len(calls) == 1
    changed = {"permissions": {"library": ["write"]}}
    with pytest.raises(ValueError, match="permission_required"):
        restored.authorize("test.plugin", "three", changed)
    restored.revoke("test.plugin")
    with pytest.raises(ValueError, match="permission_denied"):
        store.require("test.plugin", "one", descriptor, ["library@1"])


def test_service_call_checks_revocation(tmp_path):
    descriptor = {"permissions": {"library": ["read"]}}
    store = PermissionStore(tmp_path)
    store.bind_confirm(lambda *_: True)
    store.authorize("test.plugin", "one", descriptor)
    scope = SimpleNamespace(
        plugin_id="test.plugin",
        revision="one",
        descriptor=descriptor,
        action={"uses": ["library@1"]},
    )
    handle = SimpleNamespace(call=lambda *args, **kwargs: "ok")
    guarded = _AuthorizedServiceHandle(
        SimpleNamespace(permissions=store), scope, handle
    )
    assert guarded.call("service.call") == "ok"
    store.revoke("test.plugin")
    with pytest.raises(ValueError, match="permission_denied"):
        guarded.call("service.call")
    assert guarded.call("service.close") == "ok"


def test_action_admission_requires_authorization(tmp_path):
    descriptor = {
        "permissions": {"ui": ["dialog"]},
        "actions": [{"id": "run", "uses": ["dialog@1"]}],
    }
    host = object.__new__(ExtensionHost)
    host.permissions = PermissionStore(tmp_path)
    host.status = lambda _: {"can_use": True}
    host._lock = threading.RLock()
    host.descriptor = lambda _: ({"active": "one"}, tmp_path, descriptor)
    with pytest.raises(ValueError, match="permission_denied"):
        host._admit("test.plugin", "run")
    host.bind_confirm_permissions(lambda *_: True)
    host.permissions.authorize("test.plugin", "one", descriptor)
    assert host._admit("test.plugin", "run")[3]["id"] == "run"
    host.revoke_permissions("test.plugin")
    with pytest.raises(ValueError, match="permission_denied"):
        host._admit("test.plugin", "run")


def test_callback_checks_current_grant_and_uses(tmp_path):
    descriptor = {"permissions": {"ui": ["dialog"]}}
    host = object.__new__(ExtensionHost)
    host.permissions = PermissionStore(tmp_path)
    host.permissions.bind_confirm(lambda *_: True)
    host.permissions.authorize("test.plugin", "one", descriptor)
    host._changed = threading.Condition()
    host._generations = {}
    scope = SimpleNamespace(
        plugin_id="test.plugin",
        revision="one",
        descriptor=descriptor,
        action={"uses": ["dialog@1"]},
        active=True,
        accepting_callbacks=True,
        operation=object(),
        generation=0,
        callbacks=0,
    )
    host._tasks = {"task": scope}
    host._service_owners = {}
    host.services = SimpleNamespace(dispatch=lambda *args: {"ok": True})
    host.on_library_changed = None
    host.callbacks = callbacks_for(host)
    params = {"task_id": "task", "service": "dialog@1", "method": "confirm"}
    assert host.worker_call("test.plugin", "callback.call", params) == {"ok": True}
    host.permissions.revoke("test.plugin")
    with pytest.raises(ValueError, match="permission_denied"):
        host.worker_call("test.plugin", "callback.call", params)
    assert scope.callbacks == 0


def test_trigger_admission_rechecks_generation_and_grant(tmp_path):
    host = object.__new__(ExtensionHost)
    host._lock = threading.RLock()
    host._generations = {"test.plugin": 7}
    host.permissions = PermissionStore(tmp_path)
    descriptor = {
        "permissions": {"events": ["library.changed"]},
        "actions": [
            {
                "id": "run",
                "execution": "task",
                "uses": [],
                "interaction": "none",
                "task": {"concurrency": "single"},
            }
        ],
        "triggers": [{"type": "event", "event": "library.changed", "action": "run"}],
    }
    host.status = lambda _: {"can_use": True}
    host.descriptor = lambda _: ({"active": "one"}, tmp_path, descriptor)
    host._start = lambda *args, **kwargs: args
    host.bind_confirm_permissions(lambda *_: True)
    host.permissions.authorize("test.plugin", "one", descriptor)
    args = {
        "event": {
            "event_id": "one",
            "topic": "library.changed",
            "occurred_at": 1,
            "payload": {},
        }
    }
    assert (
        host.start_trigger("test.plugin", "run", args, 7, "library.changed")[-1]
        == "task"
    )
    with pytest.raises(ValueError, match="stale_generation"):
        host.start_trigger("test.plugin", "run", args, 6, "library.changed")
    host.revoke_permissions("test.plugin")
    with pytest.raises(ValueError, match="permission_denied"):
        host.start_trigger("test.plugin", "run", args, 7, "library.changed")


def test_path_grants_issued_from_dialog_and_revoked_on_scope_close(tmp_path):
    target = tmp_path / "selected.txt"
    target.write_text("fixture", encoding="utf-8")
    store = PathGrantStore(tmp_path)
    allowed = [True]
    services = HostServices(
        lambda: None, None, dialog=lambda *_: {"selected_paths": [str(target)]}
    )
    services.bind_path_grants(store, lambda *_: allowed[0])
    scope = SimpleNamespace(
        task_id="task",
        plugin_id="test.plugin",
        revision="one",
        generation=1,
        active=True,
        cancel_requested=lambda: False,
        operation=SimpleNamespace(cancel_requested=False),
        action={"uses": ["dialog@1", "resource@1"], "interaction": "dialog"},
    )
    descriptor = {"settings": {"schema": {"type": "object", "properties": {}}}}
    result = services.dispatch(
        "test.plugin",
        descriptor,
        scope,
        "dialog@1",
        "pick_path",
        {"kind": "file", "mode": "read", "lifetime": "operation"},
    )
    grant = result["grants"][0]["grant_id"]
    args = {"grant_id": grant, "mode": "read"}
    assert services.dispatch(
        "test.plugin", descriptor, scope, "resource@1", "path.resolve", args
    ) == {"path": str(target)}
    allowed[0] = False
    with pytest.raises(ValueError, match="path_grant_denied"):
        services.dispatch(
            "test.plugin", descriptor, scope, "resource@1", "path.resolve", args
        )
    allowed[0] = True
    services.close_path_scope(scope)
    with pytest.raises(ValueError, match="path_grant_denied"):
        services.dispatch(
            "test.plugin", descriptor, scope, "resource@1", "path.resolve", args
        )


def test_commands_use_trusted_scope_and_recheck_target(tmp_path):
    host = object.__new__(ExtensionHost)
    host._lock = threading.RLock()
    host._generations = {"caller.one": 2, "target.two": 3}
    host._service_owners = {}
    host.permissions = PermissionStore(tmp_path)
    host.permissions.bind_confirm(lambda *_: True)
    caller = {
        "permissions": {},
        "extension_dependencies": [{"id": "target.two", "version": ">=1.0,<2"}],
    }
    target = {
        "permissions": {},
        "actions": [
            {
                "id": "run",
                "execution": "task",
                "uses": [],
                "input_schema": {"type": "object"},
            }
        ],
        "contributes": [{"commands": [{"id": "go", "action": "run"}]}],
    }
    host.permissions.authorize("caller.one", "c", caller)
    host.permissions.authorize("target.two", "t", target)
    scope = SimpleNamespace(
        task_id="task",
        plugin_id="caller.one",
        revision="c",
        descriptor=caller,
        generation=2,
        active=True,
        accepting_callbacks=True,
        cancel_requested=lambda: False,
        command_chain=("caller.one",),
        action={"uses": []},
    )
    host._tasks = {"task": scope}
    host.status = lambda plugin: {
        "id": plugin,
        "can_use": True,
        "generation": host._generations[plugin],
        "version": "1.0.0",
        "descriptor": caller if plugin == "caller.one" else target,
    }
    host.descriptor = lambda plugin: (
        {"active": "c" if plugin == "caller.one" else "t", "version": "1.0.0"},
        tmp_path,
        caller if plugin == "caller.one" else target,
    )
    host._start = lambda *args, **kwargs: {
        "task_id": "child",
        "chain": kwargs["command_chain"],
    }
    registry = CommandRegistry(
        host.command_snapshot,
        host.authorize_command,
        host.invoke_command_target,
        enabled=True,
    )
    assert registry.invoke(scope, "target.two:go", {})["chain"] == (
        "caller.one",
        "target.two",
    )
    with pytest.raises(ValueError, match="command_cycle"):
        registry.invoke(scope, "caller.one:go", {})
    expected = {
        "caller_generation": 2,
        "target_generation": 2,
        "target_version": "1.0.0",
        "command_id": "go",
    }
    with pytest.raises(ValueError, match="stale_generation"):
        host.invoke_command_target(
            "target.two",
            "run",
            {},
            scope,
            ("caller.one", "target.two"),
            expected=expected,
        )
    target["actions"][0]["interaction"] = "dialog"
    with pytest.raises(ValueError, match="command_interaction_unsupported"):
        registry.invoke(scope, "target.two:go", {})
    target["actions"][0]["interaction"] = "none"
    host.permissions.revoke("caller.one")
    with pytest.raises(ValueError, match="permission_denied"):
        registry.invoke(scope, "target.two:go", {})


def test_features_require_actual_bindings():
    host = object.__new__(ExtensionHost)
    host.config = SimpleNamespace(get=lambda *_: False)
    host._command_registry = None
    host._event_store = None
    host.services = SimpleNamespace(available_features=lambda: [])
    host.executor = SimpleNamespace(notify_event=lambda *_: True)
    offline = {"runtime": {"payloads": []}}
    managed = {"runtime": {"environment": {}}}
    host.runtime = SimpleNamespace(environments=lambda: object())
    assert host._worker_features(offline) == []
    assert host._worker_features(managed) == ["python.environment@1"]
    host.runtime = None
    assert host._worker_features(managed) == []

    def unavailable():
        raise ValueError("environment_runtime_missing")

    host.runtime = SimpleNamespace(environments=unavailable)
    assert host._worker_features(managed) == []
    host._event_store = SimpleNamespace(ack=lambda *_: True)
    assert host._worker_features(offline) == ["events@1"]
    host.executor = None
    assert host._worker_features(offline) == []


def test_worker_logs_are_bounded_and_isolated():
    callbacks = PluginCallbacks(
        threading.Condition(),
        lambda _: None,
        lambda _: None,
        lambda plugin_id: {"a": 1, "b": 1}.get(plugin_id, 0),
        None,
        None,
        lambda *_: False,
        lambda: None,
        lambda _: False,
        lambda: None,
    )
    for index in range(300):
        callbacks.notify(
            "a", "log", {"level": "info", "message": str(index) + "x" * 5000}, 1
        )
    callbacks.notify("b", "log", {"message": "safe"}, 1)
    callbacks.notify("b", "log", {"message": "stale"}, 0)
    first = callbacks.logs("a")
    assert first["dropped"] > 0 and first["bytes"] <= 262144
    assert len(first["entries"]) <= 256
    assert all(len(row["message"].encode()) <= 4096 for row in first["entries"])
    assert callbacks.logs("b")["entries"] == [{"level": "info", "message": "safe"}]


def test_notify_clipboard_require_real_injected_consumers():
    services = HostServices(lambda: None, None)
    scope = SimpleNamespace(
        active=True,
        cancel_requested=lambda: False,
        operation=SimpleNamespace(cancel_requested=False),
        action={"uses": ["notify@1", "clipboard@1"]},
    )
    assert services.available_features() == []
    with pytest.raises(ValueError, match="service_unavailable"):
        services.dispatch(
            "x", {}, scope, "notify@1", "show", {"title": "t", "message": "m"}
        )
    calls = []
    services.bind_notify(
        lambda title, message: calls.append((title, message)) or {"ok": True}
    )
    services.bind_clipboard(lambda text: calls.append(text) or {"ok": True})
    assert services.available_features() == ["notify@1", "clipboard@1"]
    services.dispatch(
        "x", {}, scope, "notify@1", "show", {"title": "t", "message": "m"}
    )
    services.dispatch("x", {}, scope, "clipboard@1", "write_text", {"text": "hi"})
    assert calls == [("t", "m"), "hi"]


def test_host_notify_callback_rechecks_grants(tmp_path):
    host = object.__new__(ExtensionHost)
    host.permissions = PermissionStore(tmp_path)
    host.permissions.bind_confirm(lambda *_: True)
    descriptor = {"permissions": {"ui": ["notify"]}}
    host.permissions.authorize("test.plugin", "one", descriptor)
    host._changed = threading.Condition()
    host._generations = {}
    host._service_owners = {}
    calls = []
    host.services = HostServices(lambda: None, None)
    host.services.bind_notify(
        lambda title, message: calls.append((title, message)) or {"ok": True}
    )
    host.on_library_changed = None
    scope = SimpleNamespace(
        plugin_id="test.plugin",
        revision="one",
        descriptor=descriptor,
        action={"uses": ["notify@1"]},
        active=True,
        accepting_callbacks=True,
        generation=0,
        callbacks=0,
        operation=SimpleNamespace(cancel_requested=False),
        cancel_requested=lambda: False,
    )
    host._tasks = {"task": scope}
    host.callbacks = callbacks_for(host)
    params = {
        "task_id": "task",
        "service": "notify@1",
        "method": "show",
        "arguments": {"title": "title", "message": "message"},
    }
    assert host.worker_call("test.plugin", "callback.call", params) == {"ok": True}
    host.permissions.revoke("test.plugin")
    with pytest.raises(ValueError, match="permission_denied"):
        host.worker_call("test.plugin", "callback.call", params)
    assert calls == [("title", "message")]
