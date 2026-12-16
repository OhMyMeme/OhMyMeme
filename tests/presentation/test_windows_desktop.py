import ctypes
import sys
import threading
from enum import Enum
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.adapters.config_store import Config
from ohmymeme.adapters.platform import system
from ohmymeme.presentation.desktop import window_manager
from ohmymeme.presentation.desktop.api import pywebview_adapter
from ohmymeme.presentation.desktop.api import windows_file_dialog as native_dialog


@pytest.mark.parametrize(
    "active,error,expected",
    [(True, 0, []), (False, 0, [-4]), (False, 5, [-4]), (False, 87, [-4, -3])],
)
def test_windows_dpi_respects_manifest_and_process_lock(
    monkeypatch, active, error, expected
):
    # 已锁定的进程不可再次降级，旧系统仅在参数不受支持时回退。
    configure = Mock(side_effect=[not error, True])
    user32 = SimpleNamespace(
        GetThreadDpiAwarenessContext=Mock(return_value=0x100000001),
        AreDpiAwarenessContextsEqual=Mock(return_value=active),
        SetProcessDpiAwarenessContext=configure,
    )
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_args, **_kw: user32, raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: error, raising=False)
    system.configure_windows_dpi()
    assert [call.args[0] for call in configure.call_args_list] == expected


@pytest.mark.parametrize(
    "position,work_areas,dpi,renderer,expected",
    [
        (
            (-1200, 30),
            [(-1920, 0, 0, 1040), (0, 0, 1920, 1040)],
            96,
            "edgechromium",
            True,
        ),
        ((-1200, 30), [(0, 0, 1920, 1040)], 96, "edgechromium", False),
        ((200, -800), [(0, -1080, 1920, 0)], 96, "edgechromium", True),
        ((-240, 30), [(0, 0, 1920, 1040)], 96, "edgechromium", True),
        ((-241, 30), [(0, 0, 1920, 1040)], 96, "edgechromium", False),
        ((100, -40), [(0, 0, 1920, 1040)], 96, "edgechromium", False),
        ((100, 1040), [(0, 0, 1920, 1040)], 96, "edgechromium", False),
        ((-1000, 30), [(-1920, 0, -1280, 1040)], 144, "edgechromium", True),
        ((-1000, 30), [(-1920, 0, -1280, 1040)], 144, "mshtml", False),
        ((100, 30), [], 96, "edgechromium", False),
    ],
)
def test_saved_titlebar_requires_usable_work_area(
    monkeypatch, position, work_areas, dpi, renderer, expected
):
    from ctypes import wintypes

    first_monitor = 0x200000001

    def read_work_area(handle, info):
        info._obj.rcWork = wintypes.RECT(*work_areas[handle - first_monitor])
        return True

    def enumerate_monitors(_dc, _clip, callback, data):
        for index in range(len(work_areas)):
            assert callback(first_monitor + index, None, None, data)
        return bool(work_areas)

    user32 = SimpleNamespace(
        SetThreadDpiAwarenessContext=Mock(),
        GetDpiForSystem=Mock(return_value=dpi),
        GetMonitorInfoW=Mock(side_effect=read_work_area),
        EnumDisplayMonitors=Mock(side_effect=enumerate_monitors),
    )
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_args, **_kw: user32, raising=False)
    monkeypatch.setattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE, raising=False)

    usable = window_manager._windows_position_is_usable(*position, 304, 175, renderer)

    assert usable is expected
    user32.SetThreadDpiAwarenessContext.assert_not_called()
    if position == (-241, 30):
        monkeypatch.setattr(window_manager, "_monitor_dpi_scale", lambda *_: 1.5)
        assert window_manager._windows_position_is_usable(*position, 304, 175, renderer)


@pytest.mark.parametrize(
    "fitted,minimized,position",
    [
        (True, False, (-1512, 90)),
        (False, False, (-1200, 90)),
        (True, True, (-1200, 90)),
    ],
)
def test_hotkey_uses_target_dpi_for_fit_and_current_dpi_for_move(
    monkeypatch, fitted, minimized, position
):
    hwnd = 0x100000001
    monitor = 0x100000002

    def read_cursor(cursor):
        cursor._obj.x, cursor._obj.y = -100, 90
        return True

    def read_monitor(handle, info):
        assert handle == monitor
        work = info._obj.rcWork
        work.left, work.top, work.right, work.bottom = -1920, 0, 0, 1040
        return True

    def read_rect(handle, rect):
        assert handle == hwnd
        rect._obj.right, rect._obj.bottom = 1260, 775
        return True

    def read_monitor_dpi(handle, mode, x, y):
        assert handle == monitor and mode == 0
        x._obj.value = y._obj.value = 144
        return 0

    user32 = SimpleNamespace(
        GetCursorPos=Mock(side_effect=read_cursor),
        MonitorFromPoint=Mock(return_value=monitor),
        GetMonitorInfoW=Mock(side_effect=read_monitor),
        GetDpiForWindow=Mock(return_value=120),
        GetWindowRect=Mock(side_effect=read_rect),
        IsIconic=Mock(return_value=minimized),
    )
    shcore = SimpleNamespace(GetDpiForMonitor=Mock(side_effect=read_monitor_dpi))
    libraries = {"user32": user32, "shcore": shcore}
    monkeypatch.setattr(
        ctypes, "WinDLL", lambda name, **_: libraries[name], raising=False
    )
    monkeypatch.setattr(window_manager.platform, "system", lambda: "Windows")
    ui = window_manager.WebUI.__new__(window_manager.WebUI)
    ui._cfg = {"window_width": 800, "window_height": 500}
    ui._window = SimpleNamespace(
        native=SimpleNamespace(Handle=SimpleNamespace(ToInt64=lambda: hwnd)),
        width=50,
        height=50,
    )
    ui._fitted_main_window = ui._window if fitted else None

    assert ui._get_hotkey_window_position() == (position[0] / 1.25, position[1] / 1.25)
    user32.GetDpiForWindow.assert_called_once_with(hwnd)
    assert user32.GetWindowRect.called is (fitted and not minimized)


class _Shown:
    def __init__(self, shown=False):
        self.callback = None
        self.shown = shown

    def __iadd__(self, callback):
        self.callback = callback
        return self

    def is_set(self):
        return self.shown


@pytest.mark.parametrize("handled", [False, True])
def test_monitor_change_preserves_native_resize(monkeypatch, handled):
    # 模拟两种 WinForms 版本对同一次换屏的处理。
    from collections import namedtuple

    size = namedtuple("Size", "Width Height")
    pending = []
    monkeypatch.setitem(sys.modules, "System", SimpleNamespace(Action=lambda fn: fn))
    monkeypatch.setitem(sys.modules, "System.Drawing", SimpleNamespace(Size=size))
    native = SimpleNamespace(
        _scale=1.0,
        Size=size(960, 640),
        Move=_Shown(),
        Resize=_Shown(),
        DpiChanged=_Shown(),
        BeginInvoke=pending.append,
        IsDisposed=False,
        Disposing=False,
        IsHandleCreated=True,
        WindowState="Normal",
    )
    pywebview_adapter._bind_monitor_scale(native)
    native._scale = 1.5
    native.DpiChanged.callback(native, None)
    if handled:
        native.Size = size(1441, 960)
        native.Resize.callback(native, None)
    native.Move.callback(native, None)
    assert len(pending) == 1
    pending.pop()()
    assert native.Size == size(1441 if handled else 1440, 960)
    assert native.MinimumSize == size(300, 150)

    # 在上一次回调执行前再次换屏，尺寸仍以已应用的 150% 为基准。
    for scale in (1.25, 2.0):
        native._scale = scale
        native.Move.callback(native, None)
    for callback in pending:
        callback()
    assert native.Size == size(1921 if handled else 1920, 1280)
    assert native.MinimumSize == size(400, 200)


@pytest.fixture
def window_ui(monkeypatch):
    monkeypatch.setattr(
        window_manager.WebUI, "_find_free_port", staticmethod(lambda: 1234)
    )
    monkeypatch.setattr(window_manager, "JsApi", Mock())
    monkeypatch.setattr(window_manager, "SettingsApi", Mock())
    monkeypatch.setattr(pywebview_adapter, "system", lambda: "Windows")
    container = SimpleNamespace(
        config={"hotkey_show_at_mouse": True},
        catalog=None,
        settings=None,
        resource_locator=SimpleNamespace(webui_dir=None, resources_dir=None),
        assets=SimpleNamespace(resolve=None, locate=None),
        decode_desktop_stego=None,
    )
    ui = window_manager.WebUI(container, silent_start=True)
    ui._window = Mock(
        native=SimpleNamespace(WindowState="Normal"),
        events=SimpleNamespace(shown=_Shown(True)),
    )
    ui._pywebview.focus_main_search = Mock()
    return ui


def test_main_size_fit_defers_silent_start_and_runs_once():
    ui = window_manager.WebUI.__new__(window_manager.WebUI)
    window = Mock(events=SimpleNamespace(shown=_Shown(shown=True)))
    ui._window = window
    ui._fitted_main_window = None
    ui._visible = False
    fit = ui._bind_windows_size_fit(window, (960, 640))
    window.events.shown.callback()
    window.resize.assert_not_called()

    ui._visible = True
    fit()
    window.events.shown.callback()

    window.resize.assert_called_once_with(960, 640)
    assert ui._fitted_main_window is window


def test_main_size_fit_handles_late_subscription_and_replaced_window():
    ui = window_manager.WebUI.__new__(window_manager.WebUI)
    ui._visible = True
    first = Mock(events=SimpleNamespace(shown=_Shown()))
    ui._window = first
    ui._bind_windows_size_fit(first, (800, 500))

    second = Mock(events=SimpleNamespace(shown=_Shown(shown=True)))
    second.resize.side_effect = [RuntimeError("not ready"), None]
    ui._window = second
    ui._bind_windows_size_fit(second, (810, 510))
    second.events.shown.callback()
    first.events.shown.callback()

    first.resize.assert_not_called()
    assert second.resize.call_count == 2
    second.resize.assert_called_with(810, 510)
    assert ui._fitted_main_window is second


def test_main_window_size_persistence(tmp_path, monkeypatch, window_ui):
    monkeypatch.setattr(window_manager.platform, "system", lambda: "Windows")
    path = tmp_path / "config.json"
    path.write_text(
        '{"version":"0.5.0","window_width":800,"window_height":500,'
        '"settings_window_width":750,"settings_window_height":570}',
        encoding="utf-8",
    )
    ui = window_ui
    ui._cfg = Config(path)
    main = Mock(
        x=-1200,
        y=30,
        width=784,
        height=461,
        native=SimpleNamespace(WindowState="Normal"),
    )
    ui._window = main
    assert ui._configured_window_size() == (800, 500)

    ui._save_window_position()
    config = Config(path)
    assert (config.window_width, config.window_height) == (800, 500)
    assert (config.window_x, config.window_y) == (-1200, 30)
    assert "settings_window_width" not in path.read_text(encoding="utf-8")
    assert "window_width" not in config.to_dict()
    main.resize.assert_not_called()

    main.width, main.height = 240, 175
    ui._fitted_main_window = main
    ui._save_window_position()
    config = Config(path)
    assert (config.window_width, config.window_height) == (240, 175)
    assert ui._configured_window_size() == (240, 175)

    main.native.WindowState = "Minimized"
    main.x, main.y, main.width, main.height = -32000, -32000, 650, 480
    ui._save_window_position()
    config = Config(path)
    assert (config.window_x, config.window_width) == (-1200, 240)

    main.native.WindowState = "Normal"
    main.x, main.y, main.width, main.height = -900, 40, 890, 585
    ui._save_window_position()
    assert Config(path).window_x == -900


def test_saved_windows_size_round_trips_fractional_dpi(tmp_path, monkeypatch, window_ui):
    monkeypatch.setattr(window_manager.platform, "system", lambda: "Windows")
    user32 = SimpleNamespace(GetDpiForWindow=Mock(return_value=120))
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_args, **_kw: user32, raising=False)
    native = SimpleNamespace(
        Handle=SimpleNamespace(ToInt64=lambda: 1), Width=1001, Height=626
    )
    window = SimpleNamespace(x=10, y=20, width=800, height=500, native=native)
    ui = window_ui
    path = tmp_path / "config.json"
    ui._cfg = Config(path)
    ui._window = ui._fitted_main_window = window

    ui._save_window_position()

    config = Config(path)
    assert (config.window_width, config.window_height) == (801, 501)


def test_monitor_position_saved_in_startup_units(monkeypatch, window_ui):
    # 150% 副屏的负坐标需要按 125% 系统比例传给下次建窗。
    monkeypatch.setattr(window_manager.platform, "system", lambda: "Windows")
    user32 = SimpleNamespace(GetDpiForSystem=Mock(return_value=120))
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_args, **_kw: user32, raising=False)
    window = window_ui._window
    window.x, window.y = -1000, 60
    window.native.Left, window.native.Top = -1500, 90
    window.gui = SimpleNamespace(renderer="edgechromium")
    assert window_ui._position_for_save(window) == (-1200, 72)


def test_mshtml_preserves_physical_geometry(monkeypatch, window_ui):
    # 旧后端直接用物理尺寸建窗，反复保存不得再除以副屏 DPI。
    monkeypatch.setattr(window_manager.platform, "system", lambda: "Windows")
    user32 = SimpleNamespace(GetDpiForWindow=Mock(return_value=144))
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_args, **_kw: user32, raising=False)
    window = window_ui._fitted_main_window = window_ui._window
    window.gui = SimpleNamespace(renderer="mshtml")
    window.width, window.height = 960, 640
    window.x, window.y = -1500, 90
    window.native.Width, window.native.Height = 960, 640
    window.native.Handle = SimpleNamespace(ToInt64=lambda: 1)
    assert window_ui._window_size_for_save(window) == (960, 640)
    assert window_ui._position_for_save(window) == (-1500, 90)
    user32.GetDpiForWindow.assert_not_called()


def test_open_settings_dispatches_to_main_page(window_ui):
    window = window_ui._window
    assert window_ui.open_settings() is True
    window.evaluate_js.assert_called_once_with("window.openSettingsPanel?.()")
    window_ui._closing_window = True
    assert window_ui.open_settings() is False
    window.evaluate_js.assert_called_once()


def test_project_link_uses_fixed_repository_url(monkeypatch, window_ui):
    open_url = Mock(return_value=True)
    monkeypatch.setattr(pywebview_adapter.webbrowser, "open", open_url)
    assert window_ui._pywebview.open_project_page() is True
    open_url.assert_called_once_with("https://github.com/OhMyMeme/OhMyMeme")


def test_install_dialog_cancellation_and_fallback(monkeypatch, window_ui):
    # 用户取消时不能触发二次授权，系统回退应保留未知权限与精确时间。
    adapter = window_ui._pywebview
    adapter.confirm = Mock(return_value=True)
    monkeypatch.setattr(pywebview_adapter, "system", lambda: "Windows")
    native = Mock(side_effect=[False, RuntimeError("unavailable")])
    monkeypatch.setattr(pywebview_adapter, "windows_permission_dialog", native)
    monkeypatch.setattr(window_ui._window, "native", object(), raising=False)
    request = {
        "plugin_id": "third.party",
        "name": "工具",
        "version": "1.0.0",
        "upgrading": True,
        "permissions": {
            "ui": ["dialog"],
            "library": ["write"],
            "background": {"tasks": 1, "runtime_seconds": 3600},
            "other": ["future"],
        },
    }
    assert window_ui._extension_dialog("confirm_install", request) == {
        "approved": False
    }
    adapter.confirm.assert_not_called()
    with pytest.raises(RuntimeError, match="dialog_unavailable"):
        adapter.confirm_install(request)
    adapter.confirm.assert_not_called()
    monkeypatch.setattr(pywebview_adapter, "system", lambda: "Linux")
    assert adapter.confirm_install(request) is True
    message = adapter.confirm.call_args.args[2]
    for item in (
        "升级 工具",
        "third.party",
        "1.0.0",
        "显示对话框",
        "写入图库",
        "1 个任务",
        "1 小时",
        "other",
        "future",
    ):
        assert item in message


def test_extension_dialog_always_uses_main_window(window_ui):
    adapter = window_ui._pywebview
    adapter.confirm = Mock(return_value=True)
    adapter.file_dialog = Mock(return_value=("selected.png",))
    assert window_ui._extension_dialog("confirm", {"message": "message"}) == {
        "approved": True
    }
    assert window_ui._extension_dialog(
        "select", {"kind": "file", "filters": ["图片 (*.png)"]}
    ) == {"selected_paths": ["selected.png"]}
    adapter.confirm.assert_called_once_with("main", "确认", "message")
    adapter.file_dialog.assert_called_once_with(
        "main",
        "open",
        allow_multiple=False,
        file_types=("图片 (*.png)",),
        save_filename=None,
    )


def test_resize_main_window_clamps_dimensions_and_reports_failure(window_ui):
    window = window_ui._window
    adapter = window_ui._pywebview
    assert adapter.resize_main_window(30, 700) is True
    assert adapter.resize_main_window(900, 20) is True
    assert [call.args for call in window.resize.call_args_list] == [(200, 700), (900, 100)]
    window.resize.side_effect = RuntimeError
    assert adapter.resize_main_window(960, 640) is False


def test_linux_resize_dispatches_bottom_right_edge_and_reports_failure(
    monkeypatch, window_ui
):
    adapter = window_ui._pywebview
    begin = Mock()
    window_ui._window.native.begin_resize_drag = begin
    edge = object()
    glib = SimpleNamespace(
        MainContext=SimpleNamespace(
            default=lambda: SimpleNamespace(is_owner=lambda: False)
        ),
        idle_add=Mock(side_effect=lambda callback: callback()),
    )
    repository = SimpleNamespace(
        GLib=glib,
        Gdk=SimpleNamespace(WindowEdge=SimpleNamespace(SOUTH_EAST=edge), CURRENT_TIME=0),
    )
    monkeypatch.setitem(sys.modules, "gi", SimpleNamespace(repository=repository))
    monkeypatch.setitem(sys.modules, "gi.repository", repository)
    assert adapter.start_window_resize(1, -20, 300) is False
    monkeypatch.setattr(pywebview_adapter, "system", lambda: "Linux")
    assert adapter.start_window_resize(2, -20, 300) is False
    glib.idle_add.assert_not_called()
    assert adapter.start_window_resize(1, -20, 300) is True
    begin.assert_called_once_with(edge, 1, -20, 300, 0)
    begin.side_effect = RuntimeError
    assert adapter.start_window_resize(1, -20, 300) is False


def test_hotkey_placement_is_discarded_after_another_visibility_change(
    monkeypatch, window_ui
):
    def placement():
        window_ui.hide()
        return (20, 30)

    monkeypatch.setattr(window_ui, "_get_hotkey_window_position", placement)
    window_ui.toggle_hotkey_safe()

    window_ui._window.move.assert_not_called()
    window_ui._window.show.assert_not_called()


def test_hotkey_restores_minimized_window_before_moving(monkeypatch, window_ui):
    ui = window_ui
    ui._window.native.WindowState = "Minimized"
    ui._window.restore.side_effect = lambda: setattr(
        ui._window.native, "WindowState", "Normal"
    )
    monkeypatch.setattr(ui, "_get_hotkey_window_position", lambda: (20, 30))

    ui.toggle_hotkey_safe()

    assert [call[0] for call in ui._window.method_calls] == [
        "restore",
        "move",
        "show",
        "focus",
    ]
    ui._pywebview.focus_main_search.assert_called_once()
    assert ui._hotkey_session


def test_toggle_consumer_waits_for_native_and_coalesces_mixed_requests(
    monkeypatch, window_ui
):
    ui = window_ui
    window = ui._window
    window.native = None
    window.events.shown.shown = False
    entered_show = threading.Event()
    finish_show = threading.Event()
    hidden = threading.Event()
    worker_ids = []

    def show():
        worker_ids.append(threading.get_ident())
        entered_show.set()
        assert finish_show.wait(2)

    def hide():
        worker_ids.append(threading.get_ident())
        hidden.set()

    window.show.side_effect = show
    window.hide.side_effect = hide
    placement = Mock(return_value=(20, 30))
    monkeypatch.setattr(ui, "_get_hotkey_window_position", placement)
    ui.request_hotkey_toggle()
    worker = ui._start_toggle_consumer()
    try:
        assert not entered_show.wait(0.1)
        with ui._toggle_ready:
            window.native = object()
            window.events.shown.shown = True
            ui._toggle_ready.notify()
        assert entered_show.wait(2)

        ui.request_tray_toggle()
        for _ in range(20):
            ui.request_hotkey_toggle()
            ui.request_tray_toggle()
        assert ui._pending_toggle == (window, None)
        finish_show.set()
        assert hidden.wait(2)
        with ui._visibility_lock:
            assert not ui.is_visible
            assert not ui._hotkey_session
            assert ui._pending_toggle is None
        assert worker_ids == [worker.ident, worker.ident]
        assert worker.ident != threading.get_ident()
        placement.assert_called_once()
        window.show.assert_called_once()
        window.hide.assert_called_once()
    finally:
        finish_show.set()
        ui._close_window_dispatch()
        worker.join(2)
    assert not worker.is_alive()


def test_explicit_hide_invalidates_unready_toggle(window_ui):
    ui = window_ui
    window = ui._window
    window.native = None
    ui.request_hotkey_toggle()
    ui.hide()
    assert ui._pending_toggle is None
    assert not ui.is_visible
    window.show.assert_not_called()


def test_modal_discards_queued_hotkeys_and_keeps_tray_available(window_ui):
    # 弹窗打开时撤销旧请求，关闭后不重放。
    ui = window_ui
    ui.request_hotkey_toggle()
    assert ui._pending_toggle is not None
    ui._pywebview.set_modal_open(True)
    ui.request_hotkey_toggle()
    ui.toggle_hotkey_safe()
    assert ui._pending_toggle is None
    ui._window.show.assert_not_called()
    ui.request_tray_toggle()
    assert ui._pending_toggle == (ui._window, None)
    ui._pywebview.set_modal_open(False)
    assert ui._pending_toggle == (ui._window, None)


def test_native_confirmation_blocks_hotkey_until_last_dialog_closes(window_ui):
    # 原生确认仍打开时，关闭网页弹层不能提前恢复全局热键。
    ui = window_ui
    ui._pywebview.set_modal_open(True)

    def confirm(*_args):
        ui._pywebview.set_modal_open(False)
        ui.request_hotkey_toggle()
        assert ui._pending_toggle is None
        raise RuntimeError("cancelled")

    ui._window.create_confirmation_dialog.side_effect = confirm
    assert ui._pywebview.confirm("main", "test", "test") is None
    assert ui._pending_toggle is None
    ui.request_hotkey_toggle()
    assert ui._pending_toggle is not None


def test_discard_hotkey_releases_pending_slot_without_discarding_tray(window_ui):
    ui = window_ui
    ui.request_hotkey_toggle()
    original = ui._pending_toggle
    ui.discard_pending_hotkey_toggle()
    assert ui._pending_toggle is None
    ui.request_hotkey_toggle()
    assert ui._pending_toggle != original
    ui.discard_pending_hotkey_toggle()
    ui.request_tray_toggle()
    ui.discard_pending_hotkey_toggle()
    assert ui._pending_toggle == (ui._window, None)


@pytest.mark.parametrize("visible", [False, True])
def test_discard_cancels_hotkey_that_has_left_pending_slot(
    monkeypatch, window_ui, visible
):
    ui = window_ui
    ui._visible = visible
    window = ui._window
    entered = threading.Event()
    release = threading.Event()
    changed = threading.Event()

    def prepare(*_):
        if not entered.is_set():
            entered.set()
            assert release.wait(2)
        return (20, 30)

    monkeypatch.setattr(ui, "_get_hotkey_window_position", prepare)
    monkeypatch.setattr(ui, "_save_window_position", prepare)
    (window.hide if visible else window.show).side_effect = changed.set
    worker = ui._start_toggle_consumer()
    try:
        ui.request_hotkey_toggle()
        assert entered.wait(2)
        ui.discard_pending_hotkey_toggle()
        ui.request_tray_toggle()
        release.set()
        assert changed.wait(2)
        with ui._visibility_lock:
            assert ui.is_visible is not visible
            assert not ui._hotkey_session
        assert window.show.call_count == (not visible)
        assert window.hide.call_count == visible
        window.move.assert_not_called()
    finally:
        release.set()
        ui._close_window_dispatch()
        worker.join(2)


def test_minimize_keeps_taskbar_window_restorable(window_ui, monkeypatch):
    # 模拟任务栏恢复，窗口应继续可见且不会沿用上次快捷键会话。
    ui = window_ui
    ui._visible = ui._hotkey_session = True
    window = ui._window
    delayed = []
    monkeypatch.setattr(
        ui, "_run_on_gui", lambda delay, callback: delayed.append(callback)
    )
    assert ui.schedule_hide()
    window.minimize.side_effect = lambda: setattr(
        window.native, "WindowState", "Minimized"
    )
    assert ui.minimize()
    delayed[0]()
    window.hide.assert_not_called()
    ui._on_main_window_minimized()
    assert not ui.is_visible and not ui._hotkey_session
    window.hide.assert_not_called()
    window.native.WindowState = "Normal"
    assert ui.is_visible


@pytest.mark.parametrize("platform", ["Linux", "Darwin"])
def test_minimize_restores_on_first_toggle_or_system_restore(
    window_ui, monkeypatch, platform
):
    # 非 Windows 平台异步请求最小化，恢复后清除标记。
    monkeypatch.setattr(pywebview_adapter, "system", lambda: platform)
    ui = window_ui
    ui._visible = ui._hotkey_session = True
    window = ui._window
    window.events.restored = threading.Event()
    assert ui.minimize() and not ui.is_visible and not ui._hotkey_session
    ui.toggle_hotkey_safe()
    window.restore.assert_called_once()
    window.hide.assert_not_called()
    assert ui.is_visible
    window.events.restored.set()
    assert ui.minimize() and not ui.is_visible
    window.events.restored.set()
    assert ui.is_visible and not ui._hotkey_session


@pytest.mark.parametrize("late_event", [False, True])
def test_minimized_toggle_uses_native_state_and_keeps_valid_request(
    monkeypatch, window_ui, late_event
):
    ui = window_ui
    ui._visible = True
    ui._hotkey_session = True
    window = ui._window
    window.native.WindowState = "Minimized"
    called = threading.Event()
    window.show.side_effect = called.set
    window.restore.side_effect = lambda: setattr(window.native, "WindowState", "Normal")
    monkeypatch.setattr(ui, "_get_hotkey_window_position", lambda: None)
    ui.request_hotkey_toggle()
    if not late_event:
        ui._on_main_window_minimized()
        assert ui._pending_toggle is not None
    worker = ui._start_toggle_consumer()
    try:
        assert called.wait(2)
        if late_event:
            ui._on_main_window_minimized()
        with ui._visibility_lock:
            assert ui.is_visible and ui._hotkey_session
        window.restore.assert_called_once()
        window.hide.assert_not_called()
    finally:
        ui._close_window_dispatch()
        worker.join(2)


def test_explicit_hide_preserves_toggle_submitted_while_waiting(monkeypatch, window_ui):
    ui = window_ui
    window = ui._window
    preparing = threading.Event()
    release = threading.Event()
    shown = threading.Event()

    def placement():
        preparing.set()
        assert release.wait(2)
        return (20, 30)

    monkeypatch.setattr(ui, "_get_hotkey_window_position", placement)
    window.show.side_effect = shown.set
    worker = ui._start_toggle_consumer()
    hider = threading.Thread(target=ui.hide, daemon=True)
    try:
        ui.request_hotkey_toggle()
        assert preparing.wait(2)
        ui.request_hotkey_toggle()
        hider.start()
        with ui._toggle_ready:
            assert ui._toggle_ready.wait_for(lambda: ui._explicit_hide is not None, 2)
            assert ui._pending_toggle is None
        ui.request_tray_toggle()
        release.set()
        assert shown.wait(2)
        with ui._visibility_lock:
            assert ui.is_visible
        assert [call[0] for call in window.method_calls] == ["hide", "show", "focus"]
    finally:
        release.set()
        ui._close_window_dispatch()
        worker.join(2)
        if hider.ident is not None:
            hider.join(2)


def test_stop_does_not_wait_for_blocked_toggle_or_execute_pending_request(
    monkeypatch, window_ui
):
    ui = window_ui
    window = ui._window
    entered_placement = threading.Event()
    finish_placement = threading.Event()
    stopped = threading.Event()

    def placement():
        entered_placement.set()
        assert finish_placement.wait(2)
        return (20, 30)

    def stop():
        ui.stop()
        stopped.set()

    monkeypatch.setattr(ui, "_get_hotkey_window_position", placement)
    worker = ui._start_toggle_consumer()
    stopper = threading.Thread(target=stop, daemon=True)
    try:
        ui.request_hotkey_toggle()
        assert entered_placement.wait(2)
        ui.request_tray_toggle()
        stopper.start()
        assert stopped.wait(1)
        ui.request_hotkey_toggle()
        assert ui._pending_toggle is None
    finally:
        finish_placement.set()
        worker.join(2)
        if stopper.ident is not None:
            stopper.join(2)
    assert not worker.is_alive()
    assert not ui.is_visible
    window.destroy.assert_called_once()
    window.move.assert_not_called()
    window.show.assert_not_called()


def test_delayed_auto_hide_cannot_consume_new_session_request(monkeypatch, window_ui):
    ui = window_ui
    timers = []
    monkeypatch.setattr(ui, "_run_on_gui", lambda delay, func: timers.append(func))
    monkeypatch.setattr(ui, "_get_hotkey_window_position", lambda: None)
    ui.toggle_hotkey_safe()
    assert ui.schedule_hide()
    assert ui.schedule_hide()
    ui.hide()
    ui.toggle_hotkey_safe()
    assert ui.schedule_hide()

    old, current = timers
    old()
    assert ui.is_visible
    current()
    assert not ui.is_visible


def test_auto_hide_keeps_next_hotkey(monkeypatch, window_ui):
    ui = window_ui
    window = ui._window
    timers = []
    monkeypatch.setattr(ui, "_run_on_gui", lambda delay, func: timers.append(func))
    monkeypatch.setattr(ui, "_get_hotkey_window_position", lambda: None)
    ui.toggle_hotkey_safe()
    assert ui.schedule_hide()
    ui.request_hotkey_toggle()
    next_toggle = ui._pending_toggle

    timers.pop()()

    assert not ui.is_visible
    assert ui._pending_toggle is next_toggle
    window.hide.assert_called_once()


@pytest.mark.parametrize(
    "entered_gui,position_usable", [(False, True), (True, True), (True, False)]
)
def test_stop_during_start_only_destroys_native_ready_window(
    monkeypatch, window_ui, entered_gui, position_usable
):
    ui = window_ui
    ui._cfg.update(window_width=240, window_height=175, window_x=-1200, window_y=30)
    window = ui._window
    ui._window = None
    window.native = None
    window.initial_x = window.initial_y = None
    window.events = SimpleNamespace(
        shown=_Shown(),
        before_show=_Shown(),
        closing=_Shown(),
        loaded=_Shown(),
        minimized=_Shown(),
        initialized=_Shown(),
    )
    destroyed = threading.Event()
    window.destroy.side_effect = destroyed.set
    save_position = Mock()
    workers = []

    def start_gui(*, func, **_):
        window.events.initialized.callback("edgechromium")
        ui.stop()
        window.destroy.assert_not_called()
        save_position.assert_not_called()
        workers.append(func())
        with ui._toggle_ready:
            window.native = object()
            window.events.shown.shown = True
            ui._toggle_ready.notify_all()
        assert destroyed.wait(2)

    native_start = Mock(side_effect=start_gui)
    runtime = SimpleNamespace(
        windows=[window], create_window=Mock(return_value=window), start=native_start
    )
    monkeypatch.setattr(window_manager, "webview", runtime)
    monkeypatch.setattr(window_manager.platform, "system", lambda: "Windows")
    validate_position = Mock(return_value=position_usable)
    monkeypatch.setattr(
        window_manager, "_windows_position_is_usable", validate_position
    )
    monkeypatch.setattr(window_manager, "HAS_WEBVIEW", True)
    monkeypatch.setattr(window_manager, "HAS_BOTTLE", True)
    monkeypatch.setattr(window_manager.time, "sleep", lambda _: None)
    monkeypatch.setattr(ui, "_setup_bottle", lambda: None)
    monkeypatch.setattr(
        ui, "_start_folder_watch", (lambda: None) if entered_gui else ui.stop
    )
    monkeypatch.setattr(ui, "_save_window_position", save_position)

    assert ui.start() is entered_gui
    kwargs = runtime.create_window.call_args.kwargs
    assert (kwargs["width"], kwargs["height"]) == (240, 175)
    assert (kwargs["x"], kwargs["y"]) == (None, None)
    assert ui._window is None and not ui.is_visible
    if entered_gui:
        assert callable(window.events.before_show.callback)
        validate_position.assert_called_once_with(-1200, 30, 240, 175, "edgechromium")
        expected_position = (-1200, 30) if position_usable else (None, None)
        assert (window.initial_x, window.initial_y) == expected_position
        native_start.assert_called_once()
        save_position.assert_called_once_with(window)
        window.destroy.assert_called_once()
        for worker in workers:
            worker.join(2)
            assert not worker.is_alive()
    else:
        validate_position.assert_not_called()
        native_start.assert_not_called()
        save_position.assert_not_called()
        window.destroy.assert_not_called()
        assert not runtime.windows


@pytest.mark.parametrize("blocked_resource", ["clipboard", "watcher"])
def test_stop_during_resource_start_releases_late_startup_resources(
    monkeypatch, window_ui, blocked_resource
):
    ui = window_ui
    window, ui._window = ui._window, None
    window.native = None
    window.events = SimpleNamespace(
        shown=_Shown(), closing=_Shown(), loaded=_Shown(), minimized=_Shown()
    )
    runtime = SimpleNamespace(
        windows=[window], create_window=Mock(return_value=window), start=Mock()
    )
    monkeypatch.setattr(window_manager, "webview", runtime)
    monkeypatch.setattr(window_manager, "HAS_WEBVIEW", True)
    monkeypatch.setattr(window_manager, "HAS_BOTTLE", True)
    monkeypatch.setattr(window_manager.time, "sleep", lambda _: None)
    monkeypatch.setattr(ui, "_setup_bottle", lambda: None)

    entered = threading.Event()
    release = threading.Event()
    stopped = threading.Event()
    active = set()
    results = []

    def start_resource(name):
        if name == blocked_resource:
            entered.set()
            assert release.wait(2)
        active.add(name)

    watch = Mock(
        start=Mock(side_effect=lambda: start_resource("watcher")),
        stop=Mock(side_effect=lambda: active.discard("watcher")),
    )
    ui._container.create_folder_watch = Mock(return_value=watch)
    ui._container.bind_desktop_clipboard = Mock(
        side_effect=lambda: start_resource("clipboard")
    )
    ui._container.unbind_desktop_clipboard = Mock(
        side_effect=lambda: active.discard("clipboard")
    )

    def stop():
        ui.stop()
        stopped.set()

    starter = threading.Thread(target=lambda: results.append(ui.start()), daemon=True)
    stopper = threading.Thread(target=stop, daemon=True)
    starter.start()
    try:
        assert entered.wait(2)
        stopper.start()
        assert stopped.wait(1)
    finally:
        release.set()
        starter.join(2)
        if stopper.ident is not None:
            stopper.join(2)

    assert results == [False]
    assert not active and ui._folder_watch is None
    ui._container.unbind_desktop_clipboard.assert_called_once()
    assert watch.stop.call_count == (blocked_resource == "watcher")
    runtime.start.assert_not_called()
    window.destroy.assert_not_called()


def test_blocked_non_windows_focus_does_not_hold_visibility_lock(
    monkeypatch, window_ui
):
    ui = window_ui
    window = ui._window
    window.gui = None
    ui._pywebview = pywebview_adapter.PyWebViewAdapter(None, ui)
    monkeypatch.setattr(pywebview_adapter, "system", lambda: "Linux")
    entered = threading.Event()
    release = threading.Event()
    hidden = threading.Event()

    def evaluate(_script):
        entered.set()
        assert release.wait(2)

    window.evaluate_js.side_effect = evaluate
    window.hide.side_effect = hidden.set
    worker = ui._start_toggle_consumer()
    try:
        ui.request_tray_toggle()
        assert entered.wait(2)
        ui.request_tray_toggle()
        assert hidden.wait(1)
        with ui._visibility_lock:
            assert not ui.is_visible
        ui.show()
        ui.hide()
        ui.stop()
        assert ui._pywebview._pending_focus is None
    finally:
        release.set()
        ui._close_window_dispatch()
        worker.join(2)
    assert not worker.is_alive()
    window.evaluate_js.assert_called_once()


@pytest.mark.parametrize(
    "platform_name,method",
    [
        ("Linux", "evaluate_javascript"),
        ("Linux", "run_javascript"),
        ("Darwin", "evaluateJavaScript_completionHandler_"),
    ],
)
def test_webkit_focus_uses_native_scheduler_and_checks_visibility(
    monkeypatch, platform_name, method
):
    monkeypatch.setattr(pywebview_adapter, "system", lambda: platform_name)
    posted = []
    script = Mock()
    native = object()
    browser = SimpleNamespace(**{method: script})
    backend = SimpleNamespace(
        BrowserView=SimpleNamespace(
            instances={"master": SimpleNamespace(window=native, webview=browser)}
        ),
        glib=SimpleNamespace(idle_add=posted.append),
        AppHelper=SimpleNamespace(callAfter=posted.append),
    )
    window = Mock(uid="master", native=native, gui=backend)
    can_focus = Mock(return_value=True)
    adapter = pywebview_adapter.PyWebViewAdapter(None)

    adapter.focus_main_search(window, can_focus)
    script.assert_not_called()
    posted.pop()()
    script.assert_called_once()
    adapter.focus_main_search(window, can_focus)
    can_focus.return_value = False
    posted.pop()()
    script.assert_called_once()
    window.evaluate_js.assert_not_called()


@pytest.mark.parametrize("ready", [True, False])
def test_titlebar_uses_webview2_regions_before_interaction(window_ui, ready):
    # 覆盖控件已就绪与异步完成初始化两种时序。
    window = window_ui._window
    window.events.before_show = _Shown()
    settings = SimpleNamespace(IsNonClientRegionSupportEnabled=False)
    core = SimpleNamespace(Settings=settings)
    view = SimpleNamespace(
        CoreWebView2=core if ready else None,
        CoreWebView2InitializationCompleted=_Shown(),
    )
    window.native.webview = view
    window_ui._pywebview.bind_windows_titlebar(window)
    window.events.before_show.callback()
    if not ready:
        view.CoreWebView2 = core
        view.CoreWebView2InitializationCompleted.callback(
            view, SimpleNamespace(IsSuccess=True)
        )
    assert settings.IsNonClientRegionSupportEnabled is True


def test_titlebar_bridge_distinguishes_fallback_from_failure():
    # 仅明确未接管才允许页面继续移动。
    from ohmymeme.presentation.desktop.api.main_facade import MainBridgeFacade

    facade = MainBridgeFacade.__new__(MainBridgeFacade)
    start = Mock(side_effect=[False, True, RuntimeError()])
    facade._bindings = {"start_window_drag": start}
    for handled in (False, True):
        reply = facade.start_window_drag(1, -40, 80)
        assert reply["ok"] and reply["data"] is handled
    assert not facade.start_window_drag(1, -40, 80)["ok"]


def test_native_titlebar_drag_rechecks_input_on_form_thread(monkeypatch):
    # 模拟负坐标副屏与 64 位窗口句柄，不调用真实 Windows API。
    handle = 0x100000001
    native = Mock(InvokeRequired=True, IsDisposed=False, Visible=True)
    native.Handle.ToInt64.return_value = handle
    native.Invoke.side_effect = lambda action: action()
    window = SimpleNamespace(native=native)
    adapter = pywebview_adapter.PyWebViewAdapter(None, SimpleNamespace(_window=window))
    monkeypatch.setattr(pywebview_adapter, "system", lambda: "Windows")
    monkeypatch.setitem(sys.modules, "System", SimpleNamespace(Action=lambda fn: fn))
    user32 = Mock()
    monkeypatch.setattr(ctypes, "WinDLL", lambda name: user32, raising=False)
    user32.GetForegroundWindow.return_value = handle
    user32.GetSystemMetrics.return_value = 0
    user32.GetAsyncKeyState.return_value = 0x8000

    def cursor(point):
        point._obj.x, point._obj.y = -30, 100
        return True

    user32.GetCursorPos.side_effect = cursor
    assert adapter.start_window_drag("main", 1, 50, 30)
    native.Invoke.assert_called_once()
    user32.ReleaseCapture.assert_called_once()
    user32.SendMessageW.assert_called_once_with(handle, 0xA1, 2, 0x0064FFE2)
    user32.GetAsyncKeyState.return_value = 0
    assert adapter.start_window_drag("main", 1, 50, 30)
    user32.GetAsyncKeyState.return_value = 0x8000
    user32.GetForegroundWindow.return_value = handle + 1
    assert adapter.start_window_drag("main", 1, 50, 30)
    user32.GetForegroundWindow.return_value = handle
    user32.GetCursorPos.side_effect = OSError()
    assert not adapter.start_window_drag("main", 1, 50, 30)
    user32.ReleaseCapture.assert_called_once()
    assert user32.SendMessageW.call_count == 1
    # 系统已经接管捕获后发生异常，不得再让页面重放位移。
    user32.GetCursorPos.side_effect = cursor
    user32.SendMessageW.side_effect = OSError()
    assert adapter.start_window_drag("main", 1, 50, 30)
    assert user32.SendMessageW.call_count == 2


def test_first_hotkey_show_can_focus_after_page_load(monkeypatch, window_ui):
    ui = window_ui
    ui._main_page_loading = True
    monkeypatch.setattr(ui, "_get_hotkey_window_position", lambda: None)
    ui.toggle_hotkey_safe()
    assert ui.is_visible
    ui._pywebview.focus_main_search.assert_not_called()

    ui._on_main_page_loaded()
    ui._pywebview.focus_main_search.assert_called_once()
    window, can_focus = ui._pywebview.focus_main_search.call_args.args
    assert window is ui._window and can_focus()
    ui.hide()
    assert not can_focus()


@pytest.mark.parametrize(
    "invalid", [None, "generation", "identity", "hidden", "disposed"]
)
def test_windows_search_focus_posts_native_async_script(monkeypatch, invalid):
    monkeypatch.setattr(pywebview_adapter, "system", lambda: "Windows")
    monkeypatch.setitem(sys.modules, "System", SimpleNamespace(Action=lambda fn: fn))
    callbacks = []
    core = SimpleNamespace(ExecuteScriptAsync=Mock(return_value=object()))
    native = SimpleNamespace(
        BeginInvoke=callbacks.append,
        IsDisposed=False,
        Disposing=False,
        IsHandleCreated=True,
        Visible=True,
        webview=SimpleNamespace(CoreWebView2=core),
    )
    window = Mock(native=native)
    can_focus = Mock(return_value=True)
    adapter = pywebview_adapter.PyWebViewAdapter(None)
    adapter.focus_main_search(window, can_focus)
    core.ExecuteScriptAsync.assert_not_called()

    if invalid == "generation":
        can_focus.return_value = False
    elif invalid == "identity":
        window.native = object()
    elif invalid == "hidden":
        native.Visible = False
    elif invalid == "disposed":
        native.IsDisposed = True
    callbacks.pop()()

    assert core.ExecuteScriptAsync.call_count == (invalid is None)
    window.evaluate_js.assert_not_called()
    window.run_js.assert_not_called()


@pytest.mark.parametrize("visible", [False, True])
def test_windows_visibility_revalidates_inside_native_delegate(monkeypatch, visible):
    monkeypatch.setattr(pywebview_adapter, "system", lambda: "Windows")
    monkeypatch.setitem(sys.modules, "System", SimpleNamespace(Action=lambda fn: fn))
    can_change = Mock(return_value=True)

    def invoke(func):
        can_change.return_value = False
        func()

    native = SimpleNamespace(
        Invoke=invoke,
        InvokeRequired=True,
        IsHandleCreated=True,
        IsDisposed=False,
        Disposing=False,
        Show=Mock(),
        Hide=Mock(),
    )
    window = Mock(native=native)
    adapter = pywebview_adapter.PyWebViewAdapter(None)
    assert not adapter.set_main_visibility(window, visible, can_change)
    native.Show.assert_not_called()
    native.Hide.assert_not_called()
    window.show.assert_not_called()
    window.hide.assert_not_called()


def test_winforms_raises_on_native_thread_and_topmost_failure_does_not_block_show(
    monkeypatch,
):
    monkeypatch.setattr(pywebview_adapter, "system", lambda: "Windows")
    monkeypatch.setitem(sys.modules, "System", SimpleNamespace(Action=lambda fn: fn))
    calls = []

    class NativeWindow:
        InvokeRequired = True
        IsHandleCreated = True
        IsDisposed = False
        Disposing = False
        WindowState = "Normal"

        def Invoke(self, func):
            calls.append("invoke")
            func()

        @property
        def TopMost(self):
            return False

        @TopMost.setter
        def TopMost(self, value):
            calls.append(("topmost", value))
            raise RuntimeError("TopMost failed")

        def Show(self):
            calls.append("show")

        def Activate(self):
            calls.append("activate")

    window = Mock(native=NativeWindow())
    adapter = pywebview_adapter.PyWebViewAdapter(None)
    assert adapter.set_main_visibility(window, True, lambda: True)
    assert calls == ["invoke", ("topmost", True), "show", "activate"]
    window.show.assert_not_called()


def test_winforms_restore_and_position_happen_before_show_in_native_delegate(
    monkeypatch,
):
    monkeypatch.setattr(pywebview_adapter, "system", lambda: "Windows")
    monkeypatch.setitem(sys.modules, "System", SimpleNamespace(Action=lambda fn: fn))
    monkeypatch.setitem(
        sys.modules, "System.Drawing", SimpleNamespace(Point=lambda *p: p)
    )

    calls = []
    native = SimpleNamespace(
        InvokeRequired=True,
        IsHandleCreated=True,
        IsDisposed=False,
        Disposing=False,
        WindowState=_FormState.Minimized,
        _scale=1.25,
        Visible=True,
        Activate=lambda: calls.append("activate"),
    )

    def invoke(func):
        calls.append("invoke")
        func()

    def show():
        assert native.WindowState is _FormState.Normal
        assert native.Location == (-75, 25)
        assert not native.TopMost
        calls.append("show")

    native.Invoke = invoke
    native.Show = show
    window = Mock(native=native)
    adapter = pywebview_adapter.PyWebViewAdapter(None)
    assert adapter.set_main_visibility(window, True, lambda: True, position=(-60, 20))
    assert calls == ["invoke", "show", "activate"]
    window.move.assert_not_called()
    window.restore.assert_not_called()
    window.show.assert_not_called()


class _FormState(Enum):
    Normal = 0
    Minimized = 1

    def __str__(self):
        return self.name


def test_winforms_toggle_rechecks_minimized_after_position_save(monkeypatch, window_ui):
    ui = window_ui
    ui._visible = True
    window = ui._window
    monkeypatch.setitem(sys.modules, "System", SimpleNamespace(Action=lambda fn: fn))
    calls = []
    native = SimpleNamespace(
        Invoke=lambda action: action(),
        InvokeRequired=True,
        IsHandleCreated=True,
        IsDisposed=False,
        Disposing=False,
        WindowState=_FormState.Normal,
        Visible=True,
        Show=lambda: calls.append("show"),
        Hide=lambda: calls.append("hide"),
        Activate=lambda: calls.append("activate"),
    )
    window.native = native

    def save_position():
        calls.append("save")
        native.WindowState = _FormState.Minimized

    monkeypatch.setattr(ui, "_save_window_position", save_position)
    ui.toggle_safe()

    assert calls == ["save", "show", "activate"]
    assert native.WindowState is _FormState.Normal
    assert ui.is_visible
    assert not ui._hotkey_session


def test_adapter_uses_native_owner_and_suppresses_duplicate_windows_dialog(monkeypatch):
    main = Mock()
    settings = Mock()
    settings.native.Handle.ToInt64.return_value = 0x100000001
    host = SimpleNamespace(_window=main, _settings_window=settings)
    adapter = pywebview_adapter.PyWebViewAdapter(SimpleNamespace(windows=[]), host)

    def choose(*args):
        assert args == (
            "save",
            0x100000001,
            "C:\\",
            False,
            "backup.zip",
            ("ZIP (*.zip)",),
        )
        assert adapter.file_dialog("settings", "open") is None
        return ("C:\\backup.zip",)

    native = Mock(side_effect=choose)
    monkeypatch.setattr(pywebview_adapter, "system", lambda: "Windows")
    monkeypatch.setattr(pywebview_adapter, "windows_file_dialog", native)
    for _ in range(2):
        assert adapter.file_dialog(
            "settings",
            "save",
            file_types=("ZIP (*.zip)",),
            save_filename="backup.zip",
            directory="C:\\",
        ) == ("C:\\backup.zip",)
    assert native.call_count == 2
    settings.create_file_dialog.assert_not_called()
    main.create_file_dialog.assert_not_called()


def test_extension_save_dialog_passes_default_filename():
    ui = window_manager.WebUI.__new__(window_manager.WebUI)
    ui._pywebview = Mock()
    ui._pywebview.file_dialog.return_value = ("C:\\backup.zip",)

    assert ui._extension_dialog(
        "pick_path",
        {"kind": "save", "save_filename": "backup.zip", "filters": ["ZIP (*.zip)"]},
    ) == {"selected_paths": ["C:\\backup.zip"]}
    ui._pywebview.file_dialog.assert_called_once_with(
        "main",
        "save",
        allow_multiple=False,
        file_types=("ZIP (*.zip)",),
        save_filename="backup.zip",
    )


def test_extension_picker_distinguishes_cancel_from_failure(monkeypatch, window_ui):
    # 取消保留已有目录，无法打开不能返回伪造的取消结果。
    ui = window_ui
    ui._window = Mock()
    ui._window.native.Handle.ToInt64.return_value = 123
    ui._pywebview = pywebview_adapter.PyWebViewAdapter(Mock(), ui)
    monkeypatch.setattr(pywebview_adapter, "system", lambda: "Windows")
    picker = Mock(side_effect=[None, OSError("unavailable")])
    monkeypatch.setattr(pywebview_adapter, "windows_file_dialog", picker)
    assert ui._extension_dialog("pick_path", {}) == {"selected_paths": []}
    with pytest.raises(RuntimeError, match="dialog_unavailable"):
        ui._extension_dialog("pick_path", {})


@pytest.mark.parametrize("kind", ["open", "save"])
def test_sta_file_dialog_passes_filters_and_decodes_files(monkeypatch, kind):
    caller = threading.get_ident()
    calls = []

    def initialize(_reserved, mode):
        assert mode == 2 and threading.get_ident() != caller
        calls.append(("initialize", threading.get_ident()))
        return 0

    def choose(pointer):
        calls.append((kind, threading.get_ident()))
        info = pointer._obj
        assert info.hwndOwner == 0x100000001
        filter_address = ctypes.c_void_p.from_address(
            ctypes.addressof(info) + type(info).lpstrFilter.offset
        ).value
        expected_filter = "ZIP (*.zip)\0*.zip\0所有文件 (*.*)\0*.*\0\0"
        assert (
            ctypes.wstring_at(filter_address, len(expected_filter)) == expected_filter
        )
        if kind == "save":
            assert info.lpstrDefExt == "zip"
            assert ctypes.wstring_at(info.lpstrFile) == "备份.zip"
            selected = "D:\\备份.zip\0"
        else:
            assert info.Flags & 0x200
            if info.nMaxFile == 32768:
                return False
            assert info.nMaxFile == 131072
            selected = "D:\\\0第一.zip\0第二.zip\0\0"
        buffer = ctypes.create_unicode_buffer(selected)
        ctypes.memmove(info.lpstrFile, buffer, ctypes.sizeof(buffer))
        return True

    ole32 = SimpleNamespace(
        CoInitializeEx=Mock(side_effect=initialize),
        CoUninitialize=Mock(
            side_effect=lambda: calls.append(("release", threading.get_ident()))
        ),
    )
    comdlg32 = SimpleNamespace(
        GetOpenFileNameW=Mock(side_effect=choose),
        GetSaveFileNameW=Mock(side_effect=choose),
        CommDlgExtendedError=Mock(return_value=0x3003),
    )
    libraries = {"ole32": ole32, "comdlg32": comdlg32}
    monkeypatch.setattr(
        ctypes, "WinDLL", lambda name, **_: libraries[name], raising=False
    )

    result = native_dialog.windows_file_dialog(
        kind,
        0x100000001,
        "",
        kind == "open",
        "备份.zip" if kind == "save" else "",
        ("ZIP (*.zip)", "所有文件 (*.*)"),
    )

    expected = ("D:\\备份.zip",) if kind == "save" else ("D:\\第一.zip", "D:\\第二.zip")
    assert result == expected
    worker = calls[0][1]
    assert calls == [
        ("initialize", worker),
        *([(kind, worker)] * (2 if kind == "open" else 1)),
        ("release", worker),
    ]


def test_folder_dialog_frees_pidl_on_selection(monkeypatch):
    def read_path(pidl, buffer, length, flags):
        assert (pidl, length, flags) == (1234, 32768, 0)
        buffer.value = "D:\\表情"
        return True

    ole32 = SimpleNamespace(
        CoInitializeEx=Mock(return_value=0),
        CoUninitialize=Mock(),
        CoTaskMemFree=Mock(),
    )
    shell32 = SimpleNamespace(
        SHBrowseForFolderW=Mock(return_value=1234),
        SHGetPathFromIDListEx=Mock(side_effect=read_path),
    )
    libraries = {"ole32": ole32, "shell32": shell32}
    monkeypatch.setattr(
        ctypes, "WinDLL", lambda name, **_: libraries[name], raising=False
    )

    assert native_dialog.windows_file_dialog("folder", 1, "", False, "", ()) == (
        "D:\\表情",
    )
    ole32.CoTaskMemFree.assert_called_once_with(1234)
    ole32.CoUninitialize.assert_called_once_with()
