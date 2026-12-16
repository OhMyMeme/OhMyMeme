"""PyWebView 窗口管理与桌面装配。"""

import ctypes
import logging
import math
import os
import platform
import socket
import threading
import time
from ctypes import wintypes
from functools import cached_property
from pathlib import Path

# WSL 环境强制软件渲染（必须在导入 webview/GUI 之前设置）
if platform.system() == "Linux":
    try:
        with open("/proc/version", "r", encoding="utf-8") as _f:
            if "microsoft" in _f.read().lower():
                os.environ["MESA_LOADER_DRIVER_OVERRIDE"] = "llvmpipe"
                os.environ["LIBGL_ALWAYS_SOFTWARE"] = "1"
                os.environ["VK_ICD_FILENAMES"] = ""
    except Exception:
        pass

try:
    import webview

    HAS_WEBVIEW = True
except ImportError:
    HAS_WEBVIEW = False

try:
    import bottle

    HAS_BOTTLE = True
except ImportError:
    HAS_BOTTLE = False

from ohmymeme.presentation.desktop.imports import import_paths

from .api.facades import JsApi, SettingsApi
from .api.pywebview_adapter import MAIN_MIN_SIZE, PyWebViewAdapter
from .api.shared import _webview_adapter
from .bottle_app import (
    ThreadingWSGIServer,
    create_bottle_app,
    install_security_hooks,
)
from .media import find_meme_file, thumbnail_path
from .routes.extensions import register_extension_routes
from .routes.pages import STATIC_MIME_TYPES

logger = logging.getLogger(__name__)

# 分页：主窗口单页展示的表情包数量（与前端 useMemes.ts MEME_PAGE 保持一致）
MEME_PAGE = 200
HTML_DIR = Path(__file__).resolve().parents[3] / "webui"
RESOURCES_DIR = Path(__file__).resolve().parents[3] / "resources"
_MAIN_SIZE = (960, 640)
_MAIN_MAX_SIZE = (8000, 6000)

# 静态资源扩展名 → 强制 Content-Type：本机 mimetypes/注册表 .js 映射可能为
# text/plain，叠加 nosniff 会被 Chromium 拒执行脚本
_STATIC_MIME_TYPES = STATIC_MIME_TYPES

# ─── 工具函数  ───


class _MonitorInfo(ctypes.Structure):
    _fields_ = (
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    )


def _uses_physical_pixels(window):
    # pywebview 的旧 WinForms 后端固定以 1:1 创建、移动和读取窗口。
    return getattr(getattr(window, "gui", None), "renderer", None) in (
        "mshtml",
        "cef",
    )


def _system_scale(user32):
    # 保持旧配置的系统逻辑坐标，避免副屏 DPI 改变虚拟桌面原点。
    get_dpi = getattr(user32, "GetDpiForSystem", None)
    if get_dpi is None:
        return 1.0
    get_dpi.argtypes = ()
    get_dpi.restype = wintypes.UINT
    return get_dpi() / 96 or 1.0


def _windows_position_is_usable(x, y, width, height, renderer):
    # 在当前 DPI 上下文枚举物理工作区，按各屏比例检查标题栏可见范围。
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    scale = _system_scale(user32) if renderer == "edgechromium" else 1.0
    x, y = int(x * scale), int(y * scale)
    get_monitor_info = user32.GetMonitorInfoW
    get_monitor_info.argtypes = (wintypes.HMONITOR, ctypes.POINTER(_MonitorInfo))
    get_monitor_info.restype = wintypes.BOOL
    monitor_callback = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HMONITOR,
        wintypes.HDC,
        ctypes.POINTER(wintypes.RECT),
        wintypes.LPARAM,
    )
    usable = False

    @monitor_callback
    def check_monitor(monitor, _dc, _rect, _data):
        # 枚举可能包含没有工作区的镜像显示器。
        nonlocal usable
        info = _MonitorInfo(cbSize=ctypes.sizeof(_MonitorInfo))
        if get_monitor_info(monitor, ctypes.byref(info)):
            work = info.rcWork
            target = (
                _monitor_dpi_scale(monitor, scale)
                if renderer == "edgechromium"
                else 1.0
            )
            right = x + int(width * target)
            bottom = y + int(min(height, 44) * target)
            min_width, min_height = math.ceil(64 * target), math.ceil(24 * target)
            usable |= (
                min(right, work.right) - max(x, work.left) >= min_width
                and min(bottom, work.bottom) - max(y, work.top) >= min_height
            )
        return True

    enum_monitors = user32.EnumDisplayMonitors
    enum_monitors.argtypes = (
        wintypes.HDC,
        ctypes.POINTER(wintypes.RECT),
        monitor_callback,
        wintypes.LPARAM,
    )
    enum_monitors.restype = wintypes.BOOL
    return bool(enum_monitors(None, None, check_monitor, 0) and usable)


def _find_hotkey_window_position(cursor, work_area, width, height):
    """按固定候选顺序选择完整落入工作区的窗口位置"""
    cursor_x, cursor_y = cursor
    left, top, right, bottom = work_area
    candidates = (
        (cursor_x, cursor_y),
        (right - width, cursor_y),
        (cursor_x, bottom - height),
        (right - width, bottom - height),
    )
    for x, y in candidates:
        if left <= x and top <= y and x + width <= right and y + height <= bottom:
            return x, y
    return None


def _monitor_dpi_scale(monitor, fallback):
    # 目标屏 DPI 用于估算窗口换屏后的物理尺寸。
    try:
        get_dpi = ctypes.WinDLL("shcore").GetDpiForMonitor
        get_dpi.argtypes = (
            wintypes.HMONITOR,
            ctypes.c_int,
            ctypes.POINTER(wintypes.UINT),
            ctypes.POINTER(wintypes.UINT),
        )
        get_dpi.restype = wintypes.LONG
        dpi_x, dpi_y = wintypes.UINT(), wintypes.UINT()
        if get_dpi(monitor, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y)) == 0:
            return dpi_x.value / 96 or fallback
    except (AttributeError, OSError) as e:
        logger.debug("get monitor dpi: %s", e)
    return fallback


class WebUI:
    """PyWebView UI 管理器"""

    def __init__(
        self, container, update_debug: bool = False, silent_start: bool = False
    ):
        self._container = container
        self._cfg = container.config
        self._library = container.catalog
        locator = container.resource_locator
        self._html_dir = locator.webui_dir
        self._resources_dir = locator.resources_dir
        self._window = None
        self._pywebview = PyWebViewAdapter(webview if HAS_WEBVIEW else None, self)
        extensions = getattr(container, "extensions", None)
        if extensions is not None:
            extensions.services.bind_dialog(self._extension_dialog)
            extensions.on_library_changed = self._extension_library_changed
        self._port = self._find_free_port()
        self._bottle_thread = None
        self._api = JsApi(self, self._library, container.settings)
        self._visible = False
        self._started = False
        self._hotkey_session = False
        self._window_state_gen = 0
        self._pending_hide = None
        self._toggle_ready = threading.Condition()
        self._visibility_lock = threading.RLock()
        self._pending_toggle = None
        self._hotkey_toggle_gen = 0
        self._explicit_hide = None
        self._closing_window = False
        self._shutdown_windows = []
        self._main_page_loading = False
        self._focus_on_load = None
        self._fitted_main_window = None
        self._fit_main_size = None
        self._on_hotkey_change_cb = None
        self._update_debug = update_debug
        self._silent_start = silent_start
        self._resolve_media = container.assets.resolve
        self._locate_media = container.assets.locate
        self._decode_stego = container.decode_desktop_stego
        self._folder_watch = None
        self._starting_desktop_resources = False
        self._clipboard_bound = False

    @cached_property
    def _settings_api(self):
        # 仅供内部兼容调用，生产窗口只绑定主 Bridge。
        return SettingsApi(self, self._container.settings)

    def _extension_dialog(self, method, arguments):
        # 具体来源决定字段与流程，窗口只提供通用原生选择/确认能力。
        if method == "confirm_install":
            return {"approved": self._pywebview.confirm_install(arguments)}
        if method == "confirm":
            approved = self._pywebview.confirm(
                "main",
                str(arguments.get("title", "确认")),
                str(arguments.get("message", "")),
            )
            if approved is None:
                raise RuntimeError("dialog_unavailable")
            return {"approved": approved}
        kinds = {"directory": "folder", "file": "open", "save": "save"}
        kind = kinds.get(arguments.get("kind", "directory"))
        if kind is None:
            raise ValueError("dialog_kind_invalid")
        filters = arguments.get("filters", [])
        if not isinstance(filters, list) or any(
            not isinstance(item, str) for item in filters
        ):
            raise ValueError("dialog_filters_invalid")
        selected = self._pywebview.file_dialog(
            "main",
            kind,
            allow_multiple=arguments.get("multiple") is True,
            file_types=tuple(filters),
            save_filename=arguments.get("save_filename"),
        )
        if selected is None:
            raise RuntimeError("dialog_unavailable")
        if isinstance(selected, str):
            selected = [selected]
        return {"selected_paths": list(selected)}

    def _extension_library_changed(self):
        # 成功提交后通知公共图库刷新，不根据插件动作名称猜测完成。
        self._pywebview.evaluate_main(
            "refreshMemes();refreshCollections();refreshTags();"
        )

    def set_on_hotkey_change(self, cb):
        self._on_hotkey_change_cb = cb

    # --- 窗口控制（从任何线程调用安全）---

    def _get_hotkey_window_position(self):
        """在物理像素中选择位置，并转换为 pywebview.move 的坐标。"""
        if platform.system() != "Windows":
            return None
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
            user32.GetCursorPos.restype = wintypes.BOOL
            user32.MonitorFromPoint.argtypes = (wintypes.POINT, wintypes.DWORD)
            user32.MonitorFromPoint.restype = wintypes.HMONITOR
            user32.GetMonitorInfoW.argtypes = (
                wintypes.HMONITOR,
                ctypes.POINTER(_MonitorInfo),
            )
            user32.GetMonitorInfoW.restype = wintypes.BOOL
            user32.GetWindowRect.argtypes = (
                wintypes.HWND,
                ctypes.POINTER(wintypes.RECT),
            )
            user32.GetWindowRect.restype = wintypes.BOOL
            user32.IsIconic.argtypes = (wintypes.HWND,)
            user32.IsIconic.restype = wintypes.BOOL

            cursor = wintypes.POINT()
            if not user32.GetCursorPos(ctypes.byref(cursor)):
                raise ctypes.WinError(ctypes.get_last_error())
            monitor = user32.MonitorFromPoint(cursor, 2)
            if not monitor:
                raise ctypes.WinError(ctypes.get_last_error())
            monitor_info = _MonitorInfo()
            monitor_info.cbSize = ctypes.sizeof(_MonitorInfo)
            if not user32.GetMonitorInfoW(monitor, ctypes.byref(monitor_info)):
                raise ctypes.WinError(ctypes.get_last_error())

            work = monitor_info.rcWork
            window = self._window
            hwnd = window.native.Handle.ToInt64()
            if _uses_physical_pixels(window):
                move_scale = target_scale = 1.0
            else:
                move_scale = self._window_dpi_scale(user32, hwnd)
                target_scale = _monitor_dpi_scale(monitor, move_scale)
            width, height = self._configured_window_size()
            if self._fitted_main_window is window and not user32.IsIconic(hwnd):
                width, height = window.width, window.height
                rect = wintypes.RECT()
                if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                    rect_w = (rect.right - rect.left) / move_scale
                    rect_h = (rect.bottom - rect.top) / move_scale
                    if rect_w > 0 and rect_h > 0:
                        width, height = rect_w, rect_h
            position = _find_hotkey_window_position(
                (cursor.x, cursor.y),
                (work.left, work.top, work.right, work.bottom),
                math.ceil(width * target_scale),
                math.ceil(height * target_scale),
            )
            if position is not None:
                return position[0] / move_scale, position[1] / move_scale
        except Exception as e:
            logger.warning("hotkey window position error: %s", e)
        return None

    def _window_dpi_scale(self, user32, hwnd):
        # 指针宽度必须显式声明，失败时回退到系统 DPI。
        try:
            get_dpi = user32.GetDpiForWindow
            get_dpi.argtypes = (wintypes.HWND,)
            get_dpi.restype = wintypes.UINT
            dpi = get_dpi(hwnd)
            if dpi:
                return dpi / 96
        except (AttributeError, OSError) as e:
            logger.debug("get window dpi: %s", e)
        try:
            return _system_scale(user32)
        except (AttributeError, OSError):
            return 1.0

    # 普通显示清理热键会话。
    def show(self):
        with self._visibility_lock:
            self._show_main(self._window, self._window_state_gen, hotkey=False)

    def _is_current_window(self, window, generation, hotkey_gen=None):
        # 任何原生调用之前都可复核身份及显示代次。
        return (
            window is not None
            and self._window is window
            and self._window_state_gen == generation
            and (hotkey_gen is None or self._hotkey_toggle_gen == hotkey_gen)
            and not self._closing_window
        )

    def _show_main(self, window, generation, *, hotkey, position=None, hotkey_gen=None):
        # 恢复最小化后定位，并在实际显示成功后建立会话。
        def can_change():
            return self._is_current_window(window, generation, hotkey_gen)

        if not can_change():
            return
        try:
            if not self._pywebview.set_main_visibility(
                window, True, can_change, position=position
            ):
                return
            with self._toggle_ready:
                if not self._is_current_window(window, generation):
                    return
                self._window_state_gen += 1
                generation = self._window_state_gen
                self._visible = True
                self._hotkey_session = hotkey
                self._pending_hide = None

            if self._fit_main_size is not None:
                self._fit_main_size()

            def can_focus():
                return self._is_current_window(window, generation) and self.is_visible

            if can_focus():
                focus = getattr(window, "focus", None)
                if callable(focus):
                    focus()
                with self._toggle_ready:
                    if not can_focus():
                        return
                    if self._main_page_loading:
                        self._focus_on_load = (window, can_focus)
                        return
                self._pywebview.focus_main_search(window, can_focus)
        except Exception as e:
            logger.warning("show window error: %s", e)

    def _on_main_page_loaded(self):
        # 静默启动可先显示外壳，搜索聚焦等页面脚本挂载后提交。
        with self._toggle_ready:
            self._main_page_loading = False
            focus = self._focus_on_load
            self._focus_on_load = None
        if focus is not None:
            self._pywebview.focus_main_search(*focus)

    def minimize(self):
        # 在原生事件到达前结束当前会话，避免复制后的定时隐藏覆盖最小化。
        with self._visibility_lock:
            with self._toggle_ready:
                if self._closing_window or not self._visible or self._window is None:
                    return False
                self._invalidate_show_session()
            return self._pywebview.minimize_window()

    def hide(self):
        # 显式隐藏立即使旧请求失效，原生操作仍与切换串行。
        with self._toggle_ready:
            if self._closing_window or self._window is None:
                return
            self._invalidate_visibility()
            request = self._explicit_hide = object()
        try:
            with self._visibility_lock:
                with self._toggle_ready:
                    if self._explicit_hide is not request:
                        return
                    window, generation = self._window, self._window_state_gen
                self._hide_main(window, generation)
        finally:
            with self._toggle_ready:
                if self._explicit_hide is request:
                    self._explicit_hide = None
                    self._toggle_ready.notify_all()

    def _invalidate_visibility(self, *, clear_toggle=True):
        # 调用者持有条件锁。普通切换隐藏仍保留下一次切换。
        self._visible = False
        self._invalidate_show_session()
        if clear_toggle:
            self._pending_toggle = None
            self._toggle_ready.notify_all()

    def _invalidate_show_session(self):
        # 使上次显示安排的聚焦与自动隐藏回调失效。
        self._window_state_gen += 1
        self._hotkey_session = False
        self._pending_hide = None
        self._focus_on_load = None

    def _hide_main(self, window, generation, *, hotkey_gen=None, toggle=False):
        # 确认实际隐藏后更新状态，保留之后提交的切换。
        def can_change():
            return self._is_current_window(window, generation, hotkey_gen)

        if not can_change():
            return True
        try:
            self._save_window_position()
            changed = self._pywebview.set_main_visibility(
                window, False, can_change, skip_minimized=toggle
            )
            if changed is None:
                return False
            if changed:
                with self._toggle_ready:
                    if self._is_current_window(window, generation):
                        self._invalidate_visibility(clear_toggle=False)
        except Exception as e:
            logger.warning("hide window error: %s", e)
        return True

    def toggle(self):
        self.toggle_safe()

    def toggle_safe(self):
        # 同步托盘语义，外部回调使用 request_tray_toggle。
        with self._visibility_lock:
            self._toggle_main(self._window, self._window_state_gen, hotkey=False)

    def toggle_hotkey_safe(self):
        # 同步热键语义，监听回调使用 request_hotkey_toggle。
        with self._visibility_lock:
            self._toggle_main(self._window, self._window_state_gen, hotkey=True)

    def _toggle_main(self, window, generation, *, hotkey, hotkey_gen=None):
        # 托盘与热键共用执行路径，只有热键显示时计算鼠标定位。
        with self._toggle_ready:
            if hotkey and self._pywebview.dialog_open():
                return
            if not self._is_current_window(window, generation, hotkey_gen):
                return
            visible = self._visible
        if visible and not self._pywebview.main_window_minimized(window):
            if self._hide_main(window, generation, hotkey_gen=hotkey_gen, toggle=True):
                return
        position = None
        if hotkey and self._cfg.get("hotkey_show_at_mouse", False):
            try:
                position = self._get_hotkey_window_position()
            except Exception as e:
                logger.warning("hotkey window position error: %s", e)
        self._show_main(
            window, generation, hotkey=hotkey, position=position, hotkey_gen=hotkey_gen
        )

    def request_hotkey_toggle(self):
        # 监听线程只提交请求。
        self._request_toggle(hotkey=True)

    def request_tray_toggle(self):
        # 托盘线程使用同一个待处理槽位。
        self._request_toggle(hotkey=False)

    def discard_pending_hotkey_toggle(self):
        # 换绑后废弃旧热键，待处理槽中的托盘请求继续有效。
        with self._toggle_ready:
            self._hotkey_toggle_gen += 1
            if self._pending_toggle is not None and self._pending_toggle[1] is not None:
                self._pending_toggle = None
                self._toggle_ready.notify_all()

    def _request_toggle(self, *, hotkey):
        # 首个待处理请求决定行为，合并后续触发。
        with self._toggle_ready:
            if hotkey and self._pywebview.dialog_open():
                return
            if self._closing_window or self._pending_toggle is not None:
                return
            if self._window is not None:
                self._pending_toggle = (
                    self._window,
                    self._hotkey_toggle_gen if hotkey else None,
                )
                self._toggle_ready.notify()

    def _consume_toggles(self):
        # 只在有待处理请求时检查 native 及 shown，静默启动也会设置 shown。
        while True:
            with self._toggle_ready:
                while not self._closing_window and (
                    self._explicit_hide is not None or self._pending_toggle is None
                ):
                    self._toggle_ready.wait()
                if self._closing_window:
                    return
                request = self._pending_toggle
                window, hotkey_gen = request
                if self._window is not window:
                    self._pending_toggle = None
                    continue
                if not self._native_window_ready(window):
                    self._toggle_ready.wait(0.05)
                    continue
            with self._visibility_lock:
                with self._toggle_ready:
                    if (
                        self._pending_toggle is not request
                        or self._closing_window
                        or self._explicit_hide is not None
                    ):
                        continue
                    self._pending_toggle = None
                    if self._window is not window or (
                        hotkey_gen is not None and self._hotkey_toggle_gen != hotkey_gen
                    ):
                        continue
                    generation = self._window_state_gen
                try:
                    self._toggle_main(
                        window,
                        generation,
                        hotkey=hotkey_gen is not None,
                        hotkey_gen=hotkey_gen,
                    )
                except Exception:
                    logger.exception("window toggle error")

    def _start_toggle_consumer(self):
        # 消费者可等待原生调用，窗口关闭不等待此线程。
        worker = threading.Thread(
            target=self._consume_toggles, name="main-window-toggle", daemon=True
        )
        worker.start()
        return worker

    def schedule_hide(self):
        # 同一会话只安排一次自动隐藏。
        with self._toggle_ready:
            if not self._hotkey_session or self._cfg.get("disable_auto_hide", False):
                return False
            if self._pending_hide is not None:
                return True
            pending = self._pending_hide = (self._window, self._window_state_gen)
        self._run_on_gui(0.1, lambda: self._process_pending_hide(pending))
        return True

    def _process_pending_hide(self, pending=None):
        # 旧的回调不能消耗新会话的隐藏请求。
        with self._visibility_lock:
            with self._toggle_ready:
                if pending is None:
                    pending = self._pending_hide
                if pending is None or self._pending_hide is not pending:
                    return
                self._pending_hide = None
                if self._cfg.get("disable_auto_hide", False):
                    return
            self._hide_main(*pending)

    def _run_on_gui(self, delay: float, func):
        """延时在线程上执行，由 pywebview 调度需要 GUI 的原生调用。"""
        if threading.current_thread() is threading.main_thread() and delay <= 0:
            func()
            return
        t = threading.Timer(delay, func)
        t.daemon = True
        t.start()

    def _schedule_quit(self):
        """更新安装程序启动后，短暂等待并强制结束当前进程（确保 exe 不被占用）"""

        def _force_kill():
            time.sleep(1.5)
            if os.name == "nt":
                try:
                    import ctypes

                    ctypes.windll.kernel32.TerminateProcess(
                        ctypes.windll.kernel32.GetCurrentProcess(), 0
                    )
                except Exception:
                    pass
            os._exit(0)

        threading.Thread(target=_force_kill, daemon=True).start()

    @property
    def is_visible(self) -> bool:
        return self._visible and not self._pywebview.main_window_minimized(self._window)

    # --- 缩略图 ---

    def _get_thumbnail_path(self, meme_id: int, filename: str, size: int = 150) -> str:
        return thumbnail_path(self, meme_id, filename, size)

    def _find_meme_file(self, filename: str, meme_id: int | None = None) -> str:
        return find_meme_file(self, filename, meme_id)

    def _meme_filename(self, meme_id: int) -> str:
        # 路由按 id 复核文件名，避免同名文件跨分组串用
        return self._library.get_meme_filename(meme_id)

    def _do_import(self, file_paths, names=None):
        return import_paths(self, file_paths, names)

    def _on_hotkey_change(self, new_hotkey, persist):
        if self._on_hotkey_change_cb is not None:
            return self._on_hotkey_change_cb(new_hotkey, persist)
        persist()
        return True

    # --- Bottle 路由 ---

    def build_bottle_app(self):
        """构建完整 WSGI 应用（注册路由与安全钩子，不启动服务器）"""
        from .routes import contributors, media, pages, upload

        app = bottle.Bottle()

        install_security_hooks(app, bottle, self._port)

        pages.register_page_routes(self, app, bottle)
        register_extension_routes(self, app, bottle)

        contributors.register_contributor_routes(
            self, app, bottle, fetch_bytes=self._container.fetch_policy.fetch_bytes
        )
        media.register_media_routes(self, app, bottle)
        upload.register_upload_routes(self, app, bottle)
        media.register_resource_routes(self, app, bottle)
        pages.register_static_routes(self, app, bottle)
        return app

    def _setup_bottle(self):
        """启动本地 Bottle 服务器"""
        bottle.run(
            create_bottle_app(self, bottle),
            host="127.0.0.1",
            port=self._port,
            quiet=True,
            server_class=ThreadingWSGIServer,
        )

    # --- 缓存扫描 ---

    def _relative_cache_dir(self, root, cache_dir) -> str:
        # 保留旧入口；路径规则归应用层持有。
        return self._container.folders.relative_cache_dir(root, cache_dir) or ""

    def scan_cache(self) -> int:
        """扫描本地缓存目录，把已有文件注册到数据库，返回本次新增条数"""
        added, _ = self._container.folders.scan_and_rebuild()
        return added

    def _scan_cache_root(self, cache_dir):
        # 兼容已有调用者；扫描及 raw service 生命周期归应用层。
        return self._container.folders.scan_root(cache_dir)

    def _rebuild_folder_grouping(self) -> dict:
        """收敛重名与多对多归属并按磁盘目录重建派生分组，返回非零变更汇总"""
        return self._container.folders.rebuild()

    def rescan_cache(self) -> bool:
        """手动/启动重扫：扫描新文件后把目录对齐成派生分组"""
        added, summary = self._container.folders.scan_and_rebuild()
        if added or summary:
            logger.info(f"重扫目录重建完成: 新增 {added} 个文件 {summary}")
        return True

    def _start_folder_watch(self):
        # 启动目录监控协调器；失败仅降级为低频兜底，不影响启动
        if self._folder_watch is not None:
            return
        try:
            self._folder_watch = self._container.create_folder_watch(
                self._folder_watch_job
            )
            self._folder_watch.start()
        except Exception as e:
            logger.warning(f"目录监控启动失败: {e}")

    def _start_desktop_resources(self):
        # 启动期间持有资源所有权，关闭可请求取消并由启动线程退回资源。
        with self._toggle_ready:
            if self._closing_window:
                return
            self._starting_desktop_resources = True
        try:
            bind_clipboard = getattr(self._container, "bind_desktop_clipboard", None)
            if bind_clipboard is not None:
                self._clipboard_bound = True
                bind_clipboard()
            with self._toggle_ready:
                if self._closing_window:
                    return
            self._start_folder_watch()
        finally:
            with self._toggle_ready:
                self._starting_desktop_resources = False
                cancelled = self._closing_window
            if cancelled:
                self._release_desktop_resources()

    def _release_desktop_resources(self):
        # 锁内领取清理权，底层释放在锁外完成。
        with self._toggle_ready:
            if self._starting_desktop_resources:
                return
            clipboard_bound, self._clipboard_bound = self._clipboard_bound, False
            watch, self._folder_watch = self._folder_watch, None
        try:
            unbind = getattr(self._container, "unbind_desktop_clipboard", None)
            if clipboard_bound and unbind is not None:
                unbind()
        finally:
            if watch is not None:
                try:
                    watch.stop()
                except Exception as e:
                    logger.warning("目录监控停止失败: %s", e)

    def _folder_watch_job(self):
        """目录监控触发的扫描与重建，串行在监控工作线程执行，单次失败不致命"""
        added, summary = self._container.folders.scan_and_rebuild()
        if not added and not summary:
            return
        logger.info(f"目录监控重建完成: 新增 {added} 个文件 {summary}")
        _webview_adapter(self).evaluate_main(
            "refreshMemes();refreshTags();refreshCollections();"
        )

    # --- 启动 ---

    def _configured_window_size(self):
        # 旧配置中无效或缺失的尺寸采用主窗口默认值。
        size = []
        for key, default, minimum, maximum in zip(
            ("window_width", "window_height"), _MAIN_SIZE, MAIN_MIN_SIZE, _MAIN_MAX_SIZE
        ):
            try:
                value = int(self._cfg.get(key, default))
            except (TypeError, ValueError, OverflowError):
                value = default
            size.append(value if minimum <= value <= maximum else default)
        return tuple(size)

    def _bind_windows_size_fit(self, window, size):
        # 主窗口首次可见时补回 WinForms 去掉的边框尺寸。
        fit_lock = threading.Lock()
        fitted = False

        def fit():
            nonlocal fitted
            if not fit_lock.acquire(blocking=False):
                return
            try:
                if fitted:
                    return
                if self._window is not window or not self._visible:
                    return
                window.resize(*size)
                fitted = True
                if self._window is window:
                    self._fitted_main_window = window
            except Exception as e:
                logger.debug("window size correct: %s", e)
            finally:
                fit_lock.release()

        try:
            window.events.shown += fit
            if window.events.shown.is_set():
                fit()
        except Exception as e:
            logger.debug("bind window size event: %s", e)
        return fit

    def _on_main_window_minimized(self):
        # 事件在线程上派发，等执行中的切换结束再复核当前状态。
        with self._visibility_lock:
            window = self._window
            if window is None or not self._pywebview.main_window_minimized(window):
                return
            with self._toggle_ready:
                if (
                    self._window is window
                    and self._visible
                    and not self._closing_window
                ):
                    self._invalidate_show_session()

    def _close_window_dispatch(self):
        # 可从原生关闭回调执行，只取消状态，避免等待 GUI 操作排空。
        with self._toggle_ready:
            self._closing_window = True
            self._invalidate_visibility()

    @staticmethod
    def _native_window_ready(window):
        # pywebview 的窗口 API 会等待 shown，关闭时先检查以避免阻塞。
        return (
            getattr(window, "native", None) is not None and window.events.shown.is_set()
        )

    def _finish_deferred_shutdown(self):
        # 启动中的 GUI 可以继续创建原生窗口，等就绪后再兑现关闭。
        while True:
            with self._toggle_ready:
                if not self._started or not self._shutdown_windows:
                    self._shutdown_windows.clear()
                    return
                ready = next(
                    (
                        window
                        for window in self._shutdown_windows
                        if self._native_window_ready(window)
                    ),
                    None,
                )
                if ready is None:
                    self._toggle_ready.wait(0.05)
                    continue
                self._shutdown_windows.remove(ready)
            self._destroy_ready_window(ready)

    @staticmethod
    def _discard_unstarted_window(window):
        # 移除尚未创建原生对象的 pywebview 窗口登记。
        windows = getattr(webview, "windows", ())
        if window in windows:
            windows.remove(window)

    def start(self) -> bool:
        if not HAS_WEBVIEW:
            logger.error("pywebview not installed")
            return False
        if not HAS_BOTTLE:
            logger.error("bottle not installed")
            return False
        with self._toggle_ready:
            if self._closing_window:
                return False

        # 启动 Bottle 服务器
        self._bottle_thread = threading.Thread(target=self._setup_bottle, daemon=True)
        self._bottle_thread.start()
        time.sleep(0.3)

        url = f"http://127.0.0.1:{self._port}/"
        wx, wy = self._window_coordinates(
            self._cfg.get("window_x"), self._cfg.get("window_y")
        )
        width, height = size = self._configured_window_size()
        windows = platform.system() == "Windows"
        window = webview.create_window(
            "OhMyMeme",
            url,
            js_api=self._api,
            width=width,
            height=height,
            x=None if windows else wx,
            y=None if windows else wy,
            resizable=True,
            min_size=MAIN_MIN_SIZE,
            frameless=True,
            easy_drag=False,
            hidden=self._silent_start,
        )
        with self._toggle_ready:
            if self._closing_window:
                self._discard_unstarted_window(window)
                return False
            self._window = window
            self._visible = not self._silent_start
        try:
            window.events.closing += self._close_window_dispatch
        except Exception as e:
            logger.debug("bind window closing event: %s", e)
        try:
            window.events.loaded += self._on_main_page_loaded
            self._main_page_loading = True
        except Exception as e:
            logger.debug("bind main page loaded event: %s", e)
        if windows:
            self._pywebview.bind_windows_titlebar(window)
            if wx is not None:

                def restore_position(renderer):
                    # initialized 在选定后端后、创建原生窗口前同步触发。
                    try:
                        if _windows_position_is_usable(wx, wy, width, height, renderer):
                            window.initial_x, window.initial_y = wx, wy
                    except (AttributeError, OSError) as e:
                        logger.debug("validate saved window position: %s", e)

                def align_position():
                    # 初始 HWND 可能建在副屏，不能假定其 DPI 等于系统 DPI。
                    if window.initial_x is None or self._window is not window:
                        return
                    try:
                        native = window.native
                        if _uses_physical_pixels(window):
                            return
                        from System.Drawing import Point

                        scale = _system_scale(ctypes.WinDLL("user32"))
                        native.Location = Point(int(wx * scale), int(wy * scale))
                    except Exception as error:
                        logger.debug("align saved position: %s", error)

                window.events.initialized += restore_position
                window.events.before_show += align_position
            self._fit_main_size = self._bind_windows_size_fit(window, size)
            try:
                window.events.minimized += self._on_main_window_minimized
            except Exception as e:
                logger.debug("bind window minimized event: %s", e)

        self._start_desktop_resources()
        # start() blocks - 在调用线程运行 GUI 循环
        gui = "gtk" if platform.system() == "Linux" else None
        with self._toggle_ready:
            if self._closing_window:
                self._discard_unstarted_window(window)
                return False
            self._started = True
        try:
            webview.start(
                func=self._start_toggle_consumer,
                debug=False,
                http_server=False,
                gui=gui,
            )
        finally:
            with self._toggle_ready:
                self._started = False
                self._toggle_ready.notify_all()
        return True

    def open_settings(self):
        # 设置面板由主页面打开，关闭和未保存更改由页面自行处理。
        if self._window is None or self._closing_window:
            return False
        return self._pywebview.evaluate_main("window.openSettingsPanel?.()")

    @staticmethod
    def _window_coordinates(x, y, *, saved=True):
        # 负坐标可来自左侧或上方副屏，-1/-1 是默认值，极小值来自最小化。
        try:
            x, y = int(x), int(y)
        except (TypeError, ValueError, OverflowError):
            return None, None
        if saved and (x, y) == (-1, -1):
            return None, None
        if -10000 < x <= 20000 and -10000 < y <= 20000:
            return x, y
        return None, None

    def _window_size_for_save(self, window):
        # WinForms 的未校正无边框尺寸会导致下一次建窗继续缩小。
        windows = platform.system() == "Windows"
        shown = getattr(getattr(window, "events", None), "shown", None)
        if windows and self._fitted_main_window is not window:
            return None
        if not windows and shown is not None and not shown.is_set():
            return None
        width, height = window.width, window.height
        if windows and not _uses_physical_pixels(window):
            try:
                native = window.native
                hwnd = int(native.Handle.ToInt64())
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                scale = self._window_dpi_scale(user32, hwnd)
                # WinForms 在 resize 和 get_size 中各向下取整一次。
                width, height = (
                    math.ceil(native.Width / scale),
                    math.ceil(native.Height / scale),
                )
            except (AttributeError, OSError, TypeError, ValueError) as e:
                logger.debug("get native window size: %s", e)
        min_width, min_height = MAIN_MIN_SIZE
        max_width, max_height = _MAIN_MAX_SIZE
        if min_width <= width <= max_width and min_height <= height <= max_height:
            return int(width), int(height)
        return None

    def _position_for_save(self, window):
        # pywebview 的 x/y 按当前屏换算，启动坐标则使用系统 DPI。
        if platform.system() == "Windows" and not _uses_physical_pixels(window):
            try:
                native = window.native
                scale = _system_scale(ctypes.WinDLL("user32", use_last_error=True))
                return round(native.Left / scale), round(native.Top / scale)
            except (AttributeError, OSError, TypeError, ValueError) as error:
                logger.debug("get native window position: %s", error)
        return window.x, window.y

    def _save_window_position(self, window=None):
        # 最小化时系统报告的矩形并非窗口恢复后的尺寸。
        if window is None:
            window = self._window
        if window is None or self._pywebview.main_window_minimized(window):
            return
        patch = {}
        try:
            size = self._window_size_for_save(window)
            if size is not None:
                patch["window_width"], patch["window_height"] = size
        except Exception as e:
            logger.debug("save main window size: %s", e)
        try:
            wx, wy = self._window_coordinates(
                *self._position_for_save(window), saved=False
            )
            if wx is not None:
                patch["window_x"], patch["window_y"] = wx, wy
        except Exception as e:
            logger.debug("get main window coordinates: %s", e)
        try:
            if patch and not self._pywebview.main_window_minimized(window):
                self._cfg.save_patch(patch)
        except Exception as e:
            logger.debug("save main window geometry: %s", e)

    def _destroy_ready_window(self, window):
        # 调用方已取得销毁所有权且原生窗口就绪。
        self._save_window_position(window)
        try:
            window.destroy()
        except Exception as e:
            logger.debug("destroy window error: %s", e)

    def stop(self):
        with self._toggle_ready:
            ready = None
            has_deferred_shutdown = bool(self._shutdown_windows)
            window = self._window
            if window is not None:
                if self._native_window_ready(window):
                    ready = window
                elif self._started:
                    self._shutdown_windows.append(window)
            start_deferred_shutdown = not has_deferred_shutdown and bool(
                self._shutdown_windows
            )
            self._window = None
            self._close_window_dispatch()
        self._pywebview.close_search_focus()
        self._release_desktop_resources()
        extensions = getattr(self._container, "extensions", None)
        if extensions is not None:
            extensions.services.bind_dialog(None)
        if ready is not None:
            self._destroy_ready_window(ready)
        if start_deferred_shutdown:
            threading.Thread(
                target=self._finish_deferred_shutdown,
                name="desktop-window-shutdown",
                daemon=True,
            ).start()

    @staticmethod
    def _find_free_port() -> int:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        return port
