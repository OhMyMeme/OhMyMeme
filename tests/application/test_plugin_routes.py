import io
import json
import zipfile
from contextlib import contextmanager
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.core.plugins.registry import PluginCatalog
from ohmymeme.presentation.desktop import window_manager as desktop
from ohmymeme.presentation.desktop.routes import plugins

ROOT = Path(__file__).resolve().parents[2]
ASSET_ROUTE = "/api/plugins/<plugin_id>/ui/<asset:path>"


class FakeApp:
    # 只收集注册回调，不创建 HTTP 服务。
    def __init__(self):
        self.callbacks = {}

    def route(self, path, method="GET"):
        # 按路径与方法保存唯一回调。
        def register(callback):
            key = (method, path)
            assert key not in self.callbacks
            self.callbacks[key] = callback
            return callback

        return register


@pytest.fixture
def routes(tmp_path):
    # 使用真实变更边界，runtime 与原生能力全部替换为 mock。
    events = []
    runtime = Mock()
    runtime.ensure.side_effect = AssertionError("must not start worker")

    @contextmanager
    def change(plugin_id, reason):
        events.append(("stop", plugin_id, reason))
        try:
            yield
        finally:
            events.append(("release", plugin_id, reason))

    runtime.plugin_change.side_effect = change
    config = Mock(data_dir=tmp_path)
    config.get.side_effect = lambda key, default=None: default
    owner = SimpleNamespace(
        _cfg=config,
        _html_dir=ROOT / "src/webui",
        _container=SimpleNamespace(
            extensions=SimpleNamespace(change=runtime.plugin_change),
            plugin_runtime=runtime,
            plugin_catalog=PluginCatalog(config, runtime),
            lan=SimpleNamespace(
                stop=Mock(side_effect=lambda: events.append("lan-stop"))
            ),
        ),
        _runtime_import_workers={"example.plugin": object()},
        _import_workers={"example.plugin": object()},
    )
    owner._plugin_change = MethodType(desktop.WebUI._plugin_change, owner)
    owner._drop_worker_cache = MethodType(desktop.WebUI._drop_worker_cache, owner)
    bottle = SimpleNamespace(
        request=SimpleNamespace(json={}, query={}, content_length=0, body=io.BytesIO()),
        response=SimpleNamespace(status=200, set_header=Mock()),
        static_file=Mock(return_value=Mock()),
    )
    app = FakeApp()
    plugins.register_plugin_routes(owner, app, bottle)
    return SimpleNamespace(
        owner=owner, app=app, bottle=bottle, runtime=runtime, events=events
    )


def _call(routes, path, method="GET", payload=None, *args):
    # 直接调用路由回调，不经过 WSGI、socket 或真实 worker。
    routes.bottle.response.status = 200
    routes.bottle.request.json = payload or {}
    return routes.app.callbacks[(method, path)](*args)


def _archive(meta):
    # 仅构造带元数据的内存 ZIP，安装事务由 mock 接管。
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as package:
        package.writestr("plugin.json", json.dumps(meta))
    return stream.getvalue()


def _upload(routes, raw):
    # 模拟上传请求体及长度。
    routes.bottle.request.content_length = len(raw)
    routes.bottle.request.body = io.BytesIO(raw)


@pytest.mark.parametrize("action", ["uninstall", "reload", "rollback"])
def test_management_without_id_returns_failure_envelope(routes, action):
    # 管理动作输入错误保持 JSON 失败形状，不进入运行时切换。
    result = _call(routes, "/api/plugins/" + action, "POST", {})
    assert result["ok"] is False
    assert routes.bottle.response.status == 400
    routes.runtime.plugin_change.assert_not_called()


def test_registration_and_production_wiring(routes):
    # WebUI 只注册模块实现，各路径和 HTTP 方法保持不变。
    assert set(routes.app.callbacks) == {
        ("GET", "/api/plugin-ui"),
        ("GET", "/api/plugins"),
        ("POST", "/api/plugins/install"),
        ("POST", "/api/plugins/uninstall"),
        ("POST", "/api/plugins/reload"),
        ("POST", "/api/plugins/rollback"),
        ("POST", "/api/plugins/github/inspect"),
        ("POST", "/api/plugins/github/install"),
        ("GET", "/api/plugins/ui"),
        ("POST", "/api/plugins/ui/action"),
        ("GET", "/api/plugins/ui/config"),
        ("POST", "/api/plugins/ui/config"),
        ("GET", ASSET_ROUTE),
    }
    app = desktop.WebUI.build_bottle_app(
        SimpleNamespace(_port=17899, _html_dir=ROOT / "src/webui")
    )
    callbacks = {
        (route.method, route.rule): route.callback
        for route in app.routes
        if (route.method, route.rule) in routes.app.callbacks
    }
    assert callbacks.keys() == routes.app.callbacks.keys()
    assert all(
        callback.__module__ == plugins.__name__ for callback in callbacks.values()
    )


def test_fixed_projection_remains_static_without_catalog(routes, tmp_path):
    # 固定 UI 契约不消费插件目录或运行资格。
    del routes.owner._container
    expected = json.loads(
        (ROOT / "fixtures/plugin-parity/ui-valid.json").read_text(encoding="utf-8")
    )
    assert _call(routes, "/api/plugin-ui") == expected
    routes.owner._html_dir = tmp_path
    assert _call(routes, "/api/plugin-ui") == {
        "error": "ui: host contribution data rejected"
    }
    assert routes.bottle.response.status == 503


def test_catalog_of_uninstalled_plugins_never_ensures_worker(routes):
    # 空安装目录仍展示官方目录，运行资格来自同一 catalog。
    result = _call(routes, "/api/plugins")
    assert len(result["plugins"]) == 9
    for row in result["plugins"]:
        assert row["official"] is True
        assert row["available"] is False
        assert row["can_use"] is False
        assert row["reason"] == "plugin_missing"
        assert row["versions"] == []
    routes.runtime.ensure.assert_not_called()
    routes.runtime.plugin_change.assert_not_called()


def test_install_stops_before_disk_change_and_cleans_upload(routes, monkeypatch):
    # 上传与元数据解析后，磁盘安装发生在停止 worker 的边界内。
    raw = _archive({"id": "example.plugin"})
    _upload(routes, raw)
    temporary = []

    def install(data_dir, archive):
        assert data_dir == routes.owner._cfg.data_dir
        assert Path(archive).read_bytes() == raw
        assert routes.events == [("stop", "example.plugin", "install")]
        temporary.append(Path(archive))
        routes.events.append("disk-install")
        return {"id": "example.plugin", "version": "1.0"}

    monkeypatch.setattr(plugins.seeding, "install_plugin", install)
    assert _call(routes, "/api/plugins/install", "POST") == {
        "ok": True,
        "plugin": "example.plugin",
        "version": "1.0",
    }
    assert routes.events == [
        ("stop", "example.plugin", "install"),
        "disk-install",
        ("release", "example.plugin", "install"),
    ]
    assert not temporary[0].exists()
    assert not routes.owner._runtime_import_workers
    assert not routes.owner._import_workers


@pytest.mark.parametrize("meta", [{}, [], None, {"id": []}, {"id": 3}, {"id": ""}])
def test_install_bad_metadata_returns_400_and_cleans_upload(routes, monkeypatch, meta):
    # 异常元数据不得进入安装事务或遗留上传临时文件。
    install = Mock(side_effect=AssertionError("must not install"))
    monkeypatch.setattr(plugins.seeding, "install_plugin", install)
    _upload(routes, _archive(meta))
    result = _call(routes, "/api/plugins/install", "POST")
    assert result["ok"] is False
    assert routes.bottle.response.status == 400
    assert list(routes.owner._cfg.data_dir.iterdir()) == []
    install.assert_not_called()
    routes.runtime.plugin_change.assert_not_called()


@pytest.mark.parametrize("length", [None, "bad", 0, -1, 256 * 1024 * 1024 + 1])
def test_install_size_error_preserved(routes, length):
    # 长度异常仍返回既有 413 哨兵。
    routes.bottle.request.content_length = length
    assert _call(routes, "/api/plugins/install", "POST") == {
        "ok": False,
        "error": "package size",
    }
    assert routes.bottle.response.status == 413


@pytest.mark.parametrize("reason", ["uninstall", "rollback"])
def test_version_changes_stop_before_disk_mutation(routes, monkeypatch, reason):
    # 卸载和回滚都先停止 worker，成功后清缓存。
    def mutate(*args):
        assert routes.events == [("stop", "example.plugin", reason)]
        routes.events.append("disk-" + reason)
        return {"id": "example.plugin", "version": "old"}

    target = "uninstall_plugin" if reason == "uninstall" else "activate_version"
    monkeypatch.setattr(plugins.seeding, target, mutate)
    result = _call(
        routes,
        "/api/plugins/" + reason,
        "POST",
        {"id": "example.plugin", "version": "old"},
    )
    assert result == (
        {"ok": True} if reason == "uninstall" else {"ok": True, "version": "old"}
    )
    assert routes.events[-1] == ("release", "example.plugin", reason)
    assert not routes.owner._runtime_import_workers


@pytest.mark.parametrize("reason", ["install", "uninstall", "rollback"])
def test_disk_errors_preserve_400_and_worker_cache(routes, monkeypatch, reason):
    # 已知安装错误保留原响应，并退出变更边界而不清宿主缓存。
    target = {
        "install": "install_plugin",
        "uninstall": "uninstall_plugin",
        "rollback": "activate_version",
    }[reason]
    error = plugins.seeding.PluginSeedError("invalid_package", "broken")
    monkeypatch.setattr(plugins.seeding, target, Mock(side_effect=error))
    if reason == "install":
        _upload(routes, _archive({"id": "example.plugin"}))
    result = _call(routes, "/api/plugins/" + reason, "POST", {"id": "example.plugin"})
    assert result == {"ok": False, "error": str(error)}
    assert routes.bottle.response.status == 400
    assert routes.events[-1] == ("release", "example.plugin", reason)
    assert "example.plugin" in routes.owner._runtime_import_workers


def test_reload_missing_id_and_lan_stop_order(routes):
    # 缺少 ID 返回 400，LAN 重载先停止监听，再进入 worker 变更边界。
    assert _call(routes, "/api/plugins/reload", "POST") == {
        "ok": False,
        "error": "plugin id required",
    }
    assert routes.bottle.response.status == 400
    routes.runtime.plugin_change.assert_not_called()
    assert _call(routes, "/api/plugins/reload", "POST", {"id": "transport.lan"}) == {
        "ok": True
    }
    assert routes.events == [
        "lan-stop",
        ("stop", "transport.lan", "reload"),
        ("release", "transport.lan", "reload"),
    ]


@pytest.mark.parametrize("install", [False, True])
def test_github_preview_and_install_order(routes, monkeypatch, install):
    # 预览不修改磁盘，安装先停止 worker，两者都回收下载。
    fetched = {
        "repo": "a/b",
        "ref": "main",
        "version": "1.0",
        "tree_sha256": "digest",
        "meta": {"id": "source.qqnt", "entry": "package:create_plugin"},
    }
    fetch = Mock(return_value=fetched)
    dispose = Mock()
    monkeypatch.setattr(plugins.github_source, "fetch_plugin", fetch)
    monkeypatch.setattr(plugins.github_source, "dispose", dispose)

    def mutate(data_dir, selected):
        assert selected is fetched
        assert routes.events == [("stop", "source.qqnt", "install")]
        routes.events.append("disk-install")
        return {"id": "source.qqnt", "version": "1.0"}

    commit = Mock(side_effect=mutate)
    monkeypatch.setattr(plugins.github_source, "install_plugin", commit)
    result = _call(
        routes,
        "/api/plugins/github/" + ("install" if install else "inspect"),
        "POST",
        {"plugin": "source.qqnt", "repo": "a/b"},
    )
    if install:
        assert result == {"ok": True, "plugin": "source.qqnt", "version": "1.0"}
        assert routes.events[-1] == ("release", "source.qqnt", "install")
    else:
        assert result == {
            "ok": True,
            "repo": "a/b",
            "ref": "main",
            "id": "source.qqnt",
            "name": "source.qqnt",
            "version": "1.0",
            "entry": "package:create_plugin",
            "official": True,
            "tree_sha256": "digest",
        }
        commit.assert_not_called()
        assert routes.events == []
    dispose.assert_called_once_with(fetched)
    routes.runtime.ensure.assert_not_called()


@pytest.mark.parametrize("route", ["inspect", "install"])
def test_github_missing_id_and_failure(routes, monkeypatch, route):
    # 无 ID 不下载，下载失败仍返回 400。
    fetch = Mock(side_effect=RuntimeError("download failed"))
    monkeypatch.setattr(plugins.github_source, "fetch_plugin", fetch)
    assert _call(routes, "/api/plugins/github/" + route, "POST") == {
        "ok": False,
        "error": "plugin id required",
    }
    assert routes.bottle.response.status == 400
    fetch.assert_not_called()
    assert _call(
        routes, "/api/plugins/github/" + route, "POST", {"plugin": "source.qqnt"}
    ) == {"ok": False, "error": "download failed"}
    assert routes.bottle.response.status == 400


def test_ui_contributions_isolate_invalid_plugin_and_keep_catalog_status(
    routes, monkeypatch
):
    # 每次按 catalog 读取资格，不建立贡献侧状态缓存。
    rows = [{"id": "valid.plugin"}, {"id": "broken.plugin"}]
    monkeypatch.setattr(plugins.seeding, "installed_plugins", lambda _: rows)
    contribution = {"point": "imports.row"}

    def read(data_dir, provider):
        if provider == "broken.plugin":
            raise ValueError("invalid ui")
        return [contribution]

    monkeypatch.setattr(plugins.ui_injection, "read_contributions", read)
    catalog = Mock()
    routes.owner._container.plugin_catalog = catalog
    catalog.status.return_value = {"can_use": False, "reason": "provider_disabled"}
    assert _call(routes, "/api/plugins/ui") == {
        "contributions": [
            {
                "provider": "valid.plugin",
                "can_use": False,
                "reason": "provider_disabled",
                "injection": contribution,
            }
        ]
    }
    catalog.status.assert_called_once_with("valid.plugin")
    catalog.status.return_value = {"can_use": True, "reason": ""}
    assert _call(routes, "/api/plugins/ui")["contributions"][0]["can_use"] is True
    routes.runtime.ensure.assert_not_called()


@pytest.mark.parametrize(
    "path,method",
    [
        ("/api/plugins/ui/action", "POST"),
        ("/api/plugins/ui/config", "GET"),
        ("/api/plugins/ui/config", "POST"),
    ],
)
def test_unusable_ui_denied_before_data_or_worker(routes, monkeypatch, path, method):
    # 空目录下的不可用插件不读取 UI、不写配置、不调用 worker。
    read = Mock(side_effect=AssertionError("must not read contributions"))
    monkeypatch.setattr(plugins.ui_injection, "read_contributions", read)
    routes.bottle.request.query = {"provider": "missing.plugin"}
    assert _call(routes, path, method, {"provider": "missing.plugin"}) == {
        "ok": False,
        "error": "plugin_missing",
    }
    assert routes.bottle.response.status == 403
    routes.runtime.call_ui_action.assert_not_called()
    routes.owner._cfg.save.assert_not_called()
    read.assert_not_called()


def test_ui_action_allowlist_and_worker_error(routes, monkeypatch):
    # 已声明动作才进 RPC，worker 错误仍映射为 502。
    routes.owner._container.plugin_catalog = Mock()
    routes.owner._container.plugin_catalog.status.return_value = {"can_use": True}
    monkeypatch.setattr(
        plugins.ui_injection,
        "read_contributions",
        lambda *_: [{"actions": [{"name": "run"}]}],
    )
    payload = {"provider": "example.plugin", "name": "other"}
    assert _call(routes, "/api/plugins/ui/action", "POST", payload) == {
        "ok": False,
        "error": "action not declared",
    }
    assert routes.bottle.response.status == 400
    routes.runtime.call_ui_action.assert_not_called()
    payload.update(name="run", payload={"value": 1})
    routes.runtime.call_ui_action.return_value = {"done": True}
    assert _call(routes, "/api/plugins/ui/action", "POST", payload) == {
        "ok": True,
        "result": {"done": True},
    }
    routes.runtime.call_ui_action.assert_called_once_with(
        "example.plugin", "run", {"value": 1}
    )
    routes.runtime.call_ui_action.side_effect = RuntimeError("worker stopped")
    assert _call(routes, "/api/plugins/ui/action", "POST", payload) == {
        "ok": False,
        "error": "worker stopped",
    }
    assert routes.bottle.response.status == 502


def test_ui_config_declared_fields_and_secret_redaction(routes, monkeypatch):
    # 真实配置转换器保持字段白名单、严格类型与 secret 脱敏。
    routes.owner._container.plugin_catalog = Mock()
    routes.owner._container.plugin_catalog.status.return_value = {"can_use": True}
    fields = [{"key": "enabled", "type": "bool"}, {"key": "token", "type": "secret"}]
    monkeypatch.setattr(
        plugins.ui_injection,
        "read_contributions",
        lambda *_: [{"point": "plugin_detail.panel", "fields": fields}],
    )
    stored = {"enabled": True, "token": "do-not-return"}
    routes.owner._cfg.get_plugin_value.side_effect = lambda _, key, *a, **k: stored[key]
    routes.owner._cfg.set_plugin_value.side_effect = (
        lambda _, key, value, **k: stored.update({key: value})
    )
    routes.bottle.request.query = {"provider": "example.plugin"}
    assert _call(routes, "/api/plugins/ui/config") == {
        "ok": True,
        "values": {"enabled": True, "token": {"configured": True}},
    }
    assert _call(
        routes,
        "/api/plugins/ui/config",
        "POST",
        {"provider": "example.plugin", "values": {"enabled": False, "token": ""}},
    ) == {"ok": True, "values": {"enabled": False, "token": {"configured": True}}}
    assert stored["token"] == "do-not-return"
    routes.owner._cfg.save.assert_called_once_with()
    assert _call(
        routes,
        "/api/plugins/ui/config",
        "POST",
        {"provider": "example.plugin", "values": {"enabled": "false"}},
    ) == {"ok": False, "error": "expected bool"}
    assert routes.bottle.response.status == 400
    assert routes.owner._cfg.save.call_count == 1


def test_ui_asset_declared_entry_csp_and_missing_plugin(routes, monkeypatch, tmp_path):
    # iframe 资源先走 catalog 准入，再校验声明入口与 CSP。
    resolve = Mock(return_value={"package_dir": str(tmp_path)})
    monkeypatch.setattr(plugins.seeding, "resolve_plugin", resolve)
    catalog = Mock()
    routes.owner._container.plugin_catalog = catalog
    monkeypatch.setattr(
        plugins.ui_injection,
        "load_contributions",
        lambda _: [{"point": "plugin_detail.iframe", "entry": "panel.html"}],
    )
    monkeypatch.setattr(
        plugins.ui_injection, "resolve_asset", lambda *_: tmp_path / "panel.html"
    )
    callback = routes.app.callbacks[("GET", ASSET_ROUTE)]
    assert callback("example.plugin", "other.html") == "not found"
    assert routes.bottle.response.status == 404
    response = callback("example.plugin", "panel.html")
    assert response is routes.bottle.static_file.return_value
    assert catalog.require.call_args.args == ("example.plugin",)
    csp = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:"
    response.set_header.assert_any_call("Content-Security-Policy", csp)
    response.set_header.assert_any_call("Cache-Control", "no-store")
    routes.bottle.response.set_header.assert_called_once_with(
        "Content-Security-Policy", csp
    )
    catalog.require.side_effect = ValueError("plugin_missing")
    resolve.reset_mock()
    assert callback("missing.plugin", "panel.html") == "not found"
    assert routes.bottle.response.status == 404
    resolve.assert_not_called()
