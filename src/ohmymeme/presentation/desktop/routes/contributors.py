"""贡献者 SVG 响应转换。"""

from ..api.shared import _FETCH_POLICY

WHITE_BACKGROUND = '<rect width="100%" height="100%" fill="#ffffff"/>'


def remove_white_background(svg: str) -> str:
    """移除贡献者 SVG 的固定白色背景。"""
    return svg.replace(WHITE_BACKGROUND, "")


def register_contributor_routes(owner, app, bottle):
    # 迁移原有按请求抓取行为，不引入 TTL 或额外缓存
    @app.route("/api/contributors")
    def serve_contributors():
        # 代理固定 SVG 并移除既有白底，失败返回原有空 502
        try:
            svg = _FETCH_POLICY.fetch_bytes(
                "https://contributor.starsfire.top/TNTXZ/OhMyMeme",
                headers={"User-Agent": "OhMyMeme"},
                max_bytes=1024 * 1024,
            ).decode("utf-8", "replace")
            bottle.response.content_type = "image/svg+xml; charset=utf-8"
            return remove_white_background(svg)
        except Exception:
            bottle.response.status = 502
            return ""
