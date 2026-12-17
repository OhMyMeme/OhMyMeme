from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.presentation.desktop.api.controllers.library import LibraryController
from ohmymeme.presentation.desktop.api.main_facade import MainBridgeFacade


@pytest.mark.parametrize(
    "method,target,args",
    [
        ("search_memes", "search_memes", ("cat", ["x"], 2, 10, 20)),
        ("count_memes", "count_memes", ("cat", ["x"], 2)),
        ("get_tags", "get_tags", ()),
        ("get_meme_tags", "get_meme_tags", (1,)),
        ("set_meme_tags", "set_meme_tags", (1, ["x"])),
        ("toggle_favorite", "toggle_favorite", (1,)),
        ("is_favorite", "is_favorite", (1,)),
        ("rename_meme", "rename_meme", (1, "name")),
        ("get_collections", "get_collections", ()),
        ("get_child_collections", "get_child_collections", (2,)),
        ("search_collections", "search_collections", ("name",)),
        ("get_collection_members", "get_collection_members", (2,)),
        ("add_to_collection", "add_to_collection", (1, "name")),
        ("add_to_existing_collection", "add_to_existing_collection", (1, 2)),
        ("set_collection_members", "set_collection_members", (2, [1])),
        ("set_collection_members_new", "create_collection_members", ("name", [1])),
        ("reorder_memes", "reorder_memes", ([1, 2],)),
        ("reorder_collections", "reorder_collections", ([2, 3],)),
        ("reorder_collection_members", "reorder_collection_members", (2, [1])),
        ("delete_collection", "delete_collection", (2,)),
        ("rename_collection", "rename_collection", (2, "name")),
        ("create_subcollection", "create_subcollection", ("name", 2)),
        ("record_meme_use", "record_meme_use", (1,)),
        ("remove_from_recent", "remove_from_recent", (1,)),
        ("clear_recent", "clear_recent", ()),
        ("remove_from_collection", "remove_from_collection", (1, 2)),
    ],
)
def test_controller_calls_catalog(method, target, args):
    # 每个控制器入口调用明确的应用用例，不经 legacy。
    catalog = Mock()
    result = object()
    getattr(catalog, target).return_value = result
    controller = LibraryController(catalog, "#000000")
    assert getattr(controller, method)(*args) is result
    getattr(catalog, target).assert_called_once_with(*args)


@pytest.mark.parametrize("fail", [False, True])
def test_collection_progress_is_scoped_to_active_batch(fail):
    # 处理中可查进度，重复提交不覆盖现场，成功与异常都会清空进度。
    catalog = Mock()
    controller = LibraryController(catalog, "black")

    def submit(ids, target, *, progress):
        # 在同批写入结束前检查并发读取和重复提交。
        assert (ids, target) == ([1, 2], 3)
        assert controller.collection_add_progress()["stage"] == "preparing"
        progress("moving", 1, 2)
        assert controller.batch_add_to_collection([4], 5) is False
        assert controller.collection_add_progress() == {
            "collection_id": 3,
            "stage": "moving",
            "done": 1,
            "total": 2,
        }
        if fail:
            raise OSError("fixture")
        return 2

    catalog.batch_add_to_collection.side_effect = submit
    if fail:
        with pytest.raises(OSError):
            controller.batch_add_to_collection([1, 2], 3)
    else:
        assert controller.batch_add_to_collection([1, 2], 3) == 2
    assert controller.collection_add_progress() == {}


def test_move_and_copy_share_one_progress_slot():
    # 移动时不能同时复制，新一轮复制不继承上次移动的来源。
    catalog = Mock()
    controller = LibraryController(catalog, "black")

    def move(ids, source, target, *, progress):
        # 检查参数顺序、共享进度和互斥。
        assert (ids, source, target) == ([8], 3, 4)
        progress("moving", 1, 1)
        assert controller.collection_add_progress()["collection_id"] == 4
        assert controller.batch_add_to_collection([8], 5) is False
        return 1

    catalog.batch_move_to_collection.side_effect = move
    assert controller.batch_move_to_collection([8], -2, 4) is False
    assert controller.batch_move_to_collection([8], 3, 4) == 1
    assert controller.collection_add_progress() == {}
    catalog.batch_add_to_collection.assert_not_called()
    catalog.batch_add_to_collection.return_value = 1
    assert controller.batch_add_to_collection([8], 5) == 1


def test_init_projection_and_default_query_arguments():
    # 启动颜色由装配注入，默认分页与原协议一致。
    catalog = Mock()
    controller = LibraryController(catalog, "black")
    controller.get_init_data()
    controller.search_memes()
    controller.count_memes()
    controller.search_collections()
    catalog.get_init_data.assert_called_once_with("black")
    catalog.search_memes.assert_called_once_with("", None, None, 0, 200)
    catalog.count_memes.assert_called_once_with("", None, None)
    catalog.search_collections.assert_called_once_with("")


def test_gallery_preferences_restart_without_session_filters(tmp_path):
    # 保存的排序由首屏查询直接使用，禁止持久化临时筛选。
    from ohmymeme.adapters.config_store import Config

    path = tmp_path / "config.json"
    catalog = Mock()
    catalog.get_init_data.return_value = {"memes": []}
    options = {
        "mode": "size", "direction": "asc",
        "priorities": [
            {"field": field, "value": True, "enabled": field == "animated"}
            for field in ("favorite", "animated", "grouped", "tagged")
        ],
    }
    controller = LibraryController(catalog, "black", Config(path))
    assert controller.save_gallery_sort(options)
    with pytest.raises(ValueError):
        controller.save_gallery_sort({**options, "filters": {"animated": True}})
    restored = LibraryController(catalog, "black", Config(path))
    assert restored.get_init_data()["gallery_sort"] == options
    catalog.get_init_data.assert_called_once_with("black", options=options)


def test_facade_binds_controller_and_maps_exception_to_envelope():
    # 控制器异常由 facade 统一转换，不泄漏异常内容。
    catalog = Mock()
    catalog.get_tags.return_value = ["tag"]
    webui = SimpleNamespace(
        _cfg={},
        _container=SimpleNamespace(
            sync=None, create_media_controller=Mock(), create_import_controller=Mock(),
            create_settings_controller=Mock(),
            create_sync_controller=Mock(),
            create_system_controller=Mock(),
            create_window_controller=Mock(),
        ),
        schedule_hide=Mock(),
    )
    facade = MainBridgeFacade(webui, catalog, Mock())
    assert facade._bindings["get_tags"].__self__ is facade._library
    assert facade.get_tags() == {
        "ok": True, "status": "success", "data": ["tag"], "failures": []
    }
    catalog.get_tags.side_effect = RuntimeError("sensitive")
    result = facade.get_tags()
    assert result["status"] == "error"
    assert result["error"]["code"] == "internal_error"
    assert "sensitive" not in str(result)
