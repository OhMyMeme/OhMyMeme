"""贡献者 SVG 响应转换。"""

import threading
import time
from collections.abc import Callable

from ._types import Bottle, RouteApp

WHITE_BACKGROUND = '<rect width="100%" height="100%" fill="#ffffff"/>'
CONTRIBUTORS_URL = "https://contributor.starsfire.top/TNTXZ/OhMyMeme"
CACHE_TTL = 3600.0
RETRY_BACKOFF = 60.0

_CONTRIBUTORS_LOCK = threading.Lock()
_cache_svg: str | None = None
_cache_at = 0.0
_backoff_until = 0.0


def remove_white_background(svg: str) -> str:
    """移除贡献者 SVG 的固定白色背景。"""
    return svg.replace(WHITE_BACKGROUND, "")


def reset_contributor_cache() -> None:
    """清空贡献者缓存，供显式刷新与测试使用。"""
    global _cache_svg, _cache_at, _backoff_until
    with _CONTRIBUTORS_LOCK:
        _cache_svg = None
        _cache_at = 0.0
        _backoff_until = 0.0


def _load_contributor_svg(fetch_bytes: Callable[..., bytes]) -> str | None:
    # 锁内单飞：缓存新鲜直接复用，失败退避期内不再抓取，失败时回退旧缓存
    global _cache_svg, _cache_at, _backoff_until
    with _CONTRIBUTORS_LOCK:
        now = time.monotonic()
        if _cache_svg is not None and now - _cache_at < CACHE_TTL:
            return _cache_svg
        if now < _backoff_until:
            return _cache_svg
        try:
            svg = fetch_bytes(
                CONTRIBUTORS_URL,
                headers={"User-Agent": "OhMyMeme"},
                max_bytes=1024 * 1024,
            ).decode("utf-8", "replace")
        except Exception:
            _backoff_until = time.monotonic() + RETRY_BACKOFF
            return _cache_svg
        _cache_svg = remove_white_background(svg)
        _cache_at = time.monotonic()
        _backoff_until = 0.0
        return _cache_svg


def register_contributor_routes(
    _owner: object, app: RouteApp, bottle: Bottle, *, fetch_bytes: Callable[..., bytes]
) -> None:
    @app.route("/api/contributors")
    def serve_contributors() -> str:
        # 命中缓存或抓取成功返回 SVG，无可用内容时保持原有空 502
        svg = _load_contributor_svg(fetch_bytes)
        if svg is None:
            bottle.response.status = 502
            return ""
        bottle.response.content_type = "image/svg+xml; charset=utf-8"
        return svg

    _ = serve_contributors
