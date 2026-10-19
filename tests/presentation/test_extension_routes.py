import io
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.presentation.desktop.routes.extensions import register_extension_routes


@pytest.fixture
def routes(tmp_path):
    # 只调用回调，不启动 HTTP 服务或插件进程。
    callbacks = {}

    class App:
        def route(self, path, method="GET"):
            # 保存每个实际注册的唯一入口。
            def register(callback):
                callbacks[(method, path)] = callback
                return callback

            return register

    host = Mock()
    host.config.data_dir = tmp_path
    host.descriptor.return_value = (
        {},
        tmp_path,
        {
            "actions": [
                {"id": "inspect", "execution": "request"},
                {"id": "submit", "execution": "task"},
            ],
            "settings": {"schema": {"type": "object"}},
            "contributes": [{"view": {"kind": "iframe", "entry": "ui/index.html"}}],
        },
    )
    host.status.return_value = {"can_use": True}
    bottle = SimpleNamespace(
        request=SimpleNamespace(json={}, content_length=0, body=io.BytesIO()),
        response=SimpleNamespace(status=200),
        static_file=Mock(return_value=Mock()),
    )
    register_extension_routes(
        SimpleNamespace(_container=SimpleNamespace(extensions=host)), App(), bottle
    )
    return callbacks, host, bottle, tmp_path


def test_static_list_does_not_invoke_business(routes):
    # 查看目录不激活任何动作。
    callbacks, host, _, _ = routes
    host.list_plugins.return_value = [{"id": "new.external", "can_use": False}]
    assert callbacks[("GET", "/api/extensions")]()["plugins"][0]["id"] == "new.external"
    host.invoke.assert_not_called()
    host.start_task.assert_not_called()


@pytest.mark.parametrize(
    "action,method", [("inspect", "invoke"), ("submit", "start_task")]
)
def test_execution_mode_comes_from_descriptor(routes, action, method):
    # 不能通过请求随意切换同步与任务执行方式。
    callbacks, host, bottle, _ = routes
    bottle.request.json = {"action": action, "arguments": {"custom": "value"}}
    result = callbacks[("POST", "/api/extensions/<plugin_id>/invoke")]("new.external")
    assert result["ok"]
    getattr(host, method).assert_called_once_with(
        "new.external", action, {"custom": "value"}
    )


def test_bad_input_and_secret_error_do_not_escape_json_envelope(routes):
    # 非对象输入及运行错误都保持稳定失败结构，不回显参数。
    callbacks, host, bottle, _ = routes
    callback = callbacks[("POST", "/api/extensions/<plugin_id>/invoke")]
    bottle.request.json = ["bad"]
    assert callback("new.external")["ok"] is False
    assert bottle.response.status == 400
    bottle.request.json = {"action": "inspect", "arguments": {}}
    host.invoke.side_effect = RuntimeError("private-value")
    assert "private-value" not in str(callback("new.external"))


def test_incomplete_upload_never_reaches_package_transaction(routes):
    # 请求声明长度与实际字节不符时只回收本次临时文件。
    callbacks, host, bottle, root = routes
    bottle.request.content_length = 10
    bottle.request.body = io.BytesIO(b"short")
    assert not callbacks[("POST", "/api/extensions/install")]()["ok"]
    host.install_zip.assert_not_called()
    assert not list(root.glob("*.zip"))


def test_large_upload_keeps_a_single_real_bottle_body_stream(routes):
    # Bottle 的 body 属性会重置位置，大包必须持续读取同一个流。
    from bottle import BaseRequest

    callbacks, host, bottle, root = routes
    payload = b"a" * (1024 * 1024) + b"b" * (1024 * 1024) + bytes(range(256))
    bottle.request = BaseRequest(
        {
            "REQUEST_METHOD": "POST",
            "CONTENT_TYPE": "application/octet-stream",
            "CONTENT_LENGTH": str(len(payload)),
            "wsgi.input": io.BytesIO(payload),
        }
    )

    def install(path):
        # 核对跨越多个 1MiB 块之后仍逐字节保持原始内容。
        assert Path(path).read_bytes() == payload
        return {"id": "unknown.large", "version": "1"}

    host.install_zip.side_effect = install
    try:
        assert callbacks[("POST", "/api/extensions/install")]() == {
            "ok": True,
            "plugin": "unknown.large",
            "version": "1",
        }
    finally:
        bottle.request.body.close()
    host.install_zip.assert_called_once()
    assert not list(root.glob("*.zip"))


def test_invalid_zip_returns_json_error_and_cleans_upload(routes):
    # 损坏 ZIP 不得逃出统一响应，异常细节和临时路径不回传。
    callbacks, host, bottle, root = routes
    bottle.request.content_length = 7
    bottle.request.body = io.BytesIO(b"not zip")
    host.install_zip.side_effect = zipfile.BadZipFile("private path")
    assert callbacks[("POST", "/api/extensions/install")]() == {
        "ok": False,
        "error": "invalid_package",
    }
    assert bottle.response.status == 400
    assert not list(root.glob("*.zip"))


def test_assets_are_confined_to_declared_view_tree(routes):
    # UI 资源不能绕到同包内的非 UI 运行代码。
    callbacks, _, bottle, root = routes
    (root / "ui").mkdir()
    (root / "ui/index.html").write_text("view")
    (root / "module.py").write_text("runtime code")
    callback = callbacks[("GET", "/api/extensions/<plugin_id>/ui/<asset:path>")]
    assert callback("new.external", "ui/index.html") is bottle.static_file.return_value
    assert callback("new.external", "module.py")["ok"] is False


def test_enable_route_only_updates_configured_intent(routes):
    # 运行时启停不是 HTTP 控制器自行解释的业务。
    callbacks, host, bottle, _ = routes
    bottle.request.json = {"enabled": False}
    result = callbacks[("POST", "/api/extensions/<plugin_id>/enabled")]("new.external")
    assert result["ok"]
    host.set_enabled.assert_called_once_with("new.external", False)


def test_connection_state_is_read_only_and_migration_is_explicit(routes):
    # 目录查看不因为一个旧别名而写回用户设置。
    callbacks, host, _, _ = routes
    host.config.get = Mock(return_value=None)
    host.object_stores.return_value = []
    assert callbacks[("GET", "/api/extensions/connections")]() == {
        "ok": True,
        "connections": [],
        "selected": None,
    }
    host.resolve_connection.assert_not_called()
    assert callbacks[("POST", "/api/extensions/connections/migrate")]()["ok"]
    host.resolve_connection.assert_called_once_with()


@pytest.mark.parametrize("value", [None, False, 0, "not-an-object", []])
def test_non_object_json_never_reaches_configuration_or_action_writes(routes, value):
    # 无效 JSON 形状不能触发空 patch、连接迁移或业务动作。
    callbacks, host, bottle, _ = routes
    bottle.request.json = value
    for path, arguments in (
        ("/api/extensions/<plugin_id>/invoke", ("new.external",)),
        ("/api/extensions/<plugin_id>/settings", ("new.external",)),
        ("/api/extensions/connections/migrate", ()),
    ):
        assert callbacks[("POST", path)](*arguments)["ok"] is False
        assert bottle.response.status == 400
    host.settings.write.assert_not_called()
    host.resolve_connection.assert_not_called()
    host.invoke.assert_not_called()
    host.start_task.assert_not_called()
