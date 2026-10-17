import hashlib
import json
import threading
from pathlib import Path

import pytest
from lan_fixtures import Context
from ohmymeme_plugin_lan import commands, protocol
from ohmymeme_plugin_lan.server import LanServer
from ohmymeme_plugin_sdk import rpc


def fixture(root):
    # 只模拟公共文件回调，不启动 worker、socket 或真实图库。
    context = Context(root)
    return LanServer(context, "0.1.0")._commands, context


def reference(path, data):
    # 描述符中的摘要和大小基于精确 JSON bytes。
    path.write_bytes(data)
    return {
        "path": path.name, "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def test_17mib_manifest_uses_file_callbacks_and_keeps_v1_wire_capacity(tmp_path):
    command, context = fixture(tmp_path)
    assert protocol.MAX_FRAME == 64 * 1024 * 1024
    assert rpc.MAX_FRAME_BYTES == 16 * 1024 * 1024
    manifest = {
        "version": 4, "memes": [], "collections": [],
        "unknown_padding": "x" * (17 * 1024 * 1024),
    }
    # 原 dict IPC 确实无法容纳；这不是性能基准或实际网络测试。
    with pytest.raises(rpc.RpcError, match="frame too large"):
        rpc.encode_frame({"manifest": manifest})
    pushed = command.dispatch({"cmd": "push_manifest", "manifest": manifest})
    assert pushed == {"ok": True, "local_count": 0}
    pulled = command.dispatch({"cmd": "pull_manifest"})
    assert pulled == {"ok": True, "manifest": manifest}
    wire = protocol.encode_frame(bytes(32), pulled)
    assert rpc.MAX_FRAME_BYTES < len(wire) <= protocol.MAX_FRAME + 4
    assert all(method in ("apply_metadata_file", "snapshot_file")
               for _, method, _ in context.calls)
    for service, method, arguments in context.calls:
        assert service == "library@1"
        expected = {"path"} if method == "apply_metadata_file" else set()
        assert set(arguments) == expected
        assert len(rpc.encode_frame(arguments)) < 1024
    assert not list(tmp_path.glob("*.json"))


@pytest.mark.parametrize("case", [
    "size-mismatch", "digest-mismatch", "oversize", "actual-oversize",
    "bool-size", "negative-size", "bad-digest", "bad-json", "non-object",
    "bad-memes", "nonfinite-json",
])
def test_snapshot_file_rejects_invalid_descriptors_or_json_and_cleans(
    tmp_path, monkeypatch, case
):
    command, context = fixture(tmp_path)
    data = b'{"version":4,"memes":[]}'
    if case == "bad-json":
        data = b"not JSON"
    if case == "non-object":
        data = b"[]"
    if case == "bad-memes":
        data = b'{"memes":{}}'
    if case == "nonfinite-json":
        data = b'{"memes":[],"extra":NaN}'
    path = tmp_path / "snapshot.json"
    result = reference(path, data)
    if case == "size-mismatch":
        result["size"] = len(data) + 1
    if case == "digest-mismatch":
        result["sha256"] = "0" * 64
    if case == "oversize":
        result["size"] = protocol.MAX_FRAME + 1
    if case == "actual-oversize":
        monkeypatch.setattr(commands, "MAX_FRAME", len(data) - 1)
        result["size"] = 1
    if case == "bool-size":
        result["size"] = True
    if case == "negative-size":
        result["size"] = -1
    if case == "bad-digest":
        result["sha256"] = "非十六进制"
    context.handlers[("library@1", "snapshot_file")] = lambda args, timeout: result
    assert command.dispatch({"cmd": "pull_manifest"})["ok"] is False
    assert not path.exists()
    assert context.calls == [("library@1", "snapshot_file", {})]


@pytest.mark.parametrize("case", ["escape", "absolute", "symlink", "linked-parent"])
def test_snapshot_file_rejects_escape_and_symlink_without_touching_target(
    tmp_path, monkeypatch, case
):
    root = tmp_path / "workspace"
    root.mkdir()
    command, context = fixture(root)
    outside = tmp_path / "outside.json"
    data = b'{"version":4,"memes":[]}'
    result = reference(outside, data)
    target = outside
    if case == "escape":
        result["path"] = "../outside.json"
    elif case == "absolute":
        result["path"] = str(outside.resolve())
    else:
        directory = root / "linked" if case == "linked-parent" else root
        directory.mkdir(exist_ok=True)
        target = directory / "snapshot.json"
        result = reference(target, data)
        result["path"] = target.relative_to(root).as_posix()
        original = Path.is_symlink
        # 模拟 symlink 元数据，不要求 Windows 创建真实链接的权限。
        linked = directory if case == "linked-parent" else target
        monkeypatch.setattr(Path, "is_symlink", lambda path: (
            path == linked or original(path)
        ))
    context.handlers[("library@1", "snapshot_file")] = lambda args, timeout: result
    assert command.dispatch({"cmd": "pull_manifest"})["ok"] is False
    assert target.read_bytes() == data and outside.read_bytes() == data


@pytest.mark.parametrize("method,cmd", [
    ("snapshot_file", {"cmd": "pull_manifest"}),
    ("apply_metadata_file", {"cmd": "push_manifest", "manifest": {"memes": []}}),
])
def test_missing_file_service_fails_without_legacy_dict_fallback(tmp_path, method, cmd):
    command, context = fixture(tmp_path)
    def unsupported(arguments, timeout):
        raise ValueError("unsupported_service_method")
    context.handlers[("library@1", method)] = unsupported
    assert command.dispatch(cmd)["ok"] is False
    assert [item[1] for item in context.calls] == [method]
    assert not list(tmp_path.glob("*.json"))


@pytest.mark.parametrize("fail", [False, True])
def test_push_manifest_keeps_file_until_callback_finishes_then_cleans(tmp_path, fail):
    command, context = fixture(tmp_path)
    entered, release = threading.Event(), threading.Event()
    paths = []
    manifest = {"version": 4, "memes": [], "host_validates_extra": "unchanged"}
    def apply(arguments, timeout):
        assert set(arguments) == {"path"}
        path = (tmp_path / arguments["path"]).resolve(strict=True)
        assert path.is_relative_to(tmp_path.resolve())
        assert json.loads(path.read_bytes()) == manifest
        paths.append(path)
        entered.set()
        assert release.wait(2)
        assert path.exists()
        if fail:
            raise ValueError("callback failed after consuming file")
        context.snapshot = manifest
        return {"ok": True}
    context.handlers[("library@1", "apply_metadata_file")] = apply
    results = []
    thread = threading.Thread(target=lambda: results.append(command.dispatch({
        "cmd": "push_manifest", "manifest": manifest,
    })))
    thread.start()
    try:
        assert entered.wait(1)
        assert paths[0].exists()
    finally:
        release.set()
        thread.join(2)
    assert not thread.is_alive()
    assert results[0]["ok"] is not fail
    assert not paths[0].exists() and not list(tmp_path.glob("*.json"))


@pytest.mark.parametrize(
    "error", [rpc.RpcTimeout("callback.call", 1), rpc.ChannelClosed()]
)
def test_unacknowledged_callback_retains_file_for_host_scope_drain(tmp_path, error):
    command, context = fixture(tmp_path)
    paths = []
    def interrupted(arguments, timeout):
        paths.append(tmp_path / arguments["path"])
        raise error
    context.handlers[("library@1", "apply_metadata_file")] = interrupted
    assert command.dispatch({
        "cmd": "push_manifest", "manifest": {"version": 4, "memes": []},
    })["ok"] is False
    assert paths[0].is_file()


def test_push_manifest_oversize_rejected_before_creating_file(tmp_path, monkeypatch):
    command, context = fixture(tmp_path)
    monkeypatch.setattr(commands, "MAX_FRAME", 10)
    assert command.dispatch({
        "cmd": "push_manifest", "manifest": {"version": 4, "memes": []},
    })["ok"] is False
    assert not context.calls and not list(tmp_path.iterdir())
