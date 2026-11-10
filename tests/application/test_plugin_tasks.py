import threading
from types import SimpleNamespace
from unittest.mock import Mock

from ohmymeme.application.plugin.tasks import PluginTaskRunner


def test_obsolete_task_registers_cleanup_and_clears_sensitive_state(tmp_path):
    workspace = SimpleNamespace(path=tmp_path, cleanup=Mock())
    workspaces = SimpleNamespace(create=Mock(return_value=workspace))
    coordinator = SimpleNamespace(cancel=Mock())
    callbacks = SimpleNamespace(stop_accepting=Mock(), wait_drained=Mock())
    services = SimpleNamespace(close_path_scope=Mock())
    executor = Mock()
    cleanups = []
    operation = SimpleNamespace(cancel_requested=False, register_temp=cleanups.append)
    scope = SimpleNamespace(
        task_id="task",
        deadline_timer=None,
        active=True,
        handle=None,
        arguments={"secret": "value"},
        settings={"secret": "value"},
    )
    runner = PluginTaskRunner(
        threading.Condition(threading.RLock()),
        workspaces,
        coordinator,
        Mock(),
        callbacks,
        services,
        lambda: executor,
        lambda _: True,
        Mock(),
        Mock(),
        Mock(),
    )
    runner.run(scope, operation)
    assert len(cleanups) == 1
    coordinator.cancel.assert_called_once_with("task")
    executor.start.assert_not_called()
    assert not scope.active and scope.arguments is None and scope.settings is None
    callbacks.stop_accepting.assert_called_once_with(scope)
    cleanups[0]()
    workspace.cleanup.assert_called_once_with()
