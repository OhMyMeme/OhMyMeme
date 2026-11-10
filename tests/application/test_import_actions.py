from contextlib import contextmanager
from unittest.mock import Mock

from ohmymeme.application.imports.desktop import ImportActions
from ohmymeme.presentation.desktop.api.controllers.imports import ImportController


def test_import_files_cancel_and_import_result():
    # 取消时不导入；选择文件后使用同一宿主导入入口。
    do_import = Mock(return_value={"ids": [4, 5], "rejected": 1})
    actions = ImportActions(
        do_import, Mock(), Mock(), Mock(), Mock(), Mock(), {}, Mock()
    )
    picker = Mock(side_effect=[[], ["a.png"]])
    controller = ImportController(actions, picker)
    assert controller.import_memes() == {"ok": False, "cancelled": True}
    do_import.assert_not_called()
    assert controller.import_memes() == {"ok": True, "imported": 2, "rejected": 1}
    do_import.assert_called_once_with(["a.png"])


def test_folder_import_uses_scan_names_and_optional_group(tmp_path):
    # 目录扫描结果交给既有导入服务，入库成功后才添加分组。
    folder = str(tmp_path / "collection")
    do_import = Mock(return_value={"ids": [4], "rejected": 2})
    scan = Mock(return_value=(["a.png"], ["a"]))
    catalog = Mock()
    catalog.add_imported_to_collection.return_value = 7
    actions = ImportActions(
        do_import, scan, catalog, Mock(), Mock(), Mock(), {}, Mock()
    )
    result = actions.folder(folder)
    assert result == {
        "ok": True,
        "imported": 1,
        "rejected": 2,
        "collection_id": 7,
        "collection_name": "collection",
    }
    do_import.assert_called_once_with(["a.png"], ["a"])
    catalog.add_imported_to_collection.assert_called_once_with("collection", [4])


def test_empty_folder_does_not_import():
    # 无可导入图片时没有持久写入。
    do_import = Mock()
    result = ImportActions(
        do_import,
        Mock(return_value=([], [])),
        Mock(),
        Mock(),
        Mock(),
        Mock(),
        {},
        Mock(),
    ).folder("dir")
    assert result == {"ok": False, "error": "文件夹中没有支持的图片"}
    do_import.assert_not_called()


def test_clipboard_image_duplicate_and_success():
    # 图像散列命中时跳过导入；未命中时在上下文内导入并显示名称。
    @contextmanager
    def source():
        yield ["temp.png"], "digest"

    catalog = Mock()
    catalog.has_meme_hash.side_effect = [True, False]
    catalog.get_meme_display_name.return_value = "image"
    importer = Mock(return_value={"ids": [9], "rejected": 0})
    actions = ImportActions(
        importer, Mock(), catalog, source, Mock(), Mock(), {}, Mock()
    )
    assert actions.clipboard() == {"ok": False, "error": "该图片已存在"}
    importer.assert_not_called()
    assert actions.clipboard() == {"ok": True, "id": 9, "name": "image", "rejected": 0}
    importer.assert_called_once_with(["temp.png"], [""])


def test_original_image_local_and_download():
    # 本地不联网；远程只经注入下载器并剥离路径修饰。
    @contextmanager
    def download(url):
        assert url == "https://example.com/a.png?x=1"
        yield "download.png"

    importer = Mock(return_value={"ids": [3]})
    path = Mock(side_effect=["local.png", None])
    online = Mock(return_value={"ok": True})
    actions = ImportActions(
        importer,
        Mock(),
        Mock(),
        Mock(),
        path,
        download,
        {"try_original_image": True},
        online,
    )
    assert actions.original_image("file:///local.png") == {"ok": True, "id": 3}
    online.assert_not_called()
    assert actions.original_image("https://example.com/a.png@large?x=1") == {
        "ok": True,
        "id": 3,
    }
    assert importer.call_args_list == [((["local.png"],),), ((["download.png"],),)]
