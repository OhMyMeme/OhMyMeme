import os
import tempfile
import zipfile
from functools import wraps


def register_extension_routes(owner, app, bottle):
    # v2 路由只认识公共操作，插件动作/字段来自安装描述符。
    host = getattr(getattr(owner, "_container", None), "extensions", None)
    if host is None:
        return

    def json_object():
        # JSON 请求必须是对象，不能将 false/null 或数组当作空设置写入。
        value = bottle.request.json
        if not isinstance(value, dict):
            raise ValueError("invalid_request")
        return value

    def reply(callback):
        # 统一失败形状，不回传异常中的参数或配置值。
        @wraps(callback)
        def checked(*args, **kwargs):
            try:
                return callback(*args, **kwargs)
            except KeyError:
                bottle.response.status = 404
                return {"ok": False, "error": "not_found"}
            except zipfile.BadZipFile:
                bottle.response.status = 400
                return {"ok": False, "error": "invalid_package"}
            except (ValueError, RuntimeError, TypeError, OSError) as error:
                bottle.response.status = 400
                return {
                    "ok": False,
                    "error": getattr(error, "reason", type(error).__name__),
                }

        return checked

    @app.route("/api/extensions")
    @reply
    def extensions():
        # 列表只做静态发现，不启动 worker。
        return {"api_version": 2, "plugins": host.list_plugins()}

    @app.route("/api/extensions/connections")
    @reply
    def connections():
        # GET 只投影磁盘与配置状态，不迁移设置、不启动服务。
        return {
            "ok": True,
            "connections": host.object_stores(),
            "selected": host.config.get("sync_connection"),
        }

    @app.route("/api/extensions/connections", method="POST")
    @reply
    def select_connection():
        # 选择即保存公共连接引用，不向基础 Config 写插件字段。
        payload = json_object()
        return {"ok": True, "selected": host.select_connection(payload["connection"])}

    @app.route("/api/extensions/connections/migrate", method="POST")
    @reply
    def migrate_connection():
        # 迁移是独立的显式写操作，别名来自插件声明而非宿主分支。
        if json_object():
            raise ValueError("invalid_request")
        return {"ok": True, "selected": host.resolve_connection()}

    @app.route("/api/extensions/install", method="POST")
    @reply
    def install():
        # 实际包验证由公共包存储处理，临时上传始终回收。
        length = int(bottle.request.content_length or 0)
        if length <= 0 or length > 512 * 1024 * 1024:
            raise ValueError("package_size")
        query = getattr(bottle.request, "query", None)
        allow_build = query is not None and query.get("allow_build") == "1"
        path = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=host.config.data_dir, suffix=".zip", delete=False
            ) as output:
                path = output.name
                remaining = length
                body = bottle.request.body
                while remaining:
                    chunk = body.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise ValueError("incomplete_package")
                    output.write(chunk)
                    remaining -= len(chunk)
            if allow_build:
                result = host.install_zip(path, build_confirm=host.native_build_confirm)
            else:
                result = host.install_zip(path)
            return {"ok": True, "plugin": result["id"], "version": result["version"]}
        finally:
            if path:
                os.unlink(path)

    @app.route("/api/extensions/dependency-indexes")
    @reply
    def dependency_indexes():
        # 列表只规范化配置，不探测镜像。
        return {"ok": True, **host.dependency_indexes()}

    @app.route("/api/extensions/dependency-indexes/probe", method="POST")
    @reply
    def probe_dependency_indexes():
        # 探测是显式用户操作，沿用统一 POST 来源校验。
        return {"ok": True, **host.probe_dependency_indexes()}

    @app.route("/api/extensions/github/inspect", method="POST")
    @reply
    def inspect_github():
        # 来源权限和默认应用 tag 统一在宿主，不接受前端下载 URL。
        payload = json_object()
        return {
            "ok": True,
            **host.inspect_github(
                payload.get("repo"), payload.get("ref"), payload["plugin_id"]
            ),
        }

    @app.route("/api/extensions/github/install", method="POST")
    @reply
    def install_github():
        # GithubSource 再次校验 Release 归属；未完成下载不停止当前版本。
        payload = json_object()
        spec = host.install_github(
            payload.get("repo"),
            payload.get("ref"),
            payload["plugin_id"],
            payload["asset_name"],
        )
        return {"ok": True, "plugin": spec["id"], "version": spec["version"]}

    @app.route("/api/extensions/<plugin_id>/uninstall", method="POST")
    @reply
    def uninstall(plugin_id):
        # 卸载实现不清理图库或插件配置。
        host.uninstall(plugin_id)
        return {"ok": True}

    @app.route("/api/extensions/<plugin_id>/activate", method="POST")
    @reply
    def activate(plugin_id):
        # 切换仅接受已安装版本引用。
        payload = json_object()
        return {"ok": True, "plugin": host.activate(plugin_id, payload["revision"])}

    @app.route("/api/extensions/<plugin_id>/enabled", method="POST")
    @reply
    def enabled(plugin_id):
        # 启停修改为重启后的配置意图，不以按钮切换假报热生效。
        payload = json_object()
        return {"ok": True, "plugin": host.set_enabled(plugin_id, payload["enabled"])}

    @app.route("/api/extensions/<plugin_id>/invoke", method="POST")
    @reply
    def invoke(plugin_id):
        # 输入形状和执行方式都由插件动作声明决定。
        payload = json_object()
        action_id = payload["action"]
        _, _, descriptor = host.descriptor(plugin_id)
        action = next(
            (row for row in descriptor["actions"] if row["id"] == action_id), None
        )
        if action is None:
            raise ValueError("action_not_declared")
        arguments = payload.get("arguments", {})
        if action["execution"] == "task":
            result = host.start_task(plugin_id, action_id, arguments)
        else:
            result = host.invoke(plugin_id, action_id, arguments)
        return {"ok": True, "result": result}

    @app.route("/api/extensions/tasks/<task_id>")
    @reply
    def task(task_id):
        # 任务查询不会重新运行入口。
        return {"ok": True, "task": host.get_task(task_id)}

    @app.route("/api/extensions/tasks/<task_id>/cancel", method="POST")
    @reply
    def cancel(task_id):
        # 请求取消而非提前伪造完成。
        return {"ok": True, "task": host.cancel_task(task_id)}

    @app.route("/api/extensions/<plugin_id>/settings")
    @reply
    def settings(plugin_id):
        # 管理页读取草稿配置，但密钥仅返回是否已配置。
        _, _, descriptor = host.descriptor(plugin_id)
        return {
            "ok": True,
            "schema": descriptor["settings"]["schema"],
            "values": host.migrate_settings(plugin_id),
        }

    @app.route("/api/extensions/<plugin_id>/settings", method="POST")
    @reply
    def save_settings(plugin_id):
        # 插件设置与基础设置分离，不扩充根 SettingsPatch。
        _, _, descriptor = host.descriptor(plugin_id)
        return {
            "ok": True,
            "values": host.settings.write(
                plugin_id, descriptor["settings"]["schema"], json_object()
            ),
        }

    @app.route("/api/extensions/<plugin_id>/ui/<asset:path>")
    @reply
    def asset(plugin_id, asset):
        # 静态 UI 的根由声明贡献决定，不接受宿主文件路径。
        status = host.status(plugin_id)
        if not status["can_use"]:
            raise ValueError(status["reason"])
        _, root, descriptor = host.descriptor(plugin_id)
        target = (root / asset).resolve()
        allowed = []
        for contribution in descriptor["contributes"]:
            view = contribution.get("view", {})
            if view.get("kind") == "iframe":
                allowed.append((root / view["entry"]).resolve().parent)
        if not target.is_file() or not any(
            target.is_relative_to(base) for base in allowed
        ):
            raise ValueError("asset_not_declared")
        response = bottle.static_file(
            target.relative_to(root).as_posix(), root=str(root)
        )
        response.set_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "font-src 'self' data:",
        )
        return response
