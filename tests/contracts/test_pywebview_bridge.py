import inspect
import json
import re
import subprocess
from pathlib import Path

import pytest

from ohmymeme.presentation.contracts.bridge import (
    BRIDGE_CONTRACT,
    MAIN_BRIDGE_CONTRACT,
    SETTINGS_BRIDGE_CONTRACT,
    BridgeContractError,
)
from ohmymeme.presentation.desktop.api.facades import JsApi, SettingsApi

ROOT = Path(__file__).resolve().parents[2]


def test_floating_settings_round_trip_through_settings_bridge(tmp_path):
    from ohmymeme.adapters.config_store import Config
    from ohmymeme.application.settings import Settings
    from ohmymeme.composition.container import Container
    from ohmymeme.domain.config_defaults import FLOATING_DEFAULTS

    container = Container(tmp_path)
    ui = container.create_webui()
    settings = Settings(container.config, lambda: False, lambda _enabled: None)
    api = JsApi(ui, container.catalog, settings)

    def floating_values(data):
        return {key: data[key] for key in FLOATING_DEFAULTS}

    changes = {
        "floating_position": "fixed",
        "floating_action": "send",
        "floating_default": "favorites",
        "floating_hide_outside": False,
        "disable_auto_hide": True,
        "floating_remember_group": True,
        "floating_remember_size": False,
        "floating_topmost": False,
        "floating_size": 240,
        "floating_opacity": 20,
        "floating_bar": False,
        "floating_preview": False,
        "floating_delay": 0,
        "floating_animation": "never",
    }
    config_path = tmp_path / "config.json"
    try:
        assert floating_values(api.get_settings()["data"]) == FLOATING_DEFAULTS
        rejected = api.save_settings(
            {"floating_delay": 5001, "floating_action": "send"}
        )
        assert rejected["ok"] is False
        assert api.get_settings()["data"]["floating_action"] == "paste"
        assert api.save_settings(changes)["ok"] is True
        assert floating_values(api.get_settings()["data"]) == changes
        assert floating_values(Config(config_path).to_dict()) == changes
        assert floating_values(api.reset_settings()["data"]) == FLOATING_DEFAULTS
        assert floating_values(Config(config_path).to_dict()) == FLOATING_DEFAULTS
    finally:
        container.close()


def test_connection_dto_keeps_none_empty_and_opaque_reference_distinct():
    # 根 Bridge 仅展示连接引用，选择变更必须走专用 HTTP 事务。
    from pydantic import TypeAdapter

    from ohmymeme.presentation.contracts.bridge import (
        NoSyncConnection,
        SettingsPatch,
        SyncConnection,
    )

    adapter = TypeAdapter(SyncConnection | NoSyncConnection | None)
    assert adapter.validate_python(None) is None
    assert adapter.validate_python({}).model_dump() == {}
    reference = {
        "plugin_id": "arbitrary.remote",
        "service_id": "objects",
        "arguments": {"opaque": [1, "value"]},
    }
    assert adapter.validate_python(reference).model_dump() == reference
    for value in (
        {"plugin_id": "", "service_id": "objects", "arguments": {}},
        {"plugin_id": "x", "service_id": "y", "arguments": []},
        {"plugin_id": "x", "service_id": "y"},
    ):
        with pytest.raises(ValueError):
            adapter.validate_python(value)
    with pytest.raises(ValueError):
        SettingsPatch.model_validate({"sync_connection": reference})
    with pytest.raises(ValueError):
        SettingsPatch.model_validate({"sync_targets": [reference]})


@pytest.mark.parametrize("contract", [MAIN_BRIDGE_CONTRACT, SETTINGS_BRIDGE_CONTRACT])
def test_sync_contract_accepts_optional_string_target(contract):
    target = '["arbitrary.remote","objects"]'
    for name, args in (
        ("sync_preview", ("pull", False)),
        ("sync_push", (False, "approved")),
        ("sync_pull", (False, "approved")),
        ("get_remote_orphans", (False, None)),
        ("get_remote_orphans", (True, "approved")),
        ("check_sync_status", ()),
        ("delete_all_cloud", ()),
        ("sync_test", ()),
    ):
        for value in (None, target):
            assert contract.validate_input(name, (*args, value)) == (*args, value)
        with pytest.raises(BridgeContractError):
            contract.validate_input(name, (*args, ["arbitrary.remote", "objects"]))


def test_legacy_sync_policies_are_read_only_in_ordinary_settings():
    from ohmymeme.presentation.contracts.bridge import SettingsData

    for field, value in {
        "sync_threads": 3,
        "sync_delete_remote": False,
        "sync_remove_local": False,
        "sync_auto_fetch_index": False,
        "sync_auto_sync": False,
        "sync_auto_remove_local": False,
    }.items():
        assert field in SettingsData.model_fields
        for contract in (MAIN_BRIDGE_CONTRACT, SETTINGS_BRIDGE_CONTRACT):
            with pytest.raises(BridgeContractError):
                contract.validate_input("save_settings", ({field: value},))


PLUGIN_METHODS = (
    "plugin_list",
    "plugin_invoke",
    "plugin_task_start",
    "plugin_task_get",
    "plugin_task_cancel",
    "plugin_config_get",
    "plugin_config_patch",
)

MAIN_METHODS = (
    "search_memes",
    "count_memes",
    "save_gallery_sort",
    "animation_index_status",
    "get_tags",
    "get_meme_tags",
    "get_meme_info",
    "save_meme_info",
    "set_meme_tags",
    "get_init_data",
    "get_meme_path",
    "get_meme_paths",
    "start_native_drag",
    "copy_meme",
    "toggle_favorite",
    "is_favorite",
    "rename_meme",
    "delete_meme",
    "delete_memes",
    "delete_memes_confirmed",
    "delete_collection_memes",
    "get_meme_collection_paths",
    "get_collections",
    "get_child_collections",
    "search_collections",
    "get_collection_members",
    "add_to_collection",
    "add_to_existing_collection",
    "batch_add_to_collection",
    "batch_move_to_collection",
    "collection_add_progress",
    "set_collection_members",
    "set_collection_members_new",
    "reorder_memes",
    "reorder_collections",
    "reorder_collection_members",
    "delete_collection",
    "delete_collection_tree",
    "preview_collection_delete",
    "confirm_collection_delete",
    "rename_collection",
    "create_subcollection",
    "record_meme_use",
    "remove_from_recent",
    "clear_recent",
    "remove_from_collection",
    "log",
    "rescan_cache",
    "check_update",
    "start_download",
    "get_download_progress",
    "run_downloaded_installer",
    "download_update",
    "download_original_image",
    "get_sync_progress",
    "sync_push",
    "sync_pull",
    "sync_preview",
    "run_auto_sync",
    "sync_test",
    "import_memes",
    "import_folder",
    "import_from_clipboard",
    "open_settings",
    "get_settings",
    "save_settings",
    "reset_settings",
    "move_window",
    "start_window_drag",
    "minimize_window",
    "hide_window",
    "set_modal_open",
    "open_project_page",
    "resize_main_window",
    "start_window_resize",
    "get_current_version",
    "refresh_memes",
    "refresh_tags",
    "refresh_collections",
    "export_logs",
    "get_storage_info",
    "pick_storage_dir",
    "apply_storage_dir",
    "delete_all_local",
    "delete_all_cloud",
    "get_remote_orphans",
    "check_sync_status",
    "backup_get_info",
    "backup_pick_dir",
    "backup_delete",
    "backup_create",
    "backup_pick_zip",
    "backup_restore",
    "backup_restore_listed",
    "backup_progress",
) + PLUGIN_METHODS

SETTINGS_METHODS = (
    "get_settings",
    "refresh_memes",
    "refresh_tags",
    "refresh_collections",
    "save_settings",
    "reset_settings",
    "move_window",
    "start_window_drag",
    "export_logs",
    "get_storage_info",
    "pick_storage_dir",
    "apply_storage_dir",
    "import_memes",
    "close_settings",
    "get_current_version",
    "check_update",
    "start_download",
    "get_download_progress",
    "run_downloaded_installer",
    "download_update",
    "get_sync_progress",
    "sync_push",
    "sync_pull",
    "sync_preview",
    "sync_test",
    "delete_all_local",
    "delete_all_cloud",
    "get_remote_orphans",
    "check_sync_status",
    "backup_get_info",
    "backup_pick_dir",
    "backup_delete",
    "backup_create",
    "backup_pick_zip",
    "backup_restore",
    "backup_restore_listed",
    "backup_progress",
) + PLUGIN_METHODS


def test_main_surface_covers_embedded_settings_actions():
    # 面板复用设置能力，页面自身管理关闭。
    assert set(SETTINGS_METHODS) - {"close_settings"} <= set(MAIN_METHODS)
    assert "close_settings" not in MAIN_BRIDGE_CONTRACT.methods
    assert set(MAIN_METHODS) <= set(MAIN_BRIDGE_CONTRACT.methods)
    assert set(SETTINGS_METHODS) <= set(SETTINGS_BRIDGE_CONTRACT.methods)


def test_bridge_baseline_freezes_public_method_names_and_defaults():
    assert tuple(name for name in MAIN_METHODS if hasattr(JsApi, name)) == MAIN_METHODS
    assert (
        tuple(name for name in SETTINGS_METHODS if hasattr(SettingsApi, name))
        == SETTINGS_METHODS
    )

    assert inspect.signature(JsApi.search_memes).parameters["keyword"].default == ""
    assert inspect.signature(JsApi.search_memes).parameters["tags"].default is None
    assert (
        inspect.signature(JsApi.search_memes).parameters["collection_id"].default
        is None
    )
    assert inspect.signature(JsApi.search_memes).parameters["offset"].default == 0
    assert inspect.signature(JsApi.search_memes).parameters["limit"].default == 200
    assert (
        inspect.signature(JsApi.import_folder).parameters["make_collection"].default
        is True
    )
    assert inspect.signature(JsApi.check_update).parameters["debug"].default is False
    assert inspect.signature(JsApi.check_update).parameters["force"].default is False
    assert (
        inspect.signature(SettingsApi.sync_push).parameters["delete_remote"].default
        is None
    )
    assert (
        inspect.signature(SettingsApi.sync_pull).parameters["remove_local"].default
        is None
    )
    assert (
        inspect.signature(SettingsApi.get_remote_orphans).parameters["delete"].default
        is False
    )


def test_bridge_schema_and_generated_files_are_present_and_deterministic():
    # 单源 DTO：只有主窗口 generated/bridge.ts 由生成器产出
    schema_path = ROOT / "schemas" / "bridge" / "bridge.schema.json"
    main_dto = (
        ROOT / "src/ohmymeme/presentation/frontend/main/shared/generated/bridge.ts"
    )
    settings_dto = (
        ROOT / "src/ohmymeme/presentation/frontend/settings/shared/generated/bridge.ts"
    )

    assert schema_path.is_file()
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert main_dto.is_file()
    assert not settings_dto.is_file()
    attributes = (ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert b"\r\n" not in main_dto.read_bytes()
    assert f"{main_dto.relative_to(ROOT).as_posix()} text eol=lf" in attributes
    assert f"{settings_dto.relative_to(ROOT).as_posix()} text eol=lf" not in attributes
    result = subprocess.run(
        ["mise", "run", "generate-schemas", "--", "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_bridge_runtime_rejects_malformed_payload_without_calling_inner_service():
    from types import SimpleNamespace
    from unittest.mock import Mock

    from ohmymeme.presentation.desktop.api.facades import MainBridgeFacade

    calls = []

    class Inner:
        def __init__(self):
            self.result = ["tag"]

        def get_tags(self):
            calls.append("get_tags")
            return self.result

    inner = Inner()
    container = SimpleNamespace(
        sync=None,
        create_media_controller=Mock(),
        create_import_controller=Mock(),
        create_settings_controller=Mock(),
        create_sync_controller=Mock(),
        create_system_controller=Mock(),
        create_window_controller=Mock(),
    )
    webui = SimpleNamespace(_cfg=Mock(), _container=container, schedule_hide=Mock())
    facade = MainBridgeFacade(webui, inner, Mock())
    assert facade.get_tags()["data"] == ["tag"]
    inner.result = {"unexpected": True}
    assert facade.get_tags()["error"]["code"] == "contract_violation"
    assert calls == ["get_tags", "get_tags"]

    class TagInner:
        def get_meme_tags(self, _meme_id):
            raise AssertionError("malformed input crossed bridge boundary")

    facade = MainBridgeFacade(webui, TagInner(), Mock())
    assert facade.get_meme_tags(True)["error"]["code"] == "contract_violation"


def test_batch_move_validates_group_identity_and_distinguishes_noop():
    # 错误的来源不能被解释为聚合视图，重复移动返回成功的零计数。
    from types import SimpleNamespace
    from unittest.mock import Mock

    catalog = Mock()
    owner = SimpleNamespace(_cfg=Mock(), _container=Mock())
    api = JsApi(owner, catalog, Mock())
    for source, target in ((True, 5), (-2, 5), (4, False), (4, 0)):
        assert not api.batch_move_to_collection([7], source, target)["ok"]
    catalog.batch_move_to_collection.assert_not_called()
    catalog.batch_move_to_collection.side_effect = [0, False]
    assert api.batch_move_to_collection([7], 0, 5)["data"] == 0
    failure = api.batch_move_to_collection([7], 4, 5)
    assert failure["error"]["code"] == "operation_failed"
    catalog.batch_add_to_collection.assert_not_called()


def test_collection_meme_delete_never_falls_back_to_global_deletion():
    # 分组及媒体身份必须通过校验，查询失败不能返回空列表。
    from types import SimpleNamespace
    from unittest.mock import Mock

    from ohmymeme.presentation.desktop.api.controllers.media import MediaController

    catalog, deletion, container = Mock(), Mock(), Mock()
    container.create_media_controller.return_value = MediaController(
        catalog, Mock(), Mock(), deletion
    )
    owner = SimpleNamespace(_cfg=Mock(), _container=container, schedule_hide=Mock())
    api = JsApi(owner, catalog, Mock())
    for group, ids in ((-2, [7]), (0, [7]), (True, [7]), (5, []), (5, [False]), (5, [0])):
        assert api.delete_collection_memes(group, ids)["ok"] is False
    catalog.delete_collection_memes.assert_not_called()
    catalog.delete_collection_memes.side_effect = [True, False, RuntimeError()]
    assert api.delete_collection_memes(5, [7, 8])["data"] is True
    catalog.delete_collection_memes.assert_called_once_with(5, [7, 8])
    assert api.delete_collection_memes(5, [7])["error"]["code"] == "operation_failed"
    assert api.delete_collection_memes(5, [7])["error"]["code"] == "internal_error"
    catalog.get_meme_collection_paths.side_effect = [["猫/橘猫"], [], [1], RuntimeError()]
    assert api.get_meme_collection_paths([7])["data"] == ["猫/橘猫"]
    catalog.get_meme_collection_paths.assert_called_once_with([7])
    assert api.get_meme_collection_paths([8])["data"] == []
    assert api.get_meme_collection_paths([7])["error"]["code"] == "contract_violation"
    assert api.get_meme_collection_paths([7])["error"]["code"] == "internal_error"
    deletion.delete.assert_not_called()
    deletion.delete_many.assert_not_called()


def test_collection_delete_bridge_preserves_preview_and_business_errors():
    from types import SimpleNamespace
    from unittest.mock import Mock

    from ohmymeme.presentation.desktop.api.controllers.media import MediaController
    from ohmymeme.presentation.desktop.api.facades import MainBridgeFacade

    deletion = Mock()
    preview = {
        "ok": True,
        "total": 8,
        "unregistered": 3,
        "removed_members": 5,
        "preserved_originals": 2,
        "deleted_files": 6,
        "token": "scope",
        "has_children": False,
    }
    failure = {"ok": False, "error": "目录内容已变化，请重新预览。"}
    deletion.preview_collection_delete.side_effect = [preview, failure, {"ok": True}]
    deletion.confirm_collection_delete.side_effect = [failure, {"ok": True}]
    container = Mock()
    container.create_media_controller.return_value = MediaController(
        Mock(), Mock(), Mock(), deletion
    )
    webui = SimpleNamespace(_cfg=Mock(), _container=container, schedule_hide=Mock())
    facade = MainBridgeFacade(webui, Mock(), Mock())
    scope = (5, "宠物/小猫")

    assert facade.preview_collection_delete(*scope)["data"] == preview
    assert facade.preview_collection_delete(*scope)["data"] == failure
    deletion.preview_collection_delete.assert_called_with(*scope)
    malformed = facade.preview_collection_delete(*scope)
    assert malformed["error"]["code"] == "contract_violation"
    assert facade.confirm_collection_delete(*scope, "scope", False)["data"] == failure
    deletion.confirm_collection_delete.assert_called_once_with(*scope, "scope", False)
    invalid = facade.confirm_collection_delete(*scope, "scope", 1)
    assert invalid["error"]["code"] == "contract_violation"
    deletion.confirm_collection_delete.assert_called_once_with(*scope, "scope", False)
    assert facade.confirm_collection_delete(*scope, "scope", True)["data"] == {
        "ok": True
    }


def test_main_import_memes_projects_the_historical_result_object(monkeypatch):
    # Given: the main facade and an established successful import payload
    from types import SimpleNamespace
    from unittest.mock import Mock

    from ohmymeme.composition.container import Container
    from ohmymeme.presentation.desktop.api.facades import MainBridgeFacade

    container = SimpleNamespace(
        sync=None,
        config=Mock(),
        create_media_controller=Mock(),
        create_settings_controller=Mock(),
        create_sync_controller=Mock(),
        create_system_controller=Mock(),
        create_window_controller=Mock(),
    )
    container.create_import_controller = (
        lambda *args: Container.create_import_controller(container, *args)
    )
    webui = SimpleNamespace(
        _cfg=Mock(),
        _container=container,
        schedule_hide=Mock(),
        _pywebview=SimpleNamespace(file_dialog=lambda *a, **k: ["x"]),
        _do_import=Mock(return_value={"ids": [1], "rejected": 0}),
    )
    facade = MainBridgeFacade(webui, Mock(), Mock())

    # When: the main bridge dispatches the import action
    result = facade.import_memes()

    # Then: callers receive the legacy result object rather than a boolean sentinel
    assert result["data"] == {"ok": True, "imported": 1, "rejected": 0}


def test_bridge_not_ready_and_missing_method_fail_closed():
    from ohmymeme.presentation.desktop.api.pywebview_adapter import PyWebViewAdapter

    adapter = PyWebViewAdapter(None)
    assert adapter.main_window() is None
    assert adapter.settings_window() is None
    assert adapter.evaluate_main("focusSearch()") is False


def test_bridge_window_adapter_targets_roles_not_global_window_order(monkeypatch):
    from ohmymeme.presentation.desktop.api import pywebview_adapter

    monkeypatch.setattr(pywebview_adapter, "system", lambda: "Linux")

    class DialogWindow:
        def __init__(self, value):
            self.value = value
            self.x = 0
            self.y = 0

        def create_file_dialog(self, *_args, **_kwargs):
            return [self.value]

        def evaluate_js(self, _script):
            return None

        def move(self, x, y):
            self.x = x
            self.y = y

    class Dialogs:
        OPEN = "open"
        SAVE = "save"
        FOLDER = "folder"

    class Runtime:
        FileDialog = Dialogs

        def __init__(self, windows):
            self.windows = windows

    main = DialogWindow("main")
    settings = DialogWindow("settings")
    host = type("Host", (), {"_window": main, "_settings_window": settings})()
    adapter = pywebview_adapter.PyWebViewAdapter(Runtime([settings, main]), host)

    assert adapter.file_dialog("settings", "folder") == ["settings"]
    assert adapter.file_dialog("main", "folder") == ["main"]
    assert adapter.move("settings", 3, 4) is True
    assert (settings.x, settings.y) == (3, 4)


@pytest.mark.parametrize("kind", ["open", "save", "folder"])
def test_default_file_dialog_arguments_are_pywebview_compatible(kind, monkeypatch):
    # 模拟 pywebview 对目录的真实检查，不能把 None 误吞为对话框不可用。
    import os
    from types import SimpleNamespace

    from ohmymeme.presentation.desktop.api import pywebview_adapter

    monkeypatch.setattr(pywebview_adapter, "system", lambda: "Linux")

    calls = []

    class StrictWindow:
        def create_file_dialog(
            self, dialog_type, directory, multiple, save_filename, file_types
        ):
            # 与安装的 pywebview 一样首先检查目录，再核对默认字符串参数。
            os.path.exists(directory)
            assert adapter.dialog_open()
            assert isinstance(save_filename, str)
            calls.append((dialog_type, directory, multiple, save_filename, file_types))
            return ("selected",)

    runtime = SimpleNamespace(
        windows=[StrictWindow()],
        FileDialog=SimpleNamespace(OPEN="open", SAVE="save", FOLDER="folder"),
    )
    adapter = pywebview_adapter.PyWebViewAdapter(runtime)
    assert adapter.file_dialog("main", kind) == ("selected",)
    assert not adapter.dialog_open()
    assert calls == [(kind, "", False, "", ())]


def test_bridge_contract_errors_are_structured_and_fail_closed():
    from ohmymeme.presentation.contracts.bridge import (
        BRIDGE_CONTRACT,
        BridgeContractError,
    )

    with pytest.raises(BridgeContractError) as error:
        BRIDGE_CONTRACT.validate_input("missing_method", ())
    assert error.value.method == "missing_method"
    assert error.value.phase == "input"


def test_facades_do_not_access_raw_pywebview_runtime():
    facade_root = ROOT / "src/ohmymeme/presentation/desktop/api"
    for path in (facade_root / "main_facade.py", facade_root / "settings_facade.py"):
        assert "webview" not in path.read_text(encoding="utf-8")


def test_save_settings_parses_a_closed_pydantic_patch_before_legacy_projection():
    from ohmymeme.presentation.contracts.bridge import SettingsPatch

    checked = BRIDGE_CONTRACT.validate_input(
        "save_settings", ({"hotkey": "Ctrl+Shift+X"},)
    )
    assert isinstance(checked[0], SettingsPatch)
    with pytest.raises(BridgeContractError):
        BRIDGE_CONTRACT.validate_input("save_settings", ({"unknown": True},))


def test_method_specific_results_reject_malformed_search_and_init_payloads():
    with pytest.raises(BridgeContractError):
        BRIDGE_CONTRACT.validate_output("search_memes", [{"unexpected": True}])
    with pytest.raises(BridgeContractError):
        BRIDGE_CONTRACT.validate_output("get_init_data", {"memes": []})


def test_method_specific_boolean_and_void_results_preserve_legacy_semantics():
    assert BRIDGE_CONTRACT.validate_output("start_window_drag", True) is True
    assert BRIDGE_CONTRACT.validate_output("refresh_memes", None) is None


def test_main_window_actions_require_exact_arguments_and_boolean_results():
    contract = MAIN_BRIDGE_CONTRACT
    assert contract.validate_input("open_project_page", ()) == ()
    assert contract.validate_input("resize_main_window", (960, 640)) == (960, 640)
    assert contract.validate_input("start_window_resize", (1, -40, 80)) == (1, -40, 80)
    for name, invalid in (
        ("open_project_page", ("https://example.com/",)),
        ("resize_main_window", (True, 640)),
        ("start_window_resize", (1, 40.5, 80)),
    ):
        with pytest.raises(BridgeContractError):
            contract.validate_input(name, invalid)
        assert contract.validate_output(name, False) is False


def test_facade_maps_expected_runtime_error_to_legacy_sync_envelope():
    from types import SimpleNamespace
    from unittest.mock import Mock

    from ohmymeme.application.sync.desktop import DesktopSync
    from ohmymeme.presentation.desktop.api.controllers.sync import SyncController
    from ohmymeme.presentation.desktop.api.main_facade import MainBridgeFacade

    sync = Mock()
    sync.push.side_effect = RuntimeError("transport down")
    sync.get_sync_progress.return_value = {}
    container = SimpleNamespace(
        sync=sync,
        create_media_controller=Mock(),
        create_import_controller=Mock(),
        create_settings_controller=Mock(),
        create_sync_controller=Mock(
            return_value=SyncController(DesktopSync(sync, {}, Mock(), Mock()))
        ),
        create_system_controller=Mock(),
        create_window_controller=Mock(),
    )
    owner = SimpleNamespace(_cfg=Mock(), _container=container, schedule_hide=Mock())
    facade = MainBridgeFacade(owner, Mock(), Mock())
    result = facade.sync_push(False, "approved")
    assert result["data"]["outcome"] == "failed"
    assert result["data"]["error"] == "请选择同步目标"
    sync.push.assert_not_called()

    target = '["arbitrary.remote","objects"]'
    result = facade.sync_push(False, "approved", target)
    assert result["data"]["outcome"] == "failed"
    assert result["data"]["error"] == "transport down"
    sync.push.assert_called_once_with(
        delete_remote=False, approval="approved", target=target
    )


def test_facade_projects_typed_settings_patch_and_rejects_unknown_fields():
    from types import SimpleNamespace
    from unittest.mock import Mock

    from ohmymeme.presentation.desktop.api.controllers.settings import (
        SettingsController,
    )

    settings = Mock()
    settings.save_settings.return_value = None
    change_hotkey = Mock()
    controller = SettingsController(settings, change_hotkey, Mock(), Mock(), Mock())
    container = SimpleNamespace(
        sync=None,
        create_media_controller=Mock(),
        create_import_controller=Mock(),
        create_settings_controller=Mock(return_value=controller),
        create_sync_controller=Mock(),
        create_system_controller=Mock(),
        create_window_controller=Mock(),
    )
    facade = JsApi(
        SimpleNamespace(_cfg=Mock(), _container=container), Mock(), settings
    )
    assert facade.save_settings({"hotkey": "Ctrl+Shift+X"})["data"] is True
    settings.save_settings.assert_called_once_with({"hotkey": "Ctrl+Shift+X"}, change_hotkey)
    assert (
        facade.save_settings({"unknown": True})["error"]["code"] == "contract_violation"
    )
    assert facade.save_settings(None)["error"]["code"] == "contract_violation"
    settings.save_settings.assert_called_once()
    settings.save_settings.side_effect = ValueError("private")
    result = facade.save_settings({"hotkey": "Ctrl+Alt+N"})
    assert result["error"]["code"] == "operation_failed"
    assert "private" not in repr(result)


def test_settings_decoder_source_is_owned_and_declares_fail_closed_decoder():
    decoder = ROOT / "src/ohmymeme/presentation/frontend/settings-vue/shared/bridge.ts"
    source = decoder.read_text(encoding="utf-8")
    assert "decodeBridgeResult" in source
    assert "BridgeDecodeError" in source


def test_frontend_bridge_calls_are_declared_and_backed_by_contract():
    # 前端静态调用必须落在窗口方法元组内，防止调用不存在的 Bridge 方法静默失败。
    repo_root = Path(__file__).resolve().parents[2]
    frontend = repo_root / "src" / "ohmymeme" / "presentation" / "frontend"
    literal_call = re.compile(r"""api\(\s*(['"])([A-Za-z_][A-Za-z0-9_]*)\1\s*[,)]""")
    any_call = re.compile(r"api\(")
    windows = (("main", MAIN_METHODS), ("settings-vue", MAIN_METHODS))
    dynamic_allowlist = {
        # 动态方法名必须在此登记后才可新增。
        "main/shared/bridge.ts",
        "settings-vue/shared/bridge.ts",
    }

    unknown = []
    dynamic = set()
    for window, methods in windows:
        for path in sorted((frontend / window).rglob("*")):
            if path.suffix not in {".vue", ".ts", ".js"}:
                continue
            relative = path.relative_to(frontend).as_posix()
            if "generated" in Path(relative).parts:
                continue
            source = path.read_text(encoding="utf-8")
            literal_starts = set()
            for match in literal_call.finditer(source):
                literal_starts.add(match.start())
                if match.group(2) not in methods:
                    line = source.count("\n", 0, match.start()) + 1
                    unknown.append(f"{relative}:{line} {match.group(2)}")
            for match in any_call.finditer(source):
                if match.start() not in literal_starts:
                    dynamic.add(relative)

    assert not unknown, "\n".join(unknown)
    assert dynamic == dynamic_allowlist, (dynamic, dynamic_allowlist)
    # 方法必须在契约中登记才能通过 _call 的输入校验。
    assert set(MAIN_METHODS) <= set(MAIN_BRIDGE_CONTRACT.methods)
    assert set(SETTINGS_METHODS) <= set(SETTINGS_BRIDGE_CONTRACT.methods)
