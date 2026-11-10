import importlib.util
import json
import socket
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


# 加载本机探针脚本，不装配真实宿主或 sidecar。
@pytest.fixture
def probe():
    path = Path(__file__).resolve().parents[2] / "plugins/tools/probe.py"
    spec = importlib.util.spec_from_file_location("probe_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# 只读动作只按 request、名称语义与无必填字段选择。
def test_select_readonly_actions_rules(probe):
    descriptor = {
        "actions": [
            {
                "id": "inspect",
                "execution": "request",
                "uses": ["storage@1"],
                "input_schema": {"type": "object", "properties": {}},
            },
            {
                "id": "get-progress",
                "execution": "request",
                "uses": [],
                "input_schema": {"type": "object"},
            },
            {
                "id": "check-env",
                "execution": "request",
                "uses": [],
                "input_schema": {
                    "type": "object",
                    "required": ["root"],
                    "properties": {"root": {"type": "string"}},
                },
            },
            {
                "id": "check-inventory",
                "execution": "request",
                "uses": ["library.import@1"],
                "input_schema": {"type": "object"},
            },
            {
                "id": "inspect-network",
                "execution": "request",
                "uses": ["network@1"],
                "input_schema": {"type": "object"},
            },
            {
                "id": "scan",
                "execution": "task",
                "uses": [],
                "input_schema": {"type": "object"},
            },
            {
                "id": "save-settings",
                "execution": "request",
                "uses": ["config@1"],
                "input_schema": {"type": "object"},
            },
            {
                "id": "pick-path",
                "execution": "request",
                "uses": ["dialog@1"],
                "input_schema": {"type": "object"},
            },
            {
                "id": "inspect-schema-ref",
                "execution": "request",
                "uses": [],
                "input_schema": "schemas/inspect.json",
            },
            "not-an-object",
        ]
    }
    selected = [action["id"] for action in probe.select_readonly_actions(descriptor)]
    assert selected == ["inspect", "get-progress"]


# 探针只传关闭的可选布尔与 work 内路径，避免联网和真实账号发现。
def test_sandbox_arguments_disable_optional_flags(probe, tmp_path):
    action = {
        "input_schema": {
            "type": "object",
            "properties": {
                "fetch_nicknames": {"type": "boolean"},
                "overwrite": {"type": "boolean"},
                "tdata_path": {"type": "string"},
                "user_root": {"type": "string"},
                "mode": {"type": "string"},
                "limit": {"type": "integer"},
            },
        }
    }
    arguments = probe.sandbox_arguments(action, tmp_path)
    assert arguments == {
        "fetch_nicknames": False,
        "overwrite": False,
        "tdata_path": str(tmp_path),
        "user_root": str(tmp_path),
    }
    assert probe.sandbox_arguments({"input_schema": "file.json"}, tmp_path) == {}


# work 不得在仓库、真实用户数据内，也不得成为 stage 的祖先。
def test_resolve_work_rejects_unsafe_locations(probe, tmp_path):
    stage = tmp_path / "stage"
    environment = {
        "APPDATA": str(tmp_path / "roaming"),
        "LOCALAPPDATA": str(tmp_path / "local"),
    }
    with pytest.raises(probe.ProbeError) as error:
        probe.resolve_work(probe.REPOSITORY / "w-probe", stage, environment)
    assert error.value.reason == "work_inside_repository"
    with pytest.raises(probe.ProbeError) as error:
        probe.resolve_work(probe.REPOSITORY.parent, stage, environment)
    assert error.value.reason == "work_contains_repository"
    with pytest.raises(probe.ProbeError) as error:
        probe.resolve_work(
            tmp_path / "roaming" / "OhMyMeme" / "probe", stage, environment
        )
    assert error.value.reason == "work_inside_user_data"
    with pytest.raises(probe.ProbeError) as error:
        probe.resolve_work(tmp_path, stage, environment)
    assert error.value.reason == "work_conflicts_stage"
    with pytest.raises(probe.ProbeError) as error:
        probe.resolve_work(stage, stage, environment)
    assert error.value.reason == "work_conflicts_stage"
    accepted = probe.resolve_work(tmp_path / "probe", stage, environment)
    assert accepted == (tmp_path / "probe").resolve()


# 每次运行前重建 work，旧内容不得残留。
def test_clear_work_recreates_directory(probe, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "stale.txt").write_text("old", "utf-8")
    result = probe.clear_work(work)
    assert result == work
    assert work.is_dir()
    assert list(work.iterdir()) == []


# 环境变量在导入宿主前指向 work 子目录，并清理 tempfile 缓存。
def test_isolate_environment_redirects_user_dirs(probe, tmp_path, monkeypatch):
    environment = {}
    monkeypatch.setattr(probe.tempfile, "tempdir", "cached")
    paths = probe.isolate_environment(tmp_path, environment)
    assert environment["APPDATA"] == str(paths["appdata"])
    assert environment["LOCALAPPDATA"] == str(paths["localappdata"])
    assert environment["TEMP"] == str(paths["temp"])
    assert environment["TMP"] == str(paths["temp"])
    for value in paths.values():
        assert value.is_dir()
        assert value.is_relative_to(tmp_path)
    assert probe.tempfile.tempdir is None


# report.json 的条目顺序与 only 过滤保持稳定，未知 ID 标记为未组装。
def test_stage_entries_reads_report_and_only(probe, tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    good = stage / "a.zip"
    good.write_bytes(b"zip")
    (stage / "report.json").write_text(
        json.dumps(
            {
                "entries": [
                    {"id": "one", "zip": str(good)},
                    {"id": "two", "zip": ""},
                ]
            }
        ),
        "utf-8",
    )
    entries = probe.stage_entries(stage, "one,missing")
    assert [entry["id"] for entry in entries] == ["one", "missing"]
    assert entries[0]["staged"] is True
    assert entries[1]["staged"] is False


# 没有 report.json 时按 ZIP 名称枚举，ID 中带连字符也能解析。
def test_stage_entries_derives_ids_from_zip_names(probe, tmp_path):
    stage = tmp_path / "stage"
    zips = stage / "zips"
    zips.mkdir(parents=True)
    (zips / "OhMyMeme-extension-source.qq-mobile-v0.1.0-deps.zip").write_bytes(b"zip")
    entries = probe.stage_entries(stage)
    assert [entry["id"] for entry in entries] == ["source.qq-mobile"]


class _Process:
    def poll(self):
        return 0


class _Handle:
    def __init__(self, digest):
        self.spec = SimpleNamespace(digest=digest)
        self.process = _Process()
        self.lease_count = 0


class _Supervisor:
    def __init__(self):
        self.stopped = []

    def start(self, plugin_id, root, descriptor, generation):
        assert generation == 7
        return _Handle("b" * 64)

    def stop(self, plugin_id):
        self.stopped.append(plugin_id)


class _Packages:
    def resolve(self, plugin_id):
        return {"package_dir": "package-" + plugin_id}


class _Host:
    def __init__(self):
        self.packages = _Packages()
        self.invoked = []

    def install_zip(self, path):
        plugin_id = Path(path).stem
        if plugin_id == "bad":
            raise ValueError("install_failed")
        return {"id": plugin_id}

    def status(self, plugin_id):
        assert plugin_id != "bad"
        return {
            "can_use": True,
            "reason": "",
            "environment_compatible": True,
            "dependencies": {"declared": True, "materialized": True},
            "generation": 7,
        }

    def descriptor(self, plugin_id):
        return (
            {},
            Path("package"),
            {
                "actions": [
                    {
                        "id": "inspect",
                        "execution": "request",
                        "uses": [],
                        "input_schema": {
                            "type": "object",
                            "properties": {"fetch_nicknames": {"type": "boolean"}},
                        },
                    },
                    {
                        "id": "scan",
                        "execution": "task",
                        "uses": [],
                        "input_schema": {"type": "object"},
                    },
                ]
            },
        )

    def invoke(self, plugin_id, action_id, arguments, timeout=30):
        self.invoked.append((plugin_id, action_id, arguments, timeout))
        return {}


class _Target:
    def __init__(self):
        self.host = _Host()
        self.supervisor = _Supervisor()
        self.logs = {"good": ["worker stderr"]}
        self.closed = False

    def close(self):
        self.closed = True


# 单插件安装失败只记录错误，其余插件继续并保留报告字段。
def test_run_keeps_going_after_install_failure(probe, tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    good = stage / "good.zip"
    bad = stage / "bad.zip"
    good.write_bytes(b"zip")
    bad.write_bytes(b"zip")
    (stage / "report.json").write_text(
        json.dumps(
            {
                "entries": [
                    {"id": "bad", "zip": str(bad)},
                    {"id": "good", "zip": str(good)},
                ]
            }
        ),
        "utf-8",
    )
    target = _Target()
    report = probe.run(stage, tmp_path / "work", assembler=lambda *_: target)
    assert target.closed is True
    assert report["release_verified"] is False
    assert report["runtime_execution"] == "local-isolated-prototype"
    assert [entry["id"] for entry in report["entries"]] == ["bad", "good"]
    failed, passed = report["entries"]
    assert failed["installed"] is False
    assert failed["error"] == "install_failed"
    assert passed["installed"] is True
    assert passed["dependencies_materialized"] is True
    assert passed["can_use"] is True
    assert passed["worker_started"] is True
    assert passed["payload_digest"] == "b" * 64
    assert len(passed["actions_called"]) == 1
    called = passed["actions_called"][0]
    assert called["id"] == "inspect"
    assert called["ok"] is True
    assert called["error"] == ""
    assert called["arguments"] == {"fetch_nicknames": False}
    assert isinstance(called["seconds"], float)
    assert passed["worker_log"] == ["worker stderr"]
    assert target.supervisor.stopped == ["good"]
    assert target.host.invoked[0][:3] == ("good", "inspect", {"fetch_nicknames": False})
    assert probe.exit_code(report) == 1


# 只读动作失败不影响安装与启动的退出码，但会如实记录错误。
def test_run_records_action_failure_without_hiding_start(probe, tmp_path, monkeypatch):
    stage = tmp_path / "stage"
    stage.mkdir()
    good = stage / "good.zip"
    good.write_bytes(b"zip")
    (stage / "report.json").write_text(
        json.dumps({"entries": [{"id": "good", "zip": str(good)}]}), "utf-8"
    )
    target = _Target()

    def failing_invoke(plugin_id, action_id, arguments, timeout=30):
        raise RuntimeError("action_failed")

    monkeypatch.setattr(target.host, "invoke", failing_invoke)
    report = probe.run(stage, tmp_path / "work", assembler=lambda *_: target)
    entry = report["entries"][0]
    assert entry["worker_started"] is True
    assert entry["actions_called"][0]["ok"] is False
    assert entry["actions_called"][0]["error"] == "action_failed"
    assert probe.exit_code(report) == 0


# 装配失败也要为每个目标保留一条记录并返回失败退出码。
def test_run_reports_assembly_failure_per_plugin(probe, tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    good = stage / "good.zip"
    good.write_bytes(b"zip")
    (stage / "report.json").write_text(
        json.dumps({"entries": [{"id": "good", "zip": str(good)}]}), "utf-8"
    )

    def broken(*_args):
        raise RuntimeError("runtime_missing")

    report = probe.run(stage, tmp_path / "work", assembler=broken)
    assert report["error"] == "runtime_missing"
    assert report["entries"][0]["error"] == "probe_assembly_failed: runtime_missing"
    assert probe.exit_code(report) == 1


# GUI 不清空已有目录，只允许显式重开自己创建的验收目录。
def test_gui_work_preserves_existing_content_and_requires_owned_resume(probe, tmp_path):
    stage = tmp_path / "stage"
    work = tmp_path / "gui"
    assert probe.gui_work(work, stage) == work
    sample = work / "sample.txt"
    sample.write_text("keep", "utf-8")
    with pytest.raises(probe.ProbeError, match="work_exists"):
        probe.gui_work(work, stage)
    with pytest.raises(probe.ProbeError, match="gui_session_missing"):
        probe.gui_work(work, stage, resume=True)
    probe.write_gui_session(
        work,
        {
            "kind": "isolated-gui-session",
            "stage": str(stage.resolve()),
            "work": str(work.resolve()),
        },
    )
    assert probe.gui_work(work, stage, resume=True) == work
    assert sample.read_text("utf-8") == "keep"
    with pytest.raises(probe.ProbeError, match="work_conflicts_stage"):
        probe.gui_work(stage / "nested", stage)
    with pytest.raises(probe.ProbeError, match="gui_session_missing"):
        probe.gui_work(tmp_path / "missing", stage, resume=True)


# CDP 只能选择有效且空闲的端口，不能静默复用其他应用的监听。
def test_gui_debug_port_checks_range_and_availability(probe):
    for value in (-1, 1, 65536, True, "9222"):
        with pytest.raises(probe.ProbeError, match="cdp_port_invalid"):
            probe.gui_debug_port(value)
    assert 1024 <= probe.gui_debug_port(0) <= 65535
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        with pytest.raises(probe.ProbeError, match="cdp_port_busy"):
            probe.gui_debug_port(listener.getsockname()[1])


# GUI 分支不能调用会清空工作目录的旧探针入口。
def test_gui_cli_uses_full_application_branch_without_clearing_work(
    probe, tmp_path, monkeypatch
):
    calls = []

    def gui(*args):
        # 这里只记录 GUI 参数，不创建真实窗口。
        calls.append(args)
        return 0

    def forbidden(*args):
        # GUI 模式不得退回简化的无界面对象图。
        raise AssertionError("headless probe used")

    monkeypatch.setattr(probe, "run_gui", gui)
    monkeypatch.setattr(probe, "clear_work", forbidden)
    monkeypatch.setattr(probe, "run", forbidden)
    work = tmp_path / "work"
    stage = tmp_path / "stage"
    monkeypatch.setitem(sys.modules, "probe", probe)
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[2] / "plugins/tools")
    )
    from build import main

    assert (
        main(
            [
                "probe",
                "device",
                "--gui",
                "--stage",
                str(stage),
                "--work",
                str(work),
                "--resume",
                "--no-cdp",
            ]
        )
        == 0
    )
    assert calls == [(str(stage), str(work), 0, True, True)]
