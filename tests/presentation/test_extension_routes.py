import io
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.domain.errors import GitHubSourceError
from ohmymeme.presentation.desktop.routes.extensions import register_extension_routes


def test_missing_container_does_not_register_routes():
    # 未初始化容器时不访问路由或 Bottle。
    app = Mock()
    register_extension_routes(SimpleNamespace(), app, Mock())
    app.route.assert_not_called()


@pytest.fixture
def routes(tmp_path):
    # 只调用回调，不启动 HTTP 服务或插件进程。
    from bottle import HTTPResponse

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
            "contributes": [
                {
                    "view": {
                        "kind": "iframe",
                        "entry": "ui/index.html",
                        "assets_root": "ui",
                    }
                }
            ],
        },
    )
    host.status.return_value = {"can_use": True}
    host.settings_read.return_value = {
        "schema": {"type": "object"},
        "values": {},
        "migration_required": [],
    }
    host.invoke_action.return_value = {"value": "ok"}
    host.set_enabled.return_value = {"id": "new.external", "can_use": False}
    host.resolve_connection.return_value = None
    bottle = SimpleNamespace(
        request=SimpleNamespace(json={}, content_length=0, body=io.BytesIO()),
        response=SimpleNamespace(status=200),
        static_file=Mock(return_value=Mock()),
        HTTPResponse=HTTPResponse,
    )
    register_extension_routes(
        SimpleNamespace(
            _container=SimpleNamespace(extensions=host, db=host.db), _port=51234
        ),
        App(),
        bottle,
    )
    return callbacks, host, bottle, tmp_path


def test_search_results_keep_visible_ranked_thumbnails_only(routes):
    # 已删除或隐藏的成员不再返回，插件不能决定原图路径。
    callbacks, host, bottle, _ = routes
    search = callbacks[("POST", "/api/extensions/search-results")]
    bottle.request.json = {"ids": []}
    assert search()["data"] == {"ok": True, "items": []}
    host.db.query_memes_metadata.assert_not_called()
    first = {"id": 8, "filename": "cat.png", "name": "猫"}
    second = {"id": 2, "filename": "dog.png", "name": "狗"}
    host.db.query_memes_metadata.return_value = {
        "items": [dict(second, description="private"), dict(first, tags=["private"])]
    }
    bottle.request.json = {"ids": [8, 3, 2, 8]}
    assert search()["data"] == {"ok": True, "items": [first, second]}
    host.db.query_memes_metadata.assert_called_once_with(ids=[8, 3, 2])


@pytest.mark.parametrize("ids", [[True], [0], [2**53], ["1"], [1] * 101])
def test_search_results_reject_invalid_ids(routes, ids):
    # 在读取图库前拒绝无效或超量输入。
    callbacks, host, bottle, _ = routes
    bottle.request.json = {"ids": ids}
    assert not callbacks[("POST", "/api/extensions/search-results")]()["ok"]
    host.db.query_memes_metadata.assert_not_called()


def test_static_list_does_not_invoke_business(routes):
    # 查看目录不激活任何动作。
    callbacks, host, _, _ = routes
    host.list_plugins.return_value = [{"id": "new.external", "can_use": False}]
    result = callbacks[("GET", "/api/extensions")]()
    assert result["status"] == "success" and result["data"]["api_version"] == 3
    assert result["data"]["plugins"][0]["id"] == "new.external"
    host.invoke_action.assert_not_called()
    host.discover_github.assert_not_called()


def test_official_discovery_rejects_source_overrides(routes):
    # 候选查询只接受空请求，发行身份在宿主解析。
    callbacks, host, bottle, _ = routes
    discover = callbacks[("POST", "/api/extensions/github/discover")]
    bottle.request.json = {"repo": "other/repo"}
    assert not discover()["ok"]
    host.discover_github.assert_not_called()
    bottle.request.json = {}
    host.discover_github.return_value = {"ref": "v1", "candidates": []}
    assert discover()["data"] == {"ok": True, "ref": "v1", "candidates": []}


def test_github_install_forwards_exact_preview(routes):
    # 无效的预览指纹不能进入宿主安装流程。
    callbacks, host, bottle, _ = routes
    install = callbacks[("POST", "/api/extensions/github/install")]
    bottle.request.json = {
        "ref": "v1",
        "plugin_id": "new.external",
        "asset_name": "platform.zip",
        "preview": "not-a-fingerprint",
    }
    assert not install()["ok"]
    host.install_github.assert_not_called()
    bottle.request.json["preview"] = "a" * 64
    host.install_github.return_value = {"id": "new.external", "version": "1.0.0"}
    assert install()["ok"]
    host.install_github.assert_called_once_with(
        None, "v1", "new.external", "platform.zip", preview="a" * 64
    )
    for code in (
        "release_preview_changed",
        "github_request_failed",
        "repository_source_confirmation_required",
        "repository_version_not_newer",
    ):
        host.install_github.side_effect = GitHubSourceError(code)
        error = install()["error"]
        assert error["code"] == code and error["retryable"] is False
        assert bottle.response.status == 400


def test_token_routes_never_echo_secrets_and_require_explicit_clear(routes):
    callbacks, host, bottle, _ = routes
    path = "/api/extensions/github/token"
    save = callbacks[("POST", path)]
    token = "fake_token_123"
    status = {"ok": True, "configured": True}
    host.repositories.update_token.return_value = status
    host.repositories.token_status.return_value = status
    for payload in ({"operation": "set"}, {"operation": "clear", "token": token}):
        bottle.request.json = payload
        result = save()
        assert not result["ok"] and token not in str(result)
    host.repositories.update_token.assert_not_called()
    bottle.request.json = {"operation": "set", "token": token}
    assert save()["data"] == status
    host.repositories.update_token.assert_called_once_with(token)
    assert callbacks[("GET", path)]()["data"] == status
    bottle.request.json = {"operation": "clear"}
    host.repositories.update_token.return_value = {**status, "configured": False}
    assert not save()["data"]["configured"]
    host.repositories.update_token.assert_called_with(None)


def test_repository_limit_exposes_only_retry_time(routes):
    callbacks, host, bottle, _ = routes
    bottle.request.json = {"repository_id": "official", "force": True}
    host.repositories.discover.side_effect = GitHubSourceError(
        "github_rate_limited", "private", retry_at=1900000000
    )
    result = callbacks[("POST", "/api/extensions/repositories/discover")]()
    host.repositories.discover.assert_called_once_with("official", True)
    assert bottle.response.status == 429
    assert result["error"]["code"] == "github_rate_limited"
    assert result["error"]["details"] == {"retry_at": 1900000000}
    assert result["error"]["retryable"] and "private" not in str(result)


def test_repository_inspect_requires_lowercase_asset_sha256(routes):
    # 验证预览响应透传索引摘要，并拒绝缺失或无效的摘要。
    callbacks, host, bottle, _ = routes
    bottle.request.json = {
        "repository_id": "official",
        "plugin_id": "external",
        "version": "1.0",
    }
    inspect = callbacks[("POST", "/api/extensions/repositories/inspect")]
    asset = {"tag": "platform", "ref": "v1.0", "name": "platform.zip"}
    host.repositories.inspect.return_value = {
        "repository": {
            "id": "official",
            "url": "https://github.com/owner/repo.git",
            "name": "Official",
            "builtin": True,
        },
        "plugin": {
            "id": "external",
            "name": "External",
            "description": "",
            "version": "1.0",
            "engine": ">=3.0,<4",
            "compatible": True,
            "reason": "",
            "asset": asset,
        },
        "asset": {**asset, "size": 123, "sha256": "ab" * 32},
        "preview": "a" * 64,
        "requires_source_confirmation": False,
    }
    release_asset = host.repositories.inspect.return_value["asset"]
    assert inspect()["data"]["asset"] == release_asset
    host.repositories.inspect.assert_called_once_with("official", "external", "1.0")

    for digest in ("A" * 64, "a" * 63, "g" * 64):
        release_asset["sha256"] = digest
        assert inspect()["error"]["code"] == "contract_violation"
        assert bottle.response.status == 500
    del release_asset["sha256"]
    assert inspect()["error"]["code"] == "contract_violation"


def test_repository_routes_envelope_and_strict_install_reference(routes):
    # 路由只接收候选标识和预览指纹，错误可触发重新预览。
    callbacks, host, bottle, _ = routes
    prefix = "/api/extensions/repositories"
    row = {
        "id": "official",
        "name": "Official",
        "url": "https://github.com/owner/repo.git",
        "builtin": True,
    }
    host.repositories.list.return_value = {"repositories": [row]}
    assert callbacks[("GET", prefix)]()["data"] == {"repositories": [row]}
    install = callbacks[("POST", prefix + "/install")]
    bottle.request.json = {
        "repository_id": "official",
        "plugin_id": "external",
        "version": "1.0",
        "preview": "a" * 64,
        "url": "https://example.invalid/asset.zip",
    }
    assert not install()["ok"]
    host.repositories.install.assert_not_called()
    del bottle.request.json["url"]
    host.repositories.install.side_effect = GitHubSourceError(
        "repository_preview_changed"
    )
    result = install()
    host.repositories.install.assert_called_once_with(
        "official", "external", "1.0", "a" * 64, False
    )
    assert bottle.response.status == 409 and result["error"]["retryable"]
    for code, status in (
        ("release_preview_changed", 409),
        ("github_request_failed", 400),
    ):
        host.repositories.install.side_effect = GitHubSourceError(code)
        error = install()["error"]
        assert error["code"] == code and error["retryable"] is True
        assert bottle.response.status == status
    for code in (
        "incompatible_host",
        "repository_platform_unavailable",
        "repository_python_abi_mismatch",
        "runtime_invalid",
        "runtime_missing",
    ):
        host.repositories.install.side_effect = GitHubSourceError(code)
        error = install()["error"]
        assert error["code"] == code and error["retryable"] is False
        assert bottle.response.status == 400


@pytest.mark.parametrize("generation", [None, 0, 7])
def test_invoke_forwards_optional_generation_to_host(routes, generation):
    # 不能通过请求随意切换同步与任务执行方式。
    callbacks, host, bottle, _ = routes
    bottle.request.json = {"action": "inspect", "arguments": {"custom": "value"}}
    if generation is not None:
        bottle.request.json["expected_generation"] = generation
    result = callbacks[("POST", "/api/extensions/<plugin_id>/invoke")]("new.external")
    assert result["ok"]
    host.invoke_action.assert_called_once_with(
        "new.external", "inspect", {"custom": "value"}, expected_generation=generation
    )


def test_stale_or_invalid_invoke_generation_has_a_stable_error(routes):
    callbacks, host, bottle, _ = routes
    callback = callbacks[("POST", "/api/extensions/<plugin_id>/invoke")]
    for invalid in (True, "7", -1, 1.5):
        bottle.request.json = {"action": "submit", "expected_generation": invalid}
        assert callback("new.external")["ok"] is False
        assert bottle.response.status == 400
    host.invoke_action.assert_not_called()
    bottle.request.json = {"action": "submit", "expected_generation": 7}
    host.invoke_action.side_effect = ValueError("stale_generation")
    assert callback("new.external")["error"]["code"] == "stale_generation"
    assert bottle.response.status == 409


def test_bad_input_and_secret_error_do_not_escape_json_envelope(routes):
    # 非对象输入及运行错误都保持稳定失败结构，不回显参数。
    callbacks, host, bottle, _ = routes
    callback = callbacks[("POST", "/api/extensions/<plugin_id>/invoke")]
    bottle.request.json = ["bad"]
    assert callback("new.external")["ok"] is False
    assert bottle.response.status == 400
    bottle.request.json = {"action": "inspect", "arguments": {}}
    host.invoke_action.side_effect = RuntimeError("private-value")
    assert "private-value" not in str(callback("new.external"))


@pytest.mark.parametrize(
    ("code", "message", "retryable"),
    [
        ("user_gesture_required", "操作已取消，或当前窗口无法确认交互。", False),
        ("request_timeout", "扩展请求超时，请稍后重试。", True),
    ],
)
def test_invoke_projects_retry_and_cancel_feedback(routes, code, message, retryable):
    callbacks, host, bottle, _ = routes
    bottle.request.json = {"action": "pick-path"}
    host.invoke_action.side_effect = RuntimeError(code)
    invoke = callbacks[("POST", "/api/extensions/<plugin_id>/invoke")]
    assert invoke("new.external")["error"] == {
        "code": code,
        "message": message,
        "retryable": retryable,
        "details": {},
    }


def test_busy_has_retryable_409_and_does_not_expose_details(routes):
    from ohmymeme.application.operations.contracts import OperationBusyError

    callbacks, host, bottle, _ = routes
    bottle.request.json = {"action": "inspect", "arguments": {}}
    host.invoke_action.side_effect = OperationBusyError("private-group")
    result = callbacks[("POST", "/api/extensions/<plugin_id>/invoke")]("new.external")
    assert bottle.response.status == 409
    assert result["error"]["code"] == "busy" and result["error"]["retryable"] is True
    assert "private-group" not in repr(result)


def test_bad_host_projection_is_a_server_contract_error(routes):
    callbacks, host, bottle, _ = routes
    host.list_plugins.return_value = [{"id": "external", "can_use": "yes"}]
    result = callbacks[("GET", "/api/extensions")]()
    assert bottle.response.status == 500
    assert result["error"]["code"] == "contract_violation"


def test_catalog_retains_unknown_plugin_fields(routes):
    callbacks, host, _, _ = routes
    host.list_plugins.return_value = [
        {"id": "thirdparty.unique", "can_use": True, "custom": {"feature": 1}}
    ]
    result = callbacks[("GET", "/api/extensions")]()
    assert result["data"]["plugins"][0]["custom"] == {"feature": 1}


def test_settings_returns_host_grant_migration_projection(routes):
    callbacks, host, _, _ = routes
    host.settings_read.return_value = {
        "schema": {"type": "object"},
        "values": {"profile": {"path": ""}},
        "migration_required": ["profile.path"],
    }
    result = callbacks[("GET", "/api/extensions/<plugin_id>/settings")]("external")
    assert result["data"]["values"]["profile"]["path"] == ""
    assert result["data"]["migration_required"] == ["profile.path"]
    host.settings_read.assert_called_once_with("external")


def test_task_projection_rejects_invalid_identity(routes):
    callbacks, host, bottle, _ = routes
    host.get_task.return_value = {"task_id": False, "state": "running", "generation": 3}
    result = callbacks[("GET", "/api/extensions/tasks/<task_id>")]("task:1")
    assert bottle.response.status == 500
    assert result["error"]["code"] == "contract_violation"


def test_task_logs_returns_task_scoped_projection(routes):
    callbacks, host, bottle, _ = routes
    expected = {
        "entries": [
            {"task_id": "task:1", "level": "info", "message": "started"}
        ],
        "bytes": 7,
        "dropped": 0,
    }
    host.task_logs.return_value = expected

    result = callbacks[("GET", "/api/extensions/tasks/<task_id>/logs")]("task:1")

    assert result["data"] == {"ok": True, "logs": expected}
    assert bottle.response.status == 200
    host.task_logs.assert_called_once_with("task:1")


def test_non_json_unknown_plugin_field_returns_structured_error(routes):
    callbacks, host, bottle, _ = routes
    host.list_plugins.return_value = [
        {"id": "external", "can_use": True, "extra": object()}
    ]
    result = callbacks[("GET", "/api/extensions")]()
    assert bottle.response.status == 500
    assert result["error"]["code"] == "contract_violation"


def test_invalid_known_request_field_is_rejected_before_host(routes):
    callbacks, host, bottle, _ = routes
    bottle.request.json = {"enabled": "false"}
    result = callbacks[("POST", "/api/extensions/<plugin_id>/enabled")]("external")
    assert result["ok"] is False and bottle.response.status == 400
    host.set_enabled.assert_not_called()


def test_installation_has_no_dependency_materialization_routes(routes):
    callbacks, _, _, _ = routes
    assert ("GET", "/api/extensions/dependency-indexes") not in callbacks
    assert ("POST", "/api/extensions/dependency-indexes/probe") not in callbacks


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
        assert callbacks[("POST", "/api/extensions/install")]()["data"] == {
            "ok": True,
            "plugin": "unknown.large",
            "version": "1",
        }
    finally:
        bottle.request.body.close()
    host.install_zip.assert_called_once()
    assert not list(root.glob("*.zip"))


@pytest.mark.parametrize("reason", ["permission_required", "dialog_unavailable"])
def test_install_permission_failure_cleans_upload(routes, reason):
    # 取消或窗口不可用时，给安装页可识别的原因并回收 ZIP。
    callbacks, host, bottle, root = routes
    bottle.request.content_length = 3
    bottle.request.body = io.BytesIO(b"zip")
    host.install_zip.side_effect = ValueError(reason)
    result = callbacks[("POST", "/api/extensions/install")]()
    assert result["error"]["code"] == reason
    assert "权限" in result["error"]["message"]
    assert not list(root.glob("*.zip"))


def test_invalid_zip_returns_json_error_and_cleans_upload(routes):
    # 损坏 ZIP 不得逃出统一响应，异常细节和临时路径不回传。
    callbacks, host, bottle, root = routes
    bottle.request.content_length = 7
    bottle.request.body = io.BytesIO(b"not zip")
    host.install_zip.side_effect = zipfile.BadZipFile("private path")
    result = callbacks[("POST", "/api/extensions/install")]()
    assert result["ok"] is False and result["status"] == "error"
    assert result["error"]["code"] == "invalid_package"
    assert bottle.response.status == 400
    assert not list(root.glob("*.zip"))


def test_assets_are_confined_to_declared_view_tree(routes):
    # UI 资源不能绕到同包内的非 UI 运行代码。
    callbacks, _, bottle, root = routes
    (root / "ui").mkdir()
    (root / "ui/index.html").write_text("view")
    (root / "ui/shared.css").write_text("body{}")
    (root / "module.py").write_text("runtime code")
    callback = callbacks[("GET", "/api/extensions/<plugin_id>/ui/<asset:path>")]
    assert callback("new.external", "ui/index.html").body == b"view"
    assert callback("new.external", "ui/shared.css") is bottle.static_file.return_value
    assert callback("new.external", "module.py")["ok"] is False


def test_html_csp_hashes_exact_returned_style_bytes(routes):
    import base64
    import hashlib

    callbacks, _, _, root = routes
    (root / "ui").mkdir()
    style = b"body { color: red; }\n"
    content = (
        b"<!doctype html><!-- <style>fake</style> --><style>"
        + style
        + b"</style><script src='index.js'></script>"
    )
    (root / "ui/index.html").write_bytes(content)
    response = callbacks[("GET", "/api/extensions/<plugin_id>/ui/<asset:path>")](
        "new.external", "ui/index.html"
    )
    digest = base64.b64encode(hashlib.sha256(style).digest()).decode("ascii")
    csp = response.get_header("Content-Security-Policy")
    assert response.body == content
    assert "'sha256-" + digest + "'" in csp
    assert "'unsafe-inline'" not in csp
    assert "http://127.0.0.1:51234/api/extensions/new.external/ui/" in csp
    assert "allow-forms" not in csp and "allow-same-origin" not in csp


@pytest.mark.parametrize(
    "content",
    [
        b"<script>secret()</script>",
        b"<button onclick='secret()'>x</button>",
        b"<style>unclosed",
        b"\xff",
    ],
)
def test_invalid_html_asset_fails_closed_without_parser_details(routes, content):
    callbacks, _, bottle, root = routes
    (root / "ui").mkdir()
    (root / "ui/index.html").write_bytes(content)
    result = callbacks[("GET", "/api/extensions/<plugin_id>/ui/<asset:path>")](
        "new.external", "ui/index.html"
    )
    assert bottle.response.status == 403
    assert result["error"]["code"] == "invalid_asset"
    assert "secret" not in repr(result)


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
    assert callbacks[("GET", "/api/extensions/connections")]()["data"] == {
        "ok": True,
        "connections": [],
    }
    host.resolve_connection.assert_not_called()
    assert callbacks[("POST", "/api/extensions/connections/migrate")]()["ok"]
    host.resolve_connection.assert_called_once_with()


def test_service_policy_is_strict_and_never_selects_a_default(routes):
    callbacks, host, bottle, _ = routes
    path = "/api/extensions/connections"
    assert ("POST", path) not in callbacks
    save = callbacks[("POST", path + "/policy")]
    policy = dict(
        sync_threads=4,
        sync_auto_fetch_index=True,
        sync_auto_sync=False,
        sync_auto_remove_local=False,
        sync_delete_remote=False,
        sync_remove_local=True,
    )
    body = dict(
        plugin_id="test.remote",
        service_id="objects",
        expected_generation=3,
        policy=policy,
    )
    for patch in ({"sync_threads": 9}, {"sync_remove_local": 1}, {"approved": True}):
        bottle.request.json = {**body, "policy": {**policy, **patch}}
        assert not save()["ok"]
    host.save_sync_policy.assert_not_called()
    host.save_sync_policy.return_value = policy
    bottle.request.json = body
    assert save()["data"]["policy"] == policy
    host.save_sync_policy.assert_called_once_with("test.remote", "objects", 3, policy)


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
    host.invoke_action.assert_not_called()
