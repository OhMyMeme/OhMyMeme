import ast
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from ohmymeme.composition.container import Container
from ohmymeme.presentation.desktop import window_manager
from ohmymeme.presentation.desktop.api import main_facade, settings_facade, shared
from ohmymeme.presentation.desktop.api.controllers.settings import SettingsController
from ohmymeme.presentation.desktop.api.controllers.window import WindowController

API_ROOT = Path(main_facade.__file__).parent


def _owner():
    # 不创建真实应用或窗口，所有外部能力均注入。
    return SimpleNamespace(
        _cfg=Mock(),
        _library=Mock(),
        _pywebview=Mock(),
        _update_debug=False,
        _container=SimpleNamespace(
            sync=Mock(),
            updates=Mock(),
            create_media_controller=Mock(),
            create_import_controller=Mock(),
            create_settings_controller=Mock(),
            create_sync_controller=Mock(),
            create_system_controller=Mock(),
            create_window_controller=Mock(),
        ),
        close_settings=Mock(),
        schedule_hide=Mock(),
    )


def test_shared_state_has_one_owner_and_no_legacy_class():
    # 旧类和反向导入不能恢复；窗口和适配器使用同一共享状态。
    assert not (API_ROOT / "legacy.py").exists()
    assert not hasattr(window_manager, "_LegacyJsApi")
    assert not hasattr(window_manager, "_LegacySettingsApi")
    assert not hasattr(shared, "_FETCH_POLICY")
    assert not hasattr(window_manager, "_FETCH_POLICY")
    for filename in ("shared.py", "main_facade.py", "settings_facade.py"):
        tree = ast.parse((API_ROOT / filename).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert "window_manager" not in (node.module or "")
            elif isinstance(node, ast.Import):
                assert all("window_manager" not in alias.name for alias in node.names)


def test_window_imports_only_consumed_shared_symbols_and_no_dead_error_state():
    tree = ast.parse(Path(window_manager.__file__).read_text(encoding="utf-8"))
    imports = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "api.shared"
    ]
    assert len(imports) == 1
    assert [(item.name, item.asname) for item in imports[0].names] == [
        ("_webview_adapter", None)
    ]
    assert not any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name
        in {
            "_file_sha256",
            "_read_upload_body",
            "_safe_serve_filename",
            "_host_allowed",
        }
        for node in ast.walk(tree)
    )
    facade = ast.parse((API_ROOT / "facade_base.py").read_text(encoding="utf-8"))
    assert not any(
        isinstance(node, ast.Attribute)
        and node.attr == "_last_bridge_error"
        or isinstance(node, ast.Name)
        and node.id in {"_last_bridge_error", "BridgeError"}
        or isinstance(node, ast.alias)
        and node.name == "BridgeError"
        for node in ast.walk(facade)
    )


def test_facades_bind_injected_controllers_and_validate():
    # 只使用正常构造路径，不通过私有字段制造未初始化对象。
    owner = _owner()
    catalog = Mock()
    catalog.get_tags.return_value = ["tag"]
    settings = Mock()
    main = main_facade.MainBridgeFacade(owner, catalog, settings)
    config = settings_facade.SettingsBridgeFacade(owner, settings)
    assert main.get_tags()["data"] == ["tag"]
    assert main.get_meme_tags(True)["error"]["code"] == "contract_violation"
    catalog.get_meme_tags.assert_not_called()
    assert (
        config.save_settings({"unknown": True})["error"]["code"] == "contract_violation"
    )
    settings.save_settings.assert_not_called()
    owner._container.create_window_controller.assert_any_call(owner, "main")
    owner._container.create_window_controller.assert_any_call(owner, "settings")


def test_window_and_api_logs_share_one_buffer_and_export(tmp_path, monkeypatch):
    # 经真实装配入口导出当前进程唯一的日志缓冲。
    assert (
        len(
            [
                h
                for h in logging.getLogger().handlers
                if isinstance(h, shared._LogBufferHandler)
            ]
        )
        == 1
    )
    captured = []
    original_snapshot = shared.log_snapshot

    def capture_snapshot():
        # 保留导出实际使用的唯一快照，不读写或清空其他调用者的日志。
        snapshot = original_snapshot()
        captured.append(snapshot)
        return snapshot

    monkeypatch.setattr(shared, "log_snapshot", capture_snapshot)
    owner = _owner()
    destination = tmp_path / "logs.txt"
    owner._pywebview.file_dialog.return_value = (str(destination),)
    system = Container.create_system_controller(owner._container, owner, True)
    window_manager.logger.warning("existing-log-before-export")
    window_manager.logger.warning("window-log-for-export")
    system.log("api-log-for-export")
    result = system.export_logs()
    assert result["ok"] is True
    assert len(captured) == 1
    snapshot = captured[0]
    assert any("existing-log-before-export" in entry for entry in snapshot)
    assert sum("window-log-for-export" in entry for entry in snapshot) == 1
    assert sum("api-log-for-export" in entry for entry in snapshot) == 1
    assert result["count"] == len(snapshot)
    assert destination.read_text(encoding="utf-8") == "\n".join(snapshot) + "\n"


def test_shared_adapter_prefers_injected_boundary():
    # 两个角色均通过注入适配器移动。
    owner = _owner()
    assert shared._webview_adapter(owner) is owner._pywebview
    for role, delta in (("main", (3, 4)), ("settings", (5, 6))):
        WindowController(owner._pywebview, role, Mock(), Mock(), Mock()).move_window(
            *delta
        )
    assert owner._pywebview.move.call_args_list == [
        (("main", 3, 4),),
        (("settings", 5, 6),),
    ]


def test_settings_snapshot_has_no_unreachable_config_fallback():
    # 设置返回只来自已注入的 SettingsService。
    settings = Mock()
    settings.get_settings.return_value = {"hotkey": "Ctrl+Alt+N"}
    assert SettingsController(
        settings, Mock(), Mock(), Mock(), Mock()
    ).get_settings() == {"hotkey": "Ctrl+Alt+N"}


def test_shared_connectivity_uses_only_container_policy(monkeypatch):
    # 两个窗口共用容器注入的受控策略；不访问真实网络。
    from ohmymeme.adapters.network import connectivity

    probe = Mock(side_effect=[OSError("offline"), None, None])
    monkeypatch.setattr(connectivity.time, "time", lambda: 1)
    owner = _owner()
    owner._container.fetch_policy = SimpleNamespace(probe=probe)
    for is_settings in (False, True):
        controller = Container.create_system_controller(
            owner._container, owner, is_settings
        )
        assert controller.check_connectivity() == {"ok": True, "latency": "0ms"}
    assert probe.call_count == 3
