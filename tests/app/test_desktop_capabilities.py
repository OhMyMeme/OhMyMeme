import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.adapters.platform import clipboard, tray
from ohmymeme.composition.container import Container


def test_container_confirmation_and_clipboard_use_only_injected_desktop(
    tmp_path, monkeypatch
):
    container = Container(tmp_path / "application")
    copy = Mock()
    monkeypatch.setattr(clipboard, "HAS_PYPERCLIP", True)
    monkeypatch.setattr(
        clipboard.pyperclip, "determine_clipboard", lambda: (copy, Mock())
    )
    try:
        assert container.extensions.services.available_features() == []
        assert not container.extensions._user_gesture_check(
            "synthetic.plugin", "choose"
        )
        dialog = Mock(return_value={"approved": True})
        container.extensions.services.bind_dialog(dialog)
        assert container.extensions._user_gesture_check("synthetic.plugin", "choose")
        dialog.assert_called_once_with(
            "confirm",
            {
                "title": "确认执行插件操作",
                "message": "要执行 synthetic.plugin 的 choose 操作吗？",
            },
        )
        dialog.side_effect = RuntimeError("dialog_unavailable")
        assert not container.extensions._user_gesture_check(
            "synthetic.plugin", "choose"
        )
        dialog.side_effect = None
        container.bind_desktop_clipboard()
        assert container.extensions.services.available_features() == ["clipboard@1"]
        text = '";$(not-a-command)\n安全文本'
        assert container.extensions.services._clipboard(text) == {"ok": True}
        copy.assert_called_once_with(text)
        container.unbind_desktop_clipboard()
        assert container.extensions.services.available_features() == []
        container.bind_desktop_clipboard()
    finally:
        container.close()
    assert container.extensions.services.available_features() == []
    assert container.extensions._user_gesture_check is None
    assert container.extensions.services.confirm("x", "y") is False
    container._bind_tray_notification(lambda *_: True)
    container.bind_desktop_clipboard()
    assert container.extensions.services.available_features() == []


def test_clipboard_unavailable_is_not_advertised(tmp_path, monkeypatch):
    container = Container(tmp_path / "application")
    monkeypatch.setattr(clipboard, "HAS_PYPERCLIP", False)
    try:
        container.bind_desktop_clipboard()
        assert "clipboard@1" not in container.extensions.services.available_features()
    finally:
        container.close()


@pytest.mark.parametrize("supported", [True, False])
def test_tray_binds_only_after_ready_and_unbinds_on_stop(
    tmp_path, monkeypatch, supported
):
    container = Container(tmp_path / "application")
    ready, finish = threading.Event(), threading.Event()
    notifications = []

    class Icon:
        HAS_NOTIFICATION = supported

        def __init__(self, *_):
            self.visible = False

        def run(self, setup):
            setup(self)
            ready.set()
            finish.wait(5)

        def notify(self, message, title):
            notifications.append((title, message))

        def stop(self):
            finish.set()

    class Menu:
        SEPARATOR = object()

        def __init__(self, *items):
            pass

    monkeypatch.setitem(
        sys.modules,
        "pystray",
        SimpleNamespace(
            Icon=Icon, Menu=Menu, MenuItem=lambda *args, **kwargs: object()
        ),
    )
    monkeypatch.setattr(tray, "_pystray_ok", lambda: True)
    monkeypatch.setattr(tray, "_create_default_icon", lambda: object())
    instance = container.create_tray(None, None, False)
    try:
        assert "notify@1" not in container.extensions.services.available_features()
        assert instance.start()
        assert ready.wait(3)
        assert (
            "notify@1" in container.extensions.services.available_features()
        ) is supported
        if supported:
            assert container.extensions.services._notify("title", "message") == {
                "ok": True
            }
            assert notifications == [("title", "message")]
        else:
            assert instance.notify("title", "message") is False
            assert not notifications
        instance.stop()
        assert "notify@1" not in container.extensions.services.available_features()
    finally:
        finish.set()
        container.close(tray=instance)


def test_webui_wires_clipboard_after_window_and_unbinds_on_stop(monkeypatch):
    from ohmymeme.presentation.desktop import window_manager

    calls = []
    window = SimpleNamespace(
        native=object(),
        events=SimpleNamespace(shown=SimpleNamespace(is_set=lambda: True)),
        destroy=lambda: calls.append("destroy"),
    )
    fake_webview = SimpleNamespace(
        create_window=lambda *args, **kwargs: calls.append("window") or window,
        start=lambda **kwargs: calls.append("gui_loop"),
    )
    monkeypatch.setattr(window_manager, "webview", fake_webview)
    monkeypatch.setattr(window_manager, "HAS_WEBVIEW", True)
    monkeypatch.setattr(window_manager, "HAS_BOTTLE", True)
    monkeypatch.setattr(window_manager.time, "sleep", lambda _: None)
    monkeypatch.setattr(
        window_manager.WebUI, "_find_free_port", staticmethod(lambda: 1234)
    )
    monkeypatch.setattr(window_manager, "JsApi", lambda *_: None)
    monkeypatch.setattr(window_manager, "SettingsApi", lambda *_: None)
    container = SimpleNamespace(
        config={},
        catalog=None,
        settings=None,
        resource_locator=SimpleNamespace(webui_dir=None, resources_dir=None),
        assets=SimpleNamespace(resolve=None, locate=None),
        decode_desktop_stego=None,
        bind_desktop_clipboard=lambda: calls.append("bind"),
        unbind_desktop_clipboard=lambda: calls.append("unbind"),
        extensions=SimpleNamespace(
            services=SimpleNamespace(
                bind_dialog=lambda value: calls.append(("dialog", value))
            )
        ),
    )
    ui = window_manager.WebUI(container)
    ui._setup_bottle = lambda: None
    ui._start_folder_watch = lambda: None
    ui._save_window_position = lambda _window: None
    assert ui.start()
    ui.stop()
    assert calls == [
        ("dialog", ui._extension_dialog),
        "window",
        "bind",
        "gui_loop",
        "unbind",
        ("dialog", None),
        "destroy",
    ]
