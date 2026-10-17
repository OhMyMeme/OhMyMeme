import ast
import importlib.util
import json
import socket
import sys
import tomllib
import traceback
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from ohmymeme_plugin_sdk import load_descriptor

ROOT = Path(__file__).resolve().parents[1]
SECRET = "unit-r2-secret-not-production"


# 单包源码加载与 fake socket 保证没有真实云或相邻 S3 插件参与。
@pytest.fixture
def plugin(monkeypatch):
    monkeypatch.setattr(socket, "socket", Mock(
        side_effect=AssertionError("no network")))
    path = ROOT / "src/ohmymeme_plugin_sync_r2/__init__.py"
    spec = importlib.util.spec_from_file_location("ohmymeme_plugin_sync_r2", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


# namespace 明文密钥只给本连接快照。
def context(**values):
    return SimpleNamespace(settings={"account_id": "account", "bucket": "bucket",
                                     "access_key_id": "unit-access",
                                     "secret_access_key": SECRET,
                                     **values}, call=Mock())


# boto 只用替身，校验 R2 自己构造的 endpoint/region/signature。
def fake_boto(monkeypatch, wire):
    client = Mock(return_value=wire)
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=client))
    monkeypatch.setitem(sys.modules, "botocore.config", SimpleNamespace(
        Config=lambda **kwargs: SimpleNamespace(**kwargs)))
    return client


# 工厂仅返回 R2 自身真实 backend，模块源码不存在宿主或 S3 插件依赖。
def test_r2_service_and_independence(plugin):
    provider = plugin.create_plugin()
    registrar = Mock()
    provider.register(registrar)
    registrar.service.assert_called_once_with("store", provider.factory)
    backend = provider.factory(context(), {})
    assert type(backend) is plugin.R2Backend and backend.client is None
    assert provider.factory(context(), {}) is not backend
    for path in (ROOT / "src").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            names = ([item.name for item in node.names]
                     if isinstance(node, ast.Import) else [])
            if isinstance(node, ast.ImportFrom) and node.level == 0:
                names.append(node.module)
            assert not any(name == "ohmymeme" or name.startswith("ohmymeme.")
                           or name.startswith("ohmymeme_plugin_sync_")
                           for name in names)


# 插件自持 schema、迁移和全量 UI，平台槽位没有 inventory 就不宣称已物化。
def test_r2_descriptor_schema_migrations_and_ui(plugin):
    descriptor = load_descriptor(ROOT)
    assert descriptor["services"][0]["id"] == "store"
    properties = descriptor["settings"]["schema"]["properties"]
    assert properties["region"]["default"] == "auto"
    assert all("default" in value for value in properties.values())
    rules = descriptor["migrations"][0]["rules"]
    assert {item["target"] for item in rules} == set(properties)
    assert all(item["source"] == "r2_" + item["target"] for item in rules)
    assert {item["target"] for item in rules if item["secret"]} == {
        "access_key_id", "secret_access_key"}
    assert all(not (ROOT / row["root"]).exists()
               for row in descriptor["runtime"]["payloads"])
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
    assert "ohmymeme.plugins.v2" in project["entry-points"]
    assert "ohmymeme-plugin-sdk>=2,<3" in project["dependencies"]
    assert any(item.startswith("boto3") for item in project["dependencies"])
    fields = {}

    # 静态 HTML 解析只核对字段归属和默认值，不操作真实浏览器。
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


@pytest.mark.parametrize("endpoint", ["", "https://custom.invalid"])
# R2 默认 endpoint/auto、固定 SigV4 和自定义 endpoint 均由本包消费。
def test_r2_endpoint_auto_and_secret_lifecycle(plugin, monkeypatch, endpoint):
    wire = Mock()
    client = fake_boto(monkeypatch, wire)
    backend = plugin.create_plugin().factory(context(endpoint=endpoint), {})
    backend.connect()
    kwargs = client.call_args.kwargs
    assert kwargs["endpoint_url"] == (endpoint or "https://account.r2.cloudflarestorage.com")
    assert kwargs["region_name"] == "auto"
    assert kwargs["config"].signature_version == "s3v4"
    assert kwargs["aws_secret_access_key"] == SECRET
    backend.test_connection()
    wire.head_bucket.assert_called_once_with(Bucket="bucket")
    backend.close()
    backend.close()
    wire.close.assert_called_once()
    assert not backend.secrets
    missing = plugin.create_plugin().factory(context(secret_access_key=""), {})
    with pytest.raises(plugin.SyncError):
        missing.connect()
    assert client.call_count == 1


@pytest.mark.parametrize("failed", ["none", "part", "complete", "abort"])
# 从原 R2 multipart 有效覆盖迁入并补齐 complete/abort 二次失败路径。
def test_r2_multipart_completion_abort_and_parts(plugin, tmp_path, failed):
    backend = plugin.create_plugin().factory(context(path="prefix"), {})
    wire = Mock()
    backend.client = wire
    wire.create_multipart_upload.return_value = {"UploadId": "upload"}
    wire.upload_part.return_value = {"ETag": "etag"}
    if failed in ("part", "abort"):
        wire.upload_part.side_effect = OSError(SECRET)
    if failed == "complete":
        wire.complete_multipart_upload.side_effect = OSError(SECRET)
    if failed == "abort":
        wire.abort_multipart_upload.side_effect = OSError(SECRET)
    source = tmp_path / "large"
    source.write_bytes(b"x" * (backend.multipart_threshold + 1))
    assert backend.upload_file(source, "memes/large") is (failed == "none")
    wire.put_object.assert_not_called()
    if failed == "none":
        assert wire.upload_part.call_count == 2
        assert wire.complete_multipart_upload.call_args.kwargs["MultipartUpload"] == {
            "Parts": [{"ETag": "etag", "PartNumber": 1},
                      {"ETag": "etag", "PartNumber": 2}]}
        wire.abort_multipart_upload.assert_not_called()
    else:
        wire.abort_multipart_upload.assert_called_once_with(
            Bucket="bucket", Key="prefix/memes/large", UploadId="upload")


# 前缀、下载流关闭、GET fallback 和分页继续在 R2 独立实现上执行。
def test_r2_paths_stream_cleanup_and_pagination(plugin, tmp_path):
    backend = plugin.create_plugin().factory(context(path="prefix"), {})
    wire = Mock()
    backend.client = wire
    source = tmp_path / "image"
    source.write_bytes(b"payload")
    assert backend.upload_file(source, "memes/a")
    assert wire.put_object.call_args.kwargs["Key"] == "prefix/memes/a"
    body = Mock()
    body.read.return_value = b"download"
    wire.get_object.return_value = {"Body": body}
    target = tmp_path / "download/image"
    assert backend.download_file("memes/a", target)
    assert target.read_bytes() == b"download"
    body.read.side_effect = OSError(SECRET)
    assert not backend.download_file("memes/a", target)
    assert target.read_bytes() == b"download" and body.close.call_count == 2
    wire.head_object.side_effect = OSError()
    assert backend.file_exists("memes/a") and body.close.call_count == 3
    wire.list_objects_v2.side_effect = [
        {"Contents": [{"Key": "prefix/memes/a"}], "IsTruncated": True,
         "NextContinuationToken": "next"},
        {"Contents": [{"Key": "prefix/memes/b"}], "IsTruncated": False}]
    assert backend.list_files("memes") == ["a", "b"]
    assert wire.list_objects_v2.call_args.kwargs["ContinuationToken"] == "next"
    assert backend.delete_file("memes/a")
    backend.close()


# 列表失败和重复分页 token 均必须失败，不把清理范围误当为空。
def test_r2_listing_errors_redaction_and_probe_close(plugin, monkeypatch, caplog):
    backend = plugin.create_plugin().factory(context(), {})
    wire = Mock()
    backend.client = wire
    wire.list_objects_v2.return_value = {
        "IsTruncated": True, "NextContinuationToken": "same"}
    with pytest.raises(plugin.SyncError):
        backend.list_files("memes")
    wire.list_objects_v2.side_effect = OSError(SECRET)
    with pytest.raises(plugin.SyncError) as error:
        backend.list_files("memes")
    assert SECRET not in "".join(traceback.format_exception(error.value)) + caplog.text
    backend.close()
    fake_boto(monkeypatch, wire)
    wire.head_bucket.side_effect = OSError(SECRET)
    assert plugin.create_plugin().test(context(), {})["ok"] is False
    assert wire.close.call_count == 2


@pytest.mark.parametrize("operation", ["keep", "set", "clear"])
# 每个凭据的显式更新传递到通用配置服务，不读取宿主密钥字段。
def test_r2_secret_patch(plugin, operation):
    value = {"operation": operation}
    if operation == "set":
        value["value"] = SECRET
    patch = {"access_key_id": value, "secret_access_key": value}
    ctx = context()
    plugin.create_plugin().save_settings(ctx, patch)
    ctx.call.assert_called_once_with("config@1", "patch", {"patch": patch})


@pytest.mark.parametrize("values", [{"account_id": "bad/account"}, {"region": 1},
                                   {"addressing_style": "bad"}, {"endpoint": "ftp://bad"},
                                   {"multipart_threshold": True}])
# 无效字段不会创建 backend，更不会探测网络。
def test_r2_invalid_settings(plugin, values):
    with pytest.raises(plugin.SyncError):
        plugin.create_plugin().factory(context(**values), {})
