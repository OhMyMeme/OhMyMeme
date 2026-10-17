import socket
import struct
import threading
from unittest.mock import Mock

import pytest
from ohmymeme_plugin_lan import transport


@pytest.mark.parametrize("port", [True, -1, 65536, "17852", None])
def test_invalid_port_never_allocates_socket(port):
    with pytest.raises(ValueError, match="port"):
        transport.LanTransport(port)
    socket.socket.assert_not_called()


def test_listener_registration_precedes_bind_and_port_zero_is_preserved(monkeypatch):
    registered = []
    tcp, udp = Mock(), Mock()
    tcp.getsockname.return_value = ("0.0.0.0", 12345)
    tcp.bind.side_effect = lambda address: registered.index(tcp)
    udp.bind.side_effect = lambda address: registered.index(udp)
    monkeypatch.setattr(socket, "IP_PKTINFO", 8, raising=False)
    monkeypatch.setattr(socket, "socket", Mock(side_effect=[tcp, udp]))
    instance = transport.LanTransport(0)
    instance.open(registered.append)
    assert registered == [tcp, udp]
    tcp.bind.assert_called_once_with(("0.0.0.0", 0))
    udp.bind.assert_called_once_with(("0.0.0.0", 12345))
    assert instance.pktinfo and instance.port == 12345
    instance.close()
    assert tcp.close.called and udp.close.called


@pytest.mark.parametrize("phase", ["tcp", "udp", "pktinfo"])
def test_partial_open_failure_cleans_and_pktinfo_failure_degrades(monkeypatch, phase):
    tcp, udp = Mock(), Mock()
    tcp.getsockname.return_value = ("0.0.0.0", 12345)
    monkeypatch.setattr(socket, "IP_PKTINFO", 8, raising=False)
    monkeypatch.setattr(socket, "socket", Mock(side_effect=[tcp, udp]))
    if phase == "tcp":
        tcp.listen.side_effect = OSError("listen failed")
    elif phase == "udp":
        udp.bind.side_effect = OSError("bind failed")
    else:
        udp.setsockopt.side_effect = [None, OSError("pktinfo unavailable")]
    instance = transport.LanTransport()
    if phase != "pktinfo":
        with pytest.raises(OSError):
            instance.open(lambda sock: None)
        assert tcp.close.called
        if phase == "udp":
            assert udp.close.called
    else:
        instance.open(lambda sock: None)
        assert not instance.pktinfo
        instance.close()


@pytest.mark.parametrize("platform,layout,expected", [
    ("linux", struct.pack("i4s4s", 1, b"\xc0\xa8\x01\x05", b"\xff" * 4),
     ("ip", "192.168.1.5")),
    ("win32", struct.pack("4sI", b"\xff" * 4, 7), ("ifindex", 7)),
    ("win32", struct.pack("4sI", b"\xff" * 4, 0), None),
    ("linux", b"\0", None),
])
def test_pktinfo_linux_windows_zero_and_short(monkeypatch, platform, layout, expected):
    monkeypatch.setattr(socket, "IP_PKTINFO", 8, raising=False)
    monkeypatch.setattr(transport.sys, "platform", platform)
    instance = transport.LanTransport()
    assert instance._extract_pktinfo_src([(socket.IPPROTO_IP, 8, layout)]) == expected
    assert instance._extract_pktinfo_src([(socket.SOL_SOCKET, 1, bytes(4))]) is None


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_sendmsg_source_interface_pinning(monkeypatch, platform):
    monkeypatch.setattr(socket, "IP_PKTINFO", 8, raising=False)
    monkeypatch.setattr(transport.sys, "platform", platform)
    instance = transport.LanTransport()
    wire = Mock()
    instance.udp, instance.pktinfo = wire, True
    instance._win_ifindex_source_ip = lambda index, peer: "10.0.0.5"
    source = ("ifindex", 7) if platform == "win32" else ("ip", "192.168.1.5")
    instance.send_discovery(b"reply", ("192.168.0.1", 12345), source)
    wire.sendto.assert_not_called()
    args = wire.sendmsg.call_args.args
    assert args[3] == ("192.168.0.1", 12345)
    level, kind, raw = args[1][0]
    assert (level, kind) == (socket.IPPROTO_IP, 8)
    if platform == "win32":
        ip, index = struct.unpack("4sI", raw)
        assert socket.inet_ntoa(ip) == "10.0.0.5" and index == 7
    else:
        _, source_ip, _ = struct.unpack("i4s4s", raw)
        assert socket.inet_ntoa(source_ip) == "192.168.1.5"


@pytest.mark.parametrize("failure", [False, True])
def test_windows_unicast_probe_byte_order_and_close(monkeypatch, failure):
    wire = Mock()
    wire.getsockname.return_value = ("10.0.0.5", 0)
    if failure:
        wire.setsockopt.side_effect = OSError("missing interface")
    monkeypatch.setattr(socket, "socket", Mock(return_value=wire))
    instance = transport.LanTransport()
    result = instance._win_ifindex_source_ip(7, ("192.168.0.1", 12345))
    assert result == (None if failure else "10.0.0.5")
    wire.setsockopt.assert_called_once_with(
        socket.IPPROTO_IP, getattr(socket, "IP_UNICAST_IF", 31), struct.pack("!I", 7)
    )
    assert wire.close.called
    if not failure:
        wire.connect.assert_called_once_with(("192.168.0.1", 12345))


def test_recvmsg_sendmsg_fallback_preserves_discovery(monkeypatch):
    monkeypatch.setattr(socket, "IP_PKTINFO", 8, raising=False)
    instance = transport.LanTransport()
    wire = Mock()
    instance.udp, instance.pktinfo = wire, True
    wire.recvmsg.side_effect = NotImplementedError
    wire.recvfrom.return_value = (b'{"t":"discover"}', ("127.0.0.1", 1))
    assert instance.receive_discovery() is None
    assert instance.receive_discovery() == (("127.0.0.1", 1), None)
    instance.pktinfo = True
    wire.sendmsg.side_effect = NotImplementedError
    instance.send_discovery(b"reply", ("127.0.0.1", 1), ("ip", "127.0.0.1"))
    wire.sendto.assert_called_once_with(b"reply", ("127.0.0.1", 1))


@pytest.mark.parametrize("message", [b"invalid", b"[]", b"null", b'{"t":"other"}'])
def test_invalid_discovery_ignored(message):
    instance = transport.LanTransport()
    instance.udp = Mock()
    instance.udp.recvfrom.return_value = (message, ("127.0.0.1", 1))
    assert instance.receive_discovery() is None


def test_accept_wraps_connection_and_close_is_idempotent():
    instance = transport.LanTransport()
    wire = Mock()
    instance.tcp = Mock()
    instance.tcp.accept.return_value = (wire, ("127.0.0.1", 123))
    connection, address = instance.accept()
    assert isinstance(connection, transport.ByteConnection)
    assert address == ("127.0.0.1", 123)
    connection.close()
    connection.close()
    wire.shutdown.assert_called_once_with(socket.SHUT_RDWR)
    wire.close.assert_called_once()


def test_close_wakes_blocked_read_without_socket():
    entered, released, exited = (threading.Event() for _ in range(3))
    class Wire:
        def recv(self, size):
            entered.set()
            assert released.wait(1)
            return b""

        def shutdown(self, how):
            released.set()

        def close(self):
            released.set()
    connection = transport.ByteConnection(Wire())
    def read():
        try:
            connection.receive_bytes(1)
        finally:
            exited.set()
    thread = threading.Thread(target=read)
    thread.start()
    assert entered.wait(1)
    connection.close()
    assert exited.wait(1)
    thread.join(1)
    assert not thread.is_alive()


def test_ip_route_probe_is_mocked_and_closed(monkeypatch):
    wire = Mock()
    manager = Mock()
    manager.__enter__ = Mock(return_value=wire)
    manager.__exit__ = Mock()
    wire.getsockname.return_value = ("10.0.0.6", 0)
    monkeypatch.setattr(socket, "socket", Mock(return_value=manager))
    assert transport.get_lan_ip() == "10.0.0.6"
    wire.connect.assert_called_once_with(("8.8.8.8", 80))
    manager.__exit__.assert_called_once()


def test_ip_probe_failure_returns_loopback(monkeypatch):
    monkeypatch.setattr(socket, "socket", Mock(side_effect=OSError("offline")))
    assert transport.get_lan_ip() == "127.0.0.1"
