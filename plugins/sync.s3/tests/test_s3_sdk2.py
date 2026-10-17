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
SECRET = "unit-s3-secret-not-production"


# 真实 boto、HTTP、socket 都不可达，只有显式假客户端可以调用。
@pytest.fixture
def plugin(monkeypatch):
    monkeypatch.setattr(socket, "socket", Mock(
        side_effect=AssertionError("no network")))
    path = ROOT / "src/ohmymeme_plugin_sync_s3/__init__.py"
    spec = importlib.util.spec_from_file_location("ohmymeme_plugin_sync_s3", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


# 本插件明文 namespace 快照不包含宿主 Config。
def context(**values):
    return SimpleNamespace(settings={"endpoint": "https://s3.invalid",
                                     "bucket": "bucket",
                                     "access_key": "unit-access", "secret_key": SECRET,
                                     **values}, call=Mock())


# fake boto/config 保留所有关键构造参数供断言，不导入真实 boto。
def fake_boto(monkeypatch, wire):
    client = Mock(return_value=wire)
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=client))
    monkeypatch.setitem(sys.modules, "botocore.config", SimpleNamespace(
        Config=lambda **kwargs: SimpleNamespace(**kwargs)))
    return client


# SDK2 服务返回已有 S3Backend，激活和构造都不连接；源码无宿主/邻包 import。
def test_s3_factory_and_package_boundary(plugin):
    provider = plugin.create_plugin()
    registrar = Mock()
    provider.register(registrar)
    registrar.service.assert_called_once_with("store", provider.factory)
    first, second = provider.factory(context(), {}), provider.factory(context(), {})
    assert type(first) is plugin.S3Backend and first is not second
    assert first.client is None
    assert first.config.signature_version == "s3"
    assert first.config.addressing_style == "virtual"
    for path in (ROOT / "src").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            names = ([item.name for item in node.names]
                     if isinstance(node, ast.Import) else [])
            if isinstance(node, ast.ImportFrom) and node.level == 0:
                names.append(node.module)
            assert not any(name == "ohmymeme" or name.startswith("ohmymeme.")
                           or name.startswith("ohmymeme_plugin_sync_")
                           for name in names)


# schema、迁移和完整 UI 参数由 S3 自持，未物化平台槽位不能被说成可用。
def test_s3_descriptor_and_ui_fields(plugin):
    descriptor = load_descriptor(ROOT)
    assert descriptor["services"][0]["id"] == "store"
    assert descriptor["services"][0]["open_schema"] == {
        "type": "object", "properties": {}, "additionalProperties": False}
    properties = descriptor["settings"]["schema"]["properties"]
    assert all("default" in value for value in properties.values())
    rules = descriptor["migrations"][0]["rules"]
    assert {item["target"] for item in rules} == set(properties)
    assert all(item["source"] == "s3_" + item["target"] for item in rules)
    assert {item["target"] for item in rules if item["secret"]} == {
        "access_key", "secret_key"}
    assert all(not (ROOT / item["root"]).exists()
               for item in descriptor["runtime"]["payloads"])
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
    assert "ohmymeme.plugins.v2" in project["entry-points"]
    assert "ohmymeme-plugin-sdk>=2,<3" in project["dependencies"]
    assert any(item.startswith("boto3") for item in project["dependencies"])
    fields = {}

    # 表单静态校验不涉及浏览器自动化。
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


@pytest.mark.parametrize("signature,addressing", [("s3", "virtual"), ("s3v4", "path")])
# 保留 OSS 默认 SigV2 与可选 SigV4/path，关闭撤销 secret 并回收 HTTP 池。
def test_s3_connect_signatures_and_no_ambient_credentials(
    plugin, monkeypatch, signature, addressing
):
    wire = Mock()
    client = fake_boto(monkeypatch, wire)
    backend = plugin.create_plugin().factory(context(signature_version=signature,
                                                    addressing_style=addressing), {})
    backend.connect()
    kwargs = client.call_args.kwargs
    assert kwargs["config"].signature_version == signature
    assert kwargs["config"].s3["addressing_style"] == addressing
    assert kwargs["aws_access_key_id"] == "unit-access"
    assert kwargs["aws_secret_access_key"] == SECRET
    backend.test_connection()
    wire.head_bucket.assert_called_once_with(Bucket="bucket")
    backend.close()
    backend.close()
    wire.close.assert_called_once()
    assert not backend.secrets
    missing = plugin.create_plugin().factory(context(access_key="", secret_key=""), {})
    with pytest.raises(plugin.SyncError):
        missing.connect()
    assert client.call_count == 1


@pytest.mark.parametrize("failed", ["none", "part", "complete", "abort"])
# 真 multipart 算法以固定假客户端验证 parts、完成和失败中止，不能删减为 put_object。
def test_s3_multipart_completion_abort_and_bounds(plugin, tmp_path, failed):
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
    assert not wire.put_object.called
    if failed == "none":
        assert wire.upload_part.call_count == 2
        assert wire.complete_multipart_upload.call_args.kwargs["MultipartUpload"] == {
            "Parts": [{"ETag": "etag", "PartNumber": 1},
                      {"ETag": "etag", "PartNumber": 2}]}
        wire.abort_multipart_upload.assert_not_called()
    else:
        wire.abort_multipart_upload.assert_called_once_with(
            Bucket="bucket", Key="prefix/memes/large", UploadId="upload")


# prefix、分页、GET fallback、body.close 和失败目标保护来自原有效覆盖。
def test_s3_paths_pagination_stream_cleanup(plugin, tmp_path):
    backend = plugin.create_plugin().factory(context(path="prefix"), {})
    wire = Mock()
    backend.client = wire
    source = tmp_path / "source"
    source.write_bytes(b"payload")
    assert backend.upload_file(source, "memes/a")
    assert wire.put_object.call_args.kwargs["Key"] == "prefix/memes/a"
    body = Mock()
    body.read.return_value = b"download"
    wire.get_object.return_value = {"Body": body}
    target = tmp_path / "download/a"
    assert backend.download_file("memes/a", target)
    assert target.read_bytes() == b"download"
    body.close.assert_called_once()
    body.read.side_effect = OSError(SECRET)
    assert not backend.download_file("memes/a", target)
    assert target.read_bytes() == b"download" and body.close.call_count == 2
    wire.head_object.side_effect = OSError()
    assert backend.file_exists("memes/a")
    assert body.close.call_count == 3
    wire.list_objects_v2.side_effect = [
        {"Contents": [{"Key": "prefix/memes/a"}], "IsTruncated": True,
         "NextContinuationToken": "next"},
        {"Contents": [{"Key": "prefix/memes/b"}], "IsTruncated": False}]
    assert backend.list_files("memes") == ["a", "b"]
    assert wire.list_objects_v2.call_args.kwargs["ContinuationToken"] == "next"
    assert backend.delete_file("memes/a")
    backend.close()


# 列表错误、重复分页 token 和测试失败不能变成空目录或成功，错误链不得泄密。
def test_s3_listing_errors_redaction_and_probe_close(plugin, monkeypatch, caplog):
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
# 两个凭据字段都使用显式密钥 patch，结果保留宿主 configured 掩码。
def test_s3_secret_patch(plugin, operation):
    value = {"operation": operation}
    if operation == "set":
        value["value"] = SECRET
    patch = {"access_key": value, "secret_key": value}
    ctx = context()
    plugin.create_plugin().save_settings(ctx, patch)
    ctx.call.assert_called_once_with("config@1", "patch", {"patch": patch})


@pytest.mark.parametrize("patch", [{"access_key": SECRET},
                                  {"multipart_threshold": True},
                                  {"secret_key": {"operation": "set"}},
                                  {"addressing_style": "invalid"},
                                  {"signature_version": "invalid"}])
# 错误字段在存储调用前被拒绝。
def test_s3_invalid_patch(plugin, patch):
    ctx = context()
    with pytest.raises(plugin.SyncError):
        plugin.create_plugin().save_settings(ctx, patch)
    ctx.call.assert_not_called()
