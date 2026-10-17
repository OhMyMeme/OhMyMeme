import logging
import os
import tempfile
import zipfile

from ohmymeme.core.plugins.manifest import CANONICAL_PROVIDERS
from ohmymeme.core.plugins.runtime import (
    github_source,
    seeding,
    ui_config,
    ui_injection,
)
from ohmymeme.presentation.desktop.api.ui_contributions import (
    SCREENS,
    load_ui_projection,
)

logger = logging.getLogger(__name__)


def register_plugin_routes(owner, app, bottle):
    # 注册插件管理与声明式 UI 路由，不启动服务或加载 provider。
    @app.route("/api/plugin-ui")
    def plugin_ui():
        # 固定宿主投影不读取插件目录或执行 provider。
        try:
            return load_ui_projection(owner._html_dir / "plugin-ui.json")
        except (OSError, ValueError):
            bottle.response.status = 503
            return {"error": "ui: host contribution data rejected"}

    @app.route("/api/plugins")
    def plugin_catalog():
        # 展示磁盘元数据，运行可用性只取容器 catalog。
        labels = {provider: label for provider, label, *_ in SCREENS}
        disabled = owner._cfg.get("disabled_plugins", None)
        disabled = set(disabled) if isinstance(disabled, (list, tuple)) else set()
        state = seeding.read_state(owner._cfg.data_dir)
        entries = state.get("plugins") or {}
        rows = []
        for provider_id, _package_root, _capabilities in CANONICAL_PROVIDERS:
            record = entries.get(provider_id) or {}
            active = record.get("active")
            versions = dict(record.get("versions") or {})
            available = (
                bool(active)
                and (
                    seeding.plugins_dir(owner._cfg.data_dir) / provider_id / str(active)
                ).is_dir()
            )
            rows.append(
                {
                    "id": provider_id,
                    "label": labels.get(provider_id, provider_id),
                    "kind": provider_id.split(".", 1)[0],
                    "origin": record.get("origin", ""),
                    "official": True,
                    "version": (
                        (versions.get(active) or {}).get("version", "")
                        if available
                        else ""
                    ),
                    "enabled": provider_id not in disabled,
                    "available": available,
                    "versions": sorted(versions.keys()) if available else [],
                }
            )
        for row in seeding.installed_plugins(owner._cfg.data_dir):
            rows.append(
                {
                    "id": row["id"],
                    "label": row["name"],
                    "kind": row["kind"],
                    "origin": "installed",
                    "official": False,
                    "version": row["version"],
                    "enabled": row["id"] not in disabled,
                    "available": True,
                    "versions": row["versions"],
                }
            )
        for row in rows:
            row.update(owner._container.plugin_catalog.status(row["id"]))
        return {"plugins": rows}

    @app.route("/api/plugins/install", method="POST")
    def plugin_install():
        # 校验 ZIP 身份后停止旧 worker，再经安装事务原子落盘。
        try:
            length = int(bottle.request.content_length or 0)
        except (TypeError, ValueError):
            length = 0
        if length <= 0 or length > 256 * 1024 * 1024:
            bottle.response.status = 413
            return {"ok": False, "error": "package size"}
        temp = None
        try:
            with tempfile.NamedTemporaryFile(
                "wb", suffix=".zip", delete=False, dir=str(owner._cfg.data_dir)
            ) as handle:
                temp = handle.name
                body = bottle.request.body
                while True:
                    chunk = body.read(1024 * 1024)
                    if not chunk:
                        break
                    handle.write(chunk)
            with zipfile.ZipFile(temp) as package:
                plugin_id = seeding._read_plugin_meta(package)["id"]
            with owner._plugin_change(plugin_id, "install"):
                entry = seeding.install_plugin(owner._cfg.data_dir, temp)
            owner._drop_worker_cache(entry["id"])
            return {"ok": True, "plugin": entry["id"], "version": entry["version"]}
        except seeding.PluginSeedError as error:
            bottle.response.status = 400
            return {"ok": False, "error": str(error)}
        except (
            OSError,
            ValueError,
            RuntimeError,
            KeyError,
            TypeError,
            zipfile.BadZipFile,
        ) as error:
            bottle.response.status = 400
            return {"ok": False, "error": str(error)}
        finally:
            if temp:
                try:
                    os.unlink(temp)
                except OSError:
                    pass

    @app.route("/api/plugins/uninstall", method="POST")
    def plugin_uninstall():
        # 官方与第三方卸载均先停止 worker，再变更磁盘状态。
        payload = bottle.request.json or {}
        plugin_id = payload.get("id")
        try:
            with owner._plugin_change(plugin_id, "uninstall"):
                seeding.uninstall_plugin(owner._cfg.data_dir, plugin_id)
        except (seeding.PluginSeedError, ValueError, RuntimeError, TypeError) as error:
            bottle.response.status = 400
            return {"ok": False, "error": str(error)}
        owner._drop_worker_cache(plugin_id)
        return {"ok": True}

    @app.route("/api/plugins/reload", method="POST")
    def plugin_reload():
        # 停止 worker，下次动作按磁盘版本重新加载。
        payload = bottle.request.json or {}
        plugin_id = payload.get("id")
        try:
            with owner._plugin_change(plugin_id, "reload"):
                pass
        except (ValueError, RuntimeError) as error:
            bottle.response.status = 400
            return {"ok": False, "error": str(error)}
        return {"ok": True}

    @app.route("/api/plugins/rollback", method="POST")
    def plugin_rollback():
        # 停止 worker 后切换到已安装版本。
        payload = bottle.request.json or {}
        try:
            with owner._plugin_change(payload.get("id"), "rollback"):
                entry = seeding.activate_version(
                    owner._cfg.data_dir, payload.get("id"), payload.get("version")
                )
        except (seeding.PluginSeedError, ValueError, RuntimeError, TypeError) as error:
            bottle.response.status = 400
            return {"ok": False, "error": str(error)}
        owner._drop_worker_cache(entry["id"])
        return {"ok": True, "version": entry["version"]}

    @app.route("/api/plugins/github/inspect", method="POST")
    def plugin_github_inspect():
        # 下载解析仓库插件预览，不安装，并回收临时下载。
        payload = bottle.request.json or {}
        plugin_id = payload.get("plugin")
        if not isinstance(plugin_id, str) or not plugin_id:
            bottle.response.status = 400
            return {"ok": False, "error": "plugin id required"}
        repo = payload.get("repo") or github_source.OFFICIAL_REPO
        ref = payload.get("ref") or ""
        fetched = None
        try:
            from ohmymeme import __version__

            fetched = github_source.fetch_plugin(
                repo, ref, plugin_id, app_version=__version__
            )
            return {
                "ok": True,
                "repo": fetched["repo"],
                "ref": fetched["ref"],
                "id": fetched["meta"]["id"],
                "name": fetched["meta"].get("name", plugin_id),
                "version": fetched["version"],
                "entry": fetched["meta"]["entry"],
                "official": plugin_id in seeding.OFFICIAL_IDS,
                "tree_sha256": fetched["tree_sha256"],
            }
        except github_source.PluginSeedError as error:
            bottle.response.status = 400
            return {"ok": False, "error": str(error)}
        except Exception as error:
            bottle.response.status = 400
            return {"ok": False, "error": str(error)}
        finally:
            if fetched is not None:
                github_source.dispose(fetched)

    @app.route("/api/plugins/github/install", method="POST")
    def plugin_github_install():
        # 下载完成后停止旧 worker，再经安装事务落盘。
        payload = bottle.request.json or {}
        plugin_id = payload.get("plugin")
        if not isinstance(plugin_id, str) or not plugin_id:
            bottle.response.status = 400
            return {"ok": False, "error": "plugin id required"}
        repo = payload.get("repo") or github_source.OFFICIAL_REPO
        ref = payload.get("ref") or ""
        fetched = None
        try:
            from ohmymeme import __version__

            fetched = github_source.fetch_plugin(
                repo, ref, plugin_id, app_version=__version__
            )
            with owner._plugin_change(plugin_id, "install"):
                entry = github_source.install_plugin(owner._cfg.data_dir, fetched)
            owner._drop_worker_cache(entry["id"])
            return {"ok": True, "plugin": entry["id"], "version": entry["version"]}
        except github_source.PluginSeedError as error:
            bottle.response.status = 400
            return {"ok": False, "error": str(error)}
        except Exception as error:
            bottle.response.status = 400
            return {"ok": False, "error": str(error)}
        finally:
            if fetched is not None:
                github_source.dispose(fetched)

    @app.route("/api/plugins/ui")
    def plugin_ui_contributions():
        # 聚合声明式贡献，无效 ui.json 仅隔离所属插件。
        contributions = []
        for row in seeding.installed_plugins(owner._cfg.data_dir):
            try:
                injections = ui_injection.read_contributions(
                    owner._cfg.data_dir, row["id"]
                )
            except Exception as error:
                logger.warning("plugin ui rejected: %s (%s)", row["id"], error)
                continue
            for injection in injections:
                contributions.append(
                    {
                        "provider": row["id"],
                        **owner._container.plugin_catalog.status(row["id"]),
                        "injection": injection,
                    }
                )
        return {"contributions": contributions}

    def unavailable(provider):
        # 统一动作与配置的准入响应，不缓存 catalog 状态。
        status = owner._container.plugin_catalog.status(provider)
        if not status["can_use"]:
            bottle.response.status = 403
            return {"ok": False, "error": status["reason"]}
        return None

    @app.route("/api/plugins/ui/action", method="POST")
    def plugin_ui_action():
        # 只执行已声明动作，worker 继续核验 allowlist。
        payload = bottle.request.json or {}
        provider = payload.get("provider")
        name = payload.get("name")
        arguments = payload.get("payload") or {}
        rejected = unavailable(provider)
        if rejected is not None:
            return rejected
        try:
            injections = ui_injection.read_contributions(owner._cfg.data_dir, provider)
        except Exception as error:
            bottle.response.status = 400
            return {"ok": False, "error": str(error)}
        allowed = {
            action["name"] for item in injections for action in item.get("actions", ())
        }
        if name not in allowed:
            bottle.response.status = 400
            return {"ok": False, "error": "action not declared"}
        try:
            result = owner._container.plugin_runtime.call_ui_action(
                provider, name, arguments
            )
        except Exception as error:
            bottle.response.status = 502
            return {"ok": False, "error": str(error)}
        return {"ok": True, "result": result}

    @app.route("/api/plugins/ui/config")
    def plugin_ui_config_read():
        # 仅读取声明字段，secret 只返回是否已配置。
        provider = bottle.request.query.get("provider") or ""
        rejected = unavailable(provider)
        if rejected is not None:
            return rejected
        try:
            injections = ui_injection.read_contributions(owner._cfg.data_dir, provider)
            values = ui_config.read_values(owner._cfg, provider, injections)
        except Exception as error:
            bottle.response.status = 400
            return {"ok": False, "error": str(error)}
        return {"ok": True, "values": values}

    @app.route("/api/plugins/ui/config", method="POST")
    def plugin_ui_config_write():
        # 仅持久化声明过且类型有效的面板字段。
        payload = bottle.request.json or {}
        provider = payload.get("provider")
        values = payload.get("values") or {}
        rejected = unavailable(provider)
        if rejected is not None:
            return rejected
        try:
            injections = ui_injection.read_contributions(owner._cfg.data_dir, provider)
            applied = ui_config.apply_values(owner._cfg, provider, injections, values)
            owner._cfg.save()
        except Exception as error:
            bottle.response.status = 400
            return {"ok": False, "error": str(error)}
        return {"ok": True, "values": applied}

    @app.route("/api/plugins/<plugin_id>/ui/<asset:path>")
    def plugin_ui_asset(plugin_id, asset):
        # 只放行声明的 iframe 入口，禁止外部资源与缓存。
        try:
            owner._container.plugin_catalog.require(plugin_id)
            entry = seeding.resolve_plugin(owner._cfg.data_dir, plugin_id)
            injections = ui_injection.load_contributions(entry["package_dir"])
        except Exception:
            bottle.response.status = 404
            return "not found"
        allowed = {
            item["entry"]
            for item in injections
            if item.get("point") == "plugin_detail.iframe"
        }
        if asset not in allowed:
            bottle.response.status = 404
            return "not found"
        target = ui_injection.resolve_asset(entry["package_dir"], asset)
        if target is None:
            bottle.response.status = 404
            return "not found"
        response = bottle.static_file(str(target), root=str(entry["package_dir"]))
        csp = (
            "default-src 'none'; script-src 'unsafe-inline'; "
            "style-src 'unsafe-inline'; img-src data:"
        )
        response.set_header("Content-Security-Policy", csp)
        response.set_header("Cache-Control", "no-store")
        bottle.response.set_header("Content-Security-Policy", csp)
        return response
