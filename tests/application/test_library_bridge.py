import inspect
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.composition.container import Container
from ohmymeme.presentation.desktop.api.facades import JsApi, SettingsApi
from ohmymeme.presentation.desktop.window_manager import WebUI


class RejectingDatabase:
    def __getattr__(self, name):
        raise AssertionError(f"presentation bypassed library via database.{name}")


@pytest.fixture
def bridge(tmp_path):
    # 仅装配临时对象图和模拟窗口能力，不启动应用或 GUI。
    container = Container(tmp_path)
    catalog = Mock(wraps=container.catalog)
    owner = SimpleNamespace(
        _cfg=container.config,
        _db=RejectingDatabase(),
        _container=container,
        _library=catalog,
        _file_cache={},
        _resolve_media=container.assets.resolve,
        _locate_media=container.assets.locate,
        _folder_watch=None,
        _update_debug=False,
        _pywebview=Mock(),
        _do_import=Mock(return_value={"ids": [4, 5], "rejected": 1}),
        schedule_hide=Mock(),
        close_settings=Mock(),
        open_settings=Mock(),
        hide=Mock(),
    )
    main = JsApi(owner, catalog, container.settings)
    settings = SettingsApi(owner, container.settings)
    yield container, owner, catalog, main, settings
    container.db.close()
    container.remote_mutations.close()


def _add(container, name, rel_path=""):
    # 使用真实 DB 身份和磁盘相对路径构造合成媒体。
    parent = container.config.cache_dir / rel_path
    parent.mkdir(parents=True, exist_ok=True)
    (parent / name).write_bytes(b"image")
    return container.db.add_meme(name, original_name=name, rel_path=rel_path)


def test_bridge_when_library_mutations_run_then_only_library_service_owns_persistence(
    bridge, tmp_path
):
    # 图库操作经真实 LibraryService，选择器及导入能力为受控替身。
    container, owner, catalog, api, _ = bridge
    first, second, third, recent = (_add(container, f"{n}.png") for n in range(4))
    folder = tmp_path / "memes"
    folder.mkdir()
    (folder / "one.png").write_bytes(b"image")
    owner._pywebview.file_dialog.return_value = (str(folder),)
    catalog.add_imported_to_collection.return_value = 17
    catalog.get_collection_members.return_value = [{"id": 1}]
    catalog.set_collection_members.return_value = True

    assert api.set_meme_tags(first, ["tag"])["data"] is True
    assert api.get_meme_tags(first)["data"] == ["tag"]
    assert api.rename_meme(first, "renamed")["data"] is True
    assert api.delete_meme(first)["data"] is True
    assert api.delete_memes([second, second, third])["data"] == {
        "ok": True,
        "deleted": 2,
    }
    assert api.import_folder(True)["data"] == {
        "ok": True,
        "imported": 2,
        "rejected": 1,
        "collection_id": 17,
        "collection_name": "memes",
    }
    assert api.record_meme_use(recent)["data"] is True
    assert api.remove_from_recent(recent)["data"] is True
    assert api.clear_recent()["data"] is True
    assert api.get_collection_members(17)["data"] == [{"id": 1}]
    assert api.set_collection_members(17, [recent])["data"] is True
    assert catalog.delete_memes.call_args_list[0].args == ([first],)
    assert catalog.delete_memes.call_args_list[0].kwargs["lease"] is not None
    assert catalog.delete_memes.call_args_list[1].args == ([second, third],)
    catalog.add_imported_to_collection.assert_called_once_with("memes", [4, 5])
    owner._do_import.assert_called_once_with([str(folder / "one.png")], ["one"])
    assert all(container.db.get_by_id(mid) is None for mid in (first, second, third))


def test_bridge_when_library_contract_is_inspected_then_public_signatures_stay_frozen():
    # Bridge 对外签名不因控制器拆分而变化。
    methods = (
        "get_meme_tags",
        "set_meme_tags",
        "rename_meme",
        "delete_meme",
        "delete_memes",
        "get_collection_members",
        "set_collection_members",
        "record_meme_use",
        "remove_from_recent",
        "clear_recent",
        "import_folder",
    )
    signatures = {
        name: str(inspect.signature(getattr(JsApi, name))) for name in methods
    }
    assert signatures == {
        "get_meme_tags": "(self, meme_id)",
        "set_meme_tags": "(self, meme_id, tags)",
        "rename_meme": "(self, meme_id: int, new_name: str) -> bool",
        "delete_meme": "(self, meme_id: int) -> bool",
        "delete_memes": "(self, meme_ids: list) -> dict",
        "get_collection_members": "(self, collection_id: int) -> list",
        "set_collection_members": "(self, collection_id: int, meme_ids: list) -> bool",
        "record_meme_use": "(self, meme_id: int) -> bool",
        "remove_from_recent": "(self, meme_id: int) -> bool",
        "clear_recent": "(self) -> bool",
        "import_folder": "(self, make_collection=True) -> dict",
    }


def test_bridge_rename_and_delete_each_project_once(
    bridge,
):
    # 重命名和删除各发布一次 manifest，恢复路径不重复发布。
    container, _, _, api, _ = bridge
    meme_id = _add(container, "one.png")
    project = Mock(wraps=container.build_manifest)
    container.build_manifest = project
    container.catalog._build_manifest = project
    api = JsApi(api._webui, api._catalog, container.settings)
    assert api.rename_meme(meme_id, "renamed")["data"] is True
    assert api.delete_meme(meme_id)["data"] is True
    assert container.db.get_by_id(meme_id) is None
    assert project.call_count == 2


@pytest.mark.parametrize("cls", [JsApi, SettingsApi, WebUI])
def test_bridge_sources_do_not_bypass_library_service(cls):
    # 窗口和 facade 不直接访问数据库或调用 manifest 构建。
    source = inspect.getsource(cls)
    assert not any(
        marker in source
        for marker in (
            "self._db",
            "self._webui._db",
            "self._container.build_manifest",
            "self._webui._container.build_manifest",
        )
    )


def test_settings_delete_all_uses_library_and_projects_once(
    bridge,
):
    # 清空操作经图库服务且仅发布一次 manifest。
    container, _, catalog, _, api = bridge
    meme_id = _add(container, "meme.png")
    project = Mock(wraps=container.build_manifest)
    container.build_manifest = project
    api = SettingsApi(api._webui, container.settings)
    assert api.delete_all_local()["data"] == {"ok": True}
    catalog.delete_all_metadata.assert_called_once()
    assert container.db.get_by_id(meme_id) is None
    assert not (container.config.cache_dir / "meme.png").exists()
    assert project.call_count == 1


def test_bridge_when_original_file_removal_fails_then_metadata_delete_is_skipped(
    bridge, monkeypatch
):
    # journal 换出原图失败时不得删除 DB 行。
    container, _, _, api, _ = bridge
    meme_id = _add(container, "one.png")
    target = container.config.cache_dir / "one.png"
    replace = os.replace

    def deny(source, destination):
        if os.fspath(source) == os.fspath(target):
            raise PermissionError("file locked")
        return replace(source, destination)

    monkeypatch.setattr(os, "replace", deny)
    assert api.delete_meme(meme_id)["status"] == "error"
    assert container.db.get_by_id(meme_id) is not None
    assert target.is_file()


def test_settings_bridge_when_delete_all_runs_then_nested_files_go_before_metadata(
    bridge,
):
    # 根目录和嵌套目录均完成文件换出及元数据删除。
    container, _, _, _, api = bridge
    first = _add(container, "one.png", "group")
    second = _add(container, "two.png")
    assert api.delete_all_local()["data"] == {"ok": True}
    assert container.db.get_by_id(first) is None
    assert container.db.get_by_id(second) is None
    assert not list(container.config.cache_dir.rglob("*.png"))


def test_settings_bridge_when_delete_all_cannot_remove_a_file_then_metadata_survives(
    bridge, monkeypatch
):
    # 文件换出失败时原图和数据库均保留。
    container, _, _, _, api = bridge
    meme_id = _add(container, "one.png", "group")
    target = container.config.cache_dir / "group" / "one.png"
    replace = os.replace

    def deny(source, destination):
        if os.fspath(source) == os.fspath(target):
            raise PermissionError("file locked")
        return replace(source, destination)

    monkeypatch.setattr(os, "replace", deny)
    assert api.delete_all_local()["status"] == "error"
    assert container.db.get_by_id(meme_id) is not None
    assert target.is_file()


def test_bridge_when_two_groups_share_a_filename_then_id_resolution_keeps_the_other(
    bridge,
):
    # 同 basename 的两条记录必须按 ID 解析和删除。
    container, _, _, api, _ = bridge
    left = _add(container, "same.png", "left")
    right = _add(container, "same.png", "right")
    left_result = api.get_meme_path(left)
    assert left_result["status"] == "success", left_result
    assert left_result["data"] == str(container.config.cache_dir / "left" / "same.png")
    assert api.get_meme_path(right)["data"] == str(
        container.config.cache_dir / "right" / "same.png"
    )
    assert api.delete_meme(right)["data"] is True
    assert (container.config.cache_dir / "left" / "same.png").is_file()
    assert not (container.config.cache_dir / "right" / "same.png").exists()
    assert container.db.get_by_id(left) is not None
    assert container.db.get_by_id(right) is None
