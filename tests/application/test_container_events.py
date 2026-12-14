import io
import threading

import pytest
from PIL import Image

from ohmymeme.composition.container import Container
from ohmymeme.domain.imports import ImportBytes


def test_container_import_uses_persistent_outbox(tmp_path, monkeypatch):
    # 使用完整对象图与合成图片，不启动窗口、worker 或任何远端服务。
    container = Container(tmp_path / "app")
    try:
        monkeypatch.setattr(container.extensions, "event_subscribers", lambda _topic: ["fixture"])
        output = io.BytesIO()
        Image.new("RGB", (2, 2), "red").save(output, "PNG")
        result = container.create_import_service().import_bytes(
            ImportBytes(output.getvalue(), "fixture.png")
        )
        assert len(result.imported_ids) == 1
        event = container.events.claim("fixture")
        assert event is not None
        assert event["topic"] in ("library.changed", "import.completed")
        assert event["token"]
        monkeypatch.setattr(container.extensions, "event_subscribers", lambda _topic: [])
        assert container.events.claim("fixture") is None
    finally:
        container.close()


def test_permission_confirmation_uses_host_dialog_only(tmp_path):
    # 未装配原生通道一律拒绝；测试只注入假对话框，不打开 GUI。
    container = Container(tmp_path / "app")
    try:
        args = ("fixture", {"library": ["read"]}, "图库工具", "1.0.0")
        assert container._confirm_plugin_permissions(*args) is False
        calls = []

        def dialog(method, arguments):
            calls.append((method, arguments))
            return {"approved": True}

        container.extensions.services.bind_dialog(dialog)
        assert container._confirm_plugin_permissions(*args) is True
        assert calls == [
            (
                "confirm_install",
                {
                    "plugin_id": "fixture",
                    "permissions": {"library": ["read"]},
                    "name": "图库工具",
                    "version": "1.0.0",
                    "upgrading": False,
                },
            )
        ]
    finally:
        container.close()


def test_container_does_not_start_automation_until_requested(tmp_path, monkeypatch):
    container = Container(tmp_path / "app")
    monkeypatch.setattr(container.extensions, "automation_snapshot", lambda: [])
    try:
        assert container.automation._thread is None
        container.start_automation()
        assert container.automation._thread is not None
    finally:
        report = container.close()
    assert not report.shutdown_blocked
    assert not container.automation._thread.is_alive()


def test_container_keeps_database_open_when_automation_not_drained(tmp_path):
    container = Container(tmp_path / "app")

    class PendingAutomation:
        drained = False

        def request_stop(self):
            pass

        def join(self, timeout):
            return self.drained

    pending = PendingAutomation()
    container.automation = pending
    first = container.close()
    assert first.shutdown_blocked
    assert container.db.count() == 0
    pending.drained = True
    second = container.close()
    assert not second.shutdown_blocked


def test_automation_closes_its_own_database_connection_on_exit(tmp_path, monkeypatch):
    container = Container(tmp_path / "app")
    visited = threading.Event()
    original = container.events.claim

    def claim(plugin_id):
        try:
            return original(plugin_id)
        finally:
            visited.set()

    monkeypatch.setattr(container.events, "claim", claim)
    monkeypatch.setattr(container.extensions, "automation_snapshot", lambda: [{
        "id": "fixture", "can_use": True, "generation": 0,
        "authorized_actions": [], "authorized_events": [], "descriptor": {},
    }])
    try:
        container.start_automation()
        assert visited.wait(3)
    finally:
        report = container.close()
    assert not report.shutdown_blocked


def test_path_grant_validator_uses_active_descriptor_and_revision(tmp_path, monkeypatch):
    container = Container(tmp_path / "app")
    declaration = {"kind": "directory", "mode": "read"}
    schema = {"type": "object", "properties": {"source": {
        "type": "string", "x-path-grant": declaration,
    }}}
    descriptor = {"settings": {"schema": schema}}
    monkeypatch.setattr(
        container.extensions, "descriptor",
        lambda plugin: ({"active": "revision-1"}, None, descriptor),
    )
    try:
        grant = container.path_grants.issue(
            "fixture", "revision-1", "scope", 1, "directory", "read",
            [str(tmp_path)], setting="source", schema=schema,
        )["grants"][0]["grant_id"]
        container._validate_path_grant("fixture", "source", declaration, grant)
        with pytest.raises(ValueError):
            container._validate_path_grant("fixture", "source", {
                "kind": "directory", "mode": "write",
            }, grant)
        with pytest.raises(ValueError):
            container._validate_path_grant("fixture", "other", declaration, grant)
        monkeypatch.setattr(
            container.extensions, "descriptor",
            lambda plugin: ({"active": "revision-2"}, None, descriptor),
        )
        with pytest.raises(ValueError):
            container._validate_path_grant("fixture", "source", declaration, grant)
    finally:
        container.close()
