from unittest.mock import Mock

from ohmymeme.application.update.desktop import UpdateActions
from ohmymeme.presentation.desktop.api.controllers.window import WindowController


def test_update_cached_and_quit_only_after_success():
    # 检查仍为非阻塞缓存调用；安装失败不退出。
    updater, quit_app = Mock(), Mock()
    updater.check_latest_cached.return_value = {"pending": True}
    updater.run_downloaded_installer.side_effect = [False, True]
    actions = UpdateActions(updater, "1.2.3", lambda: False, quit_app)
    assert actions.check(force=True) == {"pending": True, "current": "1.2.3"}
    updater.check_latest_cached.assert_called_once_with(force=True)
    assert actions.install_downloaded() is False
    quit_app.assert_not_called()
    assert actions.install_downloaded() is True
    quit_app.assert_called_once_with()


def test_window_roles_use_injected_adapter():
    # 主窗口与设置窗口的移动、原生拖动按显式角色分派。
    adapter = Mock()
    adapter.start_window_drag.return_value = True
    controller = WindowController(adapter, "settings", Mock(), Mock(), Mock(), Mock())
    controller.move_window(1, 2)
    assert controller.start_window_drag(1, 4, 5)
    adapter.move.assert_called_once_with("settings", 1, 2)
    adapter.start_window_drag.assert_called_once_with("settings", 1, 4, 5)
def test_gpu_configuration_uses_injected_probe_and_preserves_arguments(monkeypatch):
    from ohmymeme.adapters.platform import system

    monkeypatch.setattr(system.platform, "system", lambda: "Windows")
    monkeypatch.setattr(system, "is_integrated_gpu", lambda: True)
    monkeypatch.setenv("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "--existing")
    system.configure_webview_gpu()
    system.configure_webview_gpu()
    assert __import__("os").environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] == (
        "--existing --disable-gpu-compositing"
    )
