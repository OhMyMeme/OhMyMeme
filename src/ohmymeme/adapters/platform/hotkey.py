"""通过 pynput 监听桌面全局快捷键。"""

import logging
import os
import sys
import threading
import time
from pathlib import Path
from queue import Empty, Full, Queue

logger = logging.getLogger(__name__)

_START_GRACE = 0.1
_STOP_TIMEOUT = 0.5
_CHECK_INTERVAL = 0.25
_RESTART_LIMIT = 3
_STABLE_INTERVAL = 10
_KEY_NAMES = {
    "control": "ctrl",
    "ctrl_l": "ctrl",
    "ctrl_r": "ctrl",
    "alt_l": "alt",
    "alt_r": "alt",
    "shift_l": "shift",
    "shift_r": "shift",
    "cmd_l": "cmd",
    "cmd_r": "cmd",
    "win": "cmd",
    "meta": "cmd",
    "super": "cmd",
    "escape": "esc",
    "return": "enter",
    "spacebar": "space",
    "arrowup": "up",
    "arrowdown": "down",
    "arrowleft": "left",
    "arrowright": "right",
    "pageup": "page_up",
    "pagedown": "page_down",
    "capslock": "caps_lock",
    "numlock": "num_lock",
    "scrolllock": "scroll_lock",
    "printscreen": "print_screen",
    "altgraph": "alt_gr",
    "altgr": "alt_gr",
    "contextmenu": "menu",
    "plus": "+",
}


def _parse(keyboard, shortcut):
    # 设置页用末尾的两个加号表示组合键中的字面加号。
    if not isinstance(shortcut, str):
        raise ValueError("快捷键必须是字符串")
    shortcut = shortcut.strip()
    if shortcut == "+":
        parts = ["+"]
    elif shortcut.endswith("++"):
        parts = [*shortcut[:-2].split("+"), "+"]
    else:
        parts = shortcut.split("+")
    names = []
    for part in parts:
        name = part.strip()
        if len(name) == 1:
            names.append(name)
        else:
            name = _KEY_NAMES.get(name.lower(), name.lower())
            if name == "+":
                names.append(name)
            elif name in keyboard.Key.__members__:
                names.append(f"<{name}>")
            else:
                raise ValueError("未知快捷键名称")
    return frozenset(keyboard.HotKey.parse("+".join(names)))


def _listener_type(listener_type):
    # pynput 1.8.2 的公开 Xorg 回调会丢失物理键码和事件时间戳。
    if listener_type.__module__ != "pynput.keyboard._xorg":
        return listener_type
    key_press, key_release = listener_type._EVENTS

    class XorgListener(listener_type):
        detail = None
        _pending_release = None

        def _handle_message(self, display, event, injected):
            # X11 传统自动重复以相邻且同时间戳、同键码的 release/press 表示。
            pending = self._pending_release
            self._pending_release = None
            if pending is not None:
                old_display, release = pending
                if (
                    not injected
                    and event.type == key_press
                    and event.detail == release.detail
                    and event.time == release.time
                ):
                    return
                self._forward(old_display, release, False)
            if not injected and event.type == key_release:
                self._pending_release = display, event
            else:
                self._forward(display, event, injected)

        def _forward(self, display, event, injected):
            # 沿用 pynput 的事件转换与同线程回调，只在分派期间公开物理键码。
            self.detail = event.detail
            try:
                super()._handle_message(display, event, injected)
            finally:
                self.detail = None

    return XorgListener


class GlobalHotkey:
    """持有一份监听者，设置改键只替换匹配器。"""

    def __init__(self, log_dir=None):
        self._log_dir = Path(log_dir) if log_dir is not None else None
        self._file_logger = None
        self._file_logger_tried = False
        self._file_logger_lock = threading.Lock()
        self._change_lock = threading.Lock()
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._pending = Queue(maxsize=1)
        self._listener = None
        self._listener_usable = False
        self._stop_worker = None
        self._worker = None
        self._monitor_worker = None
        self._binding = None
        self._callback = None
        self._registered = None
        self._restart_attempts = 0
        self._listener_started_at = 0

    def _get_file_logger(self):
        # 每个实例只使用显式注入的日志目录，pytest 中不写文件。
        if self._file_logger is not None:
            return self._file_logger
        if self._file_logger_tried or self._log_dir is None:
            return logger
        if "PYTEST_CURRENT_TEST" in os.environ:
            return logger
        with self._file_logger_lock:
            if self._file_logger is not None:
                return self._file_logger
            if self._file_logger_tried:
                return logger
            self._file_logger_tried = True
            try:
                self._log_dir.mkdir(parents=True, exist_ok=True)
                path = self._log_dir / "hotkey.log"
                target = logging.Logger("ohmymeme.hotkey.file", logging.INFO)
                target.propagate = False
                handler = logging.FileHandler(str(path), encoding="utf-8")
                handler.setFormatter(
                    logging.Formatter("%(asctime)s %(levelname)s %(message)s")
                )
                target.addHandler(handler)
                self._file_logger = target
                return target
            except OSError as error:
                logger.warning("热键日志初始化失败: %s", error)
                return logger

    def _log_hotkey_event(self, level, msg):
        # 将注册和失败写入常规日志及实例日志。
        target = self._get_file_logger()
        if target is not logger:
            getattr(target, level)(msg)
        getattr(logger, level)(msg)

    def register(self, hotkey, callback):
        """配置全局热键及零参数回调。"""
        with self._lock:
            if self._callback is not None or self._closed.is_set():
                return False
            self._callback = callback
        return self.change(hotkey, lambda: None)

    def change(self, hotkey, persist, *, on_commit=None):
        """验证热键，持久化成功后再启用候选匹配器。"""
        # 改键事务串行，监听状态锁只覆盖准入和提交，关闭可独立撤销监听。
        with self._change_lock:
            if self._closed.is_set() or self._callback is None:
                return False
            disabled = hotkey == "none"
            keyboard = keys = binding = None
            try:
                if not disabled:
                    from pynput import keyboard

                    keys = _parse(keyboard, hotkey)
                    binding = self._make_binding(keyboard, keys)
            except (ImportError, NotImplementedError) as error:
                platform = (
                    "X11 键盘监听" if sys.platform.startswith("linux") else "键盘监听"
                )
                self._log_hotkey_event("warning", f"pynput {platform}不可用: {error}")
                return False
            except (ValueError, OSError) as error:
                self._log_hotkey_event("warning", f"热键验证失败: {error}")
                return False
            with self._lock:
                if self._closed.is_set():
                    return False
                if not disabled and not self._ensure_listener(keyboard, hotkey):
                    return False
                if self._closed.is_set():
                    return False
            persist()
            with self._lock:
                if not self._closed.is_set():
                    self._registered = None if disabled else (hotkey, keys)
                    self._restart_attempts = 0
                    self._replace_binding(binding)
                    if on_commit is not None:
                        on_commit()
                    message = (
                        "全局热键已禁用"
                        if disabled
                        else f"热键匹配器已配置 (pynput): {hotkey}"
                    )
                    self._log_hotkey_event("info", message)
            return True

    def _make_binding(self, keyboard, keys):
        # 每份匹配器携带独立代次，排队中的旧激活会自动失效。
        token = object()

        def activate():
            binding = self._binding
            if binding is None or binding[0] is not token or self._closed.is_set():
                return
            try:
                self._pending.put_nowait(token)
            except Full:
                pass

        return token, keys, keyboard.HotKey(keys, activate)

    def _replace_binding(self, binding):
        # 丢弃上一代未消费的激活，为新匹配器留出投递位置。
        self._binding = None
        try:
            self._pending.get_nowait()
        except Empty:
            pass
        self._binding = binding

    def _ensure_listener(self, keyboard, hotkey):
        # 只在上一份监听已退出时允许安装新监听。
        if self._listener is not None and self._listener.is_alive():
            return self._listener_usable
        self._binding = None
        if not self._start_listener(keyboard, hotkey):
            return False
        self._restart_attempts = 0
        if self._registered is not None:
            # 改键抢先恢复了监听线程时，先接回已提交的快捷键。
            _, keys = self._registered
            self._replace_binding(self._make_binding(keyboard, keys))
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(
                target=self._dispatch,
                name="hotkey-dispatch",
                daemon=True,
            )
            self._worker.start()
        if self._monitor_worker is None:
            self._monitor_worker = threading.Thread(
                target=self._monitor,
                args=(keyboard,),
                name="hotkey-monitor",
                daemon=True,
            )
            self._monitor_worker.start()
        return True

    def _start_listener(self, keyboard, hotkey):
        # 键盘事件只更新匹配器并投递信号，不访问配置、日志或窗口。
        if self._closed.is_set():
            return False
        held = {}
        windows_alt_gr = (
            getattr(keyboard.Key, "alt_gr", None) if sys.platform == "win32" else None
        )
        macos = sys.platform == "darwin"
        modifiers = (
            keyboard.Key.ctrl,
            keyboard.Key.alt,
            keyboard.Key.shift,
            keyboard.Key.cmd,
        )

        def update(key, injected, pressed):
            binding = self._binding
            if injected or self._closed.is_set() or self._listener is not listener:
                return
            detail = getattr(listener, "detail", None)
            if key is None and (pressed or detail is None):
                return
            canonical = listener.canonical(key) if key is not None else None
            physical = key
            if detail is not None:
                physical = detail
            elif isinstance(key, keyboard.KeyCode):
                physical = key.vk if key.vk is not None else canonical
            if pressed:
                if physical in held:
                    return
                matched = canonical
                if binding is not None:
                    if key is windows_alt_gr:
                        matched = key if key in binding[1] else keyboard.Key.alt
                    # Windows 返回未修改字符，原始字符可匹配 Shift/AltGr 标点。
                    char = getattr(key, "char", None)
                    if char and char.isprintable():
                        raw = keyboard.KeyCode.from_char(char.lower())
                        if raw in binding[1]:
                            matched = raw
                held[physical] = (binding, matched)
                if binding is not None:
                    binding[2].press(matched)
            else:
                state = held.pop(physical, None)
                if macos and canonical in modifiers:
                    # Quartz 仅在最后一侧释放时报告修饰键松开。
                    for identity, (owner, matched) in tuple(held.items()):
                        if matched == canonical:
                            del held[identity]
                            if owner is binding:
                                state = owner, matched
                if (
                    detail is None
                    and state is None
                    and isinstance(key, keyboard.KeyCode)
                ):
                    # 某些后端仅给字符的符号码，按 canonical 值补一次匹配。
                    for identity, (_, matched) in held.items():
                        if matched == canonical:
                            state = held.pop(identity)
                            break
                if state is not None:
                    owner, matched = state
                    if (
                        owner is binding
                        and owner is not None
                        and not any(
                            other is owner and value == matched
                            for other, value in held.values()
                        )
                    ):
                        owner[2].release(matched)

        def on_press(key, injected):
            update(key, injected, True)

        def on_release(key, injected):
            update(key, injected, False)

        self._listener_usable = False
        listener = None
        try:
            listener = _listener_type(keyboard.Listener)(
                on_press=on_press, on_release=on_release
            )
            if self._closed.is_set():
                return False
            self._listener = listener
            listener.start()
            # 有界观察线程是否提前退出，is_alive() 无法验证系统钩子的安装或可达性。
            listener.join(timeout=_START_GRACE)
            if sys.platform == "darwin" and not getattr(listener, "IS_TRUSTED", True):
                raise RuntimeError("macOS 尚未授予辅助功能权限")
            if not listener.is_alive():
                raise RuntimeError("键盘监听在启动期间退出")
        except Exception as error:
            backend = "X11" if sys.platform.startswith("linux") else "pynput"
            self._log_hotkey_event(
                "warning", f"{backend} 监听初始化失败 ({hotkey}): {error}"
            )
            if listener is not None and listener.is_alive():
                self._stop_listener(listener)
            return False
        self._listener_usable = True
        self._listener_started_at = time.monotonic()
        return True

    def _monitor(self, keyboard):
        # 只依据监听线程退出进行有限重试，独立于可能阻塞的窗口回调。
        while not self._closed.wait(_CHECK_INTERVAL):
            with self._lock:
                if self._closed.is_set():
                    return
                listener = self._listener
                if listener is None or self._registered is None:
                    continue
                if listener.is_alive():
                    if time.monotonic() - self._listener_started_at >= _STABLE_INTERVAL:
                        self._restart_attempts = 0
                    continue
                if self._restart_attempts >= _RESTART_LIMIT:
                    if self._binding is not None:
                        self._replace_binding(None)
                        self._log_hotkey_event("warning", "热键监听恢复次数已用尽")
                    continue
                self._replace_binding(None)
                if self._restart_attempts == 0:
                    try:
                        listener.join(timeout=0)
                    except Exception as error:
                        self._log_hotkey_event("warning", f"热键监听退出异常: {error}")
                    self._log_hotkey_event("warning", "热键监听已退出，尝试恢复")
                self._restart_attempts += 1
                hotkey, keys = self._registered
                if self._start_listener(keyboard, hotkey):
                    self._replace_binding(self._make_binding(keyboard, keys))
                    self._log_hotkey_event("info", "pynput 监听线程已重启")
                elif self._restart_attempts == _RESTART_LIMIT:
                    self._log_hotkey_event("warning", "热键监听恢复次数已用尽")

    def _dispatch(self):
        # 投递窗口请求与切换绑定串行，旧代次不能在清空窗口槽位后重新入队。
        while not self._closed.is_set():
            try:
                token = self._pending.get(timeout=_CHECK_INTERVAL)
            except Empty:
                continue
            try:
                with self._lock:
                    binding = self._binding
                    listener = self._listener
                    if (
                        binding is not None
                        and token is binding[0]
                        and listener is not None
                        and listener.is_alive()
                        and not self._closed.is_set()
                    ):
                        self._callback()
            except Exception as error:
                self._log_hotkey_event("warning", f"热键激活失败: {error}")

    def _stop_listener(self, listener):
        # X11 的 stop 在初始化期间可能内部等待 ready，因此也放到有界等待之外。
        def stop():
            try:
                listener.stop()
            except Exception as error:
                self._log_hotkey_event("warning", f"停止热键监听失败: {error}")

        deadline = time.monotonic() + _STOP_TIMEOUT
        current = self._stop_worker
        if current is None or current[0] is not listener or not current[1].is_alive():
            worker = threading.Thread(target=stop, name="hotkey-stop", daemon=True)
            self._stop_worker = listener, worker
            worker.start()
        else:
            _, worker = current
        worker.join(timeout=_STOP_TIMEOUT)
        try:
            listener.join(timeout=max(0, deadline - time.monotonic()))
        except Exception as error:
            self._log_hotkey_event("warning", f"热键监听退出异常: {error}")

    def unregister(self):
        """撤销当前代次并有界退出监听。"""
        self._closed.set()
        with self._lock:
            self._binding = None
            listener = self._listener
            workers = self._worker, self._monitor_worker
            if listener is not None and listener.is_alive():
                self._stop_listener(listener)
                if listener.is_alive():
                    self._log_hotkey_event("warning", "热键监听未在规定时间内退出")
        deadline = time.monotonic() + _STOP_TIMEOUT
        for worker in workers:
            if worker is not None and worker is not threading.current_thread():
                worker.join(timeout=max(0, deadline - time.monotonic()))
