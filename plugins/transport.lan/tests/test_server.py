import json
import socket
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import ohmymeme_plugin_lan as plugin
import pytest
from lan_fixtures import Context, MemoryConnection
from ohmymeme_plugin_lan import protocol
from ohmymeme_plugin_lan import server as server_module
from ohmymeme_plugin_lan.server import LanServer
from ohmymeme_plugin_sdk import TaskCancelled
from test_protocol import decode


def connected(server, messages):
    # 握手由协议单测覆盖；此处使用非零会话密钥测试命令处理。
    key = protocol.derive_key("fixture-secret")
    server._handshake = lambda connection: key
    data = b"".join(protocol.encode_frame(key, msg) for msg in messages)
    wire = MemoryConnection(data)
    server._running = True
    server._sessions.add(wire)
    server._handle_conn(wire, ("192.168.1.9", 1234))
    assert wire.closed and not server._sessions
    assert wire.timeouts == [10, 60]
    return [decode(frame, True, key)[0] for frame in wire.sent]


@pytest.mark.parametrize("approved", [False, True])
def test_device_approval_native_confirm_and_dispatch_gate(tmp_path, approved):
    context = Context(tmp_path)
    context.handlers[("dialog@1", "confirm")] = lambda args, timeout: {
        "approved": approved
    }
    server = LanServer(context, "0.1.0")
    responses = connected(server, [
        {"cmd": "device_info", "name": "Pixel", "model": "Phone",
         "os": "Android", "ver": "1.0"},
        {"cmd": "ping"},
    ])
    assert responses[0] == {
        "ok": True, "approved": approved, "allow_secret_config": False
    }
    assert responses[1] == (
        {"ok": True, "ver": "0.1.0"} if approved else
        {"ok": False, "error": "设备未授权"}
    )
    args = context.calls[0][2]
    assert "Pixel" in args["message"] and "192.168.1.9" in args["message"]
    assert "approved" not in args and "_confirm_id" not in args
    assert any(event["pending_devices"] for event in context.events)
    assert any(event["approved_peers"] for event in context.events) is approved
    assert context.events[-1]["approved_peers"] == []


def test_no_native_dialog_never_auto_approves(tmp_path):
    context = Context(tmp_path)
    def unavailable(args, timeout):
        raise ValueError("dialog unavailable")
    context.handlers[("dialog@1", "confirm")] = unavailable
    responses = connected(LanServer(context, "0.1.0"), [
        {"cmd": "device_info"}, {"cmd": "pull_manifest"},
    ])
    assert responses[0]["approved"] is False
    assert responses[1] == {"ok": False, "error": "设备未授权"}
    assert not any(call[0] == "library@1" for call in context.calls)


def test_unconfirmed_command_timeout_and_unknown_type(tmp_path, monkeypatch):
    monkeypatch.setattr(server_module, "_DEVICE_CONFIRM_TIMEOUT", 0)
    responses = connected(LanServer(Context(tmp_path), "0.1.0"), [
        {"cmd": "pull_manifest"}, {"cmd": []},
    ])
    assert responses == [
        {"ok": False, "error": "设备未确认"}, {"ok": False, "error": "未知命令"}
    ]


def test_expired_native_approval_cannot_authorize(tmp_path, monkeypatch):
    context = Context(tmp_path)
    server = LanServer(context, "0.1.0")
    server._running = True
    now = iter([0, 61])
    monkeypatch.setattr(
        server_module, "time", SimpleNamespace(monotonic=lambda: next(now))
    )
    confirmed, authorized = threading.Event(), threading.Event()
    response = server._cmd_device_info(
        {"name": "late"}, confirmed, authorized, "first", ("127.0.0.1", 1)
    )
    assert response["approved"] is False and not authorized.is_set()
    assert confirmed.is_set() and not server._pending


@pytest.mark.parametrize("approved", [False, True])
def test_repeated_device_info_does_not_create_new_approval(tmp_path, approved):
    context = Context(tmp_path)
    context.handlers[("dialog@1", "confirm")] = lambda args, timeout: {
        "approved": approved
    }
    responses = connected(LanServer(context, "0.1.0"), [
        {"cmd": "device_info"}, {"cmd": "device_info"},
    ])
    assert len([call for call in context.calls if call[0] == "dialog@1"]) == 1
    assert responses[1] == (
        {"ok": True, "approved": True, "allow_secret_config": False} if approved
        else {"ok": False, "error": "设备未授权"}
    )


def test_mutating_replay_rejected_ping_and_other_sessions_unaffected(tmp_path):
    context = Context(tmp_path)
    server = LanServer(context, "0.1.0")
    server._running = True
    key = protocol.derive_key("fixture-secret")
    server._handshake = lambda connection: key
    approved = protocol.encode_frame(key, {"cmd": "device_info"})
    mutation = protocol.encode_frame(key, {
        "cmd": "send_config", "config": {"theme": "light"},
    })
    ping = protocol.encode_frame(key, {"cmd": "ping"})
    for index in range(2):
        wire = MemoryConnection(approved + mutation + mutation + ping)
        server._sessions.add(wire)
        server._handle_conn(wire, ("192.168.1.9", index))
        responses = [decode(frame, True, key)[0] for frame in wire.sent]
        assert responses[1:3] == [
            {"ok": True}, {"ok": False, "error": "重复请求"}
        ]
        assert responses[3]["ok"] is True
    assert len([call for call in context.calls if call[1] == "apply"]) == 2


def test_replay_cache_bound_and_nonmutation_compatibility(tmp_path):
    server = LanServer(Context(tmp_path), "0.1.0")
    for index in range(server_module._REPLAY_CACHE_LIMIT + 1):
        assert not server._is_replayed_mutation("push_file", index, "session")
    assert len(server._replay_cache) == server_module._REPLAY_CACHE_LIMIT
    assert not server._is_replayed_mutation("push_file", 0, "session")
    assert not server._is_replayed_mutation("ping", 0, "session")
    assert not server._is_replayed_mutation("pull_manifest", 0, "session")


def test_two_simultaneous_approvals_are_session_bound(tmp_path):
    context = Context(tmp_path)
    server = LanServer(context, "0.1.0")
    server._running = True
    ready = threading.Barrier(2)
    def approve(args, timeout):
        ready.wait(1)
        return {"approved": "name: first" in args["message"]}
    context.handlers[("dialog@1", "confirm")] = approve
    results = {}
    events = [(threading.Event(), threading.Event()) for _ in range(2)]
    def run(index, name):
        results[name] = server._cmd_device_info(
            {"name": name}, *events[index], name, ("127.0.0.1", index)
        )
    threads = [threading.Thread(target=run, args=(i, name))
               for i, name in enumerate(("first", "second"))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(2)
        assert not thread.is_alive()
    assert results["first"]["approved"] and not results["second"]["approved"]
    assert events[0][1].is_set() and not events[1][1].is_set()


def test_udp_discovery_no_secrets_and_same_wire_fields(tmp_path):
    server = LanServer(Context(tmp_path), "0.1.0")
    transport = Mock()
    server._transport = transport
    server._running = True
    server._hostname, server._secret = "desktop", "must-not-be-sent"
    transport.receive_discovery.side_effect = [
        (("192.168.1.9", 123), ("ip", "192.168.1.3")), OSError("stop")
    ]
    server._udp_loop()
    raw, address, source = transport.send_discovery.call_args.args
    result = json.loads(raw)
    assert list(result) == ["t", "name", "os", "ver", "need_secret"]
    assert result["t"] == "hello" and result["need_secret"] is True
    assert b"must-not-be-sent" not in raw
    assert address == ("192.168.1.9", 123) and source == ("ip", "192.168.1.3")
    assert server._stop.is_set()


class BlockingConnection(MemoryConnection):
    # 所有等待都由 Event 模拟，不创建 socket/socketpair。
    def __init__(self, data=b""):
        super().__init__(data)
        self.wake = threading.Event()
        self.entered = threading.Event()

    def receive_bytes(self, size):
        if self.data:
            return super().receive_bytes(size)
        self.entered.set()
        if not self.wake.wait(3):
            raise socket.timeout()
        return b""

    def close(self):
        super().close()
        self.wake.set()


class MemoryTransport:
    # 替换整个原生 transport，仍让生产服务线程运行并被真实 join。
    def __init__(self, port=17852, connection=None):
        self.port = port or 12345
        self.connection = connection
        self.closed = threading.Event()
        self.lock = threading.Lock()
        self.listeners = [Mock(), Mock()]

    def open(self, register):
        for listener in self.listeners:
            register(listener)

    def receive_discovery(self):
        if self.closed.wait(0.01):
            raise OSError("closed")
        raise socket.timeout()

    def accept(self):
        with self.lock:
            if self.connection is not None:
                connection, self.connection = self.connection, None
                return connection, ("127.0.0.1", 123)
        if self.closed.wait(0.01):
            raise OSError("closed")
        raise socket.timeout()

    def close(self):
        for listener in self.listeners:
            listener.close()
        self.closed.set()


def run_task(instance, context, arguments=None):
    # 仅本地 Python 线程运行动作，不启动 SDK worker/Popen。
    finished = threading.Event()
    result = {}
    def run():
        try:
            result["value"] = instance.serve(context, arguments or {})
        except TaskCancelled:
            result["cancelled"] = True
        finally:
            finished.set()
    thread = threading.Thread(target=run)
    thread.start()
    return thread, finished, result


def test_serve_cancellation_closes_listeners_sessions_waits_and_joins(
    tmp_path, monkeypatch
):
    cancelled = threading.Event()
    context = Context(tmp_path, cancelled=cancelled.is_set)
    connection = BlockingConnection()
    transport = MemoryTransport(connection=connection)
    monkeypatch.setattr(server_module, "LanTransport", lambda port: transport)
    monkeypatch.setattr(server_module, "get_lan_ip", lambda: "192.168.1.2")
    instance = plugin.create_plugin()
    thread, finished, result = run_task(instance, context)
    try:
        assert connection.entered.wait(1)
        server = instance._server
        children = list(server._threads)
        cancelled.set()
        assert finished.wait(2)
        thread.join(1)
        assert result == {"cancelled": True}
        assert connection.closed and transport.closed.is_set()
        assert all(not child.is_alive() for child in children)
        assert not server._threads and not server._sessions and not server._listeners
        assert server._secret == "" and instance._server is None
        assert context.events[-1]["status"] == "stopped"
        assert any(event["ip"] == "192.168.1.2" for event in context.events)
    finally:
        cancelled.set()
        transport.close()
        connection.close()
        thread.join(3)


def test_cancel_during_native_approval_waits_and_late_reply_never_authorizes(
    tmp_path, monkeypatch
):
    cancelled, entered, release = (threading.Event() for _ in range(3))
    context = Context(tmp_path, cancelled=cancelled.is_set)
    def confirm(args, timeout):
        assert timeout == 60
        entered.set()
        assert release.wait(2)
        return {"approved": True}
    context.handlers[("dialog@1", "confirm")] = confirm
    key = protocol.derive_key("fixture-secret")
    connection = BlockingConnection(
        protocol.encode_frame(key, {"cmd": "device_info", "name": "phone"})
    )
    monkeypatch.setattr(LanServer, "_handshake", lambda self, connection: key)
    transport = MemoryTransport(connection=connection)
    monkeypatch.setattr(server_module, "LanTransport", lambda port: transport)
    monkeypatch.setattr(server_module, "get_lan_ip", lambda: "127.0.0.1")
    instance = plugin.create_plugin()
    thread, finished, result = run_task(instance, context)
    try:
        assert entered.wait(1)
        server = instance._server
        cancelled.set()
        assert transport.closed.wait(1)
        assert not finished.is_set()
        release.set()
        assert finished.wait(1)
        thread.join(1)
        assert result["cancelled"] and not server._pending
        assert not server._threads and not server._approved
        assert not any(event["approved_peers"] for event in context.events)
    finally:
        cancelled.set()
        release.set()
        transport.close()
        connection.close()
        thread.join(3)


def test_duplicate_task_and_cancel_while_open_never_revives(tmp_path, monkeypatch):
    cancelled, entered, release = (threading.Event() for _ in range(3))
    context = Context(tmp_path, cancelled=cancelled.is_set)
    transport = MemoryTransport()
    open_method = transport.open
    def opening(register):
        open_method(register)
        entered.set()
        assert release.wait(2)
    transport.open = opening
    monkeypatch.setattr(server_module, "LanTransport", lambda port: transport)
    instance = plugin.create_plugin()
    thread, finished, result = run_task(instance, context)
    try:
        assert entered.wait(1)
        with pytest.raises(RuntimeError, match="正在运行"):
            instance.serve(context, {})
        server = instance._server
        cancelled.set()
        release.set()
        assert finished.wait(1)
        thread.join(1)
        assert result["cancelled"] and transport.closed.is_set()
        assert not server._running and not server._threads
    finally:
        release.set()
        cancelled.set()
        thread.join(3)


def test_start_failure_releases_owned_transport_and_no_secret_output(
    tmp_path, monkeypatch
):
    context = Context(tmp_path, settings={"secret": "private-secret"})
    transport = MemoryTransport()
    def failing(register):
        register(transport.listeners[0])
        raise OSError("private-secret")
    transport.open = failing
    monkeypatch.setattr(server_module, "LanTransport", lambda port: transport)
    instance = plugin.create_plugin()
    result = instance.serve(context, {})
    assert result["status"] == "error" and transport.closed.is_set()
    assert "private-secret" not in repr(result) + repr(context.events)
    assert instance._server is None


@pytest.mark.parametrize("port,secret", [(True, ""), (0, []), (65536, "")])
def test_bad_settings_fail_before_socket(tmp_path, port, secret):
    context = Context(tmp_path, settings={"port": port, "secret": secret})
    with pytest.raises(ValueError):
        plugin.create_plugin().serve(context, {})
    socket.socket.assert_not_called()


@pytest.mark.parametrize("approved", [False, True])
def test_secret_sharing_opt_in_is_runtime_only_and_requires_native_warning(
    tmp_path, monkeypatch, approved
):
    cancelled = threading.Event()
    context = Context(tmp_path, cancelled=cancelled.is_set)
    context.handlers[("dialog@1", "confirm")] = lambda args, timeout: {
        "approved": approved
    }
    transport = MemoryTransport()
    def opening(register):
        assert "公共网络" in context.calls[0][2]["message"]
        assert instance._server.allow_secret_config is approved
        cancelled.set()
    transport.open = opening
    monkeypatch.setattr(server_module, "LanTransport", lambda port: transport)
    instance = plugin.create_plugin()
    with pytest.raises(TaskCancelled):
        instance.serve(context, {"allow_secret_config": True})
    assert "allow_secret_config" not in context.settings
    assert not any(call[0] == "config@1" for call in context.calls)
