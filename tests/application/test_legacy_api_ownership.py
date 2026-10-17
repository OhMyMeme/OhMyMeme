import ast
import logging
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.presentation.desktop import window_manager
from ohmymeme.presentation.desktop.api import (
    legacy,
    main_facade,
    settings_facade,
    shared,
)
from ohmymeme.services.lan.server import LanServer

API_ROOT = Path(legacy.__file__).parent


def test_confirmation_acknowledges_only_current_pending_request():
    # 接受一次后不能被晚到确认覆盖；Bridge 也明确返回过期失败。
    server = LanServer()
    entry = {"approved": False, "done": threading.Event()}
    server._pending_confirms["one"] = entry
    owner = SimpleNamespace(_container=SimpleNamespace(lan=server))
    api = legacy._LegacyJsApi.__new__(legacy._LegacyJsApi)
    api._webui = owner
    assert api.lan_confirm_device(True, "one") == {"ok": True}
    assert api.lan_confirm_device(False, "one") == {"ok": False}
    assert api.lan_confirm_device(True, "expired") == {"ok": False}
    assert api.lan_confirm_device(True, "") == {"ok": False}
    assert entry["approved"] is True


def _owner():
    # 所有平台能力均显式注入 mock，不触碰真实窗口或服务。
    return SimpleNamespace(
        _cfg=Mock(),
        _library=Mock(),
        _pywebview=Mock(),
        _container=SimpleNamespace(sync=Mock()),
        close_settings=Mock(),
    )


def test_window_compatibility_names_are_exact_api_objects():
    # 旧导入路径仅重导出真实实现，不复制类或共享状态。
    assert window_manager._LegacyJsApi is legacy._LegacyJsApi
    assert window_manager._LegacySettingsApi is legacy._LegacySettingsApi
    assert legacy._LegacyJsApi.__module__ == legacy.__name__
    assert legacy._LegacySettingsApi.__module__ == legacy.__name__
    assert window_manager._LOG_BUFFER is legacy._LOG_BUFFER is shared._LOG_BUFFER
    assert window_manager._LOG_LOCK is legacy._LOG_LOCK is shared._LOG_LOCK
    assert window_manager._FETCH_POLICY is legacy._FETCH_POLICY is shared._FETCH_POLICY
    assert (
        window_manager._webview_adapter
        is legacy._webview_adapter
        is shared._webview_adapter
    )
    assert window_manager.install_log_buffer is shared.install_log_buffer
    assert window_manager._LogBufferHandler is shared._LogBufferHandler
    assert window_manager._storage_dir_validation is shared._storage_dir_validation
    assert window_manager._check_connectivity is shared._check_connectivity


def test_api_sources_have_no_import_back_to_window():
    # 静态检查所有迁出实现和 facade 的导入方向。
    for filename in ("legacy.py", "shared.py", "main_facade.py", "settings_facade.py"):
        tree = ast.parse((API_ROOT / filename).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert "window_manager" not in (node.module or "")
            elif isinstance(node, ast.Import):
                assert all("window_manager" not in alias.name for alias in node.names)
    window_tree = ast.parse(Path(window_manager.__file__).read_text(encoding="utf-8"))
    assert not any(
        isinstance(node, ast.ClassDef) and node.name.startswith("_Legacy")
        for node in window_tree.body
    )


@pytest.mark.parametrize("constructed", [True, False])
def test_facades_use_actual_api_without_window_lookup(monkeypatch, constructed):
    # 正常构造及兼容 __new__ 路径均直接绑定实际 API 并保留契约门禁。
    rejected = Mock(side_effect=AssertionError("window API lookup"))
    monkeypatch.setattr(window_manager, "_LegacyJsApi", rejected)
    monkeypatch.setattr(window_manager, "_LegacySettingsApi", rejected)
    owner = _owner()
    catalog = Mock()
    catalog.get_tags.return_value = ["tag"]
    settings = Mock()
    if constructed:
        main = main_facade.MainBridgeFacade(owner, catalog, settings)
        config = settings_facade.SettingsBridgeFacade(owner, settings)
    else:
        main = main_facade.MainBridgeFacade.__new__(main_facade.MainBridgeFacade)
        main.__dict__.update(_webui=owner, _cfg=owner._cfg, _catalog=catalog)
        config = settings_facade.SettingsBridgeFacade.__new__(
            settings_facade.SettingsBridgeFacade
        )
        config.__dict__.update(_webui=owner, _cfg=owner._cfg, _settings=settings)
    assert main.get_tags() == ["tag"]
    assert isinstance(main._legacy, legacy._LegacyJsApi)
    config.close_settings()
    owner.close_settings.assert_called_once_with()
    assert isinstance(config._legacy, legacy._LegacySettingsApi)
    main.get_meme_tags(True)
    catalog.get_meme_tags.assert_not_called()
    config.save_settings({"unknown": True})
    settings.save_settings.assert_not_called()
    rejected.assert_not_called()


def test_window_and_api_logs_share_one_buffer_and_export(tmp_path):
    # 既有日志、窗口日志和 API 日志都由同一 handler 收集后导出。
    handlers = [
        handler
        for handler in logging.getLogger().handlers
        if isinstance(handler, shared._LogBufferHandler)
    ]
    assert len(handlers) == 1
    with shared._LOG_LOCK:
        before = list(shared._LOG_BUFFER)
        shared._LOG_BUFFER.append("existing-log-before-export")
    owner = _owner()
    destination = tmp_path / "logs.txt"
    owner._pywebview.file_dialog.return_value = (str(destination),)
    try:
        window_manager.logger.warning("window-log-for-export")
        legacy._LegacyJsApi(owner, Mock(), Mock()).log("api-log-for-export")
        result = legacy._LegacySettingsApi(owner, Mock()).export_logs()
        assert result["ok"] is True
        lines = destination.read_text(encoding="utf-8").splitlines()
        assert "existing-log-before-export" in lines
        assert sum("window-log-for-export" in line for line in lines) == 1
        assert sum("api-log-for-export" in line for line in lines) == 1
        assert result["count"] == len(lines)
    finally:
        with shared._LOG_LOCK:
            shared._LOG_BUFFER[:] = before


def test_shared_adapter_prefers_injected_boundary():
    # 显式注入时不需要加载 GUI runtime。
    owner = _owner()
    assert shared._webview_adapter(owner) is owner._pywebview
    legacy._LegacyJsApi(owner, Mock(), Mock()).move_window(3, 4)
    legacy._LegacySettingsApi(owner, Mock()).move_window(5, 6)
    assert owner._pywebview.move.call_args_list == [
        (("main", 3, 4),),
        (("settings", 5, 6),),
    ]


def test_settings_snapshot_has_no_unreachable_config_fallback():
    # 设置返回只来自 SettingsService，不读取旧密钥投影或系统自启探测。
    owner = _owner()
    owner._cfg.to_dict.side_effect = AssertionError("dead config fallback")
    settings = Mock()
    settings.get_settings.return_value = {"hotkey": "Ctrl+Alt+N"}
    assert legacy._LegacySettingsApi(owner, settings).get_settings() == {
        "hotkey": "Ctrl+Alt+N"
    }
    owner._cfg.to_dict.assert_not_called()


def test_shared_connectivity_uses_only_shared_policy(monkeypatch):
    # 两个 API 的探测共用同一个策略实例与固定返回形状。
    probe = Mock(side_effect=[OSError("offline"), None, None])
    monkeypatch.setattr(shared._FETCH_POLICY, "probe", probe)
    monkeypatch.setattr(shared.time, "time", lambda: 1)
    owner = _owner()
    assert legacy._LegacyJsApi(owner, Mock(), Mock()).check_connectivity() == {
        "ok": True,
        "latency": "0ms",
    }
    assert legacy._LegacySettingsApi(owner, Mock()).check_connectivity() == {
        "ok": True,
        "latency": "0ms",
    }
    assert probe.call_count == 3
