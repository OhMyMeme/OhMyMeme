"""媒体路由与 MIME 映射。"""

import os

ORIGINAL_MIME_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


def original_mime_type(extension: str) -> str:
    """返回原图响应 MIME 类型。"""
    return ORIGINAL_MIME_TYPES.get(extension.lower(), "application/octet-stream")


def register_media_routes(owner, app, bottle):
    # 复用窗口已装配的媒体定位和缩略图能力，不另建文件解析路径
    @app.route("/api/thumb/<meme_id>/<filename>")
    def serve_thumb(meme_id, filename):
        # 缩略图保持 PNG 响应及原有缺失返回
        path = owner._get_thumbnail_path(int(meme_id), filename)
        if path:
            return bottle.static_file(
                os.path.basename(path), root=os.path.dirname(path), mimetype="image/png"
            )
        bottle.response.status = 404
        return ""

    @app.route("/api/original/<meme_id>/<filename>")
    def serve_original(meme_id, filename):
        # 先按 id 复核文件名，再按该 id 的目录定位，同名文件不跨分组串用
        try:
            identity = int(meme_id)
        except (TypeError, ValueError):
            identity = None
        if identity is None or owner._meme_filename(identity) != filename:
            bottle.response.status = 404
            return ""
        path = owner._find_meme_file(filename, identity)
        if path:
            ctype = original_mime_type(os.path.splitext(filename)[1].lower())
            return bottle.static_file(
                os.path.basename(path), root=os.path.dirname(path), mimetype=ctype
            )
        bottle.response.status = 404
        return ""


def register_resource_routes(owner, app, bottle):
    # 保持内置资源位于静态兜底之前，沿用原有 basename 处理
    @app.route("/resources/<filepath:path>")
    def serve_resources(filepath):
        # 启动视频等资源使用固定资源根
        name = os.path.basename(filepath)
        if not name or name != filepath.replace("\\", "/").split("/")[-1]:
            bottle.abort(404, "Not Found")
        return bottle.static_file(name, root=str(owner._resources_dir))
