from types import SimpleNamespace
from unittest.mock import Mock

from ohmymeme.application.sync.desktop import DesktopSync
from ohmymeme.presentation.desktop import window_manager as desktop
from ohmymeme.presentation.desktop.api.controllers.sync import SyncController
from ohmymeme.presentation.desktop.api.facade_base import FacadeBase


def _sync_facades(actions):
    # 两窗口共用同步控制器实现。
    webui = SimpleNamespace(
        _cfg=Mock(),
        _library=Mock(),
        _container=SimpleNamespace(sync=None, create_media_controller=Mock()),
        schedule_hide=Mock(),
    )
    webui._container.create_settings_controller = Mock()
    webui._container.create_import_controller = Mock()
    webui._container.create_system_controller = Mock()
    webui._container.create_window_controller = Mock()

    def sync_controller(_webui, settings_window=False):
        return SyncController(actions, settings_window)

    webui._container.create_sync_controller = sync_controller
    return desktop.SettingsApi(webui, None), desktop.JsApi(webui, Mock(), None)


def test_settings_and_main_manual_sync_refuse_missing_approval():
    # 两窗口走真正的桌面用例，并在接触同步服务前拒绝写入。
    sync = Mock()
    target = '["synthetic.remote","objects"]'
    for facade in _sync_facades(DesktopSync(sync, Mock(), Mock(), Mock())):
        for method in (facade.sync_push, facade.sync_pull):
            for args in ((), (True, None), (True, "")):
                assert method(*args)["error"]["code"] == "contract_violation"
        for args in ((True,), (True, None, target), (True, "", target)):
            result = facade.get_remote_orphans(*args)
            assert result["error"]["code"] == "contract_violation"
    assert not sync.mock_calls


def test_settings_and_main_forward_maintenance_targets():
    # 保留无目标 mock 的调用形态，并将选定目标原样传给桌面用例。
    actions = Mock()
    actions.orphans.return_value = {"approval": "scanned", "orphans": []}
    actions.status.return_value = {"ok": True, "synced": True}
    actions.delete_remote.return_value = {"ok": True}
    actions.test.return_value = "connected"
    target = '["synthetic.remote","objects"]'
    for facade in _sync_facades(actions):
        assert facade.get_remote_orphans()["data"]["approval"] == "scanned"
        actions.orphans.assert_called_with(False, None)
        assert facade.get_remote_orphans(True, "scanned", target)["ok"] is True
        actions.orphans.assert_called_with(True, "scanned", target)
        for method, action in (
            (facade.check_sync_status, actions.status),
            (facade.delete_all_cloud, actions.delete_remote),
            (facade.sync_test, actions.test),
        ):
            assert method()["data"] == action.return_value
            action.assert_called_with()
            assert method(target)["data"] == action.return_value
            action.assert_called_with(target)


def test_settings_and_main_maintenance_requires_target_for_real_actions():
    # 保留 Bridge 方法的默认值，真实桌面用例仍拒绝无目标操作。
    sync = Mock()
    for facade in _sync_facades(DesktopSync(sync, Mock(), Mock(), Mock())):
        assert facade.get_remote_orphans()["data"]["outcome"] == "failed"
        assert facade.check_sync_status()["error"]["code"] == "operation_failed"
        assert facade.delete_all_cloud()["error"]["code"] == "operation_failed"
        assert facade.sync_test()["data"] == "请选择同步目标"
    assert not sync.mock_calls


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
