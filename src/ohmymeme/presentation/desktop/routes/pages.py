"""固定运行时页面和静态资源路由约定。"""

STATIC_MIME_TYPES = {
    ".js": "text/javascript",
    ".css": "text/css",
    ".html": "text/html",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}


def static_mime_type(filepath: str):
    """返回本地静态资源的强制 MIME 类型。"""
    from os.path import splitext

    return STATIC_MIME_TYPES.get(splitext(filepath)[1].lower())


def register_page_routes(owner, app, bottle):
    # 注册两个固定页面入口，产物缺失时保留原有 503 提示
    @app.route("/")
    def index():
        # 主窗口仅使用已构建的 Vue 页面
        vue_html = owner._html_dir / "vue.html"
        if vue_html.exists() and (owner._html_dir / "dist" / "ohmymeme.js").exists():
            return bottle.static_file("vue.html", root=str(owner._html_dir))
        bottle.response.status = 503
        return (
            "主窗口前端产物缺失：请先构建两个窗口"
            "（vite build 与 vite build --config vite.settings.config.ts）"
        )

    @app.route("/settings/")
    def settings_page():
        # 设置窗口不回退到旧页面
        vue_settings = owner._html_dir / "vue-settings.html"
        if (
            vue_settings.exists()
            and (owner._html_dir / "dist" / "settings-vue.js").exists()
        ):
            return bottle.static_file("vue-settings.html", root=str(owner._html_dir))
        bottle.response.status = 503
        return (
            "设置窗口前端产物缺失：请先构建两个窗口"
            "（vite build 与 vite build --config vite.settings.config.ts）"
        )


def register_static_routes(owner, app, bottle):
    # 兜底路由必须在 API 和资源路由之后注册
    @app.route("/<filepath:path>")
    def static_files(filepath):
        # 固定已知扩展名 MIME，其余仍交由 Bottle 检测
        ctype = static_mime_type(filepath)
        if ctype:
            return bottle.static_file(
                filepath, root=str(owner._html_dir), mimetype=ctype
            )
        return bottle.static_file(filepath, root=str(owner._html_dir))
