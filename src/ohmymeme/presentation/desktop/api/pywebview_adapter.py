"""The only adapter allowed to touch the pywebview runtime object."""

import logging
import threading
from collections.abc import Sequence
from platform import system
from typing import Literal, Protocol

from .windows_file_dialog import windows_file_dialog

logger = logging.getLogger(__name__)
_FOCUS_SEARCH = "if (typeof focusSearch === 'function') focusSearch()"


class Window(Protocol):
    """Minimum pywebview window surface used by the desktop boundary."""

    x: int
    y: int

    def evaluate_js(self, script: str) -> None: ...

    def move(self, x: int, y: int) -> None: ...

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
    _settings_window: Window | None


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
        self._focus_ready = threading.Condition()
        self._pending_focus = None
        self._focus_worker_started = False
        self._focus_closed = False

    def main_window(self) -> Window | None:
        """Return the explicitly owned main window, never a settings window."""
        owned = getattr(self._host, "_window", None)
        if owned is not None:
            return owned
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

    @staticmethod
    def main_window_minimized(window):
        # WinForms 事件可能迟到，执行前读取当前原生状态。
        if system() == "Windows" and window is not None:
            try:
                return str(window.native.WindowState) == "Minimized"
            except Exception as e:
                logger.debug("read main window state: %s", e)
        return False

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

    def file_dialog(
        self,
        role: WindowRole,
        kind: Literal["open", "save", "folder"],
        allow_multiple: bool = False,
        file_types: tuple[str, ...] = (),
        save_filename: str | None = None,
        directory: str = "",
    ) -> str | tuple[str, ...] | list[str] | None:
        """Open a role-specific native dialog, returning None when unavailable."""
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
            if system() == "Windows":
                native = getattr(window, "native", None)
                hwnd = int(native.Handle.ToInt64()) if native is not None else 0
                if not hwnd:
                    return None
                return windows_file_dialog(
                    kind,
                    hwnd,
                    directory,
                    allow_multiple,
                    save_filename or "",
                    file_types,
                )
            dialog_kind = getattr(runtime.FileDialog, kind.upper())
            return window.create_file_dialog(
                dialog_kind,
                directory,
                allow_multiple,
                save_filename or "",
                file_types,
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

    def start_window_drag(self, role, button, root_x, root_y):
        """Linux 使用合成器的原生拖动接口。"""
        import platform

        if platform.system() != "Linux":
            return False
        window = self.window(role)
        if window is None:
            return False
        try:
            from gi.repository import Gdk, GLib

            native = getattr(window, "native", None)
            if native is None:
                return False
            GLib.idle_add(
                native.begin_move_drag, button, root_x, root_y, Gdk.CURRENT_TIME
            )
            return True
        except Exception:
            return False

    def confirm(self, role: WindowRole, title: str, message: str) -> bool | None:
        """在指定窗口请求通用原生确认，不可用时返回 None。"""
        window = self.window(role)
        if window is None:
            return None
        try:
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
