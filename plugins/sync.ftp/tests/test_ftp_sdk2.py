import ast
import importlib.util
import json
import socket
import sys
import tomllib
import traceback
from ftplib import error_perm
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from ohmymeme_plugin_sdk import load_descriptor

ROOT = Path(__file__).resolve().parents[1]
SECRET = "unit-ftp-secret-not-production"


# 只从本插件源码加载，所有 socket 都是明确禁止的测试边界。
@pytest.fixture
def plugin(monkeypatch):
    monkeypatch.setattr(socket, "socket", Mock(
        side_effect=AssertionError("no network")))
    path = ROOT / "src/ohmymeme_plugin_sync_ftp/__init__.py"
    spec = importlib.util.spec_from_file_location("ohmymeme_plugin_sync_ftp", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


# 工厂使用明文 namespace 快照，不需要宿主 Config 或安装插件。
def context(**values):
    return SimpleNamespace(settings={"host": "ftp.invalid", "user": "fixture",
                                     "password": SECRET, **values}, call=Mock())


# 服务注册只声明固定服务，工厂返回真实独立后端而不连接网络。
def test_ftp_service_factory_and_source_boundary(plugin):
    registrar = Mock()
    provider = plugin.create_plugin()
    assert provider is not plugin.create_plugin()
    provider.register(registrar)
    registrar.service.assert_called_once_with("store", provider.factory)
    first = provider.factory(context(), {})
    second = provider.factory(context(), {})
    assert type(first) is plugin.FtpBackend and first is not second
    assert first.ftp is None
    for path in (ROOT / "src").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            names = ([item.name for item in node.names]
                     if isinstance(node, ast.Import) else [])
            if isinstance(node, ast.ImportFrom) and node.level == 0:
                names.append(node.module)
            assert not any(name == "ohmymeme" or name.startswith("ohmymeme.")
                           or name.startswith("ohmymeme_plugin_sync_")
                           for name in names)


# 描述符和 pyproject 消费 SDK2；每个字段和密钥都有插件自持迁移声明。
def test_ftp_descriptor_settings_ui_and_missing_payload(plugin):
    descriptor = load_descriptor(ROOT)
    assert descriptor["services"] == [{"id": "store", "protocol": "object-store",
                                      "version": 1, "open_schema": {
                                          "type": "object", "properties": {},
                                          "additionalProperties": False}, "uses": [], "mode": "on_demand"}]
    properties = descriptor["settings"]["schema"]["properties"]
    assert all("default" in value for value in properties.values())
    rules = descriptor["migrations"][0]["rules"]
    assert {item["target"] for item in rules} == set(properties)
    assert all(item["source"] == "ftp_" + item["target"] for item in rules)
    assert {item["target"] for item in rules if item["secret"]} == {"password"}
    assert all(not (ROOT / item["root"]).exists()
               for item in descriptor["runtime"]["payloads"])
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
    assert "ohmymeme-plugin-sdk>=3,<4" in project["dependencies"]
    assert "ohmymeme.plugins.v3" in project["entry-points"]
    fields = {}

    # 仅静态解析表单字段，不启动浏览器或执行 UI。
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
    assert "event.source !== parent" in script and "data.sdk === 3" in script
    assert "pywebview" not in script and "fetch(" not in script


@pytest.mark.parametrize("patch", [{"password": {"operation": "keep"}},
                                  {"password": {"operation": "clear"}},
                                  {"password": {"operation": "set", "value": SECRET}}])
# 不把 masked 初始值当作密钥保存，三种操作按 config@1 原样传递。
def test_ftp_secret_patch(plugin, patch):
    ctx = context()
    ctx.call.return_value = {"password": {"configured": True}}
    result = plugin.create_plugin().save_settings(ctx, patch)
    ctx.call.assert_called_once_with("config@1", "patch", {"patch": patch})
    assert result == {"password": {"configured": True}}


@pytest.mark.parametrize("patch", [{"password": SECRET}, {"port": True},
                                  {"password": {"operation": "keep", "value": SECRET}},
                                  {"password": {"operation": "set"}}, {"unknown": 1}])
# 无效字段和隐式密码更新必须在调用宿主存储前失败且不泄露输入。
def test_ftp_invalid_patch(plugin, patch):
    ctx = context()
    with pytest.raises(plugin.SyncError) as error:
        plugin.create_plugin().save_settings(ctx, patch)
    assert SECRET not in "".join(traceback.format_exception(error.value))
    ctx.call.assert_not_called()


@pytest.mark.parametrize("values", [{"port": True}, {"tls": 1}, {"port": 65536},
                                   {"host": ""}, {"host": "bad\nhost"}])
# 类型、控制字符、端口边界均由插件配置负责，不发起连接。
def test_ftp_invalid_configuration(plugin, values):
    with pytest.raises(plugin.SyncError):
        plugin.create_plugin().factory(context(**values), {})


@pytest.mark.parametrize("protect", [False, True])
# 保留 TLS CA、数据通道开关、重连清理和独立密码快照。
def test_ftps_tls_ca_and_reconnect(plugin, monkeypatch, protect):
    first, second = Mock(), Mock()
    tls = Mock(side_effect=[first, second])
    ssl_context = Mock()
    monkeypatch.setattr(plugin, "FTP_TLS", tls)
    ca = Mock(return_value=ssl_context)
    monkeypatch.setattr(plugin.ssl, "create_default_context", ca)
    backend = plugin.create_plugin().factory(context(tls=True, tls_ca="ca.pem",
                                                    tls_protect_data=protect), {})
    backend.connect()
    backend.connect()
    assert ca.call_args.kwargs == {"cafile": "ca.pem"}
    tls.assert_called_with(context=ssl_context)
    assert first.prot_p.call_count == second.prot_p.call_count == int(protect)
    first.quit.assert_called_once()
    second.login.assert_called_once_with("fixture", SECRET)
    backend.close()
    backend.close()
    second.quit.assert_called_once()
    assert not backend.secrets


# 真实 FTP 算法只消费 fake ftplib，保留根目录、上传/下载与 NLST 语义。
def test_ftp_paths_transfers_and_cleanup(plugin, tmp_path, monkeypatch):
    wire = Mock()
    monkeypatch.setattr(plugin, "FTP", Mock(return_value=wire))
    backend = plugin.create_plugin().factory(context(path="nested/root"), {})
    backend.connect()
    wire.cwd.side_effect = [error_perm("550 missing"), None] * 3
    backend.ensure_remote_dir("memes")
    assert [call.args[0] for call in wire.mkd.call_args_list] == [
        "/nested", "/nested/root", "/nested/root/memes"]
    source = tmp_path / "source"
    source.write_bytes(b"payload")
    assert backend.upload_file(source, "memes/a")
    assert wire.storbinary.call_args.args[0] == "STOR /nested/root/memes/a"
    wire.retrbinary.side_effect = lambda _command, callback: callback(b"download")
    target = tmp_path / "download/a"
    assert backend.download_file("memes/a", target)
    assert target.read_bytes() == b"download"
    wire.retrbinary.side_effect = OSError(SECRET)
    assert not backend.download_file("memes/a", target)
    assert target.read_bytes() == b"download"
    assert not target.with_suffix(".tmp").exists()
    wire.retrlines.side_effect = lambda _command, callback: [
        callback(n) for n in ("/a", "b", "dir/")]
    assert backend.list_files("memes") == ["a", "b"]
    wire.delete.side_effect = error_perm("550 unavailable")
    wire.mlsd.return_value = [("b", {"type": "file"})]
    assert backend.delete_file("memes/a")
    backend.test_connection()
    wire.voidcmd.assert_called_once_with("NOOP")
    wire.quit.side_effect = OSError(SECRET)
    backend.close()
    wire.close.assert_called_once()


# 列表失败必须失败而非空目录，并且异常链和日志均不含 wire 密钥。
def test_ftp_failure_redaction_and_test_action_close(plugin, monkeypatch, caplog):
    wire = Mock()
    monkeypatch.setattr(plugin, "FTP", Mock(return_value=wire))
    backend = plugin.create_plugin().factory(context(), {})
    backend.connect()
    wire.retrlines.side_effect = OSError(SECRET)
    with pytest.raises(plugin.SyncError) as error:
        backend.list_files("memes")
    assert SECRET not in "".join(traceback.format_exception(error.value)) + caplog.text
    backend.close()
    wire.login.side_effect = OSError(SECRET)
    result = plugin.create_plugin().test(context(), {})
    assert result["ok"] is False and SECRET not in json.dumps(result)
    assert wire.close.called


def test_ftp_initial_upload_distinguishes_missing_child_from_inaccessible_child(plugin, monkeypatch):
    wire = Mock()
    monkeypatch.setattr(plugin, "FTP", Mock(return_value=wire))
    backend = plugin.create_plugin().factory(context(path="nested/root"), {})
    backend.connect()
    wire.retrlines.side_effect = error_perm("550 unavailable")
    wire.mlsd.side_effect = [error_perm("550 unavailable"), [("other", {"type": "dir"})]]
    assert backend.list_files("/memes") == []
    assert [entry.args[0] for entry in wire.mlsd.call_args_list] == ["/nested/root/memes", "/nested/root"]
    wire.mlsd.side_effect = [error_perm("550 unavailable"), [("Memes", {"type": "dir"})]]
    with pytest.raises(plugin.SyncError):
        backend.list_files("/memes")
    wire.mlsd.side_effect = None
    wire.mlsd.return_value = []
    assert backend.list_files("/") == []
    wire.mlsd.side_effect = [error_perm("550 unavailable"), error_perm("550 unavailable"), []]
    assert backend.list_files("/memes") == []


@pytest.mark.parametrize("listing", [[("asset.png", {"type": "file"})], OSError("denied"), []])
def test_ftp_delete_550_requires_a_confirmed_absent_file(plugin, monkeypatch, listing):
    wire = Mock()
    monkeypatch.setattr(plugin, "FTP", Mock(return_value=wire))
    backend = plugin.create_plugin().factory(context(path="remote"), {})
    backend.connect()
    wire.delete.side_effect = error_perm("550 unavailable")
    if isinstance(listing, Exception):
        wire.mlsd.side_effect = listing
    else:
        wire.mlsd.return_value = listing
    assert backend.delete_file("memes/asset.png") is (listing == [])
    wire.mlsd.assert_called_once_with("/remote/memes")
