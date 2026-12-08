import ast
import base64
import importlib.util
import io
import json
import socket
import sys
import tomllib
import traceback
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import HTTPError, URLError

import pytest
from ohmymeme_plugin_sdk import load_descriptor

ROOT = Path(__file__).resolve().parents[1]
SECRET = "unit-webdav-secret-not-production"


# 最小 HTTP 响应用于模拟传输。
class Response(io.BytesIO):
    def __init__(self, status=207, body=b"", url=None, location=None):
        super().__init__(body)
        self.status = self.code = status
        self.url = url
        self.msg = "fixture response"
        self.headers = Message()
        if location is not None:
            self.headers["Location"] = location

    def geturl(self):
        return self.url

    def info(self):
        return self.headers


# 加载本包网络算法，测试全程禁止实际 socket。
@pytest.fixture
def plugin(monkeypatch):
    monkeypatch.setattr(socket, "socket", Mock(
        side_effect=AssertionError("no network")))
    path = ROOT / "src/ohmymeme_plugin_sync_webdav/__init__.py"
    spec = importlib.util.spec_from_file_location("ohmymeme_plugin_sync_webdav", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.urllib.request, "getproxies", lambda: {})
    return module


# 配置对象只包含本 namespace 的明文快照。
def context(**values):
    return SimpleNamespace(settings={"url": "https://dav.invalid", "user": "fixture",
                                     "password": SECRET, **values}, call=Mock())


# SDK2 工厂只返回真实 WebDAVBackend，不触发探测或提供 host cfg。
def test_webdav_service_and_source_boundary(plugin):
    provider = plugin.create_plugin()
    registrar = Mock()
    provider.register(registrar)
    registrar.service.assert_called_once_with("store", provider.factory)
    first, second = provider.factory(context(), {}), provider.factory(context(), {})
    assert type(first) is plugin.WebDAVBackend and first is not second
    assert not first.auth_header and not first._dav_dirs
    for path in (ROOT / "src").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            names = ([item.name for item in node.names]
                     if isinstance(node, ast.Import) else [])
            if isinstance(node, ast.ImportFrom) and node.level == 0:
                names.append(node.module)
            assert not any(name == "ohmymeme" or name.startswith("ohmymeme.")
                           or name.startswith("ohmymeme_plugin_sync_")
                           for name in names)


# 完整参数、密钥和旧字段迁移都由本插件声明，运行 payload 仍明确未物化。
def test_webdav_descriptor_schema_ui_and_migrations(plugin):
    descriptor = load_descriptor(ROOT)
    assert descriptor["services"][0]["protocol"] == "object-store"
    properties = descriptor["settings"]["schema"]["properties"]
    assert all("default" in value for value in properties.values())
    rules = descriptor["migrations"][0]["rules"]
    assert {item["target"] for item in rules} == set(properties)
    assert all(item["source"] == "webdav_" + item["target"] for item in rules)
    assert {item["target"] for item in rules if item["secret"]} == {"password"}
    assert all(not (ROOT / row["root"]).exists()
               for row in descriptor["runtime"]["payloads"])
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
    assert "ohmymeme.plugins.v3" in project["entry-points"]
    assert project["dependencies"] == ["ohmymeme-plugin-sdk>=3,<4"]
    fields = {}

    # 静态表单对齐 schema；不启动浏览器。
    class Form(HTMLParser):
        def handle_starttag(self, _tag, attrs):
            attrs = dict(attrs)
            if "data-setting" in attrs:
                fields[attrs["data-setting"]] = attrs

    entry = ROOT / descriptor["contributes"][0]["view"]["entry"]
    Form().feed(entry.read_text("utf-8"))
    assert set(fields) == set(properties)
    for key, value in properties.items():
        if value.get("x-secret"):
            assert fields[key]["type"] == "password"
        else:
            assert json.loads(fields[key]["data-default"]) == value["default"]
    script = entry.with_name("settings.js").read_text("utf-8")
    assert "configured" in script and "operation === 'set'" in script
    assert "event.source !== parent" in script and "pywebview" not in script


# URL 编码、插件连接根和 Basic 认证/CA/timeout 不再依赖宿主旧面板。
def test_webdav_paths_auth_ca_and_timeout(plugin, monkeypatch):
    ca = Mock(return_value=object())
    monkeypatch.setattr(plugin.ssl, "create_default_context", ca)
    backend = plugin.create_plugin().factory(context(url="https://dav.invalid/my%20folder",
                                                    path="根目录", timeout=17,
                                                    ca_file="ca.pem"), {})
    backend.connect()
    assert backend._url("a b/表情?#.png") == (
        "https://dav.invalid/my%20folder/%E6%A0%B9%E7%9B%AE%E5%BD%95/"
        "a%20b/%E8%A1%A8%E6%83%85%3F%23.png")
    assert backend.base_url == "https://dav.invalid/my%20folder"
    ca.assert_called_once_with(cafile="ca.pem")
    wire = Mock(return_value=Response())
    https = plugin.urllib.request.HTTPSHandler
    monkeypatch.setattr(
        https, "https_open", lambda handler, request: wire(handler, request)
    )
    assert backend.file_exists("memes/a")
    handler, request = wire.call_args.args
    assert request.timeout == 17
    assert handler._context is ca.return_value
    expected = "Basic " + base64.b64encode(("fixture:" + SECRET).encode()).decode()
    assert request.get_header("Authorization") == expected
    backend.close()
    assert not backend.auth_header and not backend.secrets


@pytest.mark.parametrize("code", [201, 405])
# 相同目录并发只发一次 MKCOL，每 run 显式清缓存后会重新创建/检查。
def test_webdav_mkcol_dedup_clear_and_session_isolation(plugin, monkeypatch, code):
    backend = plugin.create_plugin().factory(context(), {})
    backend.connect()

    # 网络替身不建立连接，只按要求返回成功或已存在。
    def respond(_request, **_kwargs):
        if code == 405:
            raise HTTPError("https://dav.invalid", 405, "exists", {}, None)
        return Response(code)

    wire = Mock(side_effect=respond)
    monkeypatch.setattr(plugin.urllib.request.OpenerDirector, "open", wire)
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert all(pool.map(backend.ensure_remote_dir, ["memes"] * 8))
    assert wire.call_count == 1
    backend.clear_directory_cache()
    assert backend.ensure_remote_dir("memes")
    assert wire.call_count == 2
    second = plugin.create_plugin().factory(context(), {})
    second.connect()
    second.ensure_remote_dir("memes")
    assert wire.call_count == 3
    backend.close()
    second.close()


# 配置目录父级也必须按序创建，不能只创建带根前缀的最终子目录。
def test_webdav_configured_root_mkcol_parents(plugin, monkeypatch):
    backend = plugin.create_plugin().factory(context(path="a/b"), {})
    backend.connect()
    urls = []

    # 捕捉 URL 顺序但不发送任何请求。
    def request(_method, url, **_kwargs):
        urls.append(url)
        return Response(201)

    monkeypatch.setattr(backend, "_request", request)
    assert backend.ensure_remote_dir("memes")
    assert urls == ["https://dav.invalid/a", "https://dav.invalid/a/b",
                    "https://dav.invalid/a/b/memes"]


@pytest.mark.parametrize("exists", [True, False])
# 301 不能直接算创建成功，必须 PROPFIND 复核且不重复根目录前缀。
def test_webdav_mkcol_redirect_recheck(plugin, monkeypatch, exists):
    backend = plugin.create_plugin().factory(context(), {})
    backend.connect()
    responses = [HTTPError("url", 301, SECRET, {}, None),
                 Response(207) if exists else HTTPError("url", 404, SECRET, {}, None)]
    monkeypatch.setattr(backend._opener, "open", Mock(side_effect=responses))
    if exists:
        assert backend.ensure_remote_dir("memes")
    else:
        with pytest.raises(plugin.SyncError):
            backend.ensure_remote_dir("memes")


@pytest.mark.parametrize(
    ("method", "status", "headers"),
    [("PROPFIND", 207, {"Depth": "0"}), ("MKCOL", 405, {}), ("GET", 200, {})],
)
def test_webdav_301_preserves_method_and_headers(
    plugin, monkeypatch, method, status, headers
):
    backend = plugin.create_plugin().factory(context(), {})
    backend.connect()
    moved = Response(301, location="collection/")
    wire = Mock(side_effect=[moved, Response(status)])
    monkeypatch.setattr(plugin.urllib.request.HTTPSHandler, "https_open", wire)

    if status == 405:
        assert backend.ensure_remote_dir("collection")
    else:
        with backend._request(
            method, backend._url("collection"), headers=headers
        ) as response:
            assert response.status == status

    requests = [call.args[0] for call in wire.call_args_list]
    assert [request.full_url for request in requests] == [
        "https://dav.invalid/collection", "https://dav.invalid/collection/"
    ]
    for request in requests:
        assert request.get_method() == method
        assert request.data is None
        assert request.get_header("Authorization") == backend.auth_header
        for key, value in headers.items():
            assert request.get_header(key) == value
    assert moved.closed


@pytest.mark.parametrize("method", ["GET", "PROPFIND"])
@pytest.mark.parametrize("location", [
    "//elsewhere.invalid/dav/", "http://dav.invalid/dav/",
    "https://dav.invalid:444/dav/", "https://user@dav.invalid/dav/",
    "https://dav.invalid:bad/dav/", "/collection#same-request",
])
def test_webdav_rejects_unsafe_redirect_before_replay(
    plugin, monkeypatch, method, location
):
    backend = plugin.create_plugin().factory(context(), {})
    backend.connect()
    moved = Response(301, location=location)
    wire = Mock(return_value=moved)
    monkeypatch.setattr(plugin.urllib.request.HTTPSHandler, "https_open", wire)

    with pytest.raises(HTTPError) as error:
        backend._request(method, backend._url("collection"))
    assert error.value.code == 301
    wire.assert_called_once()
    assert moved.closed


@pytest.mark.parametrize("method", ["PUT", "PROPFIND"])
def test_webdav_does_not_replay_request_body(plugin, monkeypatch, method):
    backend = plugin.create_plugin().factory(context(), {})
    backend.connect()
    moved = Response(301, location="https://dav.invalid:443/next")

    def transport(request):
        assert request.data.read() == b"fixture body"
        return moved

    wire = Mock(side_effect=transport)
    monkeypatch.setattr(plugin.urllib.request.HTTPSHandler, "https_open", wire)
    with pytest.raises(HTTPError):
        backend._request(
            method, backend._url("collection"), data=io.BytesIO(b"fixture body")
        )
    wire.assert_called_once()
    assert moved.closed


@pytest.mark.parametrize(
    "locations", [["/next", "/collection"], [f"/{i}" for i in range(6)]]
)
def test_webdav_redirect_stops_at_loop_or_hop_limit(plugin, monkeypatch, locations):
    backend = plugin.create_plugin().factory(context(), {})
    backend.connect()
    replies = [Response(301, location=location) for location in locations]
    wire = Mock(side_effect=replies)
    monkeypatch.setattr(plugin.urllib.request.HTTPSHandler, "https_open", wire)

    with pytest.raises(HTTPError) as error:
        backend._request("PROPFIND", backend._url("collection"))
    assert error.value.code == 301
    assert wire.call_count == len(locations)
    assert all(reply.closed for reply in replies)


def test_webdav_connection_probes_canonical_collection_url(plugin, monkeypatch):
    backend = plugin.create_plugin().factory(context(path="memes"), {})
    backend.connect()
    wire = Mock(return_value=Response())
    monkeypatch.setattr(backend._opener, "open", wire)
    backend.test_connection()
    assert wire.call_args.args[0].full_url == "https://dav.invalid/memes/"


def test_webdav_listing_uses_redirected_collection_url(plugin, monkeypatch):
    backend = plugin.create_plugin().factory(context(), {})
    backend.connect()
    target = "https://dav.invalid:443/canonical"
    body = (
        b'<D:multistatus xmlns:D="DAV:">'
        b'<D:response><D:href>/canonical</D:href><D:status>HTTP/1.1 200 OK</D:status></D:response>'
        b'<D:response><D:href>/canonical/a.png</D:href><D:status>HTTP/1.1 200 OK</D:status></D:response>'
        b'</D:multistatus>'
    )
    wire = Mock(side_effect=[
        Response(301, location=target), Response(207, body, url=target)
    ])
    monkeypatch.setattr(plugin.urllib.request.HTTPSHandler, "https_open", wire)
    assert backend.list_files("memes") == ["a.png"]


@pytest.mark.parametrize("code", [405, 501])
# 不支持 PROPFIND 时才允许 HEAD fallback，404 仍是不存在。
def test_webdav_exists_head_fallback(plugin, monkeypatch, code):
    backend = plugin.create_plugin().factory(context(), {})
    backend.connect()
    wire = Mock(side_effect=[HTTPError("url", code, "method", {}, None), Response(200)])
    monkeypatch.setattr(backend._opener, "open", wire)
    assert backend.file_exists("memes/a")
    assert wire.call_args.args[0].method == "HEAD"
    wire.side_effect = HTTPError("url", 404, "missing", {}, None)
    assert not backend.file_exists("memes/a")
    assert not backend.delete_file("memes/a")


# 上传内容类型、原子下载及失败临时文件清理均保留真实算法。
def test_webdav_upload_download_cleanup(plugin, monkeypatch, tmp_path):
    backend = plugin.create_plugin().factory(context(), {})
    backend.connect()
    wire = Mock(return_value=Response(201))
    monkeypatch.setattr(backend._opener, "open", wire)
    source = tmp_path / "source"
    source.write_bytes(b"payload")
    assert backend.upload_file(source, "memes/a")
    request = wire.call_args.args[0]
    assert request.get_header("Content-type") == "application/octet-stream"
    assert request.get_header("Content-length") == "7"
    target = tmp_path / "download/a"
    wire.return_value = Response(200, b"download")
    assert backend.download_file("memes/a", target)
    assert target.read_bytes() == b"download"
    wire.side_effect = URLError(SECRET)
    assert not backend.download_file("memes/a", target)
    assert target.read_bytes() == b"download"
    assert not target.with_suffix(".tmp").exists()


# 列表剔除集合自身、解码文件名，并且 malformed XML 不得返回空目录。
def test_webdav_listing_paths_and_invalid_xml(plugin, monkeypatch):
    backend = plugin.create_plugin().factory(context(url="https://dav.invalid/dav"), {})
    backend.connect()
    body = (b'<D:multistatus xmlns:D="DAV:"><D:response><D:href>/dav/memes</D:href>'
            b'<D:propstat><D:prop><D:resourcetype><D:collection/></D:resourcetype></D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat>'
            b'<D:propstat><D:prop><D:getetag/></D:prop><D:status>HTTP/1.1 404 Not Found</D:status></D:propstat>'
            b'</D:response><D:response><D:href>/dav/memes/a%20b.png</D:href>'
            b'<D:status>HTTP/1.1 200 OK</D:status></D:response></D:multistatus>')
    wire = Mock(return_value=Response(207, body))
    monkeypatch.setattr(backend._opener, "open", wire)
    assert backend.list_files("memes") == ["a b.png"]
    assert wire.call_args.args[0].full_url == "https://dav.invalid/dav/memes/"
    wire.return_value = Response(207, b"<invalid")
    with pytest.raises(plugin.SyncError):
        backend.list_files("memes")


@pytest.mark.parametrize("listed_child", [False, True])
def test_webdav_initial_upload_distinguishes_missing_child_from_inaccessible_child(plugin, monkeypatch, listed_child):
    backend = plugin.create_plugin().factory(context(url="https://dav.invalid/dav"), {})
    backend.connect()
    children = b'<D:response><D:href>/dav/memes/</D:href><D:status>HTTP/1.1 200 OK</D:status></D:response>' if listed_child else b''
    body = b'<D:multistatus xmlns:D="DAV:"><D:response><D:href>/dav/</D:href><D:status>HTTP/1.1 200 OK</D:status></D:response>' + children + b'</D:multistatus>'
    wire = Mock(side_effect=[HTTPError("https://dav.invalid/dav/memes/", 404, "not visible", {}, None), Response(207, body)])
    monkeypatch.setattr(backend._opener, "open", wire)
    if listed_child:
        with pytest.raises(plugin.SyncError):
            backend.list_files("/memes")
    else:
        assert backend.list_files("/memes") == []
    assert wire.call_args.args[0].full_url == "https://dav.invalid/dav/"


def test_webdav_initial_upload_can_verify_missing_configured_prefix(plugin, monkeypatch):
    backend = plugin.create_plugin().factory(context(url="https://dav.invalid/dav", path="new/root"), {})
    backend.connect()
    missing = HTTPError("https://dav.invalid/dav/new/root/memes/", 404, "missing", {}, None)
    empty = b'<D:multistatus xmlns:D="DAV:"><D:response><D:href>/dav/</D:href><D:status>HTTP/1.1 200 OK</D:status></D:response></D:multistatus>'
    wire = Mock(side_effect=[missing, missing, missing, Response(207, empty)])
    monkeypatch.setattr(backend._opener, "open", wire)
    assert backend.list_files("/memes") == []
    assert wire.call_args.args[0].full_url == "https://dav.invalid/dav/"


@pytest.mark.parametrize("responses", [
    b'<D:response><D:href>/dav/</D:href><D:status>HTTP/1.1 403 Forbidden</D:status></D:response>',
    b'<D:response><D:href>/dav/</D:href><D:propstat><D:prop/><D:status>HTTP/1.1 403 Forbidden</D:status></D:propstat></D:response>',
    b'<D:response><D:href>/dav/</D:href><D:status>HTTP/1.1 200 OK</D:status></D:response><D:response><D:href>/dav/memes/</D:href><D:status>HTTP/1.1 403 Forbidden</D:status></D:response>',
    b'',
])
def test_webdav_404_requires_valid_readable_parent_listing(plugin, monkeypatch, responses):
    backend = plugin.create_plugin().factory(context(url="https://dav.invalid/dav"), {})
    backend.connect()
    body = b'<D:multistatus xmlns:D="DAV:">' + responses + b'</D:multistatus>'
    missing = HTTPError("https://dav.invalid/dav/memes/", 404, "missing", {}, None)
    wire = Mock(side_effect=[missing, Response(207, body)])
    monkeypatch.setattr(backend._opener, "open", wire)
    with pytest.raises(plugin.SyncError):
        backend.list_files("/memes")


@pytest.mark.parametrize("method", ["ensure_remote_dir", "file_exists", "list_files",
                                   "test_connection"])
# 网络异常及其 HTTP cause 不能把密码、URL 或认证内容回显到日志/异常链。
def test_webdav_error_redaction_and_action_cleanup(plugin, monkeypatch, caplog, method):
    backend = plugin.create_plugin().factory(context(), {})
    backend.connect()
    wire = Mock(side_effect=HTTPError("https://dav.invalid", 403, SECRET, {}, None))
    monkeypatch.setattr(plugin.urllib.request.OpenerDirector, "open", wire)
    with pytest.raises(plugin.SyncError) as error:
        getattr(backend, method)(*(() if method == "test_connection" else ("memes",)))
    assert SECRET not in "".join(traceback.format_exception(error.value)) + caplog.text
    result = plugin.create_plugin().test(context(), {})
    assert result["ok"] is False and SECRET not in json.dumps(result)
    backend.close()
    assert not backend.auth_header and not backend.secrets


@pytest.mark.parametrize("operation", ["keep", "set", "clear"])
# masked 初始密码只显示 configured；保存显式操作不丢失 keep 语义。
def test_webdav_secret_patch(plugin, operation):
    value = {"operation": operation}
    if operation == "set":
        value["value"] = SECRET
    ctx = context()
    plugin.create_plugin().save_settings(ctx, {"password": value})
    ctx.call.assert_called_once_with("config@1", "patch",
                                     {"patch": {"password": value}})


@pytest.mark.parametrize("values", [{"url": "http:///dav"}, {"url": "ftp://dav.invalid"},
                                   {"url": "https://user:password@dav.invalid"},
                                   {"timeout": "30"}, {"timeout": True},
                                   {"timeout": 0}])
# 无效配置在任何认证和网络操作之前被插件拒绝。
def test_webdav_invalid_config(plugin, values):
    with pytest.raises(plugin.SyncError):
        plugin.create_plugin().factory(context(**values), {})
