import sys
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from PIL import Image, features

from ohmymeme.presentation.desktop import floating_layout


@pytest.fixture
def panel(monkeypatch):
    values = {}
    cfg = SimpleNamespace(get=values.get, save_patch=Mock(side_effect=values.update))
    monkeypatch.setattr(floating_layout, "system", lambda: "Windows")
    layout = floating_layout.FloatingLayout(cfg)
    windows = Mock()
    windows.handle.return_value = 80
    windows.bounds.return_value = (100, 120, 520, 600)
    windows.cursor.return_value = (-20, 950)
    windows.buttons.return_value = set()
    windows.monitor.return_value = ((-1600, -100, 0, 970), 1.5)
    layout._windows = windows
    native = SimpleNamespace(
        IsDisposed=False,
        IsHandleCreated=True,
        InvokeRequired=False,
        Visible=True,
        _scale=1.5,
    )
    return layout, SimpleNamespace(native=native), values, cfg, windows


def test_cursor_flips_into_target_work_area_at_target_dpi(panel):
    layout, window, values, _, windows = panel
    values.update(floating_topmost=False, floating_opacity=75)
    layout.prepare(window)
    windows.position.assert_called_once_with(
        window.native, (-662, 218), (630, 720), 1.5
    )
    assert window.native.TopMost is False
    assert window.native.Opacity == 0.75


def test_remember_clamps_removed_monitor_and_undersized_saved_size(panel):
    layout, window, values, _, windows = panel
    values.update(
        floating_position="remember",
        floating_x=4000,
        floating_y=-900,
        floating_width=100,
        floating_height=360,
    )
    layout.prepare(window)
    windows.monitor.assert_called_once_with((4000, -900), 1.5)
    windows.position.assert_called_once_with(
        window.native, (-480, -100), (480, 540), 1.5
    )
    assert window.native.TopMost is True
    assert window.native.Opacity == 1.0


def test_fixed_updates_after_native_move_and_saves_logical_size(panel):
    layout, window, values, cfg, windows = panel
    values.update(floating_position="fixed", floating_x=-1050, floating_y=50)
    layout.prepare(window)
    assert windows.position.call_args.args[1] == (-1050, 50)
    windows.bounds.return_value = (-1200, 40, -450, 760)
    windows.gesture.return_value = True
    assert layout.gesture(window, "move") is True
    windows.gesture.assert_called_once_with(window.native, "move")
    layout.prepare(window)
    assert windows.position.call_args.args[1] == (-1200, 40)
    layout.save(window)
    cfg.save_patch.assert_called_once_with(
        {
            "floating_x": -1200,
            "floating_y": 40,
            "floating_width": 500,
            "floating_height": 480,
        }
    )


def test_remember_size_can_be_disabled(panel):
    layout, window, values, cfg, windows = panel
    values.update(floating_remember_size=False, floating_width=800, floating_height=900)
    layout.prepare(window)
    assert windows.position.call_args.args[2] == (630, 720)
    layout.save(window)
    cfg.save_patch.assert_called_once_with({"floating_x": 100, "floating_y": 120})


def test_outside_only_reports_new_button_press(panel):
    layout, window, _, _, windows = panel
    windows.buttons.return_value = {1}
    layout.prepare(window)
    assert not layout.outside(window)  # Held before showing.
    windows.buttons.return_value = set()
    assert not layout.outside(window)
    windows.cursor.return_value = (110, 130)
    windows.buttons.return_value = {1}
    assert not layout.outside(window)
    windows.cursor.return_value = (520, 130)
    assert not layout.outside(window)  # Held while moving outside.
    windows.buttons.return_value = {1, 2}
    assert layout.outside(window)
    assert not layout.outside(window)
    layout.stop()
    assert not layout.outside(window)


@pytest.fixture
def native_gesture(monkeypatch):
    windows = floating_layout._Windows.__new__(floating_layout._Windows)
    windows.api = Mock()
    windows.api.GetSystemMetrics.return_value = 0
    windows.api.WindowFromPoint.return_value = 81
    windows.api.GetAncestor.return_value = 80
    windows.handle = Mock(return_value=80)
    windows.buttons = Mock(return_value={1})
    windows.cursor = Mock(return_value=(-2, 130))
    windows.bounds = Mock(return_value=(-100, 10, 0, 150))
    windows._subclass = windows.api.SetWindowSubclass
    windows._frame_proc = windows._frame_message
    windows._remove_subclass = Mock()
    windows._default = Mock(return_value=42)
    monkeypatch.setattr(floating_layout.ctypes, "set_last_error", Mock(), raising=False)
    form = SimpleNamespace(Visible=True, IsDisposed=False, IsHandleCreated=True)
    return windows, form


def test_win32_move_keeps_frame_style_and_ignores_released_button(native_gesture):
    windows, form = native_gesture
    windows.buttons.return_value = set()
    assert not windows.gesture(form, "move")
    windows.api.SendMessageW.assert_not_called()
    windows.buttons.return_value = {1}
    assert windows.gesture(form, "move")
    assert windows.api.mock_calls[-3:] == [
        call.SetWindowSubclass(80, windows._frame_proc, 1, 0),
        call.ReleaseCapture(),
        call.SendMessageW(80, 0x00A1, 2, (130 << 16) | 0xFFFE),
    ]
    windows.api.SetWindowLongW.assert_not_called()
    windows.api.SetWindowPos.assert_not_called()


@pytest.mark.parametrize("interrupted", [False, True])
def test_win32_resize_refreshes_full_client_frame_and_restores_style(
    native_gesture, interrupted
):
    windows, form = native_gesture
    windows.api.GetWindowLongW.side_effect = (0x10000000, 0x14040000)
    if interrupted:
        windows.api.SendMessageW.side_effect = RuntimeError("sizing interrupted")
        with pytest.raises(RuntimeError, match="sizing interrupted"):
            windows.gesture(form, "resize")
    else:
        assert windows.gesture(form, "resize")
    assert windows.api.mock_calls[-9:] == [
        call.SetWindowSubclass(80, windows._frame_proc, 1, 0),
        call.GetWindowLongW(80, -16),
        call.SetWindowLongW(80, -16, 0x10040000),
        call.SetWindowPos(80, None, 0, 0, 0, 0, 0x0037),
        call.ReleaseCapture(),
        call.SendMessageW(80, 0x00A1, 17, (130 << 16) | 0xFFFE),
        call.GetWindowLongW(80, -16),
        call.SetWindowLongW(80, -16, 0x14000000),
        call.SetWindowPos(80, None, 0, 0, 0, 0, 0x0037),
    ]


def test_win32_frame_hook_keeps_client_rect_and_forwards_dpi_and_activation(
    native_gesture,
):
    windows, _ = native_gesture
    for wparam in (0, 1):
        assert windows._frame_message(80, 0x0083, wparam, 99, 1, 0) == 0
    windows._default.assert_not_called()
    for message in (0x02E0, 0x0021, 0x0082):
        assert windows._frame_message(80, message, 1, 99, 1, 0) == 42
        windows._default.assert_called_with(80, message, 1, 99)
    windows._remove_subclass.assert_called_once_with(80, windows._frame_proc, 1)


def test_win32_position_reapplies_target_dpi_bounds_without_activation(
    native_gesture, monkeypatch
):
    windows, form = native_gesture
    size = Mock(return_value="minimum")
    monkeypatch.setitem(sys.modules, "System.Drawing", SimpleNamespace(Size=size))
    windows.bounds.return_value = (-500, 80, 0, 500)
    windows.position(form, (-500, 80), (630, 720), 1.5)
    size.assert_called_once_with(480, 510)
    assert form.MinimumSize == "minimum"
    assert windows.api.mock_calls == [
        call.SetWindowSubclass(80, windows._frame_proc, 1, 0),
        call.SetWindowPos(80, None, -500, 80, 630, 720, 0x0034),
        call.SetWindowPos(80, None, -500, 80, 630, 720, 0x0034),
    ]


def test_win32_preview_passes_clicks_and_shows_without_activation(monkeypatch):
    windows = floating_layout._Windows.__new__(floating_layout._Windows)
    windows.api = Mock()
    windows.api.GetWindowLongW.return_value = 0
    windows.handle = Mock(return_value=81)
    monkeypatch.setattr(floating_layout.ctypes, "set_last_error", Mock(), raising=False)
    form = SimpleNamespace(Owner=SimpleNamespace(TopMost=False))
    windows.show_preview(form, (25, 40), (200, 140))
    windows.api.SetWindowLongW.assert_called_once_with(81, -20, 0x080800A0)
    windows.api.SetLayeredWindowAttributes.assert_called_once_with(81, 0, 255, 2)
    windows.api.SetWindowPos.assert_called_once_with(81, None, 25, 40, 200, 140, 0x0010)
    windows.api.ShowWindow.assert_called_once_with(81, 8)


def test_preview_replaces_and_disposes_current_form(panel, monkeypatch, tmp_path):
    layout, window, _, _, windows = panel
    first, second = tmp_path / "a.gif", tmp_path / "b.webp"
    previews = [
        SimpleNamespace(path=path, closed=False, close=Mock())
        for path in (first, second)
    ]
    create = Mock(side_effect=previews)
    monkeypatch.setattr(floating_layout, "_Preview", create)
    assert not layout.preview(window, "relative.png")
    assert layout.preview(window, first)
    create.assert_called_once_with(window.native, windows, first)
    assert layout.preview(window, first)
    assert create.call_count == 1
    assert layout.preview(window, second)
    previews[0].close.assert_called_once_with()
    layout.stop()
    layout.stop()
    previews[1].close.assert_called_once_with()


class _Event:
    def __iadd__(self, handler):
        self.handler = handler
        return self


class _Form:
    def __init__(self):
        self.Disposed = _Event()

    def Dispose(self):
        self.Disposed.handler(None, None)


def _fake_winforms(monkeypatch):
    timer = SimpleNamespace(Tick=_Event(), Start=Mock(), Stop=Mock(), Dispose=Mock())
    forms = SimpleNamespace(
        Form=_Form,
        FormBorderStyle=SimpleNamespace(**{"None": 0}),
        FormStartPosition=SimpleNamespace(Manual=0),
        ImageLayout=SimpleNamespace(Center=0),
        Timer=lambda: timer,
    )
    monkeypatch.setitem(
        sys.modules,
        "System.Drawing",
        SimpleNamespace(Color=SimpleNamespace(FromArgb=Mock())),
    )
    monkeypatch.setitem(sys.modules, "System.Windows.Forms", forms)
    return timer


@pytest.mark.parametrize("format", ["GIF", "WEBP", "JPEG"])
def test_preview_continues_pillow_animation_and_fits_beside_owner(
    monkeypatch, tmp_path, format
):
    if format == "WEBP" and not features.check("webp"):
        pytest.skip("Pillow has no WebP support")
    path = tmp_path / f"preview.{format.lower()}"
    with (
        Image.new("RGB", (450, 300), "red") as first,
        Image.new("RGB", (450, 300), "blue") as second,
    ):
        first.save(
            path,
            format,
            save_all=format != "JPEG",
            append_images=[second],
            duration=[55, 80],
        )
    timer = _fake_winforms(monkeypatch)
    windows = Mock()
    windows.bounds.return_value = (500, 50, 920, 530)
    windows.monitor.return_value = ((0, 0, 1000, 700), 1)
    frames = []

    def render(preview):
        preview.image.seek(preview.frame)
        frames.append(preview.image.convert("RGB").getpixel((0, 0)))

    monkeypatch.setattr(floating_layout._Preview, "_render", render)
    owner = object()
    preview = floating_layout._Preview(owner, windows, path)
    assert preview.form.Owner is owner
    windows.show_preview.assert_called_once_with(preview.form, (252, 50), (240, 160))
    if format != "JPEG":
        timer.Start.assert_called_once_with()
        timer.Tick.handler(None, None)
        assert frames[1][2] > frames[1][0]
        timer.Tick.handler(None, None)
        assert frames[0] == frames[2]
    preview.close()
    assert preview.closed and preview.image is None
    if format != "JPEG":
        timer.Dispose.assert_called_once_with()


def test_generic_backend_restores_size_and_position(monkeypatch):
    monkeypatch.setattr(floating_layout, "system", lambda: "Darwin")
    values = {"floating_position": "remember", "floating_x": 22, "floating_y": 15}
    layout = floating_layout.FloatingLayout(values)
    window = SimpleNamespace(native=None, move=Mock(), resize=Mock())
    layout.prepare(window)
    assert window.on_top
    window.move.assert_called_once_with(22, 15)
    window.resize.assert_called_once_with(420, 480)
    assert not layout.gesture(window, "resize")
    assert not layout.outside(window)
