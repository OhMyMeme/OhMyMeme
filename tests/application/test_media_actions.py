from unittest.mock import Mock

import pytest

from ohmymeme.application.library.media import MediaActions


@pytest.mark.parametrize("mode", [1, 2, 3])
def test_copy_converts_then_records_and_hides(mode):
    # 各转换模式均应先复制，成功后才产生使用记录及隐藏。
    events = []
    catalog = Mock()
    catalog.get_meme_filename.return_value = "image.png"
    catalog.record_meme_use.side_effect = lambda mid: events.append(("recent", mid))
    converter = Mock(return_value="converted")
    actions = MediaActions(
        catalog,
        {"copy_resize_mode": mode, "copy_resize_max": 300},
        lambda name, mid: "original",
        {mode: converter},
        lambda path: events.append(("copy", path)) or True,
        lambda path: False,
        lambda: events.append(("hide",)),
    )
    assert actions.copy(4) == {"ok": True, "status": "copied"}
    converter.assert_called_once_with("original", 300)
    assert events == [("copy", "converted"), ("recent", 4), ("hide",)]


def test_copy_failure_and_conversion_fallback():
    # 转换失败回退原图；剪贴板失败不记录、不隐藏。
    catalog = Mock()
    catalog.get_meme_filename.return_value = "image.png"
    clipboard, hide = Mock(return_value=False), Mock()
    actions = MediaActions(
        catalog,
        {},
        lambda *args: "original",
        {1: lambda *args: None},
        clipboard,
        Mock(),
        hide,
    )
    assert actions.copy(1) == {"ok": False, "status": "copy_failed"}
    clipboard.assert_called_once_with("original")
    catalog.record_meme_use.assert_not_called()
    hide.assert_not_called()


def test_drag_missing_cancel_failure_and_success():
    # 不存在、取消或平台异常均不隐藏；成功只隐藏一次。
    catalog = Mock()
    catalog.get_meme_filename.return_value = "image.png"
    drag, hide = Mock(), Mock()
    actions = MediaActions(catalog, {}, lambda *args: "path", {}, Mock(), drag, hide)
    drag.side_effect = [False, RuntimeError(), True]
    assert not actions.start_drag(1)
    assert not actions.start_drag(1)
    assert actions.start_drag(1)
    hide.assert_called_once_with()
    catalog.get_meme_filename.return_value = None
    assert not actions.start_drag(2)
    assert drag.call_count == 3


def test_copy_without_recent_record():
    # 禁用最近使用仅影响记录，不影响成功复制和隐藏。
    catalog = Mock()
    catalog.get_meme_filename.return_value = "image.png"
    hide = Mock()
    actions = MediaActions(
        catalog,
        {"copy_resize_mode": 0, "record_recent_use": False},
        lambda *args: "path",
        {},
        Mock(return_value=True),
        Mock(),
        hide,
    )
    assert actions.copy(1)["ok"]
    catalog.record_meme_use.assert_not_called()
    hide.assert_called_once_with()
