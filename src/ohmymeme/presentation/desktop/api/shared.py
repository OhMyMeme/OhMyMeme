import logging
import threading

from ..security import storage_dir_validation
from .pywebview_adapter import PyWebViewAdapter

_LOG_BUFFER = []
_LOG_LOCK = threading.Lock()
_LOG_MAX = 5000
_STARTUP_BG_COLOR = "#000000"


def log_snapshot():
    # 导出时读取唯一的内存日志快照。
    with _LOG_LOCK:
        return list(_LOG_BUFFER)


class _LogBufferHandler(logging.Handler):
    # 将本次运行日志写入唯一的有界缓冲。
    def emit(self, record):
        # 格式化失败时保留原消息，不丢失日志。
        try:
            line = self.format(record)
        except Exception:
            line = record.getMessage()
        with _LOG_LOCK:
            _LOG_BUFFER.append(line)
            if len(_LOG_BUFFER) > _LOG_MAX:
                del _LOG_BUFFER[: len(_LOG_BUFFER) - _LOG_MAX]


def install_log_buffer():
    # 挂载 DEBUG 内存日志，控制台级别仍由启动入口控制。
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    handler = _LogBufferHandler()
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(logging.Formatter("[%(levelname)s] %(name)s: %(message)s"))
    root.addHandler(handler)
    return handler


def _webview_adapter(webui):
    # 优先使用已注入边界，兼容没有窗口宿主适配器的旧调用。
    adapter = getattr(webui, "_pywebview", None)
    if adapter is not None:
        return adapter
    try:
        import webview
    except ImportError:
        webview = None
    return PyWebViewAdapter(webview, webui)


def _strip_url_modifiers(url: str) -> str:
    # 去掉图片 URL 路径中的原图修饰参数。
    from urllib.parse import urlparse, urlunparse

    parsed = urlparse(url)
    if "@" in parsed.path:
        clean_path = parsed.path[: parsed.path.index("@")]
    else:
        clean_path = parsed.path
    return urlunparse(
        (
            parsed.scheme,
            parsed.netloc,
            clean_path,
            parsed.params,
            parsed.query,
            parsed.fragment,
        )
    )


def _storage_dir_validation(new_dir, old_dir, protected=()):
    # 统一存储目录保护校验，窗口与 API 复用同一实现。
    return storage_dir_validation(new_dir, old_dir, protected)


install_log_buffer()
