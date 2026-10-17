"""PyWebView 窗口管理与桌面装配。"""

import json
import logging
import os
import platform
import socket
import threading
import time
from contextlib import contextmanager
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

# 仅核显禁用 WebView2 GPU 合成，独显保持硬件加速避免 CPU 滥用
if platform.system() == "Windows":
    from ohmymeme.integrations.platform.system import is_integrated_gpu

    if is_integrated_gpu():
        logging.getLogger(__name__).debug(
            "integrated GPU detected, disable gpu compositing"
        )
        _wv2_args = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "")
        if "--disable-gpu-compositing" not in _wv2_args:
            os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
                f"{_wv2_args} --disable-gpu-compositing".strip()
            )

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

from ohmymeme.app.folder_watch import FolderWatch
from ohmymeme.integrations.imports import adb_qq

from .api.facades import JsApi, SettingsApi
from .api.legacy import (
    _LegacyJsApi as _LegacyJsApi,
)
from .api.legacy import (
    _LegacySettingsApi as _LegacySettingsApi,
)
from .api.legacy import (
    convert_image_mode_1 as convert_image_mode_1,
)
from .api.legacy import (
    convert_image_mode_2 as convert_image_mode_2,
)
from .api.legacy import (
    convert_image_mode_3 as convert_image_mode_3,
)
from .api.legacy import (
    copy_image_to_clipboard as copy_image_to_clipboard,
)
from .api.legacy import (
    qqnt as qqnt,
)
from .api.legacy import (
    sync_module as sync_module,
)
from .api.legacy import (
    updater as updater,
)
from .api.plugin_dispatch import compatibility_registry
from .api.pywebview_adapter import PyWebViewAdapter
from .api.shared import (
    _FETCH_POLICY as _FETCH_POLICY,
)
from .api.shared import (
    _LOG_BUFFER as _LOG_BUFFER,
)
from .api.shared import (
    _LOG_LOCK as _LOG_LOCK,
)
from .api.shared import (
    _LOG_MAX as _LOG_MAX,
)
from .api.shared import (
    _STARTUP_BG_COLOR as _STARTUP_BG_COLOR,
)
from .api.shared import (
    _check_connectivity as _check_connectivity,
)
from .api.shared import (
    _LogBufferHandler as _LogBufferHandler,
)
from .api.shared import (
    _storage_dir_validation as _storage_dir_validation,
)
from .api.shared import (
    _strip_url_modifiers as _strip_url_modifiers,
)
from .api.shared import (
    _webview_adapter as _webview_adapter,
)
from .api.shared import (
    install_log_buffer as install_log_buffer,
)
from .bottle_app import create_bottle_app, install_security_hooks
from .import_workers import import_paths
from .media import find_meme_file, thumbnail_path
from .routes.extensions import register_extension_routes
from .routes.pages import STATIC_MIME_TYPES
from .routes.plugins import register_plugin_routes
from .routes.upload import UPLOAD_BODY_LIMIT, read_upload_body
from .security import host_allowed, safe_serve_filename

logger = logging.getLogger(__name__)

# 分页：主窗口单页展示的表情包数量（与前端 useMemes.ts MEME_PAGE 保持一致）
MEME_PAGE = 200
_UPLOAD_BODY_LIMIT = UPLOAD_BODY_LIMIT


def _read_upload_body(stream):
    return read_upload_body(stream)


HTML_DIR = Path(__file__).resolve().parents[3] / "webui"
RESOURCES_DIR = Path(__file__).resolve().parents[3] / "resources"

# 静态资源扩展名 → 强制 Content-Type：本机 mimetypes/注册表 .js 映射可能为
# text/plain，叠加 nosniff 会被 Chromium 拒执行脚本
_STATIC_MIME_TYPES = STATIC_MIME_TYPES

# ─── 工具函数  ───


def _safe_serve_filename(name: str) -> bool:
    """校验用于文件服务/DB 查询的文件名，拒绝路径穿越与绝对路径"""
    return safe_serve_filename(name)


def _host_allowed(host: str, port: int) -> bool:
    """仅接受本地回环 Host，阻断 DNS rebinding / 跨站直连"""
    return host_allowed(host, port)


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


def _file_sha256(path):
    """计算文件 SHA-256"""
    import hashlib

    sha = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            sha.update(chunk)
    return sha.hexdigest()


def _detect_image_ext(path):
    """读取文件头魔数识别真实扩展名（QQ 保存常为 .jpg，实为 png/webp 等），未知返回空串"""  # noqa: E501
    try:
        with open(path, "rb") as f:
            return adb_qq._detect_ext(f.read(16))
    except OSError:
        return ""


def _try_decode_stego(data):
    """实验性：在内存中解码 GIF 隐写；非隐写或失败返回 None。"""
    try:
        if b"STG3" not in data:
            return None
        from ohmymeme.core.gif_stego import decode_bytes
    except Exception as e:
        logger.warning(f"_try_decode_stego detect: {e}")
        return None
    try:
        decoded, _extension = decode_bytes(data)
        return decoded
    except Exception as e:
        logger.warning(f"_try_decode_stego decode: {e}")
        return None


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
        self._settings_window = None
        self._pywebview = PyWebViewAdapter(webview if HAS_WEBVIEW else None, self)
        extensions = getattr(container, "extensions", None)
        if extensions is not None:
            extensions.services.bind_dialog(self._extension_dialog)
            extensions.on_library_changed = self._extension_library_changed
        self._port = self._find_free_port()
        self._bottle_thread = None
        self._api = JsApi(self, self._library, container.settings)
        self._settings_api = SettingsApi(self, container.settings)
        self._plugin_action_registry = compatibility_registry(
            self._settings_api._legacy
        )
        self._enabled_import_plugins = None
        self._visible = False
        self._started = False
        self._pending_hide = False
        self._hotkey_session = False
        self._on_hotkey_change_cb = None
        self._update_debug = update_debug
        self._silent_start = silent_start
        self._decode_stego = _try_decode_stego
        self._folder_watch = None

    def _extension_dialog(self, method, arguments):
        # 具体来源决定字段与流程，窗口只提供通用原生选择/确认能力。
        role = "settings" if self._pywebview.settings_window() is not None else "main"
        if method == "confirm":
            approved = self._pywebview.confirm(
                role,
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
            role,
            kind,
            allow_multiple=arguments.get("multiple") is True,
            file_types=tuple(filters),
        )
        if isinstance(selected, str):
            selected = [selected]
        return {"paths": list(selected or [])}

    def _extension_library_changed(self):
        # 成功提交后通知公共图库刷新，不根据插件动作名称猜测完成。
        self._pywebview.evaluate_main(
            "refreshMemes();refreshCollections();refreshTags();"
        )

    def _init_lan(self):
        from ohmymeme.services import lan

        service = getattr(self._container, "lan", lan)
        service.set_confirm_callback(self._lan_confirm_cb)

    def set_on_hotkey_change(self, cb):
        self._on_hotkey_change_cb = cb

    def _lan_confirm_cb(self, device: dict):
        """LAN 设备连接确认：显示主窗口并弹窗展示设备信息，等待 JS 回传结果"""

        service = getattr(self._container, "lan", None)
        if service is None:
            from ohmymeme.services import lan

            service = lan
        if not self._window:
            service.confirm_device(False, device.get("_confirm_id", ""))
            return
        try:
            self.show()
            js = "window.showLanDeviceConfirm(%s)" % json.dumps(
                device, ensure_ascii=False
            )
            self._window.evaluate_js(js)
        except Exception as e:
            logger.warning(f"lan confirm dialog error: {e}")
            service.confirm_device(False, device.get("_confirm_id", ""))

    # --- 窗口控制（从任何线程调用安全）---

    def _get_hotkey_window_position(self):
        """获取 Windows 光标所在显示器工作区内的热键窗口位置"""
        if platform.system() != "Windows":
            return None
        try:
            import ctypes
            from ctypes import wintypes

            class POINT(ctypes.Structure):
                _fields_ = (("x", wintypes.LONG), ("y", wintypes.LONG))

            class RECT(ctypes.Structure):
                _fields_ = (
                    ("left", wintypes.LONG),
                    ("top", wintypes.LONG),
                    ("right", wintypes.LONG),
                    ("bottom", wintypes.LONG),
                )

            class MONITORINFO(ctypes.Structure):
                _fields_ = (
                    ("cbSize", wintypes.DWORD),
                    ("rcMonitor", RECT),
                    ("rcWork", RECT),
                    ("dwFlags", wintypes.DWORD),
                )

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.GetCursorPos.argtypes = (ctypes.POINTER(POINT),)
            user32.GetCursorPos.restype = wintypes.BOOL
            user32.MonitorFromPoint.argtypes = (POINT, wintypes.DWORD)
            user32.MonitorFromPoint.restype = wintypes.HMONITOR
            user32.GetMonitorInfoW.argtypes = (
                wintypes.HMONITOR,
                ctypes.POINTER(MONITORINFO),
            )
            user32.GetMonitorInfoW.restype = wintypes.BOOL

            cursor = POINT()
            if not user32.GetCursorPos(ctypes.byref(cursor)):
                raise ctypes.WinError(ctypes.get_last_error())
            monitor = user32.MonitorFromPoint(cursor, 2)
            if not monitor:
                raise ctypes.WinError(ctypes.get_last_error())
            monitor_info = MONITORINFO()
            monitor_info.cbSize = ctypes.sizeof(MONITORINFO)
            if not user32.GetMonitorInfoW(monitor, ctypes.byref(monitor_info)):
                raise ctypes.WinError(ctypes.get_last_error())

            work = monitor_info.rcWork
            return _find_hotkey_window_position(
                (cursor.x, cursor.y),
                (work.left, work.top, work.right, work.bottom),
                self._window.width,
                self._window.height,
            )
        except Exception as e:
            logger.warning("hotkey window position error: %s", e)
            return None

    # 显示主窗口并清理非热键会话状态
    def show(self):
        self._visible = True
        self._hotkey_session = False
        if self._window:
            try:
                self._window.on_top = True  # 置顶一下提升 z-order，随即复位不长期置顶
                self._window.on_top = False
                if callable(self._window.show):
                    self._window.show()
                if callable(self._window.focus):
                    self._window.focus()
                self._window.evaluate_js("focusSearch()")
            except Exception as e:
                logger.warning(f"show window error: {e}")

    def hide(self):
        self._visible = False
        self._hotkey_session = False
        if self._window:
            try:
                self._save_window_position()
                if callable(self._window.hide):
                    self._window.hide()
            except Exception as e:
                logger.warning(f"hide window error: {e}")

    def toggle(self):
        if self._visible:
            self.hide()
        else:
            self.show()

    def toggle_safe(self):
        # show/hide 底层为 Invoke 调度，任意线程调用均安全
        if self._window:
            self.toggle()

    def toggle_hotkey_safe(self):
        """按热键专用定位规则安全切换窗口"""
        if not self._window:
            return
        if self._visible:
            self.hide()
            return
        if self._cfg.get("hotkey_show_at_mouse", False):
            try:
                position = self._get_hotkey_window_position()
                if position is not None:
                    self._window.move(*position)
            except Exception as e:
                logger.warning("hotkey window move error: %s", e)
        self.show()
        self._hotkey_session = True

    def schedule_hide(self):
        if not self._hotkey_session:
            return False
        self._pending_hide = True
        if self._window:
            self._run_on_gui(0.1, self._process_pending_hide)
        return True

    def _process_pending_hide(self):
        if self._pending_hide:
            self._pending_hide = False
            self.hide()

    def _run_on_gui(self, delay: float, func):
        """延时在 GUI 线程执行（pywebview Window 无 after 方法）"""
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
        return self._visible

    # --- 缩略图 ---

    def _get_thumbnail_path(self, meme_id: int, filename: str, size: int = 150) -> str:
        return thumbnail_path(self, meme_id, filename, size)

    def _find_meme_file(self, filename: str) -> str:
        return find_meme_file(self, filename)

    def _do_import(self, file_paths, names=None):
        return import_paths(self, file_paths, names)

    # 丢弃宿主导入 worker 缓存，让下次动作按当前磁盘版本重新加载
    def _drop_worker_cache(self, plugin_id):
        for name in ("_runtime_import_workers", "_import_workers"):
            cache = vars(self).get(name)
            if isinstance(cache, dict):
                cache.pop(plugin_id, None)

    # 变更磁盘版本前停止新调用和当前监听，结束后推进目录代次。
    @contextmanager
    def _plugin_change(self, plugin_id, reason):
        if not isinstance(plugin_id, str) or not plugin_id:
            raise ValueError("plugin id required")
        if plugin_id == "transport.lan":
            self._container.lan.stop()
        with self._container.extensions.change(plugin_id, reason):
            yield

    def _on_hotkey_change(self, new_hotkey: str):
        if self._on_hotkey_change_cb:
            self._on_hotkey_change_cb(new_hotkey)

    # --- Bottle 路由 ---

    def build_bottle_app(self):
        """构建完整 WSGI 应用（注册路由与安全钩子，不启动服务器）"""
        from .routes import contributors, media, pages, upload

        app = bottle.Bottle()

        install_security_hooks(app, bottle, self._port)

        pages.register_page_routes(self, app, bottle)
        register_plugin_routes(self, app, bottle)
        register_extension_routes(self, app, bottle)

        contributors.register_contributor_routes(self, app, bottle)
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
        )

    # --- 缓存扫描 ---

    def _relative_cache_dir(self, root, cache_dir) -> str:
        # 保留旧入口；路径规则归应用层持有。
        return self._container.folders.relative_cache_dir(root, cache_dir) or ""

    def scan_cache(self) -> int:
        """扫描本地缓存目录，把已有文件注册到数据库，返回本次新增条数"""
        added, _ = self._container.folders.scan_and_rebuild(self._scan_cache_root)
        return added

    def _scan_cache_root(self, cache_dir):
        # 兼容已有调用者；扫描及 raw service 生命周期归应用层。
        return self._container.folders.scan_root(cache_dir)

    def _rebuild_folder_grouping(self) -> dict:
        """收敛重名与多对多归属并按磁盘目录重建派生分组，返回非零变更汇总"""
        return self._container.folders.rebuild()

    def rescan_cache(self) -> bool:
        """手动/启动重扫：扫描新文件后把目录对齐成派生分组"""
        added, summary = self._container.folders.scan_and_rebuild(self._scan_cache_root)
        if added or summary:
            logger.info(f"重扫目录重建完成: 新增 {added} 个文件 {summary}")
        return True

    def _start_folder_watch(self):
        # 启动目录监控协调器；失败仅降级为低频兜底，不影响启动
        if self._folder_watch is not None:
            return
        try:
            self._folder_watch = FolderWatch(
                cache_dir=self._container.assets.cache_dir,
                job=self._folder_watch_job,
            )
            self._folder_watch.start()
        except Exception as e:
            logger.warning(f"目录监控启动失败: {e}")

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

    def start(self) -> bool:
        if not HAS_WEBVIEW:
            logger.error("pywebview not installed")
            return False
        if not HAS_BOTTLE:
            logger.error("bottle not installed")
            return False

        # 启动 Bottle 服务器
        self._bottle_thread = threading.Thread(target=self._setup_bottle, daemon=True)
        self._bottle_thread.start()
        time.sleep(0.3)

        url = f"http://127.0.0.1:{self._port}/"
        wx = self._cfg.get("window_x", -1)
        wy = self._cfg.get("window_y", -1)
        self._window = webview.create_window(
            "OhMyMeme",
            url,
            js_api=self._api,
            width=960,
            height=640,
            x=wx if (wx is not None and wx >= 0) else None,
            y=wy if (wy is not None and wy >= 0) else None,
            resizable=True,
            frameless=True,
            easy_drag=False,
            hidden=self._silent_start,
        )
        self._visible = not self._silent_start

        self._started = True
        # 注册 LAN 设备确认回调（窗口创建完成后）
        self._init_lan()
        # 启动目录实时监控（失败仅降级为低频兜底，不影响启动）
        self._start_folder_watch()
        # start() blocks - 在调用线程运行 GUI 循环
        gui = "gtk" if platform.system() == "Linux" else None
        webview.start(debug=False, http_server=False, gui=gui)
        return True

    def open_settings(self):
        return self._create_settings_window()

    def _create_settings_window(self):
        try:
            if self._settings_window is not None:
                try:
                    self._settings_window.destroy()
                except Exception:
                    pass
                self._settings_window = None

            settings_url = f"http://127.0.0.1:{self._port}/settings/"
            sx = None
            sy = None
            try:
                if self._window is not None:
                    wx = self._window.x
                    wy = self._window.y
                    if wx is not None and wx >= 0:
                        sx = wx + (960 - 720) // 2
                    if wy is not None and wy >= 0:
                        sy = wy + (640 - 560) // 2
            except Exception:
                sx = None
                sy = None
            self._settings_window = webview.create_window(
                "设置 - OhMyMeme",
                settings_url,
                js_api=self._settings_api,
                width=720,
                height=560,
                x=sx,
                y=sy,
                resizable=False,
                frameless=True,
                easy_drag=False,
            )
            return True
        except Exception as e:
            logger.warning(f"create settings window error: {e}")
            return False

    def close_settings(self):
        if self._settings_window:
            try:
                self._settings_window.destroy()
            except Exception as e:
                logger.warning(f"destroy settings error: {e}")
            self._settings_window = None
        # 关闭设置页时自动停止局域网服务
        try:
            service = getattr(self._container, "lan", None)
            if service is not None:
                service.stop()
            else:
                from ohmymeme.services import lan

                lan.stop()
        except Exception:
            pass

    def _save_window_position(self):
        if not self._window:
            return
        try:
            self._cfg.set("window_x", self._window.x)
            self._cfg.set("window_y", self._window.y)
            self._cfg.save()
        except Exception:
            pass

    def stop(self):
        if self._folder_watch is not None:
            try:
                self._folder_watch.stop()
            except Exception as e:
                logger.warning(f"目录监控停止失败: {e}")
            self._folder_watch = None
        self._save_window_position()
        if self._window:
            try:
                self._window.destroy()
            except Exception:
                pass
            self._window = None
        if self._settings_window:
            try:
                self._settings_window.destroy()
            except Exception:
                pass
            self._settings_window = None

    @staticmethod
    def _find_free_port() -> int:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        return port
