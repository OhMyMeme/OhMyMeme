import importlib
import socket
import threading
from unittest.mock import Mock, patch

import pytest

from ohmymeme.services.lan.server import LanServer


@pytest.fixture
def lifecycle_server(monkeypatch):
    # 生命周期用例只使用内存 transport，并隔离模块级 UI 状态。
    module = importlib.import_module("ohmymeme.services.lan.server")
    monkeypatch.setattr(module, "_lan_state", dict(module._lan_state, clients=[]))
    monkeypatch.setattr(module, "HAS_AESGCM", True)
    monkeypatch.setattr(socket, "socket", Mock(side_effect=AssertionError("network")))
    runtime = Mock()
    runtime.open_lan.return_value.port = 12345
    runtime.open_lan.return_value.pktinfo = False
    server = LanServer(plugin_runtime=runtime)
    server._spawn_thread = Mock()
    yield server
    server.stop()
    server._coordinator.shutdown(timeout=1)


@pytest.mark.parametrize("flag", ["_running", "_starting"])
def test_lifecycle_duplicate_start_never_opens_transport(lifecycle_server, flag):
    # 重复调用必须在触达 runtime 之前被实例锁拒绝。
    server = lifecycle_server
    setattr(server, flag, True)
    try:
        assert server.start(0, "") is False
        server._plugin_runtime.open_lan.assert_not_called()
    finally:
        setattr(server, flag, False)


def test_lifecycle_concurrent_start_has_one_owner(lifecycle_server):
    # 第一次 open 阻塞期间，第二个 start 不能创建另一会话。
    server = lifecycle_server
    entered, release = threading.Event(), threading.Event()
    transport = server._plugin_runtime.open_lan.return_value

    def open_transport(config):
        # 使用事件控制 runtime 返回，不触达真实 socket。
        entered.set()
        assert release.wait(1)
        return transport

    server._plugin_runtime.open_lan.side_effect = open_transport
    results = []
    thread = threading.Thread(target=lambda: results.append(server.start(0, "")))
    thread.start()
    try:
        assert entered.wait(1)
        assert server.start(0, "") is False
        assert server._plugin_runtime.open_lan.call_count == 1
    finally:
        release.set()
        thread.join(1)
    assert results == [True]


@pytest.mark.parametrize("closed", [False, True])
def test_lifecycle_coordinator_rejection_never_opens(lifecycle_server, closed):
    # 忙碌或关闭的协调器不得先创建 transport，也不能取消既有任务。
    from ohmymeme.core.domain import TaskKind

    server = lifecycle_server
    if closed:
        server._coordinator.shutdown(timeout=0)
    else:
        server._coordinator.start(
            TaskKind.LAN_SERVICE, lambda ctx: ctx.wait_cancelled()
        )
    assert server.start(0, "") is False
    server._plugin_runtime.open_lan.assert_not_called()
    if not closed:
        assert not server._coordinator.query(TaskKind.LAN_SERVICE).cancel_requested


@pytest.mark.parametrize("reason", ["busy", "closed"])
def test_lifecycle_coordinator_start_exception_never_opens(
    lifecycle_server, monkeypatch, reason
):
    # 接纳阶段抛出 busy/closed 时，runtime 尚未创建任何会话。
    from ohmymeme.app.operations import OperationBusyError, OperationClosedError

    server = lifecycle_server
    error = OperationBusyError("lan") if reason == "busy" else OperationClosedError()
    monkeypatch.setattr(server._coordinator, "start", Mock(side_effect=error))
    assert server.start(0, "") is False
    server._plugin_runtime.open_lan.assert_not_called()
    assert not server._starting


def test_lifecycle_timeout_does_not_cancel_foreign_operation(
    lifecycle_server, monkeypatch
):
    # query 与 start 之间已有其他会话胜出时，超时不能取消那个 operation。
    from ohmymeme.core.domain import TaskKind

    module = importlib.import_module("ohmymeme.services.lan.server")
    monkeypatch.setattr(module, "_LAN_START_TIMEOUT", 0)
    server = lifecycle_server
    coordinator = server._coordinator
    coordinator.start(TaskKind.LAN_SERVICE, lambda ctx: ctx.wait_cancelled())
    query = coordinator.query
    monkeypatch.setattr(coordinator, "query", Mock(return_value=None))
    assert server.start(0, "") is False
    assert not query(TaskKind.LAN_SERVICE).cancel_requested
    server._plugin_runtime.open_lan.assert_not_called()


@pytest.mark.parametrize("phase", ["open_lan", "open"])
def test_lifecycle_open_failure_releases_owned_transport(lifecycle_server, phase):
    # runtime 或 transport 初始化失败都必须解除 starting 占位。
    server = lifecycle_server
    transport = server._plugin_runtime.open_lan.return_value
    if phase == "open_lan":
        server._plugin_runtime.open_lan.side_effect = RuntimeError("worker gone")
    else:
        transport.open.side_effect = OSError("bind failed")
    assert server.start(0, "") is False
    assert not server._starting
    assert not server._running
    assert server.get_status()["status"] == "error"
    if phase == "open":
        transport.close.assert_called_once()


def test_lifecycle_timeout_closes_late_transport(lifecycle_server, monkeypatch):
    # 启动超时撤销令牌；晚返回的 transport 只能关闭、不能复活服务。
    from ohmymeme.core.domain import TaskKind

    module = importlib.import_module("ohmymeme.services.lan.server")
    monkeypatch.setattr(module, "_LAN_START_TIMEOUT", 0.02)
    server = lifecycle_server
    entered, release = threading.Event(), threading.Event()
    transport = server._plugin_runtime.open_lan.return_value

    def open_transport(config):
        # 阻塞 worker 返回直到 start 已经报告超时。
        entered.set()
        assert release.wait(1)
        return transport

    server._plugin_runtime.open_lan.side_effect = open_transport
    try:
        assert server.start(0, "") is False
        assert entered.is_set()
        assert server.get_status()["status"] == "error"
    finally:
        release.set()
        server._coordinator.wait(TaskKind.LAN_SERVICE, 1)
    transport.close.assert_called_once()
    assert not server._running
    assert server._transport is None
    server._spawn_thread.assert_not_called()


def test_lifecycle_stop_during_open_does_not_revive(lifecycle_server, monkeypatch):
    # 停止先于 open 返回时，本次 transport 关闭且不能恢复 running。
    from ohmymeme.core.domain import TaskKind

    module = importlib.import_module("ohmymeme.services.lan.server")
    monkeypatch.setattr(module, "_LAN_STOP_TIMEOUT", 0)
    server = lifecycle_server
    entered, release = threading.Event(), threading.Event()
    transport = server._plugin_runtime.open_lan.return_value

    def open_transport(config):
        # 暂停 runtime 返回，确保 stop 发生在启动过程中。
        entered.set()
        assert release.wait(1)
        return transport

    server._plugin_runtime.open_lan.side_effect = open_transport
    results = []
    thread = threading.Thread(target=lambda: results.append(server.start(0, "")))
    thread.start()
    try:
        assert entered.wait(1)
        server.stop()
    finally:
        release.set()
        thread.join(1)
        server._coordinator.wait(TaskKind.LAN_SERVICE, 1)
    assert results == [False]
    assert not server._running
    transport.close.assert_called_once()
    server._spawn_thread.assert_not_called()


@pytest.mark.parametrize(
    "loop,method", [("_udp_loop", "receive_discovery"), ("_tcp_loop", "accept")]
)
def test_lifecycle_listener_failure_drains_sessions(lifecycle_server, loop, method):
    # 监听失联取消 operation，关闭既有会话并退出 UI running 状态。
    from ohmymeme.core.domain import TaskKind

    server = lifecycle_server
    assert server.start(0, "") is True
    connection = Mock()
    wait = threading.Event()
    server._session_sockets.add(connection)
    server._session_waits.add(wait)
    transport = server._transport
    getattr(transport, method).side_effect = OSError("worker disconnected")
    getattr(server, loop)()
    snapshot = server._coordinator.wait(TaskKind.LAN_SERVICE, 1)
    assert snapshot.cancel_requested
    assert not server._running
    assert server.get_status()["status"] != "running"
    assert "worker disconnected" in server.get_status()["last_error"]
    connection.close.assert_called_once()
    transport.close.assert_called_once()
    assert wait.is_set()


def test_lifecycle_ip_query_rejects_disabled_and_missing(lifecycle_server):
    # 地址查询不允许禁用或缺失插件通过 ensure 启动 worker。
    server = lifecycle_server
    runtime = server._plugin_runtime
    server._enabled = frozenset()
    assert server.get_lan_ip() == "127.0.0.1"
    runtime.get_lan_ip.assert_not_called()
    runtime._resolve_spec.assert_not_called()
    server._enabled = None
    runtime._resolve_spec.side_effect = RuntimeError("plugin_missing")
    assert server.get_lan_ip() == "127.0.0.1"
    runtime.get_lan_ip.assert_not_called()
    runtime.ensure.assert_not_called()


def test_lifecycle_instance_confirmation_uses_exact_id(lifecycle_server):
    # 实例确认只更新指定 confirm_id；空值、未知值不能确认其他设备。
    server = lifecycle_server
    first = {"approved": False, "done": threading.Event()}
    second = {"approved": True, "done": threading.Event()}
    server._pending_confirms.update(first=first, second=second)
    server.confirm_device(True)
    server.confirm_device(True, "unknown")
    assert not first["done"].is_set()
    assert not second["done"].is_set()
    server.confirm_device(True, "first")
    assert first["approved"] and first["done"].is_set()
    assert not second["done"].is_set()
    server.confirm_device(False, "second")
    assert not second["approved"] and second["done"].is_set()


@pytest.mark.parametrize("port,secret,field", [(True, "", "port"), (0, [], "secret")])
def test_lan_config_rejected_before_network(port, secret, field):
    # Construction errors retain the public false sentinel, with an exact field.
    server = LanServer()
    with patch("socket.socket", side_effect=AssertionError("network")) as network:
        assert server.start(port, secret) is False
        assert field in server.get_status()["last_error"]
        network.assert_not_called()


def test_lan_missing_provider_does_not_bind():
    from ohmymeme.core.plugins.registry import PluginRegistry

    server = LanServer(registry=PluginRegistry((), {}, ()))
    with patch("socket.socket", side_effect=AssertionError("network")) as network:
        assert server.start(0, "") is False
        network.assert_not_called()


def test_close_wakes_blocked_byte_read():
    # Events observe entry into recv; closing must wake it without a timeout/sleep.
    module = importlib.import_module("ohmymeme_plugin_lan")
    left, right = socket.socketpair()
    entered, exited = threading.Event(), threading.Event()

    class Wire:
        def recv(self, size):
            entered.set()
            return left.recv(size)

        def shutdown(self, how):
            left.shutdown(how)

        def close(self):
            left.close()

    transport = module.ByteConnection(Wire())

    def read():
        try:
            transport.receive_bytes(1)
        except OSError:
            pass
        finally:
            exited.set()

    thread = threading.Thread(target=read)
    try:
        thread.start()
        assert entered.wait(1)
        transport.close()
        transport.close()
        assert exited.wait(1)
    finally:
        right.close()
        transport.close()
        thread.join(1)
    assert not thread.is_alive()


def test_invalid_approval_mapping_never_loads_provider():
    # Only a host callback or explicit headless None is a valid approval mapping.
    registry = Mock()
    server = LanServer(registry=registry)
    server._confirm_cb = "allow"
    with patch("socket.socket", side_effect=AssertionError("network")) as network:
        assert server.start(0, "") is False
        assert "approval" in server.get_status()["last_error"]
        registry.get.assert_not_called()
        network.assert_not_called()


def test_malformed_proof_is_rejected_without_crashing():
    # The byte provider cannot make an untyped proof bypass host HMAC validation.
    server = LanServer()
    server._secret = "fixture"
    messages = iter([{"t": "proof", "mac": []}] * 3)
    replies = []
    server._recv_plain = lambda conn: next(messages)
    server._send_plain = lambda conn, message: replies.append(message)
    assert server._handshake(None) is None
    assert [item["t"] for item in replies] == ["challenge", "no", "no", "no"]


def test_listener_registration_precedes_blocking_operations():
    # The actual package's listener setup calls the narrow host resource hook first.
    module = importlib.import_module("ohmymeme_plugin_lan")
    from ohmymeme.core.plugins.network_config import LanTransportConfig

    registered = []
    tcp, udp = Mock(), Mock()
    tcp.getsockname.return_value = ("127.0.0.1", 12345)
    tcp.bind.side_effect = lambda address: registered.index(tcp)
    udp.bind.side_effect = lambda address: registered.index(udp)
    with patch.object(module.socket, "socket", side_effect=[tcp, udp]):
        transport = module.create_plugin().create_transport(LanTransportConfig(port=0))
        try:
            transport.open(registered.append)
            assert registered == [tcp, udp]
            udp.bind.assert_called_once_with(("0.0.0.0", 12345))
        finally:
            transport.close()


def test_udp_recvmsg_and_sendmsg_fallback():
    # Unsupported ancillary I/O downgrades only transport, not the wire message.
    module = importlib.import_module("ohmymeme_plugin_lan")
    from ohmymeme.core.plugins.network_config import LanTransportConfig

    transport = module.create_plugin().create_transport(LanTransportConfig())
    wire = Mock()
    transport.udp = wire
    transport.pktinfo = True
    wire.recvmsg.side_effect = NotImplementedError
    wire.recvfrom.return_value = (b'{"t":"discover"}', ("127.0.0.1", 1))
    assert transport.receive_discovery() is None
    assert transport.receive_discovery() == (("127.0.0.1", 1), None)
    transport.pktinfo = True
    wire.sendmsg.side_effect = NotImplementedError
    with patch.object(module.socket, "IP_PKTINFO", 8, create=True):
        transport.send_discovery(b"reply", ("127.0.0.1", 1), ("ip", "127.0.0.1"))
    wire.sendto.assert_called_once_with(b"reply", ("127.0.0.1", 1))


def test_settings_bridge_does_not_coerce_invalid_saved_port(tmp_path):
    # Exercise the normal fixed UI entry, not just direct LanServer.start.
    from ohmymeme.app.container import Container
    from ohmymeme.presentation.desktop.window_manager import SettingsApi

    container = Container(tmp_path)
    try:
        container.config.set("lan_port", True)
        api = SettingsApi(container.create_webui(), container.settings)
        with patch(
            "socket.socket", side_effect=AssertionError("invalid config network")
        ) as network:
            result = api.lan_start()
        assert result["ok"] is False
        assert "lan_port" in result["status"]["last_error"]
        network.assert_not_called()
    finally:
        container.close()
        container.db.close()
