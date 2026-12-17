import ctypes
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.presentation.desktop import floating_focus as module

TARGET = (0x100000001, 111, 222)
FOCUS = (0x100000002, 333, 444)
SEARCH = (0x100000003, 555, 666)
PASTE = ((0x11, False), (0x56, False), (0x56, True), (0x11, True))
ENTER = ((0x0D, False), (0x0D, True))


@pytest.fixture
def windows(monkeypatch):
    state = SimpleNamespace(
        foreground=TARGET[0], focus=FOCUS, keys_idle=True, ctrl_down=False
    )
    api = Mock()
    api.foreground.side_effect = lambda: state.foreground
    api.external_target.side_effect = lambda: (
        (TARGET, state.focus) if state.foreground == TARGET[0] else None
    )
    api.identity.side_effect = {item[0]: item for item in (TARGET, FOCUS, SEARCH)}.get
    api.keys_idle.side_effect = lambda allow_ctrl=False: (
        state.keys_idle and (allow_ctrl or not state.ctrl_down)
    )
    api.set_foreground.side_effect = lambda hwnd: setattr(state, "foreground", hwnd)
    api.show.return_value = True
    api.activation_mode.return_value = True
    api.send_keys.return_value = True
    monkeypatch.setattr(module, "system", lambda: "Windows")
    monkeypatch.setattr(module, "_windows_focus", lambda: api)
    native = SimpleNamespace(
        InvokeRequired=False,
        IsDisposed=False,
        IsHandleCreated=True,
        Handle=SimpleNamespace(ToInt64=lambda: SEARCH[0]),
        webview=SimpleNamespace(Focus=Mock(return_value=True)),
    )
    window = SimpleNamespace(native=native, show=Mock(), focus=False)
    return module.FloatingFocus(), window, api, state


def test_normal_window_on_other_platforms(monkeypatch):
    monkeypatch.setattr(module, "system", lambda: "Linux")
    window = SimpleNamespace(show=Mock())
    focus = module.FloatingFocus()

    assert not focus.capture()
    assert focus.show(window)
    assert focus.activate(window)
    assert not focus.deliver(window, send=True)
    assert window.show.call_count == 2


def test_show_and_paste_without_activation(windows):
    focus, window, api, _ = windows
    assert focus.capture()
    window.focus = True
    assert focus.show(window)
    assert not window.focus
    api.show.assert_called_once_with(SEARCH[0], window.native, True, topmost=True)
    api.set_foreground.assert_not_called()
    window.show.assert_not_called()
    window.native.webview.Focus.assert_not_called()

    assert focus.deliver(window)
    api.send_keys.assert_called_once_with(PASTE)
    assert not focus.deliver(window)


def test_explicit_search_then_restore_and_send(windows):
    focus, window, api, state = windows
    assert focus.capture()
    assert focus.activate(window)
    api.show.assert_called_once_with(SEARCH[0], window.native, False)
    assert window.focus
    window.native.webview.Focus.assert_called_once_with()
    assert state.foreground == SEARCH[0]

    assert focus.deliver(window, send=True)
    assert state.foreground == TARGET[0]
    assert not window.focus
    api.activation_mode.assert_called_once_with(SEARCH[0], window.native, True)
    assert [call.args for call in api.send_keys.call_args_list] == [(PASTE,), (ENTER,)]


@pytest.mark.parametrize("change", ["foreground", "focus", "keys_idle", "clear"])
def test_rejects_changed_or_invalid_target(windows, change):
    focus, window, api, state = windows
    assert focus.capture()
    if change == "clear":
        focus.clear()
    else:
        setattr(
            state,
            change,
            {"foreground": 999, "focus": TARGET, "keys_idle": False}[change],
        )
    assert not focus.deliver(window, send=True)
    api.send_keys.assert_not_called()
    api.set_foreground.assert_not_called()


def test_does_not_restore_an_unrelated_or_untracked_search_window(windows):
    focus, window, api, state = windows
    assert focus.capture()
    state.foreground = SEARCH[0]
    assert not focus.deliver(window)
    api.set_foreground.assert_not_called()
    assert not focus.capture()

    state.foreground = TARGET[0]
    assert focus.capture()
    state.foreground = 999
    assert focus.activate(window)
    assert not focus.deliver(window)
    api.set_foreground.assert_called_once_with(SEARCH[0])
    api.send_keys.assert_not_called()


def test_does_not_send_if_restore_cannot_recover_exact_control(windows):
    focus, window, api, state = windows
    assert focus.capture()
    assert focus.activate(window)
    state.focus = TARGET
    assert not focus.deliver(window)
    assert state.foreground == TARGET[0]
    api.send_keys.assert_not_called()


def test_does_not_send_if_original_handle_changed_owner(windows):
    focus, window, api, _ = windows
    assert focus.capture()
    assert focus.activate(window)
    api.identity.side_effect = {
        SEARCH[0]: SEARCH,
        TARGET[0]: TARGET,
        FOCUS[0]: TARGET,
    }.get
    api.set_foreground.reset_mock()
    assert not focus.deliver(window)
    api.set_foreground.assert_not_called()
    api.send_keys.assert_not_called()


@pytest.mark.parametrize("change", ["focus", "keys", "failed", "clear", "enter_failed"])
def test_checks_again_before_enter(windows, change):
    focus, window, api, state = windows
    assert focus.capture()

    def paste(keys):
        if keys == ENTER:
            return False
        if change == "focus":
            state.focus = TARGET
        elif change == "keys":
            state.keys_idle = False
        elif change == "clear":
            focus.clear()
        return change != "failed"

    api.send_keys.side_effect = paste
    expected = False if change == "failed" else "pasted"
    assert focus.deliver(window, send=True, keep=True) == expected
    batches = [PASTE, ENTER] if change == "enter_failed" else [PASTE]
    assert [call.args[0] for call in api.send_keys.call_args_list] == batches
    assert not focus.deliver(window)


def test_keep_reuses_only_the_exact_target_and_drops_it_on_mismatch(windows):
    focus, window, api, state = windows
    assert focus.capture()
    assert focus.activate(window)
    assert focus.deliver(window, keep=True)
    assert focus.deliver(window, keep=True)
    state.focus = TARGET
    assert not focus.deliver(window, keep=True)
    state.focus = FOCUS
    assert not focus.deliver(window, keep=True)
    assert [call.args[0] for call in api.send_keys.call_args_list] == [PASTE, PASTE]


def test_keep_then_default_delivery_consumes_capture(windows):
    focus, window, api, _ = windows
    assert focus.capture()
    assert focus.deliver(window, keep=True)
    assert focus.deliver(window)
    assert not focus.deliver(window)
    assert api.send_keys.call_count == 2


@pytest.mark.parametrize("search", [False, True])
def test_waits_off_forms_thread_for_ctrl_release(windows, monkeypatch, search):
    focus, window, api, state = windows
    assert focus.capture()
    if search:
        assert focus.activate(window)
    state.ctrl_down = True
    window.native.InvokeRequired = True
    window.native.Invoke = Mock(side_effect=lambda callback: callback())
    monkeypatch.setitem(sys.modules, "System", SimpleNamespace(Action=lambda fn: fn))

    def release(_seconds):
        window.native.Invoke.assert_not_called()
        assert not focus.deliver(window, keep=True, wait_ctrl=True)
        state.ctrl_down = False

    monkeypatch.setattr(module, "sleep", release)
    assert focus.deliver(window, keep=True, wait_ctrl=True)
    assert focus.deliver(window, wait_ctrl=True)
    assert api.send_keys.call_count == 2


@pytest.mark.parametrize("change", ["target", "modifier", "timeout", "clear"])
def test_ctrl_wait_aborts_on_changes_or_timeout(windows, monkeypatch, change):
    focus, window, api, state = windows
    assert focus.capture()
    state.ctrl_down = True
    window.native.InvokeRequired = True
    now = 0.0

    def wait(seconds):
        nonlocal now
        now += seconds
        if change == "target":
            state.focus = TARGET
        elif change == "modifier":
            state.keys_idle = False
        elif change == "clear":
            focus.clear()

    monkeypatch.setattr(module, "monotonic", lambda: now)
    monkeypatch.setattr(module, "sleep", wait)
    assert not focus.deliver(window, keep=True, wait_ctrl=True)
    api.send_keys.assert_not_called()
    state.ctrl_down = False
    assert not focus.deliver(window)


@pytest.mark.parametrize("wait_ctrl", [False, True])
def test_ctrl_held_never_waits_on_forms_thread(windows, monkeypatch, wait_ctrl):
    focus, window, api, state = windows
    assert focus.capture()
    state.ctrl_down = True
    snooze = Mock()
    monkeypatch.setattr(module, "sleep", snooze)
    assert not focus.deliver(window, wait_ctrl=wait_ctrl)
    snooze.assert_not_called()
    api.send_keys.assert_not_called()


def test_clear_invalidates_delivery_queued_on_forms_thread(windows, monkeypatch):
    focus, window, api, _ = windows
    assert focus.capture()

    def invoke(callback):
        focus.clear()
        callback()

    monkeypatch.setitem(sys.modules, "System", SimpleNamespace(Action=lambda fn: fn))
    window.native.InvokeRequired = True
    window.native.Invoke = Mock(side_effect=invoke)
    assert not focus.deliver(window)
    window.native.Invoke.assert_called_once()
    api.send_keys.assert_not_called()


def test_native_snapshot_accepts_cross_thread_child_and_rechecks_foreground(
    monkeypatch,
):
    api = object.__new__(module._WindowsFocus)
    api.identity = {TARGET[0]: TARGET, FOCUS[0]: FOCUS}.get
    api._is_child = Mock(return_value=True)
    monkeypatch.setattr(module.os, "getpid", lambda: SEARCH[2])

    def thread_info(tid, pointer):
        assert tid == TARGET[1]
        pointer._obj.hwndActive = TARGET[0]
        pointer._obj.hwndFocus = FOCUS[0]
        return True

    api._thread_info = thread_info
    api.foreground = Mock(return_value=TARGET[0])
    assert api.external_target() == (TARGET, FOCUS)
    api._is_child.assert_called_once_with(TARGET[0], FOCUS[0])
    api.foreground.side_effect = [TARGET[0], SEARCH[0]]
    assert api.external_target() is None


def test_reopen_restores_z_order_without_activating_or_moving(windows):
    # 模拟同一窗体重复呼出、关闭置顶及进入搜索，核对原生调用顺序。
    focus, window, api, state = windows
    api.show.side_effect = module._WindowsFocus.show.__get__(api)
    api._is_visible.return_value = True
    events = []
    api._show_window.side_effect = lambda *args: events.append(args)
    api._set_window_pos.side_effect = lambda *args: events.append(args) or True
    hwnd = SEARCH[0]
    for enabled, order in ((True, -1), (True, -1), (False, -2)):
        events.clear()
        assert focus.show(window, topmost=enabled)
        assert events == [(hwnd, 8), (hwnd, order, 0, 0, 0, 0, 0x13)]
        assert state.foreground == TARGET[0]
    events.clear()
    assert focus.activate(window)
    assert events == [(hwnd, 8)]


def test_native_mouse_activate_preserves_click_and_removes_subclass():
    api = object.__new__(module._WindowsFocus)
    api._get_style = Mock(side_effect=[0x08000000, 0])
    api._mouse_proc = object()
    api._remove = Mock()
    api._default = Mock(return_value=123)

    assert api._mouse_activate(FOCUS[0], 0x0021, 0, 0, 1, SEARCH[0]) == 3
    api._default.assert_not_called()
    assert api._mouse_activate(FOCUS[0], 0x0021, 0, 0, 1, SEARCH[0]) == 123
    assert api._mouse_activate(FOCUS[0], 0x0082, 0, 0, 1, SEARCH[0]) == 123
    api._remove.assert_called_once_with(FOCUS[0], api._mouse_proc, 1)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows last-error API")
def test_native_show_marks_form_and_managed_webview_nonactivating():
    api = object.__new__(module._WindowsFocus)
    child = (FOCUS[0], SEARCH[1], SEARCH[2])
    api.identity = {SEARCH[0]: SEARCH, child[0]: child}.get
    api._is_child = Mock(return_value=True)
    api._mouse_proc = object()
    api._subclass = Mock(return_value=True)
    api._get_style = Mock(side_effect=[8, 0x08000008])
    api._set_style = Mock(return_value=8)
    api._show_window = Mock(return_value=False)
    api._is_visible = Mock(return_value=True)
    native = SimpleNamespace(
        webview=SimpleNamespace(
            IsHandleCreated=True, Handle=SimpleNamespace(ToInt64=lambda: child[0])
        )
    )

    assert api.show(SEARCH[0], native, True)
    assert [call.args[0] for call in api._subclass.call_args_list] == [
        SEARCH[0],
        child[0],
    ]
    api._set_style.assert_called_once_with(SEARCH[0], -20, 0x08000008)
    api._show_window.assert_called_once_with(SEARCH[0], 8)

    assert api.show(SEARCH[0], native, False)
    api._set_style.assert_called_with(SEARCH[0], -20, 8)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows INPUT ABI")
def test_native_input_width_and_cleanup_on_partial_send():
    api = object.__new__(module._WindowsFocus)
    batches = []

    def send(count, inputs, size):
        assert size == (40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)
        batches.append(
            [
                (event.type, event.data.keyboard.wVk, event.data.keyboard.dwFlags)
                for event in inputs
            ]
        )
        return min(count, 2)

    api._send = send
    assert not api.send_keys(PASTE)
    assert batches == [
        [(1, 0x11, 0), (1, 0x56, 0), (1, 0x56, 2), (1, 0x11, 2)],
        [(1, 0x56, 2), (1, 0x11, 2)],
    ]
