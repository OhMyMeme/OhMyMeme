import base64
import hashlib
import http.server
import io
import json
import sys
import threading
import zipfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.app import extension_host
from ohmymeme.app.extension_host import ExtensionHost
from ohmymeme.app.operation_coordinator import OperationCoordinator
from ohmymeme.application.settings import Settings
from ohmymeme.core.config import Config
from ohmymeme.core.plugins import dependency_index
from ohmymeme.core.plugins.dependency_index import normalize_indexes
from ohmymeme.core.plugins.dependency_materializer import DependencyError
from ohmymeme.presentation.desktop.routes.extensions import register_extension_routes


# 计算测试文件摘要。
def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# 生成最小合规的 wheel 成员集合。
def wheel_members():
    dist_info = "demo-1.0.dist-info"
    return {
        "demo/__init__.py": "VALUE = 1\n",
        f"{dist_info}/METADATA": ("Metadata-Version: 2.1\nName: demo\nVersion: 1.0\n"),
        f"{dist_info}/WHEEL": (
            "Wheel-Version: 1.0\nGenerator: test\n"
            "Root-Is-Purelib: true\nTag: py3-none-any\n"
        ),
        f"{dist_info}/RECORD": "",
    }


# 写入合成 wheel 并返回路径。
def build_wheel(directory, filename=None):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (filename or "demo-1.0-py3-none-any.whl")
    with zipfile.ZipFile(path, "w") as archive:
        for name, value in wheel_members().items():
            archive.writestr(name, value)
    return path


# 生成一条指向真实 wheel 文件的锁条目。
def lock_row(path, tag="py3-none-any"):
    return {
        "distribution": "demo",
        "version": "1.0",
        "filename": Path(path).name,
        "sha256": digest(path),
        "tag": tag,
    }


# 构造只声明依赖物化的扩展描述符。
def dependency_descriptor(version="1.0.0", build=None):
    runtime = {
        "entry_point": {
            "group": "ohmymeme.plugins.v2",
            "name": "acme.wheels",
            "value": "acme_wheels:create_plugin",
        },
        "payloads": [{"tag": "py3-none-any", "root": "payloads/py3-none-any"}],
        "dependencies": {"lock": "dependencies.lock", "wheels": "wheels"},
    }
    if build is not None:
        runtime["dependencies"]["build"] = build
    return {
        "schema_version": 2,
        "id": "acme.wheels",
        "version": version,
        "display_name": "依赖扩展",
        "engines": {"host_api": {"min": 2, "max_exclusive": 3}},
        "runtime": runtime,
        "settings": {"version": 1, "schema": "schemas/settings.json"},
        "actions": [],
        "contributes": [],
    }


# 直接写出包含声明、锁与可选 wheel 的依赖 ZIP。
def write_archive(path, document, rows=None, wheel=None, payload=None, script=None):
    entries = {
        "plugin.json": json.dumps(document, ensure_ascii=False, indent=2),
        "schemas/settings.json": '{"type":"object","properties":{}}',
    }
    if rows is not None:
        entries["dependencies.lock"] = json.dumps(
            {"schema_version": 1, "wheels": rows}, indent=2
        )
    if wheel is not None:
        entries["wheels/" + Path(wheel).name] = Path(wheel).read_bytes()
    if script is not None:
        entries[script[0]] = script[1]
    entries.update(payload or {})
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        for name in sorted(entries):
            archive.writestr(name, entries[name])
    return path


# 最小运行时替身：只按声明检查载荷目录。
class Runtime:
    def __init__(self, root):
        self.root = Path(root)

    # 依赖与资格都按同一平台标签选择载荷。
    def target_tags(self):
        return ("py3-none-any",)

    # 缺失载荷时保留现有 reason 语义。
    def resolve_descriptor(self, descriptor, root):
        row = next(
            (
                item
                for item in descriptor["runtime"]["payloads"]
                if item["tag"] == "py3-none-any"
            ),
            None,
        )
        if row is None:
            raise _ReasonError("payload_incompatible")
        payload = Path(root) / row["root"]
        if not (payload / "site-packages").is_dir():
            raise _ReasonError("payload_missing")
        return {"payload": str(payload)}


class _ReasonError(ValueError):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class Executor:
    # 安装测试不启动 worker，只提供排空接口。
    def stop(self, plugin_id):
        pass

    # 关闭时不持有任何进程。
    def shutdown(self):
        pass


# 建立最小 ExtensionHost 装配，不启动任何 worker。
def make_host(tmp_path, runtime=None):
    config = Config(tmp_path / "config.json", tmp_path / "data")
    coordinator = OperationCoordinator()
    host = ExtensionHost(
        config,
        coordinator,
        lambda: None,
        Executor(),
        Runtime(tmp_path / "runtime") if runtime is None else runtime,
    )
    return host, coordinator


# 只把测试镜像作为唯一索引，避免访问真实网络。
def use_only_index(monkeypatch, url):
    entry = {"id": "test-mirror", "name": "test", "url": url}
    monkeypatch.setattr(dependency_index, "DEFAULT_INDEXES", (entry,))
    monkeypatch.setattr(dependency_index, "OFFICIAL_INDEX", entry)


class _MirrorHandler(http.server.BaseHTTPRequestHandler):
    # 静默测试请求日志。
    def log_message(self, format, *args):
        pass

    # 只按测试服务模式响应探测、JSON 与下载。
    def _handle(self, head=False):
        server = self.server
        server.requests.append((self.command, self.path))
        if server.mode == "fail":
            self.send_response(500)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path in ("/simple/", "/simple/demo/"):
            if server.mode == "missing":
                body = b"<html></html>"
            else:
                body = (
                    '<html><a href="/files/' + server.wheel_name + '">wheel</a></html>'
                ).encode()
            self._send(200, body, head)
            return
        if self.path == "/pypi/demo/json":
            if server.mode == "missing":
                self._send(404, b"", head)
                return
            body = json.dumps(
                {
                    "urls": [
                        {
                            "filename": server.wheel_name,
                            "url": "/files/" + server.wheel_name,
                        }
                    ]
                }
            ).encode()
            self._send(200, body, head)
            return
        if self.path == "/files/" + server.wheel_name:
            self._send(200, server.wheel_bytes, head)
            return
        self._send(404, b"", head)

    # 写出固定状态与响应体，HEAD 不发送正文。
    def _send(self, status, body, head):
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not head:
            self.wfile.write(body)

    # 探测与下载都使用 GET。
    def do_GET(self):
        self._handle()

    # 探测优先使用 HEAD。
    def do_HEAD(self):
        self._handle(head=True)


# 启动本机镜像，测试结束立即关闭。
@contextmanager
def mirror_server(wheel, mode="ok"):
    wheel = Path(wheel)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MirrorHandler)
    server.wheel_name = wheel.name
    server.wheel_bytes = wheel.read_bytes()
    server.mode = mode
    server.requests = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


# 自带 wheel 安装后状态按纯文件检查报告已物化。
def test_bundled_wheel_install_reports_materialized(tmp_path, monkeypatch):
    wheel = build_wheel(tmp_path / "wheels")
    archive = write_archive(
        tmp_path / "deps.zip",
        dependency_descriptor(),
        [lock_row(wheel)],
        wheel=wheel,
    )
    host, coordinator = make_host(tmp_path)
    try:
        host.config.set("dependency_probe", False)
        host.install_zip(archive)
        state = host.status("acme.wheels")
        assert state["dependencies"] == {"declared": True, "materialized": True}
        assert state["can_use"] is True
        assert state["reason"] == ""

        def missing(descriptor, root):
            raise _ReasonError("payload_missing")

        monkeypatch.setattr(host.runtime, "resolve_descriptor", missing)
        state = host.status("acme.wheels")
        assert state["can_use"] is False
        assert state["reason"] == "payload_missing"
        assert state["dependencies"]["materialized"] is True
    finally:
        coordinator.shutdown()
        host.shutdown()


# 本机镜像提供 wheel 时安装成功并记录来源摘要。
def test_mirror_wheel_install_records_source_summary(tmp_path, monkeypatch):
    wheel = build_wheel(tmp_path / "mirror")
    archive = write_archive(
        tmp_path / "deps.zip", dependency_descriptor(), [lock_row(wheel)]
    )
    host, coordinator = make_host(tmp_path)
    try:
        with mirror_server(wheel) as server:
            url = "http://127.0.0.1:%d" % server.server_address[1]
            use_only_index(monkeypatch, url)
            host.config.set("dependency_indexes", [url])
            host.config.set("dependency_probe", True)
            host.install_zip(archive)
            assert any(
                method == "HEAD" and path == "/simple/"
                for method, path in server.requests
            )
        state = host.status("acme.wheels")
        assert state["dependencies"]["materialized"] is True
        assert state["can_use"] is True
        source = host.packages.list()[0]["source"]
        summary = source["dependencies"]
        assert summary["status"] == "installed"
        assert summary["tag"] == "py3-none-any"
        assert summary["used"] == ["IndexWheelSource"]
        assert summary["events"][-1]["result"] == "ok"
        assert all("?" not in event["index"] for event in summary["events"])
    finally:
        coordinator.shutdown()
        host.shutdown()


# 镜像失败时安装报错且活动版本与状态文件保持不变。
def test_mirror_failure_keeps_active_version(tmp_path, monkeypatch):
    wheel = build_wheel(tmp_path / "wheels")
    host, coordinator = make_host(tmp_path)
    try:
        host.config.set("dependency_probe", False)
        host.install_zip(
            write_archive(
                tmp_path / "one.zip",
                dependency_descriptor("1.0.0"),
                [lock_row(wheel)],
                wheel=wheel,
            )
        )
        state_path = host.packages.state_path
        before_bytes = state_path.read_bytes()
        before_active = host.packages.list()[0]["active"]
        missing = build_wheel(tmp_path / "elsewhere", "demo-1.0-py3-none-any.whl")
        archive = write_archive(
            tmp_path / "two.zip",
            dependency_descriptor("2.0.0"),
            [lock_row(missing)],
        )
        with mirror_server(wheel, mode="fail") as server:
            url = "http://127.0.0.1:%d" % server.server_address[1]
            use_only_index(monkeypatch, url)
            host.config.set("dependency_indexes", [url])
            host.config.set("dependency_probe", True)
            with pytest.raises(DependencyError) as error:
                host.install_zip(archive)
        assert error.value.reason == "network_failed"
        assert state_path.read_bytes() == before_bytes
        assert host.packages.list()[0]["active"] == before_active
    finally:
        coordinator.shutdown()
        host.shutdown()


# 缺 wheel 且声明了构建时，未提供确认只能报 build_required。
def test_missing_wheel_with_declared_build_requires_confirmation(tmp_path, monkeypatch):
    wheel = build_wheel(tmp_path / "elsewhere")
    build = [
        {
            "tag": "py3-none-any",
            "script": "scripts/build.py",
            "output": wheel.name,
            "timeout_seconds": 60,
        }
    ]
    archive = write_archive(
        tmp_path / "deps.zip",
        dependency_descriptor(build=build),
        [lock_row(wheel)],
        script=("scripts/build.py", "raise SystemExit(1)\n"),
    )
    host, coordinator = make_host(tmp_path)
    try:
        with mirror_server(wheel, mode="missing") as server:
            url = "http://127.0.0.1:%d" % server.server_address[1]
            use_only_index(monkeypatch, url)
            host.config.set("dependency_indexes", [url])
            host.config.set("dependency_probe", False)
            with pytest.raises(DependencyError) as error:
                host.install_zip(archive)
        assert error.value.reason == "build_required"
        assert error.value.message == "py3-none-any"
        assert not (host.config.data_dir / "plugins").exists()
    finally:
        coordinator.shutdown()
        host.shutdown()


# 原生确认拒绝时构建路径同样报 build_required。
def test_build_confirmation_denied(tmp_path, monkeypatch):
    wheel = build_wheel(tmp_path / "elsewhere")
    build = [
        {
            "tag": "py3-none-any",
            "script": "scripts/build.py",
            "output": wheel.name,
            "timeout_seconds": 60,
        }
    ]
    archive = write_archive(
        tmp_path / "deps.zip",
        dependency_descriptor(build=build),
        [lock_row(wheel)],
        script=("scripts/build.py", "raise SystemExit(1)\n"),
    )
    host, coordinator = make_host(tmp_path)
    calls = []
    host.services.bind_dialog(
        lambda method, arguments: calls.append((method, arguments))
        or {"approved": False}
    )
    monkeypatch.setattr(host, "_runtime_executable", lambda: Path(sys.executable))
    try:
        with mirror_server(wheel, mode="missing") as server:
            url = "http://127.0.0.1:%d" % server.server_address[1]
            use_only_index(monkeypatch, url)
            host.config.set("dependency_indexes", [url])
            host.config.set("dependency_probe", False)
            with pytest.raises(DependencyError) as error:
                host.install_zip(archive, build_confirm=host.native_build_confirm)
        assert error.value.reason == "build_required"
        assert error.value.message == "not_confirmed"
        assert calls and calls[0][0] == "confirm"
        assert calls[0][1]["title"] == "允许在本机运行构建脚本"
        assert not (host.config.data_dir / "plugins").exists()
    finally:
        coordinator.shutdown()
        host.shutdown()


# 原生确认同意后运行合成脚本并交付 wheel。
def test_build_confirmation_runs_synthetic_script(tmp_path, monkeypatch):
    wheel = build_wheel(tmp_path / "elsewhere")
    payload = base64.b64encode(wheel.read_bytes()).decode()
    script = (
        "import base64\n"
        "import pathlib\n"
        "import sys\n"
        "args = sys.argv[1:]\n"
        "out = pathlib.Path(args[args.index('--output-dir') + 1])\n"
        "name = args[args.index('--wheel') + 1]\n"
        "(out / name).write_bytes(base64.b64decode('%s'))\n" % payload
    )
    build = [
        {
            "tag": "py3-none-any",
            "script": "scripts/build.py",
            "output": wheel.name,
            "timeout_seconds": 60,
            "requires_toolchain": True,
        }
    ]
    archive = write_archive(
        tmp_path / "deps.zip",
        dependency_descriptor(build=build),
        [lock_row(wheel)],
        script=("scripts/build.py", script),
    )
    host, coordinator = make_host(tmp_path)
    calls = []
    host.services.bind_dialog(
        lambda method, arguments: calls.append((method, arguments))
        or {"approved": True}
    )
    monkeypatch.setattr(host, "_runtime_executable", lambda: Path(sys.executable))
    try:
        with mirror_server(wheel, mode="missing") as server:
            url = "http://127.0.0.1:%d" % server.server_address[1]
            use_only_index(monkeypatch, url)
            host.config.set("dependency_indexes", [url])
            host.config.set("dependency_probe", False)
            host.install_zip(archive, build_confirm=host.native_build_confirm)
        state = host.status("acme.wheels")
        assert state["dependencies"]["materialized"] is True
        assert state["can_use"] is True
        source = host.packages.list()[0]["source"]
        assert source["dependencies"]["used"] == ["built"]
        message = calls[0][1]["message"]
        assert "scripts/build.py" in message
        assert hashlib.sha256(script.encode("utf-8")).hexdigest()[:12] in message
        assert "py3-none-any" in message
        assert "60" in message
        assert "该脚本将以当前用户权限运行" in message
    finally:
        coordinator.shutdown()
        host.shutdown()


# 已带完整 payload 的旧包不触发镜像探测。
def test_existing_payload_never_probes_indexes(tmp_path, monkeypatch):
    archive = write_archive(
        tmp_path / "deps.zip",
        dependency_descriptor(),
        rows=[],
        payload={"payloads/py3-none-any/inventory.json": '{"schema_version":1}'},
    )
    calls = []

    # 任何探测调用都记为失败。
    def forbidden(*args, **kwargs):
        calls.append(1)
        return []

    monkeypatch.setattr(extension_host, "probe_indexes", forbidden)
    host, coordinator = make_host(tmp_path)
    try:
        host.config.set("dependency_probe", True)
        host.install_zip(archive)
        assert calls == []
        assert "dependencies" not in host.packages.list()[0]["source"]
    finally:
        coordinator.shutdown()
        host.shutdown()


# 非法镜像设置由设置服务明确拒绝。
def test_invalid_dependency_indexes_are_rejected(tmp_path):
    config = Config(tmp_path / "config.json", tmp_path / "data")
    settings = Settings(config, lambda: False, lambda value: None)
    with pytest.raises(ValueError, match="dependency_indexes_invalid"):
        settings.save_settings({"dependency_indexes": ["ftp://example.com"]})
    with pytest.raises(ValueError, match="dependency_indexes_invalid"):
        settings.save_settings({"dependency_indexes": "https://example.com"})
    settings.save_settings(
        {
            "dependency_indexes": ["https://mirror.example.com/pypi"],
            "dependency_probe": False,
        }
    )
    assert config.get("dependency_indexes") == ["https://mirror.example.com/pypi"]
    assert config.get("dependency_probe") is False
    assert normalize_indexes(config.get("dependency_indexes"))[0]["url"] == (
        "https://mirror.example.com/pypi"
    )


# 路由只做请求投影，不自行解释安装或探测语义。
def test_dependency_routes(tmp_path):
    callbacks = {}

    class App:
        def route(self, path, method="GET"):
            def register(callback):
                callbacks[(method, path)] = callback
                return callback

            return register

    host = Mock()
    host.config.data_dir = tmp_path
    host.install_zip.return_value = {"id": "acme.wheels", "version": "1.0.0"}
    host.native_build_confirm = Mock(name="native_build_confirm")
    host.dependency_indexes.return_value = {
        "indexes": [{"id": "test", "name": "test", "url": "https://test"}],
        "defaults": [],
    }
    host.probe_dependency_indexes.return_value = {
        "indexes": [{"id": "test", "url": "https://test", "latency": 0.1}]
    }
    bottle = SimpleNamespace(
        request=SimpleNamespace(
            json={},
            content_length=2,
            body=io.BytesIO(b"PK"),
            query={},
        ),
        response=SimpleNamespace(status=200),
        static_file=Mock(),
    )
    register_extension_routes(
        SimpleNamespace(_container=SimpleNamespace(extensions=host)), App(), bottle
    )
    assert callbacks[("GET", "/api/extensions/dependency-indexes")]() == {
        "ok": True,
        **host.dependency_indexes.return_value,
    }
    assert callbacks[("POST", "/api/extensions/dependency-indexes/probe")]() == {
        "ok": True,
        **host.probe_dependency_indexes.return_value,
    }

    install = callbacks[("POST", "/api/extensions/install")]
    bottle.request.body = io.BytesIO(b"PK")
    assert install()["ok"]
    assert host.install_zip.call_args.kwargs == {}

    bottle.request.body = io.BytesIO(b"PK")
    bottle.request.query = {"allow_build": "1"}
    assert install()["ok"]
    assert host.install_zip.call_args.kwargs == {
        "build_confirm": host.native_build_confirm
    }

    bottle.request.body = io.BytesIO(b"PK")
    bottle.request.query = {}
    host.install_zip.side_effect = DependencyError("build_required")
    result = install()
    assert result == {"ok": False, "error": "build_required"}
    assert bottle.response.status == 400
