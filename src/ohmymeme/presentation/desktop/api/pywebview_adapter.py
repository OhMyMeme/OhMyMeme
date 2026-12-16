"""The only adapter allowed to touch the pywebview runtime object."""

import logging
import threading
import webbrowser
from collections.abc import Sequence
from concurrent.futures import Future, TimeoutError
from contextlib import contextmanager
from platform import system
from typing import Literal, Protocol

from ohmymeme import __repository__

from .permission_dialog import permission_message, windows_permission_dialog
from .windows_file_dialog import windows_file_dialog

logger = logging.getLogger(__name__)
_FOCUS_SEARCH = "if (typeof focusSearch === 'function') focusSearch()"
MAIN_MIN_SIZE = (200, 100)


def _bind_monitor_scale(native):
    # 部分 WinForms 运行时仅更新 DPI，不自动调整无边框窗体的尺寸。
    from System import Action
    from System.Drawing import Size

    scale = native._scale
    size = native.Size
    pending = None
    if scale:
        native.MinimumSize = Size(*(int(n * scale) for n in MAIN_MIN_SIZE))

    def changed(sender, event):
        # 移动与缩放都可能触发换屏，同一个 DPI 只调度一次。
        nonlocal scale, size, pending
        if native.IsDisposed or native.Disposing or not native.IsHandleCreated:
            return
        target = native._scale
        if not target or not scale or target == scale:
            scale, size, pending = target, native.Size, None
            return
        if pending == target:
            return
        pending = target

        def fit():
            # 等原生 DPI 消息处理结束，保留 WinForms 已应用的建议矩形。
            nonlocal scale, size, pending
            if native.IsDisposed or pending != target or native._scale != target:
                return
            previous, old_size = scale, size
            scale, pending = target, None
            resize = native.Size == old_size and str(native.WindowState) == "Normal"
            native.MinimumSize = Size(*(int(n * target) for n in MAIN_MIN_SIZE))
            if resize:
                native.Size = Size(
                    round(old_size.Width * target / previous),
                    round(old_size.Height * target / previous),
                )
            size = native.Size

        native.BeginInvoke(Action(fit))

    native.Move += changed
    native.Resize += changed
    if hasattr(native, "DpiChanged"):
        native.DpiChanged += changed


class Window(Protocol):
    """Minimum pywebview window surface used by the desktop boundary."""

    x: int
    y: int

    def evaluate_js(self, script: str) -> None: ...

    def move(self, x: int, y: int) -> None: ...

    def resize(self, width: int, height: int) -> None: ...

    def minimize(self) -> None: ...

    def create_file_dialog(
        self,
        dialog_kind: str,
        directory: str | None = None,
        allow_multiple: bool = False,
        save_filename: str | None = None,
        file_types: tuple[str, ...] = (),
    ) -> str | tuple[str, ...] | list[str] | None: ...

    def create_confirmation_dialog(self, title: str, message: str) -> bool: ...


class WindowHost(Protocol):
    """Desktop owner that keeps explicit window-role handles."""

    _window: Window | None


class FileDialogValues(Protocol):
    """Dialog enum values exposed by pywebview."""

    OPEN: str
    SAVE: str
    FOLDER: str


class WebViewRuntime(Protocol):
    """Minimum module surface exposed by pywebview."""

    windows: Sequence[Window]
    FileDialog: FileDialogValues


WindowRole = Literal["main", "settings"]


class PyWebViewAdapter:
    """Resolve windows by role and fail closed when the runtime is unavailable."""

    def __init__(
        self, runtime: WebViewRuntime | None, host: WindowHost | None = None
    ) -> None:
        self._runtime = runtime
        self._host = host
        self._dialog_guard = threading.Lock()
        self._active_dialogs: set[int] = set()
        self._native_dialogs = 0
        self._modal_open = False
        self._focus_ready = threading.Condition()
        self._pending_focus = None
        self._focus_worker_started = False
        self._focus_closed = False
        self._minimized_window = None

    def main_window(self) -> Window | None:
        """Return the explicitly owned main window, never a settings window."""
        if self._host is not None:
            return self._host._window
        return self._window_at(0)

    def settings_window(self) -> Window | None:
        """Return the explicitly owned settings window, never a guessed window."""
        owned = getattr(self._host, "_settings_window", None)
        if owned is not None:
            return owned
        return self._window_at(1)

    def window(self, role: WindowRole) -> Window | None:
        """Resolve a named desktop window."""
        if role == "main":
            return self.main_window()
        return self.settings_window()

    def evaluate_main(self, script: str) -> bool:
        """Evaluate JavaScript in the main window when it exists."""
        window = self.main_window()
        if window is None:
            return False
        try:
            window.evaluate_js(script)
        except (AttributeError, RuntimeError, TypeError):
            return False
        return True

    def set_main_visibility(
        self, window, visible, can_change, *, position=None, skip_minimized=False
    ):
        # WinForms 直接在原生线程执行显隐及置顶，委托内再次核对请求。
        native = getattr(window, "native", None)
        windows = system() == "Windows"
        if windows and getattr(native, "IsHandleCreated", False):
            from System import Action

            changed = False

            def change():
                nonlocal changed
                if (
                    window.native is not native
                    or native.IsDisposed
                    or native.Disposing
                    or not can_change()
                ):
                    return
                if visible:
                    try:
                        state = native.WindowState
                        if str(state) == "Minimized" and can_change():
                            native.WindowState = type(state).Normal
                            changed = native.Visible
                        if position is not None and can_change():
                            from System.Drawing import Point

                            # 复用 pywebview 的逻辑坐标比例，移动时保持当前可见状态。
                            x, y = position
                            scale = native._scale
                            native.Location = Point(int(x * scale), int(y * scale))
                    except Exception as e:
                        logger.warning("restore or move window error: %s", e)
                    if not can_change():
                        return
                    try:
                        native.TopMost = True
                        native.TopMost = False
                    except Exception as e:
                        logger.debug("raise main window: %s", e)
                    if not can_change():
                        return
                    native.Show()
                    changed = True
                    try:
                        native.Activate()
                    except Exception as e:
                        logger.debug("activate main window: %s", e)
                else:
                    if skip_minimized and str(native.WindowState) == "Minimized":
                        # 最后一次原生检查改变了切换方向，交给显示路径定位。
                        changed = None
                        return
                    if not can_change():
                        return
                    native.Hide()
                    changed = True

            if native.InvokeRequired:
                native.Invoke(Action(change))
            else:
                change()
            return changed

        if not can_change():
            return False
        if visible:
            try:
                if self.main_window_minimized(window) and can_change():
                    window.restore()
                    self._minimized_window = None
                if position is not None and can_change():
                    window.move(*position)
            except Exception as e:
                logger.warning("restore or move window error: %s", e)
            if not can_change():
                return False
            if not windows:
                try:
                    window.on_top = True
                    window.on_top = False
                except Exception as e:
                    logger.debug("raise main window: %s", e)
            if not can_change():
                return False
            window.show()
        else:
            window.hide()
        return True

    def main_window_minimized(self, window):
        # WinForms 事件可能迟到，执行前读取当前原生状态。
        if system() == "Windows" and window is not None:
            try:
                return str(window.native.WindowState) == "Minimized"
            except Exception as e:
                logger.debug("read main window state: %s", e)
        # GTK 和 Cocoa 在系统恢复时设置事件，直接读标志避免迟到的回调。
        return (
            window is not None
            and self._minimized_window is window
            and not window.events.restored.is_set()
        )

    def focus_main_search(self, window, can_focus):
        # 搜索聚焦只对仍然有效的主窗口执行。
        if not can_focus():
            return
        platform_name = system()
        if platform_name != "Windows":
            if not self._post_webkit_focus(window, can_focus, platform_name):
                self._queue_search_focus(window, can_focus)
            return

        try:
            from System import Action

            native = getattr(window, "native", None)
            if native is None or native.IsDisposed or not native.IsHandleCreated:
                return

            def focus():
                try:
                    if (
                        not can_focus()
                        or window.native is not native
                        or native.IsDisposed
                        or native.Disposing
                        or not native.IsHandleCreated
                        or not native.Visible
                    ):
                        return
                    core = native.webview.CoreWebView2
                    if core is not None:
                        core.ExecuteScriptAsync(_FOCUS_SEARCH)
                except Exception as e:
                    logger.debug("focus main search: %s", e)

            native.BeginInvoke(Action(focus))
        except Exception as e:
            logger.debug("dispatch main search focus: %s", e)

    def _post_webkit_focus(self, window, can_focus, platform_name):
        # GTK 与 Cocoa 的原生 WebKit API 返回后由 GUI 自行完成脚本执行。
        try:
            backend = window.gui
            native = window.native
            instances = backend.BrowserView.instances
            if platform_name == "Linux":
                post = backend.glib.idle_add
            elif platform_name == "Darwin":
                post = backend.AppHelper.callAfter
            else:
                return False

            def focus():
                try:
                    view = instances.get(window.uid)
                    if view is None or view.window is not native or not can_focus():
                        return
                    browser = view.webview
                    if platform_name == "Darwin":
                        browser.evaluateJavaScript_completionHandler_(
                            _FOCUS_SEARCH, None
                        )
                    elif hasattr(browser, "evaluate_javascript"):
                        browser.evaluate_javascript(
                            _FOCUS_SEARCH, len(_FOCUS_SEARCH), None, None, None, None
                        )
                    else:
                        browser.run_javascript(_FOCUS_SEARCH, None, None, None)
                except Exception as e:
                    logger.debug("focus main search in WebKit: %s", e)

            post(focus)
            return True
        except Exception as e:
            logger.debug("dispatch main search focus in WebKit: %s", e)
            return False

    def _queue_search_focus(self, window, can_focus):
        # 其他后端的同步 JS 调用只占用一个独立消费者及一个待处理槽位。
        with self._focus_ready:
            if self._focus_closed:
                return
            self._pending_focus = (window, can_focus)
            if not self._focus_worker_started:
                threading.Thread(
                    target=self._consume_search_focus,
                    name="desktop-search-focus",
                    daemon=True,
                ).start()
                self._focus_worker_started = True
            self._focus_ready.notify()

    def _consume_search_focus(self):
        # 窗口线程可以在后端等待脚本时继续显隐。
        while True:
            with self._focus_ready:
                while self._pending_focus is None and not self._focus_closed:
                    self._focus_ready.wait()
                if self._focus_closed:
                    return
                window, can_focus = self._pending_focus
                self._pending_focus = None
            try:
                if can_focus():
                    window.evaluate_js(_FOCUS_SEARCH)
            except Exception as e:
                logger.debug("focus main search: %s", e)

    def close_search_focus(self):
        # 清空聚焦队列，已经进入后端等待的消费者自行结束。
        with self._focus_ready:
            self._focus_closed = True
            self._pending_focus = None
            self._focus_ready.notify_all()

    def dialog_open(self):
        # 网页弹层与原生对话框可以重叠，最后一层关闭才恢复热键。
        with self._dialog_guard:
            return (
                self._modal_open
                or self._native_dialogs > 0
                or bool(self._active_dialogs)
            )

    def set_modal_open(self, opened):
        # 只同步页面弹层，原生对话框独立计数。
        with self._dialog_guard:
            self._modal_open = opened
        if opened:
            self._discard_hotkey()

    def _discard_hotkey(self):
        # 离开对话框后不得重放先前排队的显隐请求。
        discard = getattr(self._host, "discard_pending_hotkey_toggle", None)
        if discard is not None:
            discard()

    @contextmanager
    def _native_dialog(self):
        # 原生调用失败或用户取消时也释放本层。
        with self._dialog_guard:
            self._native_dialogs += 1
        try:
            self._discard_hotkey()
            yield
        finally:
            with self._dialog_guard:
                self._native_dialogs -= 1

    def file_dialog(
        self,
        role: WindowRole,
        kind: Literal["open", "save", "folder"],
        allow_multiple: bool = False,
        file_types: tuple[str, ...] = (),
        save_filename: str | None = None,
        directory: str = "",
    ) -> str | tuple[str, ...] | list[str] | None:
        """用户取消返回空元组，选择器不可用返回 None。"""
        window = self.window(role)
        runtime = self._runtime
        if window is None or runtime is None:
            return None
        window_id = id(window)
        with self._dialog_guard:
            if window_id in self._active_dialogs:
                return None
            self._active_dialogs.add(window_id)
        try:
            self._discard_hotkey()
            if system() == "Windows":
                native = getattr(window, "native", None)
                hwnd = int(native.Handle.ToInt64()) if native is not None else 0
                if not hwnd:
                    return None
                return (
                    windows_file_dialog(
                        kind,
                        hwnd,
                        directory,
                        allow_multiple,
                        save_filename or "",
                        file_types,
                    )
                    or ()
                )
            dialog_kind = getattr(runtime.FileDialog, kind.upper())
            return (
                window.create_file_dialog(
                    dialog_kind,
                    directory,
                    allow_multiple,
                    save_filename or "",
                    file_types,
                )
                or ()
            )
        except Exception as e:
            logger.warning("file dialog error (kind=%s): %s", kind, e)
            return None
        finally:
            with self._dialog_guard:
                self._active_dialogs.remove(window_id)

    def move(self, role: WindowRole, dx: int, dy: int) -> bool:
        """Move a named window by a delta, returning false when not ready."""
        window = self.window(role)
        if window is None:
            return False
        try:
            window.move(window.x + dx, window.y + dy)
        except (AttributeError, RuntimeError, TypeError):
            return False
        return True

    # 在 WinForms 创建控件后绑定，首次按下即由 WebView2 命中原生标题栏。
    def bind_windows_titlebar(self, window):
        # before_show 和初始化完成事件均在窗体线程执行，静默启动也会触发。
        def before_show():
            if self.main_window() is not window:
                return
            native = window.native

            try:
                if hasattr(native.webview, "CoreWebView2InitializationCompleted"):
                    _bind_monitor_scale(native)
            except Exception as error:
                logger.debug("bind WinForms monitor DPI: %s", error)

            # 旧版 WebView2 不支持非客户区时，保留页面的拖动回退。
            def enable(view, event):
                if event is not None and not event.IsSuccess:
                    return
                if self.main_window() is not window or window.native is not native:
                    return
                try:
                    view.CoreWebView2.Settings.IsNonClientRegionSupportEnabled = True
                except Exception as error:
                    logger.debug("enable WebView2 titlebar: %s", error)

            try:
                view = native.webview
                if view.CoreWebView2 is None:
                    view.CoreWebView2InitializationCompleted += enable
                else:
                    enable(view, None)
            except Exception as error:
                logger.debug("bind WebView2 titlebar: %s", error)

        if hasattr(window.events, "before_show"):
            window.events.before_show += before_show

    # 仅当页面实际收到鼠标按下时回退到 WinForms 标题栏拖动。
    def _windows_drag(self, role, window, native):
        import ctypes
        from ctypes import wintypes

        handled = False
        try:
            from System import Action

            user32 = ctypes.WinDLL("user32")
            user32.GetForegroundWindow.restype = wintypes.HWND
            send = user32.SendMessageW
            send.argtypes = [
                wintypes.HWND,
                wintypes.UINT,
                wintypes.WPARAM,
                wintypes.LPARAM,
            ]
            send.restype = ctypes.c_ssize_t

            # Bridge 请求到达时可能已松键、切换窗口或关闭窗体。
            def begin():
                nonlocal handled
                primary = 0x02 if user32.GetSystemMetrics(23) else 0x01  # SM_SWAPBUTTON
                if (
                    self.window(role) is not window
                    or native.IsDisposed
                    or not native.Visible
                    or user32.GetForegroundWindow() != native.Handle.ToInt64()
                    or not user32.GetAsyncKeyState(primary) & 0x8000
                ):
                    handled = True
                    return
                point = wintypes.POINT()
                if not user32.GetCursorPos(ctypes.byref(point)):
                    return
                coords = (point.x & 0xFFFF) | ((point.y & 0xFFFF) << 16)
                handle = native.Handle.ToInt64()
                # 释放捕获后不能再用页面累计的位移重放这次手势。
                handled = True
                user32.ReleaseCapture()
                send(handle, 0x00A1, 2, coords)  # WM_NCLBUTTONDOWN, HTCAPTION

            if native.InvokeRequired:
                native.Invoke(Action(begin))
            else:
                begin()
        except Exception as error:
            logger.debug("start native window drag: %s", error)
        return handled

    def start_window_drag(self, role, button, root_x, root_y):
        """优先使用平台原生标题栏拖动。"""
        if button != 1:
            return False

        window = self.window(role)
        if window is None:
            return False
        native = getattr(window, "native", None)
        if native is None:
            return False
        platform = system()
        if platform == "Windows":
            return self._windows_drag(role, window, native)
        if platform != "Linux":
            return False
        try:
            from gi.repository import Gdk, GLib

            GLib.idle_add(
                native.begin_move_drag, button, root_x, root_y, Gdk.CURRENT_TIME
            )
            return True
        except Exception:
            return False

    @staticmethod
    def open_project_page():
        # 目标由应用元数据固定，Bridge 不接收 URL。
        try:
            return webbrowser.open(f"https://github.com/{__repository__}")
        except (OSError, webbrowser.Error) as error:
            logger.debug("open project page: %s", error)
            return False

    def minimize_window(self):
        # 由系统保留任务栏入口，现有最小化事件负责结束显示会话。
        window = self.main_window()
        if window is None:
            return False
        try:
            if system() != "Windows":
                window.events.restored.clear()
                self._minimized_window = window
            window.minimize()
        except Exception as error:
            self._minimized_window = None
            logger.debug("minimize main window: %s", error)
            return False
        return True

    def resize_main_window(self, width, height):
        # pywebview 使用逻辑像素，边界与创建窗口时一致。
        window = self.main_window()
        if window is None:
            return False
        try:
            min_width, min_height = MAIN_MIN_SIZE
            window.resize(max(width, min_width), max(height, min_height))
        except Exception as error:
            logger.debug("resize main window: %s", error)
            return False
        return True

    def start_window_resize(self, button, root_x, root_y):
        # GTK 原生缩放必须由 GUI 线程发起，回报分派失败以启用尺寸回退。
        if system() != "Linux" or button != 1:
            return False
        window = self.main_window()
        native = getattr(window, "native", None)
        begin_resize = getattr(native, "begin_resize_drag", None)
        if not callable(begin_resize):
            return False
        try:
            from gi.repository import Gdk, GLib

            started = Future()

            def begin():
                # 已超时或窗口已替换时，避免迟到的拖拽与前端回退并行。
                if not started.set_running_or_notify_cancel():
                    return False
                try:
                    if self.main_window() is not window or window.native is not native:
                        started.set_result(False)
                    else:
                        begin_resize(
                            Gdk.WindowEdge.SOUTH_EAST,
                            button,
                            root_x,
                            root_y,
                            Gdk.CURRENT_TIME,
                        )
                        started.set_result(True)
                except Exception as error:
                    started.set_exception(error)
                return False

            if GLib.MainContext.default().is_owner():
                begin()
            else:
                GLib.idle_add(begin)
            try:
                return started.result(timeout=0.25)
            except TimeoutError:
                return not started.cancel()
        except Exception as error:
            logger.debug("start native window resize: %s", error)
            return False

    # 安装只能经主窗口确认，已取消的对话框不得再次询问。
    def confirm_install(self, request):
        window = self.main_window()
        if window is None:
            return False
        if system() == "Windows":
            try:
                with self._native_dialog():
                    return windows_permission_dialog(getattr(window, "native"), request)
            except Exception:
                logger.exception("无法打开插件权限窗口")
                raise RuntimeError("dialog_unavailable") from None
        return self.confirm("main", "插件权限确认", permission_message(request)) is True

    def confirm(self, role: WindowRole, title: str, message: str) -> bool | None:
        """在指定窗口请求通用原生确认，不可用时返回 None。"""
        window = self.window(role)
        if window is None:
            return None
        try:
            with self._native_dialog():
                return bool(window.create_confirmation_dialog(title, message))
        except (AttributeError, RuntimeError, TypeError):
            return None

    def _window_at(self, index: int) -> Window | None:
        runtime = self._runtime
        if runtime is None:
            return None
        windows = runtime.windows
        if index >= len(windows):
            return None
        return windows[index]
