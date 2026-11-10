import json
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.application.plugin.callbacks import PluginCallbacks


def test_container_constructs_callbacks_and_installer(tmp_path):
    from ohmymeme.adapters.plugins.github_source import GithubSource
    from ohmymeme.adapters.plugins.isolated_runtime import payload_digest
    from ohmymeme.composition.container import Container

    container = Container(tmp_path)
    try:
        host = container.extensions
        assert isinstance(host.callbacks, PluginCallbacks)
        assert host.installer.validate_payload is payload_digest
        source = host.installer.github_source_factory(tmp_path, ("py3-none-any",))
        assert isinstance(source, GithubSource)
    finally:
        container.close()


def test_callbacks_register_before_blocking_and_drain_after_exit():
    entered, release, drained = (threading.Event() for _ in range(3))
    scope = SimpleNamespace(
        plugin_id="example.plugin",
        revision="rev",
        generation=4,
        descriptor={},
        action={"uses": ["config@1"]},
        active=True,
        accepting_callbacks=True,
        operation=object(),
        callbacks=0,
    )
    permissions = SimpleNamespace(require=Mock(), grants=lambda *_: [])

    def dispatch(*_):
        assert scope.callbacks == 1
        entered.set()
        assert release.wait(5)
        return {"ok": True}

    callbacks = PluginCallbacks(
        threading.Condition(threading.RLock()),
        lambda task_id: scope if task_id == "task" else None,
        lambda _: None,
        lambda plugin_id: 4 if plugin_id == "example.plugin" else 0,
        permissions,
        SimpleNamespace(dispatch=dispatch),
        lambda *_: False,
        lambda: None,
        lambda _: False,
        lambda: None,
    )
    params = {"task_id": "task", "service": "config@1", "method": "read"}
    result = []
    worker = threading.Thread(
        target=lambda: result.append(
            callbacks.call("example.plugin", "callback.call", params, 4)
        )
    )
    waiter = None
    worker.start()
    try:
        assert entered.wait(2)
        callbacks.stop_accepting(scope)
        waiter = threading.Thread(
            target=lambda: (callbacks.wait_drained(scope), drained.set())
        )
        waiter.start()
        assert not drained.wait(0.05)
        with pytest.raises(ValueError, match="inactive_task"):
            callbacks.call("example.plugin", "callback.call", params, 4)
    finally:
        release.set()
        worker.join(5)
        if waiter is not None:
            waiter.join(5)
    assert drained.is_set() and scope.callbacks == 0
    assert result == [{"ok": True}]


def test_callbacks_bind_channel_identity_ack_and_log_snapshot():
    ack = Mock(return_value=True)
    scope = SimpleNamespace(
        plugin_id="example.plugin",
        revision="rev",
        generation=4,
        descriptor={},
        action={"uses": []},
        active=True,
        accepting_callbacks=True,
        operation=object(),
        callbacks=0,
    )
    callbacks = PluginCallbacks(
        threading.Condition(),
        lambda task_id: scope if task_id == "task" else None,
        lambda _: None,
        lambda plugin_id: 4 if plugin_id == "example.plugin" else 0,
        SimpleNamespace(),
        None,
        ack,
        lambda: None,
        lambda _: False,
        lambda: None,
    )
    with pytest.raises(ValueError, match="inactive_task"):
        callbacks.call("other.plugin", "callback.call", {"task_id": "task"}, 4)
    with pytest.raises(ValueError, match="inactive_task"):
        callbacks.call("example.plugin", "callback.call", {"task_id": "task"}, 3)
    assert callbacks.call(
        "example.plugin", "event.ack", {"event_id": "e", "token": "t"}, 4
    ) == {"acknowledged": True}
    ack.assert_called_once_with("example.plugin", 4, {"event_id": "e", "token": "t"})
    callbacks.notify("example.plugin", "log", {"message": "ok"}, 4)
    snapshot = callbacks.logs("example.plugin")
    snapshot["entries"].clear()
    assert (
        json.loads(callbacks.export_logs("example.plugin"))["entries"][0]["message"]
        == "ok"
    )
