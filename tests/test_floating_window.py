from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.adapters.config_store import Config
from ohmymeme.presentation.desktop import floating_window as picker


@pytest.fixture
def panel(monkeypatch):
    # 模拟原生窗体、剪贴板和前台焦点，禁止真实桌面调用。
    monkeypatch.setattr(picker, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(picker, "FloatingLayout", Mock())
    monkeypatch.setattr(picker, "FloatingFocus", Mock())
    owner = Mock(_cfg={"floating_action": "paste", "password": "private"})
    owner._api._media.copy_meme.return_value = {"ok": True}
    owner._api._media.get_meme_path.return_value = "example.gif"
    owner._library.picker_groups.return_value = []
    floating = picker.FloatingWindow(owner)
    floating._create = Mock()
    floating.layout.outside.return_value = False
    floating.focus.deliver.return_value = True
    floating.toggle()
    try:
        yield floating, picker.FloatingApi(floating)
    finally:
        floating.stop()


def test_toggle_reuses_window_revokes_old_actions_and_never_hides_main(panel):
    # 两次呼出共享窗口，旧回执不能操作新会话。
    floating, api = panel
    first = api.floating_init()
    assert "password" not in first["settings"]
    floating.focus.show.assert_called_once_with(floating.window, topmost=True)
    floating.toggle()
    assert not api.floating_init()["visible"]
    floating.cfg["floating_topmost"] = False
    floating.toggle()
    floating.focus.show.assert_called_with(floating.window, topmost=False)
    assert api.floating_action(first["session"], "send", 1) == "failed"
    assert api.floating_action(floating.session, "default", 1) == "ok"
    floating.focus.deliver.assert_called_once_with(
        floating.window, send=False, keep=False, wait_ctrl=False
    )
    floating._create.assert_called_once()
    floating.owner._window.hide.assert_not_called()
    floating.owner._window.show.assert_not_called()
    assert not floating.visible


def test_pinned_delivery_and_manual_dismiss(panel):
    # 图钉保留原目标，外部点击和成功使用均不自动收起。
    floating, api = panel
    session = floating.session
    assert api.floating_action(session, "pin", 0, 1) == "ok"
    floating._hide(session, automatic=True)
    for meme in (1, 2):
        assert api.floating_action(session, "send", meme, 1) == "ok"
    assert floating.visible and floating.focus.deliver.call_count == 2
    floating.focus.deliver.assert_called_with(
        floating.window, send=True, keep=True, wait_ctrl=True
    )
    assert api.floating_action(session, "hide") == "ok"
    assert not floating.visible


def test_late_copy_cannot_send_to_a_new_session(panel):
    # 转码期间收起并重新呼出，已写剪贴板但不能向新目标发键。
    floating, api = panel

    def copy(_meme):
        floating.toggle()
        floating.toggle()
        return {"ok": True}

    floating.owner._api._media.copy_meme.side_effect = copy
    assert api.floating_action(floating.session, "send", 42) == "copied"
    floating.focus.deliver.assert_not_called()
    assert floating.visible


def test_failed_delivery_preserves_panel_and_distinguishes_partial_success(panel):
    # 焦点失效和回车失败都不重试或收起。
    floating, api = panel
    floating.focus.deliver.side_effect = [False, "pasted"]
    assert api.floating_action(floating.session, "paste", 1) == "copied"
    assert api.floating_action(floating.session, "send", 1) == "pasted"
    floating.owner._api._media.copy_meme.return_value = {"ok": False}
    assert api.floating_action(floating.session, "send", 1) == "failed"
    assert floating.visible and floating.focus.deliver.call_count == 2


def test_drag_uses_source_window_and_only_hides_on_success(panel):
    # 取消拖放不写入剪贴板，也不关闭面板。
    floating, api = panel
    drag = floating.owner._container.drag_from_window
    drag.side_effect = [False, True]
    assert api.floating_action(floating.session, "drag", 3) == "failed"
    assert floating.visible
    assert api.floating_action(floating.session, "drag", 3) == "ok"
    assert drag.call_args.args[:2] == ("example.gif", floating.window)
    assert not drag.call_args.args[2]()
    floating.owner._api._media.copy_meme.assert_not_called()
    assert not floating.visible


def test_shutdown_releases_resources_even_if_hide_fails(panel):
    # 窗体已失效也必须排空预览与原生窗口。
    floating, _ = panel
    window = floating.window
    window.hide.side_effect = RuntimeError("disposed")
    floating.stop()
    floating.layout.stop.assert_called_once()
    window.destroy.assert_called_once()


def test_recent_query_filters_and_limits_projection(panel):
    # 最近使用带关键词查询也需要显式传入图库选项。
    floating, api = panel
    catalog = floating.owner._library
    catalog.search_memes.return_value = [
        dict(id=5, filename="5.png", name="猫", favorited=True, is_animated=False)
    ]
    catalog.count_memes.return_value = 1
    result = api.floating_search("猫", -3, 0, 100)
    catalog.search_memes.assert_called_once_with("猫", [], -3, 0, 100, options={})
    assert result["total"] == 1 and result["items"][0]["original_name"] == "猫"
    with pytest.raises(ValueError):
        api.floating_search("", None, 0, 1000000)
    assert api.floating_action(True, "send", 1) == "failed"
    assert api.floating_action(floating.session, "delete_meme", 1) == "failed"


def test_group_preferences_and_geometry_survive_a_new_local_port(panel, tmp_path):
    # 重启更换 HTTP 端口后仍按图库配置恢复，旧窗口不得覆盖新分组。
    floating, api = panel
    path = tmp_path / "config.json"
    floating.cfg = Config(path, tmp_path)
    session = floating.session
    counts = {str(cid): cid for cid in range(1, 11)}
    counts[str(2**53 - 1)] = 2**53 - 1
    assert api.floating_save_groups(session, [4, 7], counts, 7)
    assert not api.floating_save_groups(session, [True], {}, None)
    assert not api.floating_save_groups(session, [], {}, True)
    bounds = dict(
        floating_x=-800, floating_y=50, floating_width=540, floating_height=410
    )
    floating.cfg.save_patch(bounds)
    floating.cfg = Config(path, tmp_path)
    assert api.floating_init()["group_state"] == {
        "fixed": [4, 7],
        "counts": counts,
        "last": 7,
    }
    assert all(floating.cfg.get(key) == value for key, value in bounds.items())
    assert "floating_groups" not in floating.cfg.to_dict()


@pytest.mark.parametrize(
    "recorded_last", [{}, {"last": None}, {"last": -2}, {"last": 7}]
)
def test_old_group_preferences_keep_fixed_and_explicit_last(panel, recorded_last):
    floating, api = panel
    assert api.floating_init()["group_state"] == {"fixed": [], "counts": {}}
    floating.cfg["floating_groups"] = {"fixed": [4, 7], "recent": [7], **recorded_last}
    assert api.floating_init()["group_state"] == {
        "fixed": [4, 7],
        "counts": {},
        **recorded_last,
    }


@pytest.mark.parametrize(
    "counts",
    [
        [],
        {1: 1},
        {"": 1},
        {"0": 1},
        {"01": 1},
        {"-2": 1},
        {"１": 1},
        {str(2**53): 1},
        {"1": 0},
        {"1": -1},
        {"1": True},
        {"1": 1.0},
        {"1": 2**53},
    ],
)
def test_group_preferences_reject_invalid_count_maps(panel, counts):
    floating, api = panel
    assert not api.floating_save_groups(floating.session, [], counts, None)
    assert "floating_groups" not in floating.cfg


def test_group_preferences_can_save_after_successful_auto_hide(panel, tmp_path):
    floating, api = panel
    floating.cfg = Config(tmp_path / "config.json", tmp_path)
    session = floating.session
    assert api.floating_action(session, "copy", 1) == "ok"
    assert not floating.visible
    assert api.floating_save_groups(session, [4], {"4": 1}, 4)

    floating.toggle()
    assert not api.floating_save_groups(session, [], {}, None)
    floating.stop()
    assert not api.floating_save_groups(floating.session, [], {}, None)
    assert floating.cfg.get("floating_groups") == {
        "fixed": [4],
        "counts": {"4": 1},
        "last": 4,
    }
