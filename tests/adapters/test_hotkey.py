import re
import sys
import threading
from dataclasses import dataclass
from enum import Enum
from types import SimpleNamespace

import pytest

from ohmymeme.adapters.platform import hotkey as platform_hotkey


class Key(Enum):
    ctrl = 17
    ctrl_l = 162
    ctrl_r = 163
    alt = 18
    alt_l = 164
    alt_r = (165, True)
    alt_gr = (165, False)
    shift = 16
    shift_l = 160
    shift_r = 161
    cmd = 91
    cmd_l = 92
    cmd_r = 93
    space = 32
    up = 38
    f12 = 123

    @property
    def vk(self):
        return self.value[0] if isinstance(self.value, tuple) else self.value


MODIFIERS = {
    Key.ctrl_l: Key.ctrl,
    Key.ctrl_r: Key.ctrl,
    Key.alt_l: Key.alt,
    Key.alt_r: Key.alt,
    Key.shift_l: Key.shift,
    Key.shift_r: Key.shift,
    Key.cmd_l: Key.cmd,
    Key.cmd_r: Key.cmd,
}
CANONICAL_MODIFIERS = set(MODIFIERS.values()) | {Key.alt_gr}


@dataclass(frozen=True)
class KeyCode:
    char: str | None = None
    vk: int | None = None

    @classmethod
    def from_char(cls, char):
        return cls(char)

    @classmethod
    def from_vk(cls, vk):
        return cls(vk=vk)


class HotKey:
    def __init__(self, keys, activate):
        self.keys = set(keys)
        self.pressed = set()
        self.activate = activate

    @staticmethod
    def parse(shortcut):
        # Fake 只实现这些用例用到的 pynput 公共契约。
        parts = re.split(r"(?<=[^+])\+", shortcut)
        keys = []
        for part in parts:
            if len(part) == 1:
                keys.append(KeyCode.from_char(part.lower()))
            else:
                key = Key[part[1:-1]]
                keys.append(
                    key if key in CANONICAL_MODIFIERS else KeyCode.from_vk(key.vk)
                )
        if len(set(keys)) != len(keys):
            raise ValueError("duplicate key")
        return keys

    def press(self, key):
        if key in self.keys and key not in self.pressed:
            self.pressed.add(key)
            if self.pressed == self.keys:
                self.activate()

    def release(self, key):
        self.pressed.discard(key)


@pytest.fixture
def listener_factory(monkeypatch):
    listeners = []

    class Listener:
        IS_TRUSTED = True
        start_blocked = False
        stop_blocked = False

        def __init__(self, on_press, on_release):
            if listeners:
                assert not listeners[-1].is_alive()
            self.on_press = on_press
            self.on_release = on_release
            self.running = False
            listeners.append(self)

        def canonical(self, key):
            if isinstance(key, KeyCode):
                if key.char is None:
                    return key
                return KeyCode(
                    {17: "a", 29: "=", 30: "é", 31: "n"}.get(key.vk, key.char.lower())
                )
            key = MODIFIERS.get(key, key)
            return key if key in CANONICAL_MODIFIERS else KeyCode.from_vk(key.vk)

        def start(self):
            self.running = not self.start_blocked

        def stop(self):
            if not self.stop_blocked:
                self.running = False

        def join(self, timeout):
            assert timeout is not None

        def is_alive(self):
            return self.running

    backend = SimpleNamespace(
        Key=Key, KeyCode=KeyCode, HotKey=HotKey, Listener=Listener
    )
    monkeypatch.setitem(sys.modules, "pynput", SimpleNamespace(keyboard=backend))
    monkeypatch.setattr(platform_hotkey, "_CHECK_INTERVAL", 0.01)
    yield listeners, Listener


def test_activation_ignores_injected_and_repeats_and_tracks_both_modifier_sides(
    listener_factory,
):
    listeners, _ = listener_factory
    fired = threading.Semaphore(0)
    shortcut = platform_hotkey.GlobalHotkey()
    assert shortcut.register("Ctrl+Alt+N", fired.release)
    try:
        listener = listeners[0]
        main = KeyCode("\x0e", 31)
        listener.on_press(Key.ctrl_l, True)
        listener.on_press(Key.alt, False)
        listener.on_press(main, False)
        assert not fired.acquire(timeout=0.03)
        listener.on_press(Key.ctrl_l, False)
        assert fired.acquire(timeout=1)
        listener.on_press(Key.ctrl_r, False)
        listener.on_release(Key.ctrl_l, False)
        listener.on_release(main, True)
        listener.on_press(main, False)
        assert not fired.acquire(timeout=0.03)
        listener.on_release(main, False)
        listener.on_press(main, False)
        assert fired.acquire(timeout=1)
        listener.on_release(Key.ctrl_r, False)
        listener.on_release(main, False)
        listener.on_press(main, False)
        assert not fired.acquire(timeout=0.03)
    finally:
        shortcut.unregister()
    assert not listener.is_alive()


@pytest.mark.parametrize(
    ("shortcut", "modifier", "primary", "released"),
    [
        ("Shift++", Key.shift, KeyCode("+", 29), KeyCode("=", 29)),
        ("Ctrl+É", Key.ctrl_l, KeyCode("\x05", 30), KeyCode("é", 30)),
        ("Cmd+Space", Key.cmd, Key.space, Key.space),
        ("Win+ArrowUp", Key.cmd, Key.up, Key.up),
        ("Alt+F12", Key.alt, Key.f12, Key.f12),
    ],
)
def test_saved_key_names_and_layout_variants(
    listener_factory, shortcut, modifier, primary, released
):
    listeners, _ = listener_factory
    activated = threading.Semaphore(0)
    hotkey = platform_hotkey.GlobalHotkey()
    assert hotkey.register(shortcut, activated.release)
    try:
        listener = listeners[0]
        listener.on_press(modifier, False)
        for _ in range(2):
            listener.on_press(primary, False)
            assert activated.acquire(timeout=1)
            listener.on_release(released, False)
    finally:
        hotkey.unregister()


@pytest.mark.parametrize(
    ("shortcut", "left", "right"),
    [("Ctrl_r+A", Key.ctrl_l, Key.ctrl_r), ("Alt_r+A", Key.alt_l, Key.alt_gr)],
)
def test_windows_modifier_aliases_match_either_side_and_track_each_side(
    listener_factory, monkeypatch, shortcut, left, right
):
    listeners, _ = listener_factory
    monkeypatch.setattr(sys, "platform", "win32")
    activated = threading.Semaphore(0)
    hotkey = platform_hotkey.GlobalHotkey()
    assert hotkey.register(shortcut, activated.release)
    try:
        listener = listeners[0]
        a = KeyCode("a")
        listener.on_press(left, False)
        listener.on_press(a, False)
        assert activated.acquire(timeout=1)
        listener.on_release(a, False)
        listener.on_press(right, False)
        listener.on_release(left, False)
        listener.on_press(a, False)
        assert activated.acquire(timeout=1)
        listener.on_release(a, False)
        listener.on_release(right, False)
        listener.on_press(a, False)
        assert not activated.acquire(timeout=0.03)
    finally:
        hotkey.unregister()


def test_windows_explicit_altgr_only_matches_right_alt(listener_factory, monkeypatch):
    listeners, _ = listener_factory
    monkeypatch.setattr(sys, "platform", "win32")
    hotkey = platform_hotkey.GlobalHotkey()
    activated = threading.Semaphore(0)
    assert hotkey.register("AltGr+A", activated.release)
    try:
        listener = listeners[0]
        a = KeyCode("a")
        right_alt = {key.vk: key for key in Key}[Key.alt_r.vk]
        assert right_alt is Key.alt_gr
        listener.on_press(Key.alt_l, False)
        listener.on_press(a, False)
        assert not activated.acquire(timeout=0.03)
        listener.on_press(right_alt, False)
        assert activated.acquire(timeout=1)
    finally:
        hotkey.unregister()


@pytest.mark.parametrize("target", ["B", "none"])
def test_rebind_keeps_listener_and_discards_pending_old_activation(
    listener_factory, monkeypatch, target
):
    listeners, _ = listener_factory
    activated = threading.Semaphore(0)
    unblock = threading.Event()

    hotkey = platform_hotkey.GlobalHotkey()
    dispatch = hotkey._dispatch

    def start_dispatch():
        if unblock.wait(timeout=2):
            dispatch()

    monkeypatch.setattr(hotkey, "_dispatch", start_dispatch)
    assert hotkey.register("A", activated.release)
    try:
        listener = listeners[0]
        a, b = KeyCode("a", 17), KeyCode("b")
        listener.on_press(a, False)
        assert not hotkey.change(
            "Ctrl+Bogus",
            lambda: pytest.fail("invalid key"),
            on_commit=activated.release,
        )
        assert not activated.acquire(blocking=False)
        committed = []
        assert hotkey.change(
            target, lambda: committed.append(target), on_commit=activated.release
        )
        assert activated.acquire(blocking=False)
        assert committed == [target]
        unblock.set()
        assert not activated.acquire(timeout=0.05)
        if target == "none":
            listener.on_release(a, False)
            listener.on_press(a, False)
            assert not activated.acquire(timeout=0.03)
            assert hotkey.change("B", lambda: None)
        listener.on_press(b, False)
        assert activated.acquire(timeout=1)
        assert listeners == [listener]
    finally:
        unblock.set()
        hotkey.unregister()


@pytest.mark.parametrize("target", ["B", "none"])
def test_failure_to_persist_preserves_active_matcher(listener_factory, target):
    listeners, _ = listener_factory
    fired = threading.Event()

    def fail():
        raise ValueError("disk full")

    hotkey = platform_hotkey.GlobalHotkey()
    assert hotkey.register("A", fired.set)
    try:
        with pytest.raises(ValueError, match="disk full"):
            hotkey.change(
                target, fail, on_commit=lambda: pytest.fail("uncommitted hotkey")
            )
        listeners[0].on_press(KeyCode("b"), False)
        assert not fired.wait(timeout=0.03)
        listeners[0].on_press(KeyCode("a"), False)
        assert fired.wait(timeout=1)
    finally:
        hotkey.unregister()


def test_change_restarts_dead_listener_and_failed_save_keeps_committed_matcher(
    listener_factory, monkeypatch
):
    listeners, _ = listener_factory
    hotkey = platform_hotkey.GlobalHotkey()
    monkeypatch.setattr(hotkey, "_monitor", lambda _keyboard: hotkey._closed.wait())
    activated = threading.Semaphore(0)
    assert hotkey.register("A", activated.release)
    try:
        listeners[0].stop()

        def fail():
            assert len(listeners) == 2
            assert listeners[1].is_alive()
            raise OSError("disk full")

        with pytest.raises(OSError, match="disk full"):
            hotkey.change("B", fail)
        listeners[1].on_press(KeyCode("b"), False)
        assert not activated.acquire(timeout=0.03)
        listeners[1].on_press(KeyCode("a"), False)
        assert activated.acquire(timeout=1)
    finally:
        hotkey.unregister()


@pytest.mark.parametrize("target", ["B", "none"])
def test_shutdown_disables_activation_while_persist_is_blocked(
    listener_factory, target
):
    listeners, _ = listener_factory
    hotkey = platform_hotkey.GlobalHotkey()
    activated = threading.Event()
    assert hotkey.register("A", activated.set)
    saving = threading.Event()
    release_save = threading.Event()
    closed = threading.Event()
    results = []

    def persist():
        saving.set()
        release_save.wait(timeout=5)
        results.append("written")

    def close():
        hotkey.unregister()
        closed.set()

    save_thread = threading.Thread(
        target=lambda: results.append(
            hotkey.change(
                target, persist, on_commit=lambda: results.append("committed")
            )
        )
    )
    close_thread = threading.Thread(target=close)
    save_thread.start()
    try:
        assert saving.wait(timeout=1)
        close_thread.start()
        assert closed.wait(timeout=1)
        assert save_thread.is_alive()
        assert not listeners[0].is_alive()
        listeners[0].on_press(KeyCode("a"), False)
        assert not activated.is_set()
    finally:
        release_save.set()
        save_thread.join(timeout=1)
        if close_thread.ident is not None:
            close_thread.join(timeout=1)
        else:
            hotkey.unregister()
    assert results == ["written", True]
    assert not hotkey.change("C", lambda: pytest.fail("closed"))
    assert len(listeners) == 1


@pytest.fixture
def xorg_listener_factory(listener_factory, monkeypatch):
    listeners, fake = listener_factory

    class XorgListener(fake):
        __module__ = "pynput.keyboard._xorg"
        _EVENTS = 2, 3

        def _handle_message(self, display, event, injected):
            callback = self.on_press if event.type == 2 else self.on_release
            callback(event.key, injected)

    monkeypatch.setattr(sys.modules["pynput"].keyboard, "Listener", XorgListener)
    monkeypatch.setattr(sys, "platform", "linux")
    return listeners


def xorg_event(listener, event_type, detail, timestamp, key, injected=False):
    event = SimpleNamespace(type=event_type, detail=detail, time=timestamp, key=key)
    listener._handle_message(None, event, injected)


def test_x11_shifted_symbol_can_repeat_after_modifier_is_released_first(
    xorg_listener_factory,
):
    activated = threading.Semaphore(0)
    hotkey = platform_hotkey.GlobalHotkey()
    assert hotkey.register("Shift++", activated.release)
    try:
        listener = xorg_listener_factory[0]
        for timestamp in (10, 20):
            xorg_event(listener, 2, 50, timestamp, Key.shift)
            xorg_event(listener, 2, 21, timestamp + 1, KeyCode("+", 43))
            assert activated.acquire(timeout=1)
            xorg_event(listener, 3, 50, timestamp + 2, Key.shift)
            xorg_event(listener, 3, 21, timestamp + 3, KeyCode("=", 61))
    finally:
        hotkey.unregister()


def test_x11_legacy_auto_repeat_and_nonrepeat_release_use_raw_detail_and_time(
    xorg_listener_factory,
):
    activated = threading.Semaphore(0)
    hotkey = platform_hotkey.GlobalHotkey()
    assert hotkey.register("+", activated.release)
    try:
        listener = xorg_listener_factory[0]
        plus = KeyCode("+", 43)
        xorg_event(listener, 2, 21, 1, plus)
        assert activated.acquire(timeout=1)
        xorg_event(listener, 3, 21, 2, KeyCode("=", 61))
        xorg_event(listener, 2, 21, 2, plus)
        assert not activated.acquire(timeout=0.03)
        xorg_event(listener, 3, 21, 3, None)
        xorg_event(listener, 2, 21, 4, plus)
        assert activated.acquire(timeout=1)
        xorg_event(listener, 3, 21, 5, KeyCode("=", 61))
        xorg_event(listener, 2, 22, 5, plus)
        assert activated.acquire(timeout=1)
        xorg_event(listener, 3, 22, 6, plus)
        xorg_event(listener, 2, 22, 6, plus, injected=True)
        xorg_event(listener, 2, 22, 7, plus)
        assert activated.acquire(timeout=1)
    finally:
        hotkey.unregister()


def test_macos_final_modifier_release_clears_both_sides(listener_factory, monkeypatch):
    listeners, _ = listener_factory
    monkeypatch.setattr(platform_hotkey.sys, "platform", "darwin")
    activated = threading.Semaphore(0)
    hotkey = platform_hotkey.GlobalHotkey()
    assert hotkey.register("Ctrl+A", activated.release)
    try:
        listener = listeners[0]
        a = KeyCode("a")
        listener.on_press(Key.ctrl_l, False)
        listener.on_press(Key.ctrl_r, False)
        listener.on_press(a, False)
        assert activated.acquire(timeout=1)
        listener.on_release(a, False)
        listener.on_press(Key.ctrl_l, False)
        listener.on_release(Key.ctrl_r, False)
        listener.on_press(a, False)
        assert not activated.acquire(timeout=0.03)
    finally:
        hotkey.unregister()


def test_unexpected_exit_recovers_and_start_failures_have_finite_budget(
    listener_factory, monkeypatch
):
    listeners, fake = listener_factory
    restored = threading.Event()
    exhausted = threading.Event()
    monkeypatch.setattr(platform_hotkey, "_RESTART_LIMIT", 2)
    hotkey = platform_hotkey.GlobalHotkey()

    def observe(_level, message):
        if "监听线程已重启" in message:
            restored.set()
        if "已用尽" in message:
            exhausted.set()

    monkeypatch.setattr(hotkey, "_log_hotkey_event", observe)
    fired = threading.Event()
    assert hotkey.register("A", fired.set)
    try:
        listeners[0].stop()
        assert restored.wait(timeout=1)
        listeners[0].on_press(KeyCode("a"), False)
        assert not fired.wait(timeout=0.03)
        listeners[1].on_press(KeyCode("a"), False)
        assert fired.wait(timeout=1)
        fake.start_blocked = True
        listeners[1].stop()
        assert exhausted.wait(timeout=1)
        assert len(listeners) == 3
    finally:
        hotkey.unregister()


def test_successful_rebind_reopens_the_restart_budget(listener_factory, monkeypatch):
    listeners, _ = listener_factory
    monkeypatch.setattr(platform_hotkey, "_RESTART_LIMIT", 1)
    restarted = threading.Semaphore(0)
    hotkey = platform_hotkey.GlobalHotkey()

    def observe(_level, message):
        if "监听线程已重启" in message:
            restarted.release()

    monkeypatch.setattr(hotkey, "_log_hotkey_event", observe)
    activated = threading.Event()
    assert hotkey.register("A", activated.set)
    try:
        listeners[0].stop()
        assert restarted.acquire(timeout=1)
        assert hotkey.change("B", lambda: None)
        listeners[1].stop()
        assert restarted.acquire(timeout=1)
        listeners[2].on_press(KeyCode("b"), False)
        assert activated.wait(timeout=1)
    finally:
        hotkey.unregister()


def test_trust_failure_keeps_previous_live_listener_until_it_exits(
    listener_factory, monkeypatch, caplog
):
    listeners, fake = listener_factory
    monkeypatch.setattr(platform_hotkey.sys, "platform", "darwin")
    fake.IS_TRUSTED = False
    fake.stop_blocked = True
    hotkey = platform_hotkey.GlobalHotkey()
    assert not hotkey.register("A", lambda: pytest.fail("untrusted listener"))
    try:
        assert "macOS 尚未授予辅助功能权限" in caplog.text
        assert not hotkey.change("B", lambda: pytest.fail("listener still alive"))
        assert len(listeners) == 1
        assert listeners[0].is_alive()
    finally:
        fake.stop_blocked = False
        hotkey.unregister()


def test_missing_linux_backend_logs_reason(monkeypatch, caplog):
    monkeypatch.setitem(sys.modules, "pynput", None)
    monkeypatch.setattr(platform_hotkey.sys, "platform", "linux")
    hotkey = platform_hotkey.GlobalHotkey()
    assert not hotkey.register("A", lambda: pytest.fail("X11 unavailable"))
    assert "pynput X11 键盘监听不可用" in caplog.text
    hotkey.unregister()


def test_register_disabled_without_backend_then_enable(listener_factory, monkeypatch):
    listeners, _ = listener_factory
    backend = sys.modules["pynput"]
    monkeypatch.setitem(sys.modules, "pynput", None)
    hotkey = platform_hotkey.GlobalHotkey()
    fired = threading.Event()
    assert hotkey.register("none", fired.set)
    try:
        assert not listeners
        assert hotkey._worker is None
        assert hotkey._monitor_worker is None
        monkeypatch.setitem(sys.modules, "pynput", backend)
        assert hotkey.change("A", lambda: None)
        listeners[0].on_press(KeyCode("a"), False)
        assert fired.wait(timeout=1)
    finally:
        hotkey.unregister()


def test_disabled_hotkey_suppresses_monitor_restart(listener_factory, monkeypatch):
    listeners, _ = listener_factory
    hotkey = platform_hotkey.GlobalHotkey()
    fired = threading.Event()
    restarted = threading.Event()

    def observe(_level, message):
        if "监听线程已重启" in message:
            restarted.set()

    monkeypatch.setattr(hotkey, "_log_hotkey_event", observe)
    assert hotkey.register("A", fired.set)
    try:
        assert hotkey.change("none", lambda: None)
        listeners[0].stop()
        assert not restarted.wait(timeout=0.05)
        assert len(listeners) == 1
        assert hotkey.change("B", lambda: None)
        listeners[1].stop()
        assert restarted.wait(timeout=1)
        listeners[2].on_press(KeyCode("b"), False)
        assert fired.wait(timeout=1)
    finally:
        hotkey.unregister()


def test_shutdown_finishes_when_backend_stop_blocks(
    listener_factory, monkeypatch, caplog
):
    listeners, _ = listener_factory
    monkeypatch.setattr(platform_hotkey, "_STOP_TIMEOUT", 0.04)
    hotkey = platform_hotkey.GlobalHotkey()
    fired = threading.Event()
    assert hotkey.register("A", fired.set)
    listener = listeners[0]
    original_stop = listener.stop
    release_stop = threading.Event()
    stop_entered = threading.Event()
    stop_finished = threading.Event()

    def blocked_stop():
        stop_entered.set()
        release_stop.wait(timeout=2)
        original_stop()
        stop_finished.set()

    monkeypatch.setattr(listener, "stop", blocked_stop)
    try:
        hotkey.unregister()
        assert stop_entered.is_set()
        assert listener.is_alive()
        assert "监听未在规定时间内退出" in caplog.text
        assert not hotkey.change("B", lambda: pytest.fail("closed"))
        listener.on_press(KeyCode("a"), False)
        assert not fired.is_set()
        assert listeners == [listener]
    finally:
        release_stop.set()
        assert stop_finished.wait(timeout=1)
