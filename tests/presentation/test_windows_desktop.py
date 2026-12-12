import ctypes
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.adapters.config_store import Config
from ohmymeme.presentation.desktop import window_manager
from ohmymeme.presentation.desktop.api import pywebview_adapter
from ohmymeme.presentation.desktop.api import windows_file_dialog as native_dialog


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


def test_main_size_fit_defers_silent_start_and_runs_once():
    ui = window_manager.WebUI.__new__(window_manager.WebUI)
    window = Mock(events=SimpleNamespace(shown=_Shown(shown=True)))
    ui._window = window
    ui._fitted_main_window = None
    ui._visible = False
    fit = ui._bind_windows_size_fit(window, (960, 640), main=True)
    window.events.shown.callback()
    window.resize.assert_not_called()

    ui._visible = True
    fit()
    window.events.shown.callback()

    window.resize.assert_called_once_with(960, 640)
    assert ui._fitted_main_window is window


def test_settings_size_fit_handles_late_subscription_and_recreated_window():
    ui = window_manager.WebUI.__new__(window_manager.WebUI)
    first = Mock(events=SimpleNamespace(shown=_Shown()))
    ui._settings_window = first
    ui._bind_windows_size_fit(first, (720, 560), main=False)
    first.events.shown.callback()

    second = Mock(events=SimpleNamespace(shown=_Shown(shown=True)))
    ui._settings_window = second
    ui._bind_windows_size_fit(second, (720, 560), main=False)
    second.events.shown.callback()
    first.events.shown.callback()

    first.resize.assert_called_once_with(720, 560)
    second.resize.assert_called_once_with(720, 560)
    assert ui._fitted_settings_window is second


def test_main_and_settings_window_size_persistence(tmp_path, monkeypatch):
    monkeypatch.setattr(window_manager.platform, "system", lambda: "Windows")
    path = tmp_path / "config.json"
    path.write_text(
        '{"version":"0.5.0","window_width":800,"window_height":500,'
        '"settings_window_width":750,"settings_window_height":570}',
        encoding="utf-8",
    )
    ui = window_manager.WebUI.__new__(window_manager.WebUI)
    ui._cfg = Config(path)
    ui._window_state_gen = 0
    ui._main_window_minimized = False
    main = Mock(x=-1200, y=30, width=784, height=461)
    ui._window = main
    ui._fitted_main_window = None
    assert ui._configured_window_size("window") == (800, 500)

    ui._save_window_position()
    config = Config(path)
    assert (config.window_width, config.window_height) == (800, 500)
    assert (config.window_x, config.window_y) == (-1200, 30)
    main.resize.assert_not_called()

    main.width, main.height = 890, 585
    ui._fitted_main_window = main
    ui._save_window_position()
    config = Config(path)
    assert (config.window_width, config.window_height) == (890, 585)
    ui._on_main_window_minimized()
    main.x, main.y, main.width, main.height = -32000, -32000, 650, 480
    ui._save_window_position()
    assert (Config(path).window_x, Config(path).window_width) == (-1200, 890)

    ui._port = 5000
    ui._settings_api = object()
    ui._settings_window = None
    ui._fitted_settings_window = None
    ui._on_main_window_restored()
    assert ui._visible and ui._window_state_gen == 2
    main.x, main.y, main.width, main.height = -900, 40, 890, 585
    ui._save_window_position()
    assert Config(path).window_x == -900
    ui._on_main_window_minimized()
    main.restore.side_effect = ui._on_main_window_restored
    ui._restore_main_window()
    assert not ui._main_window_minimized and ui._window_state_gen == 3
    ui._on_main_window_minimized()
    ui.hide()
    ui._on_main_window_restored()
    assert not ui._visible and not ui._main_window_minimized
    main.x, main.y, main.width, main.height = -1200, 30, 890, 585
    settings = Mock(width=734, height=531, events=SimpleNamespace(shown=_Shown()))
    create_window = Mock(return_value=settings)
    monkeypatch.setattr(
        window_manager, "webview", SimpleNamespace(create_window=create_window)
    )
    assert ui.open_settings()
    kwargs = create_window.call_args.kwargs
    assert (kwargs["width"], kwargs["height"]) == (750, 570)
    assert kwargs["min_size"] == (600, 480)
    assert (kwargs["x"], kwargs["y"]) == (-1130, 37)

    settings.resize.side_effect = [RuntimeError("not ready"), None]
    settings.events.shown.callback()
    assert ui._fitted_settings_window is None
    settings.events.shown.callback()
    settings.width, settings.height = 800, 600
    ui.close_settings()
    config = Config(path)
    assert (config.settings_window_width, config.settings_window_height) == (800, 600)
    assert settings.resize.call_count == 2
    settings.destroy.assert_called_once_with()


def test_saved_windows_size_round_trips_fractional_dpi(tmp_path, monkeypatch):
    monkeypatch.setattr(window_manager.platform, "system", lambda: "Windows")
    user32 = SimpleNamespace(GetDpiForWindow=Mock(return_value=120))
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_args, **_kw: user32, raising=False)
    native = SimpleNamespace(
        Handle=SimpleNamespace(ToInt64=lambda: 1), Width=1001, Height=626
    )
    window = SimpleNamespace(x=10, y=20, width=800, height=500, native=native)
    ui = window_manager.WebUI.__new__(window_manager.WebUI)
    path = tmp_path / "config.json"
    ui._cfg = Config(path)
    ui._window = ui._fitted_main_window = window
    ui._main_window_minimized = False

    ui._save_window_position()

    config = Config(path)
    assert (config.window_width, config.window_height) == (801, 501)


def test_hotkey_placement_is_discarded_after_another_visibility_change(monkeypatch):
    ui = window_manager.WebUI.__new__(window_manager.WebUI)
    ui._cfg = {"hotkey_show_at_mouse": True}
    ui._window = Mock()
    ui._visible = False
    ui._window_state_gen = 0
    ui.show = Mock()

    def placement():
        ui._window_state_gen += 1
        return (20, 30)

    monkeypatch.setattr(ui, "_get_hotkey_window_position", placement)
    ui.toggle_hotkey_safe()

    ui._window.move.assert_not_called()
    ui.show.assert_not_called()


def test_hotkey_restores_minimized_window_before_moving(monkeypatch):
    ui = window_manager.WebUI.__new__(window_manager.WebUI)
    ui._cfg = {"hotkey_show_at_mouse": True}
    ui._window = Mock()
    ui._window_state_gen = 0
    ui._fit_main_size = None
    ui._on_main_window_minimized()
    monkeypatch.setattr(ui, "_get_hotkey_window_position", lambda: (20, 30))

    ui.toggle_hotkey_safe()

    assert [call[0] for call in ui._window.method_calls] == [
        "restore",
        "move",
        "show",
        "focus",
        "evaluate_js",
    ]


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
        "settings",
        "save",
        allow_multiple=False,
        file_types=("ZIP (*.zip)",),
        save_filename="backup.zip",
    )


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
