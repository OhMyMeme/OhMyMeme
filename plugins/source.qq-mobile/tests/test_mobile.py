import ast
import hashlib
import io
import json
import subprocess
import sys
import zipfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT.parents[1] / "packages/plugin-sdk/src"))

import ohmymeme_plugin_qq_mobile as mobile  # noqa: E402
from ohmymeme_plugin_sdk import (  # noqa: E402
    PluginContext,
    Registrar,
    TaskCancelled,
    load_descriptor,
)


@pytest.fixture(autouse=True)
def no_real_io(monkeypatch):
    # 即使误接生产路径也禁止真实进程、网络及端口绑定。
    class Socket:
        def __enter__(self):
            return self
        def __exit__(self, *arguments):
            return None
        def bind(self, address):
            assert address == ("127.0.0.1", 0)
        def getsockname(self):
            return ("127.0.0.1", 49123)
    monkeypatch.setattr(mobile.socket, "socket", Socket)
    monkeypatch.setattr(
        mobile.subprocess, "Popen",
        Mock(side_effect=AssertionError("real process prohibited")),
    )
    monkeypatch.setattr(
        mobile.urllib.request, "urlopen",
        Mock(side_effect=AssertionError("real network prohibited")),
    )


class Context(PluginContext):
    # 服务全部为内存桩，绝不连接真实设备或原生对话框。
    def __init__(self, root):
        self.workspace = root / "workspace"
        self.workspace.mkdir(exist_ok=True)
        self.settings, self.calls, self.events = {}, [], []
        self.paths = []
        self.grants = {}
        self.cancel = False
        self.resource = None
        super().__init__(
            "mobile-fixture", self.dispatch, report=self.events.append,
            cancelled=lambda: self.cancel,
            uses=["dialog@1", "config@1", "resource@1"],
        )

    # 资源服务只返回本包资源，无宿主资源知识。
    def dispatch(self, service, method, arguments, timeout=None):
        self.calls.append((service, method, arguments))
        if service == "dialog@1":
            if not self.paths:
                return {"grants": []}
            token = "selected-" + str(len(self.grants))
            self.grants[token] = (self.paths[0], arguments["mode"])
            return {"grants": [{"grant_id": token, "display_path": self.paths[0]}]}
        if service == "config@1":
            self.settings.update(arguments["patch"])
            return self.settings
        if method == "path.resolve":
            path, mode = self.grants[arguments["grant_id"]]
            assert arguments["mode"] == mode
            return {"path": path}
        resources = {
            item["id"]: item["path"] for item in load_descriptor(ROOT)["resources"]
        }
        return {"path": str(self.resource or ROOT / resources[arguments["id"]])}


# 假工具仅供摘要校验，任何测试执行它都会失败。
def tool(ctx, tmp_path):
    path = tmp_path / "adb.exe"
    path.write_bytes(b"not-executable-test-fixture")
    ctx.settings = {
        "adb_path": "fixture-adb",
        "adb_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }
    ctx.grants["fixture-adb"] = (str(path), "execute")
    return str(path)


def result(code=0, out=""):
    # 模拟 subprocess 返回结构。
    return subprocess.CompletedProcess([], code, out, "")


def test_descriptor_registration_resources_and_missing_payloads(tmp_path):
    descriptor = load_descriptor(ROOT)
    registrar = Registrar(descriptor["actions"], descriptor["services"])
    mobile.create_plugin().register(registrar)
    registrar.freeze()
    assert descriptor["runtime"]["entry_point"]["name"] == "source.qq-mobile"
    assert not (ROOT / "payloads").exists()
    text = registrar.dispatch("help", Context(tmp_path), {})["text"]
    assert "HDC" in text and "小米" in text and "unauthorized" in text


def test_missing_tool_does_not_search_path_or_spawn(tmp_path, monkeypatch):
    spawn = Mock(side_effect=AssertionError("real process prohibited"))
    monkeypatch.setattr(mobile.subprocess, "Popen", spawn)
    ctx = Context(tmp_path)
    provider = mobile.create_plugin()
    assert provider.inspect(ctx, {})["ready"] is False
    ctx.paths = [str(tmp_path / "out.zip")]
    with pytest.raises(ValueError, match="adb_missing_or_changed"):
        provider.run_export(ctx, {})
    spawn.assert_not_called()
    assert ctx.events[-1]["error_code"] == "adb_missing_or_changed"
    assert "显式选择" in ctx.events[-1]["error"]


def test_pick_tool_records_digest_and_changed_tool_is_refused(tmp_path):
    ctx = Context(tmp_path)
    path = tool(ctx, tmp_path)
    ctx.settings = {}
    ctx.paths = [path]
    provider = mobile.create_plugin()
    chosen = provider.pick_tool(ctx, {})
    assert chosen["display_path"] == path
    assert ctx.settings["adb_path"] == chosen["grant_id"] != path
    assert provider.inspect(ctx, {})["ready"] is True
    Path(path).write_bytes(b"changed")
    assert provider.inspect(ctx, {})["ready"] is False


def test_old_or_revoked_tool_never_runs(tmp_path):
    ctx = Context(tmp_path)
    path = tool(ctx, tmp_path)
    ctx.settings["adb_path"] = path
    with pytest.raises(ValueError, match="migration_required"):
        mobile.create_plugin().inspect(ctx, {})
    ctx.settings["adb_path"] = "fixture-adb"
    del ctx.grants["fixture-adb"]
    with pytest.raises(KeyError):
        mobile.create_plugin().inspect(ctx, {})


@pytest.mark.parametrize("extension,data", [
    (".png", b"\x89PNG123"), (".jpg", b"\xff\xd8"), (".gif", b"GIF87a"),
    (".gif", b"GIF89a"), (".webp", b"RIFF1234WEBP"), (".bmp", b"BM"),
    ("", b"RIFF1234WAVE"), ("", b"unknown"),
])
def test_magic(extension, data):
    assert mobile._detect_ext(data) == extension


@pytest.mark.parametrize(
    "hit", ["/storage/emulated/0", "/sdcard", "/storage/1234-5678", None]
)
def test_primary_sdcard_external_volume_fallbacks(tmp_path, monkeypatch, hit):
    provider = mobile.create_plugin()
    provider._context = Context(tmp_path)
    calls = []
    def run(adb, args, timeout=30):
        calls.append(args)
        if args[:3] == ["shell", "ls", "/storage/"]:
            return result(out="emulated\nself\n1234-5678\n.hidden\n../escape\n")
        return result(
            0 if hit and args[-1] == hit + "/" + mobile._QQ_FAVORITE_SUFFIX else 1
        )
    monkeypatch.setattr(provider, "_run_adb", run)
    found = provider._find_qq_favorite_dir("fixture")
    assert found == (hit + "/" + mobile._QQ_FAVORITE_SUFFIX if hit else None)
    assert calls[0] == ["shell", "ls", "/storage/"]
    assert len(calls) == {
        "/storage/emulated/0": 2, "/sdcard": 3, "/storage/1234-5678": 4, None: 4
    }[hit]
    assert all("/self/" not in args[-1] and ".." not in args[-1] for args in calls)


def test_probe_timeout_propagates_after_volume_listing_fallback(tmp_path, monkeypatch):
    provider = mobile.create_plugin()
    provider._context = Context(tmp_path)
    monkeypatch.setattr(
        provider, "_run_adb",
        Mock(side_effect=subprocess.TimeoutExpired("fake-adb", 10)),
    )
    with pytest.raises(subprocess.TimeoutExpired):
        provider._find_qq_favorite_dir("fixture")


def test_cancel_during_probe_calls_no_command(tmp_path, monkeypatch):
    provider = mobile.create_plugin()
    provider._context = Context(tmp_path)
    provider._context.cancel = True
    run = Mock(return_value=result())
    monkeypatch.setattr(provider, "_run_adb", run)
    with pytest.raises(TaskCancelled):
        provider._find_qq_favorite_dir("fixture")


def test_download_requires_explicit_permission_before_network(tmp_path, monkeypatch):
    ctx = Context(tmp_path)
    network = Mock(side_effect=AssertionError("network prohibited"))
    monkeypatch.setattr(mobile.urllib.request, "urlopen", network)
    with pytest.raises(ValueError, match="adb_download_not_allowed"):
        mobile.create_plugin()._download_tool(ctx)
    network.assert_not_called()
    assert not (ctx.workspace / "tools").exists()


def test_download_rejects_archive_hash_before_extract(tmp_path, monkeypatch):
    ctx = Context(tmp_path)
    ctx.settings["allow_download"] = True
    policy = json.loads(
        (ROOT / "src/ohmymeme_plugin_qq_mobile/resources/adb-policy.json")
        .read_text(encoding="utf-8")
    )
    for entry in policy["platforms"].values():
        entry.update(
            archive_sha256="0" * 64,
            binary_sha256=hashlib.sha256(b"adb").hexdigest(),
        )
    ctx.resource = tmp_path / "policy.json"
    ctx.resource.write_text(json.dumps(policy))
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as target:
        target.writestr("platform-tools/adb", b"adb")
    response = io.BytesIO(archive.getvalue())
    response.geturl = lambda: policy["platforms"][mobile.platform.system()]["url"]
    monkeypatch.setattr(mobile.urllib.request, "urlopen", Mock(return_value=response))
    with pytest.raises(ValueError, match="adb_archive_hash_mismatch"):
        mobile.create_plugin()._download_tool(ctx)
    assert not (ctx.workspace / "tools/platform-tools").exists()
    assert not (ctx.workspace / "tools/platform-tools.zip").exists()


@pytest.mark.parametrize("name,mode", [
    ("../escape", 0), ("/absolute", 0), ("C:/absolute", 0),
    ("a\\escape", 0), ("link", 0o120777 << 16),
])
def test_zip_rejects_traversal_and_links_before_any_extract(tmp_path, name, mode):
    path = tmp_path / "tools.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("first", b"first")
        item = zipfile.ZipInfo(name)
        item.external_attr = mode
        archive.writestr(item, b"evil")
    if "\\" in name:
        # Windows 的 ZipInfo 会规范化反斜线；还原未经规范化的原始归档字节。
        path.write_bytes(path.read_bytes().replace(
            name.replace("\\", "/").encode(), name.encode()
        ))
    with pytest.raises(ValueError):
        mobile._extract_zip_safely(path, tmp_path / "out")
    assert not (tmp_path / "out/first").exists()


def test_fake_pull_magic_zip_and_private_server_cleanup(tmp_path, monkeypatch):
    ctx = Context(tmp_path)
    tool(ctx, tmp_path)
    output = tmp_path / "export.zip"
    ctx.paths = [str(output)]
    provider = mobile.create_plugin()
    calls = []
    def run(adb, args, timeout=30, cleanup=False):
        calls.append((args, cleanup, provider._port))
        if args == ["devices"]:
            return result(out="List of devices attached\nfixture\tdevice\n")
        if args[:3] == ["shell", "ls", "/storage/"]:
            return result(out="emulated\n")
        if args[0] == "pull":
            pull = Path(args[-1]) / "QQ_Favorite"
            pull.mkdir()
            (pull / "image").write_bytes(b"GIF89a-fake")
            (pull / "unknown").write_bytes(b"unknown")
            (pull / "already.png").write_bytes(b"old-export-semantics")
        return result()
    monkeypatch.setattr(provider, "_run_adb", run)
    result_value = provider.run_export(ctx, {})
    assert result_value["files"] == 3 and result_value["zip_path"] == str(output)
    with zipfile.ZipFile(output) as archive:
        assert set(archive.namelist()) == {"image.gif", "unknown", "already.png"}
    assert calls[-1][0] == ["kill-server"] and calls[-1][1] is True
    assert all(port for _, _, port in calls)
    assert provider._context is None and provider._port is None
    assert all(service in ("dialog@1", "resource@1") for service, _, _ in ctx.calls)
    assert ctx.calls[0][2]["save_filename"] == "QQ收藏.zip"


@pytest.mark.parametrize("failure", ["create", "write", "close", "replace"])
def test_export_zip_temporary_file_failure_reports_and_raises(
    tmp_path, monkeypatch, failure
):
    ctx = Context(tmp_path)
    tool(ctx, tmp_path)
    output = tmp_path / "export.zip"
    output.write_bytes(b"previous export")
    ctx.paths = [str(output)]
    provider = mobile.create_plugin()
    monkeypatch.setattr(provider, "_wait_device", Mock())
    monkeypatch.setattr(provider, "_find_qq_favorite_dir", Mock(return_value="fixture"))
    commands = Mock(return_value=result())
    monkeypatch.setattr(provider, "_run_adb", commands)
    error = PermissionError("ZIP 临时文件不可写")
    fail = Mock(side_effect=error)
    if failure == "replace":
        owner = Mock(wraps=mobile.os)
        monkeypatch.setattr(mobile, "os", owner)
        monkeypatch.setattr(owner, "replace", fail)
    elif failure == "create":
        monkeypatch.setattr(mobile.tempfile, "NamedTemporaryFile", fail)
    else:
        create = mobile.tempfile.NamedTemporaryFile

        # 写入时仍持有真实文件；退出上下文后确认句柄已释放。
        @contextmanager
        def temporary(**kwargs):
            with create(**kwargs) as stream:
                if failure == "write":
                    stream.write = fail
                yield stream
            if failure == "close":
                fail()

        monkeypatch.setattr(mobile.tempfile, "NamedTemporaryFile", temporary)

    descriptor = load_descriptor(ROOT)
    registrar = Registrar(descriptor["actions"], descriptor["services"])
    provider.register(registrar)
    registrar.freeze()
    with pytest.raises(PermissionError, match="ZIP 临时文件不可写"):
        registrar.dispatch("export", ctx, {})

    fail.assert_called_once()
    killed = [
        call for call in commands.call_args_list if call.args[1] == ["kill-server"]
    ]
    assert len(killed) == 1 and killed[0].kwargs["cleanup"] is True
    assert ctx.events[-1] == {
        "status": "error",
        "message": "ZIP 导出失败",
        "error_code": "qq_mobile_export_failed",
        "error": "ZIP 临时文件不可写",
    }
    assert output.read_bytes() == b"previous export"
    assert not list(tmp_path.glob(".qq-mobile-*.tmp"))
    assert provider._context is None and provider._port is None


def test_cancel_after_start_always_kills_server_without_zip(tmp_path, monkeypatch):
    ctx = Context(tmp_path)
    tool(ctx, tmp_path)
    ctx.paths = [str(tmp_path / "out.zip")]
    provider = mobile.create_plugin()
    calls = []
    def run(adb, args, timeout=30, cleanup=False):
        calls.append((args, cleanup))
        if args == ["start-server"]:
            ctx.cancel = True
        return result()
    monkeypatch.setattr(provider, "_run_adb", run)
    with pytest.raises(TaskCancelled):
        provider.run_export(ctx, {})
    assert calls[-1] == (["kill-server"], True)
    assert not (tmp_path / "out.zip").exists()


def test_wait_rejects_multiple_and_unauthorized_devices(tmp_path, monkeypatch):
    ctx = Context(tmp_path)
    provider = mobile.create_plugin()
    monkeypatch.setattr(provider, "_run_adb", Mock(return_value=result(
        out="List of devices attached\na\tdevice\nb\toffline\n"
    )))
    with pytest.raises(ValueError, match="adb_multiple_devices"):
        provider._wait_device(ctx, "fixture")
    monkeypatch.setattr(provider, "_run_adb", Mock(return_value=result(
        out="List of devices attached\na\tunauthorized\n"
    )))
    monkeypatch.setattr(
        mobile.time, "sleep", lambda value: setattr(ctx, "cancel", True)
    )
    with pytest.raises(TaskCancelled):
        provider._wait_device(ctx, "fixture")


def test_wait_reports_device_state_changes_without_serials(tmp_path, monkeypatch):
    ctx = Context(tmp_path)
    provider = mobile.create_plugin()
    rows = ["", "fixture\tunauthorized", "fixture\tunauthorized", "fixture\toffline", "fixture\tdevice"]
    outputs = [
        result(out=f"List of devices attached\n{row}\n") for row in rows
    ]
    run = Mock(side_effect=outputs)
    monkeypatch.setattr(provider, "_run_adb", run)
    monkeypatch.setattr(mobile.time, "sleep", lambda _: None)
    report = Mock()
    monkeypatch.setattr(ctx, "report", report)
    assert provider._wait_device(ctx, "fixture") == "fixture"
    assert [call.args[0]["status"] for call in report.call_args_list] == [
        "adb_no_device",
        "adb_unauthorized",
        "adb_offline",
        "adb_device_ready",
    ]
    assert "fixture" not in str(report.call_args_list)
    assert all(call.args[1] == ["devices"] for call in run.call_args_list)


@pytest.mark.parametrize(
    "state, code", [("unauthorized", "adb_unauthorized"), ("offline", "adb_offline")]
)
def test_wait_timeout_keeps_latest_device_diagnosis(tmp_path, monkeypatch, state, code):
    ctx = Context(tmp_path)
    provider = mobile.create_plugin()
    run = Mock(return_value=result(out=f"List of devices attached\na\t{state}\n"))
    monkeypatch.setattr(provider, "_run_adb", run)
    times = iter([0, 0, 0, 301, 301])
    monkeypatch.setattr(mobile.time, "monotonic", lambda: next(times))
    with pytest.raises(ValueError, match=code):
        provider._wait_device(ctx, "fixture")
    run.assert_called_once()


class Process:
    # Popen 桩：取消必须 kill 并 wait，不能只从清单移除。
    def __init__(self):
        self.returncode = None
        self.killed = self.waited = False

    def communicate(self, timeout=None):
        raise subprocess.TimeoutExpired("fixture", timeout)

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9

    def wait(self, timeout=None):
        self.waited = True
        return self.returncode


def test_active_process_cancellation_kill_wait_and_no_shell(tmp_path, monkeypatch):
    ctx = Context(tmp_path)
    provider = mobile.create_plugin()
    provider._context = ctx
    proc = Process()
    def spawn(command, **options):
        assert options["shell"] is False
        ctx.cancel = True
        return proc
    monkeypatch.setattr(mobile.subprocess, "Popen", spawn)
    with pytest.raises(TaskCancelled):
        provider._run_adb(str(tmp_path / "adb.exe"), ["pull"])
    assert proc.killed and proc.waited
    assert not provider._processes


def test_no_host_or_sibling_imports():
    tree = ast.parse(
        (ROOT / "src/ohmymeme_plugin_qq_mobile/__init__.py").read_text(encoding="utf-8")
    )
    imports = [
        node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    ] + [
        alias.name for node in ast.walk(tree)
        if isinstance(node, ast.Import) for alias in node.names
    ]
    assert not any(
        value == "ohmymeme" or value.startswith("ohmymeme.")
        or (value.startswith("ohmymeme_plugin_")
            and not value.startswith("ohmymeme_plugin_sdk"))
        for value in imports if value
    )


def test_device_wait_transient_timeout_retries_then_succeeds(tmp_path, monkeypatch):
    ctx = Context(tmp_path)
    provider = mobile.create_plugin()
    run = Mock(side_effect=[
        subprocess.TimeoutExpired("fake-adb", 1),
        result(out="List of devices attached\nfixture\tdevice\n"),
    ])
    monkeypatch.setattr(provider, "_run_adb", run)
    monkeypatch.setattr(mobile.time, "sleep", lambda value: None)
    assert provider._wait_device(ctx, "fixture") == "fixture"
    assert run.call_count == 2


def test_device_wait_timeout_is_bounded(tmp_path, monkeypatch):
    ctx = Context(tmp_path)
    provider = mobile.create_plugin()
    times = iter([0, 301])
    monkeypatch.setattr(mobile.time, "monotonic", lambda: next(times))
    with pytest.raises(ValueError, match="adb_no_device"):
        provider._wait_device(ctx, "fixture")


def test_command_timeout_kills_and_waits_before_return(tmp_path, monkeypatch):
    provider = mobile.create_plugin()
    provider._context = Context(tmp_path)
    proc = Process()
    monkeypatch.setattr(mobile.subprocess, "Popen", Mock(return_value=proc))
    times = iter([0, 5])
    monkeypatch.setattr(mobile.time, "monotonic", lambda: next(times))
    with pytest.raises(subprocess.TimeoutExpired):
        provider._run_adb(str(tmp_path / "adb"), ["version"], timeout=1)
    assert proc.killed and proc.waited and not provider._processes


def test_save_dialog_cancel_does_not_touch_tool_or_server(tmp_path, monkeypatch):
    provider = mobile.create_plugin()
    command = Mock(side_effect=AssertionError("must not spawn"))
    monkeypatch.setattr(provider, "_run_adb", command)
    assert provider.run_export(Context(tmp_path), {})["status"] == "cancelled"
    command.assert_not_called()


# 模拟完整上游 ZIP 与 opener，不访问网络、不创建真实进程。
def download_fixture(ctx, tmp_path, monkeypatch, hashes=False, data=None):
    policy = json.loads(
        (ROOT / "src/ohmymeme_plugin_qq_mobile/resources/adb-policy.json")
        .read_text(encoding="utf-8")
    )
    entry = policy["platforms"][mobile.platform.system()]
    binary_data = b"fake-adb-executable"
    if data is None:
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr(entry["binary"], binary_data)
            archive.writestr("platform-tools/AdbWinApi.dll", b"api-dll-fixture")
            archive.writestr("platform-tools/AdbWinUsbApi.dll", b"usb-dll-fixture")
            archive.writestr("platform-tools/NOTICE.txt", b"upstream-notice")
        data = stream.getvalue()
    if hashes:
        entry["archive_sha256"] = hashlib.sha256(data).hexdigest()
        entry["binary_sha256"] = hashlib.sha256(binary_data).hexdigest()
    ctx.settings["allow_download"] = True
    ctx.resource = tmp_path / "download-policy.json"
    ctx.resource.write_text(json.dumps(policy), encoding="utf-8")
    response = io.BytesIO(data)
    response.geturl = lambda: entry["url"]
    opener = Mock(return_value=response)
    monkeypatch.setattr(mobile.urllib.request, "urlopen", opener)
    return entry, response, opener


@pytest.mark.parametrize("hashes", [False, True])
def test_export_downloads_whole_tool_directory_and_starts_fake_adb(
    tmp_path, monkeypatch, hashes
):
    ctx = Context(tmp_path)
    entry, _, opener = download_fixture(ctx, tmp_path, monkeypatch, hashes)
    output = tmp_path / "result.zip"
    ctx.paths = [str(output)]
    commands = []

    def spawn(command, **options):
        # 真正经过插件 _run_adb，仅 Popen 对端为假进程。
        binary = Path(command[0])
        assert binary == (ctx.workspace / "tools" / entry["binary"]).resolve()
        assert binary.is_file()
        assert (binary.parent / "AdbWinApi.dll").read_bytes() == b"api-dll-fixture"
        assert (binary.parent / "AdbWinUsbApi.dll").is_file()
        assert (binary.parent / "NOTICE.txt").is_file()
        assert options["shell"] is False
        args = command[3:]
        commands.append(args)

        class CommandProcess(Process):
            def communicate(self, timeout=None):
                self.returncode = 0
                if args == ["devices"]:
                    return "List of devices attached\nfixture\tdevice\n", ""
                if args[0] == "pull":
                    target = Path(args[-1]) / "QQ_Favorite"
                    target.mkdir()
                    (target / "one").write_bytes(b"GIF89a-fake-image")
                return "", ""

        return CommandProcess()

    monkeypatch.setattr(mobile.subprocess, "Popen", spawn)
    provider = mobile.create_plugin()
    result_value = provider.run_export(ctx, {})
    opener.assert_called_once_with(entry["url"], timeout=15)
    assert commands[:2] == [["version"], ["start-server"]]
    assert commands[-1] == ["kill-server"]
    assert result_value["files"] == 1
    assert "不代表正式发布验证" in result_value["tool_notice"]
    assert not (ctx.workspace / "tools").exists()
    with zipfile.ZipFile(output) as archive:
        assert archive.namelist() == ["one.gif"]
    download_event = next(event for event in ctx.events
                          if event["status"] == "downloading_adb")
    assert entry["url"] in download_event["message"]
    assert ("未提供完整发布摘要证明" in download_event["message"]) is not hashes


@pytest.mark.parametrize("kind", ["invalid-zip", "missing-binary", "binary-hash"])
def test_download_wrong_zip_or_configured_binary_sha_cleans_tools(
    tmp_path, monkeypatch, kind
):
    ctx = Context(tmp_path)
    data = None
    if kind == "invalid-zip":
        data = b"not-a-zip"
    elif kind == "missing-binary":
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("platform-tools/NOTICE.txt", b"notice")
        data = stream.getvalue()
    entry, _, _ = download_fixture(ctx, tmp_path, monkeypatch, data=data)
    if kind == "binary-hash":
        policy = json.loads(ctx.resource.read_text(encoding="utf-8"))
        policy["platforms"][mobile.platform.system()]["binary_sha256"] = "0" * 64
        ctx.resource.write_text(json.dumps(policy), encoding="utf-8")
    expected = zipfile.BadZipFile if kind == "invalid-zip" else ValueError
    with pytest.raises(expected):
        mobile.create_plugin()._download_tool(ctx)
    assert not (ctx.workspace / "tools").exists()


@pytest.mark.parametrize("phase", ["download", "extract", "start-server"])
def test_download_cancellation_cleans_partial_directory_and_stops_server(
    tmp_path, monkeypatch, phase
):
    ctx = Context(tmp_path)
    entry, response, _ = download_fixture(ctx, tmp_path, monkeypatch)
    provider = mobile.create_plugin()
    ctx.paths = [str(tmp_path / "cancelled.zip")]
    calls = []
    if phase == "download":
        original_read = response.read
        def read(size):
            value = original_read(size)
            ctx.cancel = True
            return value
        response.read = read
    elif phase == "extract":
        original_extract = mobile.zipfile.ZipFile.extract
        def extract(archive, member, root):
            value = original_extract(archive, member, root)
            ctx.cancel = True
            return value
        monkeypatch.setattr(mobile.zipfile.ZipFile, "extract", extract)
    else:
        def run(adb, args, timeout=30, cleanup=False):
            assert Path(adb).is_file()
            assert (Path(adb).parent / "AdbWinApi.dll").exists()
            calls.append((args, cleanup))
            if args == ["start-server"]:
                ctx.cancel = True
            return result()
        monkeypatch.setattr(provider, "_run_adb", run)
    with pytest.raises(TaskCancelled):
        provider.run_export(ctx, {})
    assert not (ctx.workspace / "tools").exists()
    assert not (tmp_path / "cancelled.zip").exists()
    if phase == "start-server":
        assert calls[-1] == (["kill-server"], True)
    else:
        assert not calls


def test_inspect_with_download_allowed_never_downloads(tmp_path, monkeypatch):
    ctx = Context(tmp_path)
    ctx.settings["allow_download"] = True
    opener = Mock(side_effect=AssertionError("status must not download"))
    monkeypatch.setattr(mobile.urllib.request, "urlopen", opener)
    assert mobile.create_plugin().inspect(ctx, {})["ready"] is False
    opener.assert_not_called()
    assert not ctx.calls


def test_explicit_configured_tool_does_not_require_missing_digest(tmp_path):
    ctx = Context(tmp_path)
    value = tool(ctx, tmp_path)
    ctx.settings.pop("adb_sha256")
    status = mobile.create_plugin().inspect(ctx, {})
    assert status["ready"] is True
    assert status["path"] == value
    assert "未提供校验摘要" in status["message"]
