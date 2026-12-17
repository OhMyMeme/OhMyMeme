import ctypes
import logging
import os
from ctypes import wintypes
from platform import system
from threading import Lock, RLock
from time import monotonic, sleep

logger = logging.getLogger(__name__)

_GWL_EXSTYLE = -20
_WS_EX_NOACTIVATE = 0x08000000
_SW_SHOWNA = 8
_HWND_TOPMOST = -1
_HWND_NOTOPMOST = -2
_SWP_KEEP_BOUNDS_NOACTIVATE = 0x0001 | 0x0002 | 0x0010  # NOSIZE | NOMOVE | NOACTIVATE
_WM_MOUSEACTIVATE = 0x0021
_WM_NCDESTROY = 0x0082
_MA_NOACTIVATE = 3
_GUI_BUSY = 0x02 | 0x04 | 0x08 | 0x10  # Move/size and menu modes.
_VK_CONTROL = 0x11
_VK_V = 0x56
_VK_RETURN = 0x0D
_BLOCKING_KEYS = (0x10, 0x12, 0x5B, 0x5C, _VK_V, _VK_RETURN)
_CTRL_RELEASE_TIMEOUT = 0.5
_CTRL_RELEASE_INTERVAL = 0.01
_PASTE = ((_VK_CONTROL, False), (_VK_V, False), (_VK_V, True), (_VK_CONTROL, True))
_ENTER = ((_VK_RETURN, False), (_VK_RETURN, True))
_api_lock = Lock()
_api = None


class _GuiThreadInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hwndActive", wintypes.HWND),
        ("hwndFocus", wintypes.HWND),
        ("hwndCapture", wintypes.HWND),
        ("hwndMenuOwner", wintypes.HWND),
        ("hwndMoveSize", wintypes.HWND),
        ("hwndCaret", wintypes.HWND),
        ("rcCaret", wintypes.RECT),
    ]


class _KeyboardInput(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _MouseInput(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _InputData(ctypes.Union):
    _fields_ = [("keyboard", _KeyboardInput), ("mouse", _MouseInput)]


class _Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("data", _InputData)]


class _WindowsFocus:
    # 声明 Win32 ABI，保留 HWND、回调返回值和 INPUT 的原生指针宽度。
    def __init__(self):
        user = ctypes.WinDLL("user32", use_last_error=True)
        controls = ctypes.WinDLL("comctl32", use_last_error=True)
        hwnd = wintypes.HWND
        int_ = ctypes.c_int
        uint = wintypes.UINT
        bool_ = wintypes.BOOL
        long = wintypes.LONG
        size = ctypes.c_size_t
        result = ctypes.c_ssize_t
        message = (hwnd, uint, wintypes.WPARAM, wintypes.LPARAM)
        subclass_proc = ctypes.WINFUNCTYPE(result, *message, size, size)

        self.foreground = self._bind(user, "GetForegroundWindow", hwnd)
        self.set_foreground = self._bind(user, "SetForegroundWindow", bool_, hwnd)
        self._thread_pid = self._bind(
            user, "GetWindowThreadProcessId", uint, hwnd, ctypes.POINTER(wintypes.DWORD)
        )
        self._thread_info = self._bind(
            user,
            "GetGUIThreadInfo",
            bool_,
            wintypes.DWORD,
            ctypes.POINTER(_GuiThreadInfo),
        )
        self._is_child = self._bind(user, "IsChild", bool_, hwnd, hwnd)
        self._get_style = self._bind(user, "GetWindowLongW", long, hwnd, ctypes.c_int)
        self._set_style = self._bind(
            user, "SetWindowLongW", long, hwnd, ctypes.c_int, long
        )
        self._show_window = self._bind(user, "ShowWindow", bool_, hwnd, ctypes.c_int)
        self._set_window_pos = self._bind(
            user, "SetWindowPos", bool_, hwnd, hwnd, int_, int_, int_, int_, uint
        )
        self._is_visible = self._bind(user, "IsWindowVisible", bool_, hwnd)
        self._key_state = self._bind(
            user, "GetAsyncKeyState", ctypes.c_short, ctypes.c_int
        )
        self._send = self._bind(
            user, "SendInput", uint, uint, ctypes.POINTER(_Input), ctypes.c_int
        )
        self._subclass = self._bind(
            controls, "SetWindowSubclass", bool_, hwnd, subclass_proc, size, size
        )
        self._remove = self._bind(
            controls, "RemoveWindowSubclass", bool_, hwnd, subclass_proc, size
        )
        self._default = self._bind(controls, "DefSubclassProc", result, *message)
        self._mouse_proc = subclass_proc(self._mouse_activate)

    # 绑定具有完整参数和返回值类型的原生函数。
    @staticmethod
    def _bind(dll, name, result, *args):
        function = getattr(dll, name)
        function.argtypes = args
        function.restype = result
        return function

    # 捕获窗口句柄及其拥有线程和进程，拒绝已消失的句柄。
    def identity(self, hwnd):
        pid = wintypes.DWORD()
        tid = self._thread_pid(hwnd, ctypes.byref(pid)) if hwnd else 0
        return (hwnd, tid, pid.value) if tid and pid.value else None

    # 使用前台线程的原生焦点快照，包含 WebView2 等跨线程子窗口。
    def external_target(self):
        top = self.identity(self.foreground())
        if top is None or top[2] == os.getpid():
            return None
        hwnd, tid, _ = top
        info = _GuiThreadInfo(cbSize=ctypes.sizeof(_GuiThreadInfo))
        if (
            not self._thread_info(tid, ctypes.byref(info))
            or info.hwndActive != hwnd
            or info.flags & _GUI_BUSY
            or info.hwndCapture
        ):
            return None
        focus = self.identity(info.hwndFocus)
        if (
            focus is None
            or (focus[0] != hwnd and not self._is_child(hwnd, focus[0]))
            or self.foreground() != hwnd
        ):
            return None
        return top, focus

    # 检查正在按住的修饰键和发送所用的键。
    def keys_idle(self, *, allow_ctrl=False):
        if not allow_ctrl and self._key_state(_VK_CONTROL) & 0x8000:
            return False
        return not any(self._key_state(key) & 0x8000 for key in _BLOCKING_KEYS)

    # 按键批量入队，部分成功时仅释放本次已经按下的键。
    def send_keys(self, keys):
        count = self._send_batch(keys)
        if count == len(keys):
            return True
        pressed = {}
        for key, up in keys[:count]:
            if up:
                pressed.pop(key, None)
            else:
                pressed[key] = True
        if pressed:
            self._send_batch(tuple((key, True) for key in reversed(pressed)))
        return False

    # 写入 INPUT 的键盘成员，联合体维持 Windows 所需的结构尺寸。
    def _send_batch(self, keys):
        inputs = (_Input * len(keys))()
        for event, (key, up) in zip(inputs, keys):
            event.type = 1  # INPUT_KEYBOARD
            event.data.keyboard = _KeyboardInput(wVk=key, dwFlags=0x0002 if up else 0)
        return self._send(len(inputs), inputs, ctypes.sizeof(_Input))

    # 在窗体线程安装鼠标激活处理，保留点击事件向 WebView2 传递。
    def activation_mode(self, hwnd, native, no_activate):
        if no_activate:
            owner = self.identity(hwnd)
            if owner is None or not self._subclass(hwnd, self._mouse_proc, 1, hwnd):
                return False
            view = getattr(native, "webview", None)
            if view is not None and view.IsHandleCreated:
                child = view.Handle.ToInt64()
                identity = self.identity(child)
                # Comctl32 只允许在所属线程子类化，外进程渲染窗口由父链处理。
                if (
                    identity is not None
                    and identity[1:] == owner[1:]
                    and self._is_child(hwnd, child)
                    and not self._subclass(child, self._mouse_proc, 1, hwnd)
                ):
                    return False
        ctypes.set_last_error(0)
        style = self._get_style(hwnd, _GWL_EXSTYLE)
        if not style and ctypes.get_last_error():
            return False
        updated = (
            style | _WS_EX_NOACTIVATE if no_activate else style & ~_WS_EX_NOACTIVATE
        )
        if updated != style:
            ctypes.set_last_error(0)
            previous = self._set_style(hwnd, _GWL_EXSTYLE, updated)
            if not previous and ctypes.get_last_error():
                return False
        return True

    # 保持 SW_SHOWNA 的 WM_SHOWWINDOW 通知，让 WinForms 同步 Visible。
    def show(self, hwnd, native, no_activate, *, topmost=None):
        if not self.activation_mode(hwnd, native, no_activate):
            return False
        # ShowWindow 返回先前的可见性，显示结果须另外查询。
        self._show_window(hwnd, _SW_SHOWNA)
        if not self._is_visible(hwnd):
            return False
        # 复用隐藏窗时在显示后重新设置层级，保留外部输入焦点和跨屏定位。
        if topmost is not None:
            order = _HWND_TOPMOST if topmost else _HWND_NOTOPMOST
            if not self._set_window_pos(
                hwnd, order, 0, 0, 0, 0, _SWP_KEEP_BOUNDS_NOACTIVATE
            ):
                logger.warning(
                    "悬浮窗层级设置失败，WinError=%s", ctypes.get_last_error()
                )
        return True

    # 只在无激活模式拦截鼠标激活，在 HWND 销毁时移除子类。
    def _mouse_activate(self, hwnd, message, wparam, lparam, subclass_id, owner):
        if message == _WM_MOUSEACTIVATE:
            if self._get_style(owner, _GWL_EXSTYLE) & _WS_EX_NOACTIVATE:
                return _MA_NOACTIVATE
        if message == _WM_NCDESTROY:
            self._remove(hwnd, self._mouse_proc, subclass_id)
        return self._default(hwnd, message, wparam, lparam)


# 保留子类回调直到进程退出，避免窗体仍存活时回调被回收。
def _windows_focus():
    global _api
    with _api_lock:
        if _api is None:
            _api = _WindowsFocus()
        return _api


class FloatingFocus:
    # 同一捕获可在成功后保留，搜索窗口仅对当前捕获有效。
    def __init__(self):
        self._lock = RLock()
        self._generation = 0
        self._target = None
        self._search_window = None

    # 在热键回调中记录前台窗口及控件身份。
    def capture(self):
        with self._lock:
            self.clear()
            if system() == "Windows":
                try:
                    self._target = _windows_focus().external_target()
                except Exception:
                    logger.debug("Capture floating window target failed", exc_info=True)
            return self._target is not None

    # 撤销当前目标及尚未执行的窗口线程回调。
    def clear(self):
        with self._lock:
            self._generation += 1
            self._target = None
            self._search_window = None

    # 显示普通窗口或切换到 Windows 的无激活模式。
    def show(self, window, *, topmost=True):
        if system() != "Windows":
            window.show()
            return True

        # WinForms 的 Activated 回调也使用 pywebview 的 focus 标志。
        def show(api, native, hwnd):
            window.focus = False
            return api.show(hwnd, native, True, topmost=topmost)

        return self._on_window_thread(window, show)

    # 允许搜索窗口取得前台，并将原生键盘焦点交给 WebView。
    def activate(self, window):
        if system() != "Windows":
            return self.show(window)
        with self._lock:
            generation = self._generation

        # 只有从同一外部控件接手的搜索窗口才可恢复该控件。
        def activate(api, native, hwnd):
            with self._lock:
                if generation != self._generation:
                    return False
                owner = api.identity(hwnd)
                search = (window, owner)
                if not api.show(hwnd, native, False):
                    self.clear()
                    return False
                foreground = api.foreground()
                if self._target and (
                    foreground != hwnd or search != self._search_window
                ):
                    if api.external_target() != self._target:
                        self.clear()
                # 本地 WinForms 的 Activated 回调会按 focus 重新添加 NOACTIVATE。
                window.focus = True
                if foreground != hwnd:
                    api.set_foreground(hwnd)
                if api.foreground() != hwnd:
                    self.clear()
                    window.focus = False
                    api.activation_mode(hwnd, native, True)
                    return False
                if owner and self._target and generation == self._generation:
                    self._search_window = search
                view = getattr(native, "webview", None)
                return bool(view.Focus() if view is not None else native.Focus())

        return self._on_window_thread(window, activate)

    # 预留捕获以串行发送，全成功时可继续使用同一目标。
    def deliver(self, window, send=False, *, keep=False, wait_ctrl=False):
        if system() != "Windows":
            return False
        with self._lock:
            target = self._target
            if target is None:
                return False
            search = self._search_window
            self.clear()
            generation = self._generation
        top, focus = target

        # 在等待和恢复前核对搜索窗及原目标的原生身份。
        def can_restore(api, hwnd):
            return (
                search is not None
                and search[0] is window
                and search[1] == api.identity(hwnd)
                and api.identity(top[0]) == top
                and api.identity(focus[0]) == focus
                and api.foreground() == hwnd
            )

        # 只有 Ctrl 可延迟松开，等待期间不持锁、不占用 WinForms 线程。
        def wait_for_ctrl():
            try:
                api = _windows_focus()
                deadline = monotonic() + _CTRL_RELEASE_TIMEOUT
                while True:
                    with self._lock:
                        if (
                            generation != self._generation
                            or not api.keys_idle(allow_ctrl=True)
                            or (
                                api.external_target() != target
                                and not can_restore(api, api.foreground())
                            )
                        ):
                            return False
                        if api.keys_idle():
                            return True
                    remaining = deadline - monotonic()
                    native = window.native
                    if remaining <= 0 or native is None or not native.InvokeRequired:
                        return False
                    sleep(min(_CTRL_RELEASE_INTERVAL, remaining))
                    if monotonic() >= deadline:
                        return False
            except Exception:
                logger.debug(
                    "Wait for floating window Ctrl release failed", exc_info=True
                )
                return False

        # 仅从本次主动激活的搜索窗口恢复，外部控件焦点由 Windows 管理。
        def deliver(api, native, hwnd):
            with self._lock:
                if generation != self._generation or not api.keys_idle():
                    return False
                if api.foreground() == hwnd:
                    if not can_restore(api, hwnd):
                        return False
                    api.set_foreground(top[0])
                    if api.foreground() != top[0]:
                        return False
                if generation != self._generation:
                    return False
                if (
                    search is not None
                    and search[0] is window
                    and search[1] == api.identity(hwnd)
                ):
                    window.focus = False
                    if not api.activation_mode(hwnd, native, True):
                        return False
                if not ready(api) or not api.send_keys(_PASTE):
                    return False
                if send:
                    try:
                        if not ready(api) or not api.send_keys(_ENTER):
                            return "pasted"
                    except Exception:
                        logger.debug("Send floating window Enter failed", exc_info=True)
                        return "pasted"
                if keep and generation == self._generation:
                    self._target = target
                return True

        # SendInput 指向系统前台队列，因此这里紧邻每次入队重新取样。
        def ready(api):
            return (
                generation == self._generation
                and api.keys_idle()
                and api.external_target() == target
            )

        if wait_ctrl and not wait_for_ctrl():
            return False
        return self._on_window_thread(window, deliver)

    # 获取 WinForms 句柄并操作控件只在其所属线程进行。
    @staticmethod
    def _on_window_thread(window, operation):
        result = False
        try:
            native = window.native
            if native is None:
                return False

            # 在排队后的实际执行时复核窗体生命周期。
            def run():
                nonlocal result
                if (
                    window.native is native
                    and not native.IsDisposed
                    and native.IsHandleCreated
                ):
                    hwnd = native.Handle.ToInt64()
                    if hwnd:
                        result = operation(_windows_focus(), native, hwnd)

            if not native.IsHandleCreated:
                return False
            if native.InvokeRequired:
                from System import Action

                native.Invoke(Action(run))
            else:
                run()
        except Exception:
            logger.debug("Floating window focus operation failed", exc_info=True)
        return result
