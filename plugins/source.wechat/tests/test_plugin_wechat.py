import hashlib
import io
import json
import socket
import sqlite3
import struct
import subprocess
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import ohmymeme_plugin_wechat as wx
import ohmymeme_plugin_wechat.fetch as fetch_module
import pytest
from ohmymeme_plugin_sdk import (
    PluginContext,
    Registrar,
    TaskCancelled,
    apply_defaults,
    load_descriptor,
)
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]


def image_bytes():
    # 真实可解码的小图，不依赖魔数桩。
    output = io.BytesIO()
    Image.new("RGBA", (2, 2), (20, 60, 100, 255)).save(output, "PNG")
    return output.getvalue()


def source_database(root, encrypted=False):
    # 来源库仅是 tmp_path 下独立 SQLite 测试输入。
    path = root / "wxid_fixture/db_storage/emoticon/emoticon.db"
    path.parent.mkdir(parents=True)
    if encrypted:
        path.write_bytes(bytes(4096))
        return path
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(
            "CREATE TABLE kNonStoreEmoticonTable "
            "(type, md5, aes_key, cdn_url, encrypt_url, extern_url, extern_md5)"
        )
        conn.execute(
            "INSERT INTO kNonStoreEmoticonTable VALUES (?,?,?,?,?,?,?)",
            (1, hashlib.md5(image_bytes()).hexdigest(), "",
             "https://vweixinf.tc.qq.com/meme", "", "", ""),
        )
        conn.commit()
    return path


class Context(PluginContext):
    # 仅实现公共 SDK2 services；无任何宿主导入或专属 callback。
    def __init__(self, root, settings=None, cancelled=None):
        self.workspace = root / "workspace"
        self.workspace.mkdir(exist_ok=True)
        self.settings = dict(settings or {})
        self.grants = {}
        for field in ("user_root", "helper_path"):
            if self.settings.get(field) and Path(self.settings[field]).is_absolute():
                token = "fixture-" + field
                self.grants[token] = self.settings[field]
                self.settings[field] = token
        self.events, self.calls = [], []
        self.paths, self.kv = [], {}
        self.import_result = {"imported_ids": [101], "rejected": 0}
        super().__init__(
            "fixture", self.dispatch, report=self.events.append, cancelled=cancelled,
            uses=(
                "library.import@1", "dialog@1", "config@1", "resource@1", "storage@1"
            ),
        )

    def dispatch(self, service, method, arguments, timeout=None):
        # 路径只能由 workspace 或声明资源解析得到。
        self.calls.append((service, method, arguments))
        if service == "dialog@1":
            if not self.paths:
                return {"grants": []}
            token = "selected-" + str(len(self.grants))
            self.grants[token] = self.paths[0]
            return {"grants": [{"grant_id": token, "display_path": self.paths[0]}]}
        if service == "config@1":
            self.settings.update(arguments.get("patch", {}))
            return self.settings.copy()
        if service == "resource@1":
            if method == "path.resolve":
                assert arguments["mode"] == "read"
                return {"path": self.grants[arguments["grant_id"]]}
            assert arguments == {"id": "offsets"}
            path = ROOT / "src/ohmymeme_plugin_wechat/resources/offsets.json"
            return {"path": str(path)}
        if service == "storage@1":
            key = arguments["key"]
            if method == "put":
                self.kv[key] = arguments["value"]
                return {"ok": True}
            return {"found": key in self.kv, "value": self.kv.get(key)}
        assert service == "library.import@1" and method == "import_batch"
        for item in arguments["items"]:
            assert not Path(item["path"]).is_absolute()
            assert (self.workspace / item["path"]).is_file()
        return self.import_result


class Process:
    # 假 helper，记录 terminate/kill/wait 和管道释放。
    def __init__(self, value=None, code=0, hung=False, raw=None):
        self.raw = (
            json.dumps(value or {"ok": True, "key": "01" * 32}).encode()
            if raw is None else raw
        )
        self.returncode = None
        self.code, self.hung = code, hung
        self.stdout, self.stderr = io.BytesIO(), io.BytesIO()
        self.waited = self.terminated = self.killed = False

    def communicate(self, timeout=None):
        # 不睡眠，通过 TimeoutExpired 模拟阻塞。
        if self.hung:
            raise subprocess.TimeoutExpired("fixture", timeout)
        self.returncode = self.code
        return self.raw, b"secret stderr"

    def poll(self):
        # 模拟真实退出状态。
        return self.returncode

    def terminate(self):
        # 保留 hung 用例的 kill 回退。
        self.terminated = True

    def kill(self):
        # kill 后 wait 才确认退出。
        self.killed = True
        self.returncode = -9

    def wait(self, timeout=None):
        # 必须等待，不能只调用 terminate 就回收 workspace。
        self.waited = True
        if self.hung and not self.killed:
            raise subprocess.TimeoutExpired("fixture", timeout)
        return self.returncode


def encrypted_database(plain, key):
    # 保留旧回归的真实 SQLite 80 字节 reserve / AES-CBC 构造。
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    reserved = bytearray(plain)
    reserved[20] = 80
    encrypted = bytearray()
    for offset in range(0, len(reserved), 4096):
        header = offset + (100 if offset == 0 else 0)
        assert reserved[header] == 13
        count = struct.unpack_from(">H", reserved, header + 3)[0]
        start = struct.unpack_from(">H", reserved, header + 5)[0]
        if start:
            reserved[offset + start - 80:offset + 4016] = reserved[
                offset + start:offset + 4096
            ]
            struct.pack_into(">H", reserved, header + 5, start - 80)
        for cell in range(count):
            pos = header + 8 + cell * 2
            struct.pack_into(
                ">H", reserved, pos,
                struct.unpack_from(">H", reserved, pos)[0] - 80,
            )
        reserved[offset + 4016:offset + 4096] = bytes(80)
        page = reserved[offset:offset + 4096]
        begin = 16 if offset == 0 else 0
        iv = bytes(range(16))
        cipher = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
        encrypted.extend(
            (b"fixture-db-salt!" + b"!")[:begin] + cipher.update(page[begin:4016])
            + cipher.finalize() + iv + bytes(64)
        )
    return bytes(encrypted), bytes(reserved)


def configured_helper(tmp_path, context):
    # 明确工具路径加真实测试摘要，不走任何开发绕过。
    helper = tmp_path / "trusted.exe"
    helper.write_bytes(b"fixture helper")
    context.settings.update(
        helper_path="fixture-helper",
        helper_sha256=hashlib.sha256(helper.read_bytes()).hexdigest(),
    )
    context.grants["fixture-helper"] = str(helper)
    return helper


def test_sdk_descriptor_registration_and_package_boundaries():
    descriptor = load_descriptor(ROOT)
    registrar = Registrar(descriptor["actions"], descriptor["services"])
    wx.create_plugin().register(registrar)
    registrar.freeze()
    assert {a["id"] for a in descriptor["actions"]} == {
        "inspect", "pick-path", "pick-tool", "save-settings", "scan", "import"
    }
    assert descriptor["migrations"] == []
    assert apply_defaults(descriptor["settings"]["schema"], {})["helper_sha256"] == ""
    assert all(
        not (ROOT / p["root"]).exists() for p in descriptor["runtime"]["payloads"]
    )
    assert "ohmymeme." not in Path(wx.__file__).read_text(encoding="utf-8")


def test_factory_is_instance_scoped():
    first, second = wx.create_plugin(), wx.create_plugin()
    first.stop()
    first._update_wechat(message="first only")
    with pytest.raises(TaskCancelled):
        first._check_cancel()
    assert not second._check_cancel()
    assert second.get_progress()["message"] == ""


@pytest.mark.parametrize(
    "kind", ["plain", "encrypted", "missing-db", "empty", "missing-root", "msg"]
)
def test_environment_supported_layouts(tmp_path, kind):
    root = tmp_path / "source"
    root.mkdir()
    if kind not in ("empty", "missing-root"):
        path = source_database(root, kind == "encrypted")
        if kind == "missing-db":
            path.unlink()
        if kind == "msg":
            destination = root / "wxid_fixture/Msg/emoticon.db"
            destination.parent.mkdir()
            path.replace(destination)
    selected = root / "missing" if kind == "missing-root" else root
    env = wx.inspect_wechat_environment(str(selected))
    assert env["status"] == {
        "plain": "supported", "encrypted": "encrypted_index",
        "missing-db": "no_database", "empty": "no_accounts",
        "missing-root": "not_found", "msg": "supported",
    }[kind]


def test_multiple_accounts_and_explicit_selection(tmp_path):
    path = source_database(tmp_path)
    other = tmp_path / "wxid_other/db_storage/emoticon/emoticon.db"
    other.parent.mkdir(parents=True)
    other.write_bytes(path.read_bytes())
    env = wx.inspect_wechat_environment(str(tmp_path))
    assert wx._pick_account(env) is None
    assert wx._pick_account(env, "wxid_other")["path"] == str(other.parents[2])
    single = wx.inspect_wechat_environment(str(path.parents[2]))
    assert single["account_directory_count"] == 1
    assert wx._pick_account(env, "missing") is None


def test_environment_unsupported_platform(tmp_path, monkeypatch):
    monkeypatch.setattr(wx.platform, "system", lambda: "Linux")
    result = wx.inspect_wechat_environment(str(tmp_path))
    assert result["status"] == "unsupported_platform"


@pytest.mark.parametrize(
    "value", ["", "PLACEHOLDER_UPDATE_ON_RELEASE", "0" * 64, "F" * 64, "x" * 64]
)
def test_invalid_or_mismatched_helper_hash_never_launches(tmp_path, monkeypatch, value):
    context = Context(tmp_path, {"helper_sha256": value})
    configured_helper(tmp_path, context)
    context.settings["helper_sha256"] = value
    monkeypatch.setenv("OHMYMEME_INSECURE_SKIP_HELPER_HASH", "1")
    assert not wx.verify_binary_integrity(
        context.grants[context.settings["helper_path"]], value, allow_missing=True
    )
    with pytest.raises(wx.WeChatError):
        wx.prepare_helper(context)
    wx.subprocess.Popen.assert_not_called()


def test_helper_stages_binary_and_declared_offsets(tmp_path):
    context = Context(tmp_path)
    source = configured_helper(tmp_path, context)
    binary, offsets = wx.prepare_helper(context)
    assert Path(binary).is_relative_to(context.workspace)
    assert Path(binary).read_bytes() == source.read_bytes()
    assert json.loads(Path(offsets).read_text())["version"] == "4.1.12.26"
    assert ("resource@1", "resolve", {"id": "offsets"}) in context.calls


def test_helper_download_verified_cache_and_tamper(tmp_path, monkeypatch):
    data = b"fixture helper"
    context = Context(tmp_path, {
        "helper_sha256": hashlib.sha256(data).hexdigest(),
        "helper_url": "https://example.com/helper.exe",
    })
    fetch = Mock(return_value=data)
    monkeypatch.setattr(wx._FETCH_POLICY, "fetch_bytes", fetch)
    binary, _ = wx.prepare_helper(context)
    assert Path(binary).read_bytes() == data
    wx.prepare_helper(context)
    assert fetch.call_count == 1
    context.kv["helper-cache-v1"]["data"] = "dGFtcGVy"
    wx.prepare_helper(context)
    assert fetch.call_count == 2


@pytest.mark.parametrize("raw,expected", [
    (b"bad JSON", "parse_error"), (b"[]", "parse_error"),
    (b'{"ok":true,"key":"wrong"}', "no_key"),
    (b'{"ok":false,"reason":"key_not_found","detail":"secret","key":"secret"}',
     "key_not_found"),
])
def test_helper_json_errors_and_redaction(monkeypatch, raw, expected):
    process = Process(raw=raw)
    monkeypatch.setattr(wx.subprocess, "Popen", Mock(return_value=process))
    result = wx._run_keyfinder("fake.exe", "source.db", "offsets.json", lambda: False)
    assert result["reason"] == expected
    assert "secret" not in repr(result)
    assert process.waited and process.stdout.closed and process.stderr.closed


def test_helper_timeout_and_cancel_drain(monkeypatch):
    for cancel in (False, True):
        process = Process(hung=True)
        monkeypatch.setattr(wx.subprocess, "Popen", Mock(return_value=process))
        clock = iter([0, 0, 91])
        monkeypatch.setattr(
            wx, "time", SimpleNamespace(monotonic=lambda: next(clock))
        )
        checks = iter([False, False, True] if cancel else [False] * 5)
        result = wx._run_keyfinder(
            "fake.exe", "source.db", "offsets.json", lambda: next(checks)
        )
        assert result["reason"] == ("cancelled" if cancel else "binary_timeout")
        assert process.waited and process.terminated and process.killed
        assert process.stdout.closed and process.stderr.closed


def test_pre_cancel_does_not_launch(monkeypatch):
    result = wx._run_keyfinder("fake", "db", "json", lambda: True)
    assert result["reason"] == "cancelled"
    wx.subprocess.Popen.assert_not_called()


def test_real_decryption_and_committed_wal_fallback(tmp_path):
    source = source_database(tmp_path / "source")
    key = bytes(range(32))
    encrypted, reserved = encrypted_database(source.read_bytes(), key)
    assert len(wx._query_sticker_metadata(reserved, tmp_path)) == 1
    cipher = tmp_path / "encrypted.db"
    cipher.write_bytes(encrypted)
    assert bytes(wx._decrypt_database(str(cipher), key.hex())) == reserved
    with closing(sqlite3.connect(source)) as conn:
        conn.execute("DELETE FROM kNonStoreEmoticonTable")
        conn.commit()
    empty, _ = encrypted_database(source.read_bytes(), key)
    cipher.write_bytes(empty)
    header = bytearray(32)
    header[:4] = wx._WAL_MAGIC_BE
    struct.pack_into(">I", header, 8, 4096)
    header[16:24] = b"salt1234"
    wal = bytes(header)
    for index in range(len(encrypted) // 4096):
        wal += (
            struct.pack(">II", index + 1, 2 if index == 1 else 0)
            + b"salt1234" + bytes(8) + encrypted[index * 4096:(index + 1) * 4096]
        )
    wal += struct.pack(">II", 2, 0) + b"salt1234" + bytes(8) + empty[4096:8192]
    Path(str(cipher) + "-wal").write_bytes(wal)
    rows = wx._load_sticker_metadata(str(cipher), key.hex(), temporary=tmp_path)
    assert len(rows) == 1
    assert rows[0]["md5"] == hashlib.md5(image_bytes()).hexdigest()


@pytest.mark.parametrize(
    "kind", ["bad-header", "wrong-size", "other-salt", "uncommitted"]
)
def test_wal_invalid_frames_preserve_output(tmp_path, kind):
    output = bytearray(b"keep" * 1024)
    before = bytes(output)
    wal = tmp_path / "emoticon.db-wal"
    header = bytearray(32)
    header[:4] = wx._WAL_MAGIC_BE
    struct.pack_into(">I", header, 8, 512 if kind == "wrong-size" else 4096)
    header[16:24] = b"salt1234"
    frame = (
        struct.pack(">II", 1, 0 if kind == "uncommitted" else 1)
        + (b"otherslt" if kind == "other-salt" else b"salt1234")
        + bytes(8) + bytes(4096)
    )
    wal.write_bytes(b"invalid wal" if kind == "bad-header" else bytes(header) + frame)
    assert wx._apply_wal(output, b"key", str(wal)) == 0
    assert bytes(output) == before


@pytest.mark.parametrize("bad", [
    "https://evil.example/meme", "http://vweixinf.tc.qq.com/meme",
    "https://vweixinf.tc.qq.com:444/meme", "https://user@vweixinf.tc.qq.com/meme",
])
def test_cdn_rejects_untrusted_url(bad):
    assert not wx._url_allowed(bad)


@pytest.mark.parametrize("address", ["127.0.0.1", "192.168.1.1", "169.254.1.1", "::1"])
def test_cdn_rejects_private_dns(monkeypatch, address):
    monkeypatch.setattr(
        socket, "getaddrinfo",
        lambda *args: [(socket.AF_INET, 1, 6, "", (address, 443))],
    )
    assert not wx._resolve_safe("vweixinf.tc.qq.com")


def test_download_checks_decryption_md5_and_image(monkeypatch):
    data = image_bytes()
    monkeypatch.setattr(wx._FETCH_POLICY, "fetch_bytes", Mock(return_value=data))
    assert wx._download_sticker(
        "fixture", expected_md5=hashlib.md5(data).hexdigest()
    ) == data
    assert wx._download_sticker("fixture", expected_md5="0" * 32) is None
    monkeypatch.setattr(
        wx._FETCH_POLICY, "fetch_bytes", Mock(return_value=b"invalid bytes")
    )
    assert wx._download_sticker("fixture") is None


@pytest.mark.parametrize("key", ["01" * 16, "not-hex"])
def test_download_keeps_plain_image_even_with_aes_metadata(monkeypatch, key):
    # PNG 压缩结果随平台变化，用未压缩文本块补齐 AES 块长度。
    from PIL.PngImagePlugin import PngInfo

    image = Image.new("RGBA", (9, 9), (20, 60, 100, 255))
    output = io.BytesIO()
    image.save(output, "PNG")
    info = PngInfo()
    info.add_text("pad", "x" * (-output.tell() % 16))
    output = io.BytesIO()
    image.save(output, "PNG", pnginfo=info)
    data = output.getvalue()
    assert len(data) % 16 == 0
    monkeypatch.setattr(wx._FETCH_POLICY, "fetch_bytes", Mock(return_value=data))

    assert wx._download_sticker("fixture", key, hashlib.md5(data).hexdigest()) == data
    assert wx._download_sticker("fixture", key, "0" * 32) is None


def test_download_falls_back_to_aes_for_encrypted_image(monkeypatch):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    data = image_bytes()
    padding_size = -len(data) % 16
    padded = data + bytes(padding_size)
    key = bytes(range(16))
    encryptor = Cipher(algorithms.AES(key), modes.CBC(key)).encryptor()
    encrypted = encryptor.update(padded) + encryptor.finalize()
    monkeypatch.setattr(wx._FETCH_POLICY, "fetch_bytes", Mock(return_value=encrypted))

    assert wx._download_sticker(
        "fixture", key.hex(), hashlib.md5(padded).hexdigest()
    ) == padded
    assert wx._download_sticker("fixture", key.hex(), "0" * 32) is None


@pytest.mark.parametrize("case", ["success", "redirect", "size", "hash"])
def test_plugin_http_pins_and_closes_with_bounded_reads(monkeypatch, case):
    # 本插件真实抓取算法配合 socket/HTTP/TLS 桩，不执行任何 HTTP。
    response = Mock()
    response.status = 302 if case == "redirect" else 200
    response.getheader.side_effect = lambda key, default=None: (
        "https://127.0.0.1/private" if key == "Location" else ""
    )
    response.read.side_effect = [b"fixture bytes", b""]
    connection = Mock()
    connection.getresponse.return_value = response
    sock = Mock()
    factory = Mock(return_value=connection)
    monkeypatch.setattr(fetch_module.http.client, "HTTPConnection", factory)
    monkeypatch.setattr(fetch_module.socket, "socket", Mock(return_value=sock))
    monkeypatch.setattr(fetch_module.ssl, "create_default_context", lambda: (
        SimpleNamespace(wrap_socket=lambda value, **kwargs: value)
    ))
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *args: [
        (socket.AF_INET, 1, 6, "", (
            "127.0.0.1" if host == "127.0.0.1" else "93.184.216.34", 443
        ))
    ])
    options = {"max_bytes": 3} if case == "size" else {}
    if case == "hash":
        options["expected_sha256"] = "0" * 64
    if case == "success":
        assert wx._FETCH_POLICY.fetch_bytes(
            "https://example.com/image", **options
        ) == b"fixture bytes"
    else:
        with pytest.raises(wx.FetchError):
            wx._FETCH_POLICY.fetch_bytes("https://example.com/image", **options)
    sock.connect.assert_called_once_with(("93.184.216.34", 443))
    assert connection.close.called and sock.close.called
    assert connection.request.call_args.kwargs["headers"]["Host"] == "example.com"


@pytest.mark.parametrize("scan", [False, True])
def test_sdk_task_source_to_relative_library_sink(tmp_path, monkeypatch, scan):
    source = source_database(tmp_path / "source")
    before = source.read_bytes()
    context = Context(tmp_path, {"user_root": str(tmp_path / "source")})
    monkeypatch.setattr(
        wx._FETCH_POLICY, "fetch_bytes", Mock(return_value=image_bytes())
    )
    descriptor = load_descriptor(ROOT)
    registrar = Registrar(descriptor["actions"], descriptor["services"])
    wx.create_plugin().register(registrar)
    registrar.freeze()
    result = registrar.dispatch("scan" if scan else "import", context, {})
    assert result["status"] == "done" and result["total"] == 1
    assert result["imported"] == (0 if scan else 1)
    assert source.read_bytes() == before
    assert context.events[-1]["status"] == "done"
    assert any(call[0] == "library.import@1" for call in context.calls) is not scan


@pytest.mark.parametrize("method", ["masked", "rva"])
def test_helper_protocol_to_real_decryption_and_sink(tmp_path, monkeypatch, method):
    source = source_database(tmp_path / "source")
    key = bytes(range(32))
    encrypted, _ = encrypted_database(source.read_bytes(), key)
    source.write_bytes(encrypted)
    context = Context(tmp_path, {"user_root": str(tmp_path / "source")})
    helper = configured_helper(tmp_path, context)
    process = Process({"ok": True, "key": key.hex(), "method": method})
    def popen(cmd, **kwargs):
        # 原生工具只从任务目录启动，测试不创建进程。
        assert cmd[1] == "--config"
        assert cmd[3:] == ["--db-path", str(source), "--no-snapshot"]
        assert Path(cmd[0]).is_relative_to(context.workspace)
        assert Path(cmd[0]).read_bytes() == helper.read_bytes()
        return process
    monkeypatch.setattr(wx.subprocess, "Popen", popen)
    monkeypatch.setattr(
        wx._FETCH_POLICY, "fetch_bytes", Mock(return_value=image_bytes())
    )
    result = wx.create_plugin().run_import(context, {})
    assert result["imported"] == 1
    assert process.waited and process.stdout.closed and process.stderr.closed
    assert key.hex() not in json.dumps(context.events)
    assert source.read_bytes() == encrypted


def test_task_helper_failure_redacts_every_output(tmp_path, monkeypatch):
    source_database(tmp_path / "source", True)
    context = Context(tmp_path, {"user_root": str(tmp_path / "source")})
    configured_helper(tmp_path, context)
    secret = "ab" * 32
    process = Process({
        "ok": False, "key": secret, "reason": "key_not_found",
        "detail": "failure " + secret,
    }, 1)
    monkeypatch.setattr(wx.subprocess, "Popen", Mock(return_value=process))
    result = wx.create_plugin().run_import(context, {})
    assert result["error_code"] == "key_not_found"
    assert secret not in json.dumps([result, context.events, context.calls])
    assert not any(call[0] == "library.import@1" for call in context.calls)


def test_cancelled_task_never_submits(tmp_path):
    context = Context(tmp_path, cancelled=lambda: True)
    with pytest.raises(TaskCancelled):
        wx.create_plugin().run_import(context, {})
    assert not context.calls


def test_pick_and_save_actions_use_only_generic_services(tmp_path):
    context = Context(tmp_path)
    provider = wx.create_plugin()
    assert provider.pick_path(context, {}) == {"cancelled": True}
    source_database(tmp_path / "source")
    context.paths = [str(tmp_path / "source")]
    result = provider.pick_path(context, {})
    assert result["environment"]["status"] == "supported"
    assert context.settings["user_root"] == result["grant_id"]
    context.paths = [str(tmp_path / "explicit.exe")]
    assert provider.pick_tool(context, {})["display_path"] == context.paths[0]
    saved = provider.save_settings(context, {"helper_sha256": "0" * 64})
    assert saved["helper_sha256"] == "0" * 64


def test_source_grant_revocation_and_account_identity(tmp_path):
    context = Context(tmp_path)
    context.settings["user_root"] = str(tmp_path / "legacy")
    with pytest.raises(ValueError, match="migration_required"):
        wx.create_plugin().inspect(context, {})
    context.settings["user_root"] = "revoked"
    with pytest.raises(KeyError):
        wx.create_plugin().inspect(context, {})
    env = {"accounts": [{"id": "wxid_one", "path": str(tmp_path / "outside"),
                          "status": "supported"}]}
    assert wx._pick_account(env, str(tmp_path / "outside")) is None
    assert wx._pick_account(env, "wxid_one")["id"] == "wxid_one"


def test_invalid_library_result_fails_closed(tmp_path, monkeypatch):
    source_database(tmp_path / "source")
    context = Context(tmp_path, {"user_root": str(tmp_path / "source")})
    context.import_result = {"imported_ids": [True], "rejected": 0}
    monkeypatch.setattr(
        wx._FETCH_POLICY, "fetch_bytes", Mock(return_value=image_bytes())
    )
    result = wx.create_plugin().run_import(context, {})
    assert result["error_code"] == "invalid_import_result"
