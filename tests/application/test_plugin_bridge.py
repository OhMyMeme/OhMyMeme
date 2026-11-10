from types import SimpleNamespace
from unittest.mock import Mock

from ohmymeme.presentation.desktop import window_manager as desktop
from ohmymeme.presentation.desktop.api.facade_base import FacadeBase


def test_settings_and_main_sync_defaults():
    # 两窗口保留公共同步参数，不依赖固定 provider 分派器。
    config = Mock()
    config.get.side_effect = lambda key, default=None: default
    sync = Mock()
    sync.push.return_value = {"uploaded": 2, "skipped": 1}
    webui = SimpleNamespace(
        _cfg=config,
        _library=Mock(),
        _container=SimpleNamespace(sync=sync, create_media_controller=Mock()),
        schedule_hide=Mock(),
    )
    webui._container.create_settings_controller = Mock()
    webui._container.create_import_controller = Mock()
    webui._container.create_system_controller = Mock()
    webui._container.create_window_controller = Mock()

    def sync_controller(_webui, settings_window=False):
        def transfer(_direction, value):
            result = sync.push(delete_remote=value) if settings_window else sync.push()
            return {"ok": True, **result}

        return SimpleNamespace(_actions=SimpleNamespace(transfer=transfer))

    webui._container.create_sync_controller = sync_controller
    settings = desktop.SettingsApi(webui, None)
    main = desktop.JsApi(webui, Mock(), None)
    assert settings.sync_push()["data"] == {"ok": True, "uploaded": 2, "skipped": 1}
    sync.push.assert_called_once_with(delete_remote=None)
    sync.push.reset_mock()
    assert main.sync_push()["data"] == {"ok": True, "uploaded": 2, "skipped": 1}
    sync.push.assert_called_once_with()


def test_base_exposes_only_seven_generic_extension_methods():
    # 扩展入口是有限协议，不动态注册来源方法。
    public = {name for name in vars(FacadeBase) if not name.startswith("_")}
    assert public == {
        "plugin_list",
        "plugin_invoke",
        "plugin_task_start",
        "plugin_task_get",
        "plugin_task_cancel",
        "plugin_config_get",
        "plugin_config_patch",
    }


def test_unknown_bridge_method_does_not_invoke_an_attribute():
    # 根 Bridge 的固定契约先于执行体查找。
    webui = SimpleNamespace(
        _cfg=Mock(),
        _library=Mock(),
        _container=SimpleNamespace(
            sync=None,
            create_media_controller=Mock(),
            create_settings_controller=Mock(),
            create_import_controller=Mock(),
            create_sync_controller=Mock(),
            create_system_controller=Mock(),
            create_window_controller=Mock(),
        ),
    )
    api = desktop.SettingsApi(webui, Mock())
    assert (
        api._call("synthetic_unknown", (), {"ok": False})["error"]["code"]
        == "contract_violation"
    )
    assert "synthetic_unknown" not in api._bindings


def test_bridge_schema_models_match_existing_generator():
    # 仍通过现有模型生成根 DTO，插件自己的字段不展开到此处。
    from tools.gen_bridge import SCHEMA_PATH, _schema_bytes

    assert SCHEMA_PATH.read_bytes() == _schema_bytes()
