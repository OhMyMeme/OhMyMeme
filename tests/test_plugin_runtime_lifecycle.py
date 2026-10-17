import base64
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.core.plugins.runtime import manager as runtime
from ohmymeme.core.plugins.runtime import protocol
from ohmymeme.core.plugins.runtime.channel import ChannelClosed, RpcError
from ohmymeme.core.plugins.runtime.worker import PluginWorker


def test_worker_rejects_runtime_api_mismatch(tmp_path, monkeypatch):
    # 元数据版本正确也不能掩盖实际工厂返回的不兼容 ABI。
    from ohmymeme.core.plugins.runtime import worker as worker_module

    monkeypatch.setattr(worker_module.sys, "path", list(worker_module.sys.path))
    monkeypatch.setattr(
        worker_module.importlib,
        "import_module",
        lambda _: SimpleNamespace(
            create_plugin=lambda: SimpleNamespace(
                provider_id="transport.lan", api_version=999
            )
        ),
    )
    plugin = PluginWorker("transport.lan", "token")
    with pytest.raises(RuntimeError, match="identity mismatch"):
        plugin._load_plugin(
            {
                "id": "transport.lan",
                "package_dir": str(tmp_path),
                "entry": "example:create_plugin",
            }
        )


# 构造无进程、无后台线程的 worker 与管理器
@pytest.fixture
def handles():
    worker = runtime.WorkerHandle("transport.lan", {}, "token")
    worker.channel = Mock()
    manager = runtime.PluginRuntimeManager.__new__(runtime.PluginRuntimeManager)
    manager._stop_worker = Mock()
    return manager, worker


# 成功心跳不得延长业务空闲时间
def test_heartbeat_does_not_refresh_activity(handles):
    manager, worker = handles
    worker.last_activity = 1
    manager._ping_worker(worker)
    assert worker.last_activity == 1
    assert manager._reap_idle(worker, runtime.IDLE_TTL + 2)
    manager._stop_worker.assert_called_once_with(worker, "idle", intentional=True)


# 活动操作或在途 RPC 即使无进度也不能被回收
@pytest.mark.parametrize("field", ["operations", "active_calls"])
def test_idle_protects_active_work(handles, field):
    manager, worker = handles
    worker.last_activity = 0
    setattr(worker, field, {"op": object()} if field == "operations" else 1)
    assert not manager._reap_idle(worker, runtime.IDLE_TTL + 1)
    manager._stop_worker.assert_not_called()


# 业务调用在执行期间计数，失败也更新活动时刻并释放
@pytest.mark.parametrize("failure", [False, True])
def test_business_call_lifetime(handles, failure):
    manager, worker = handles
    worker.last_activity = 0

    # 在 RPC 执行体内验证回收保护
    def call(*_args, **_kwargs):
        assert worker.active_calls == 1
        assert not manager._reap_idle(worker, runtime.IDLE_TTL + 1)
        if failure:
            raise ChannelClosed("gone")
        return {"ok": True}

    worker.channel.call.side_effect = call
    if failure:
        with pytest.raises(ChannelClosed):
            worker.call("plugin.query")
    else:
        assert worker.call("plugin.query") == {"ok": True}
    assert worker.active_calls == 0
    assert worker.last_activity > 0


# 三种长会话都持有 worker，关闭失败与重复关闭只释放一次
@pytest.mark.parametrize("kind", ["sync", "transport", "connection"])
@pytest.mark.parametrize("failure", [None, ChannelClosed("gone"), RuntimeError("bad")])
def test_session_idle_pin_and_idempotent_close(handles, kind, failure):
    manager, worker = handles
    if kind == "sync":
        session = runtime.RuntimeSyncSession(worker, "session")
    elif kind == "transport":
        session = runtime.RuntimeLanTransport(worker, "session", 1234, False)
    else:
        session = runtime.RuntimeLanConnection(worker, "session", "conn", ())
    worker.last_activity = 0
    assert worker.sessions == 1
    assert not manager._reap_idle(worker, runtime.IDLE_TTL + 1)
    worker.channel.call.side_effect = failure
    if type(failure) is RuntimeError:
        with pytest.raises(RuntimeError):
            session.close()
    else:
        session.close()
    session.close()
    assert worker.sessions == 0
    assert worker.channel.call.call_count == 1
    assert manager._reap_idle(worker, worker.last_activity + runtime.IDLE_TTL + 1)


# transport 关闭后尚未关闭的连接仍持有 worker
def test_connection_outlives_transport_pin(handles):
    manager, worker = handles
    transport = runtime.RuntimeLanTransport(worker, "s", 1234, False)
    connection = runtime.RuntimeLanConnection(worker, "s", "c", ())
    transport.close()
    worker.last_activity = 0
    assert worker.sessions == 1
    assert not manager._reap_idle(worker, runtime.IDLE_TTL + 1)
    connection.close()
    assert worker.sessions == 0


# 并发关闭只发送一次关闭请求，不重复释放引用
def test_concurrent_close_is_idempotent(handles):
    _, worker = handles
    session = runtime.RuntimeSyncSession(worker, "s")
    entered = threading.Event()
    release = threading.Event()

    # 暂停首个关闭请求，以便第二个关闭并发进入
    def close(*_args, **_kwargs):
        entered.set()
        assert release.wait(5)

    worker.channel.call.side_effect = close
    thread = threading.Thread(target=session.close)
    thread.start()
    try:
        assert entered.wait(5)
        session.close()
        assert worker.sessions == 1
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert worker.sessions == 0
    assert worker.channel.call.call_count == 1


# 超过旧 RPC 容量的 LAN 数据被分块且字节顺序不变
def test_lan_send_large_payload_fits_rpc_frames(handles):
    _, worker = handles
    connection = runtime.RuntimeLanConnection(worker, "s", "c", ())
    data = b"a" * (13 * 1024 * 1024)
    connection.send_bytes(data)
    chunks = []
    for call in worker.channel.call.call_args_list:
        method, params = call.args
        protocol.encode_frame(protocol.build_request(1, method, params))
        chunks.append(base64.b64decode(params["data"]))
    assert len(chunks) > 1
    assert b"".join(chunks) == data


# 两个并发发送的分块不得互相穿插
def test_lan_concurrent_sends_are_serialized(handles, monkeypatch):
    _, worker = handles
    monkeypatch.setattr(runtime, "LAN_CHUNK_BYTES", 4)
    connection = runtime.RuntimeLanConnection(worker, "s", "c", ())
    entered = threading.Event()
    release = threading.Event()
    attempting = threading.Event()
    chunks = []

    # 暂停第一条消息的首块
    def send(_method, params, **_kwargs):
        chunks.append(base64.b64decode(params["data"]))
        if len(chunks) == 1:
            entered.set()
            assert release.wait(5)

    # 在首条消息发送期间尝试发送第二条消息
    def second_send():
        attempting.set()
        connection.send_bytes(b"b" * 9)

    worker.channel.call.side_effect = send
    first = threading.Thread(target=connection.send_bytes, args=(b"a" * 9,))
    second = threading.Thread(target=second_send)
    first.start()
    try:
        assert entered.wait(5)
        second.start()
        assert attempting.wait(5)
    finally:
        release.set()
        first.join(5)
        if second.ident is not None:
            second.join(5)
    assert not first.is_alive() and not second.is_alive()
    assert b"".join(chunks) == b"a" * 9 + b"b" * 9


# 接收保留 ByteConnection 的短读契约，主机与 worker 双侧限量
def test_lan_receive_is_bounded_on_both_sides(handles):
    _, worker = handles
    connection = runtime.RuntimeLanConnection(worker, "s", "c", ())
    worker.channel.call.return_value = {"data": base64.b64encode(b"short").decode()}
    assert connection.receive_bytes(protocol.MAX_FRAME_BYTES * 2) == b"short"
    assert worker.channel.call.call_args.args[1]["size"] == runtime.LAN_CHUNK_BYTES
    plugin = PluginWorker("transport.lan", "token")
    backend = Mock()
    backend.receive_bytes.side_effect = lambda size: b"x" * size
    plugin._lan_sessions["s"] = {"connections": {"c": backend}}
    result = plugin._handle_lan_call(
        "lan.connection.receive",
        {
            "session_id": "s",
            "connection_id": "c",
            "size": protocol.MAX_FRAME_BYTES * 2,
        },
    )
    backend.receive_bytes.assert_called_once_with(runtime.LAN_CHUNK_BYTES)
    protocol.encode_frame(protocol.build_response(1, result))


# worker 失联、通道缺失与远端连接消失均投影为调用方可捕获的 OSError
@pytest.mark.parametrize("missing", [False, True])
@pytest.mark.parametrize("kind", ["sync", "transport", "connection"])
def test_closed_worker_becomes_oserror(handles, kind, missing):
    _, worker = handles
    if missing:
        worker.channel = None
    else:
        worker.channel.call.side_effect = ChannelClosed("eof")
    if kind == "sync":
        session = runtime.RuntimeSyncSession(worker, "s")
        call = lambda: session.call("connect")
    elif kind == "transport":
        session = runtime.RuntimeLanTransport(worker, "s", 1234, False)
        call = session.accept
    else:
        session = runtime.RuntimeLanConnection(worker, "s", "c", ())
        call = lambda: session.receive_bytes(10)
    with pytest.raises(OSError):
        call()
    session.close()
    assert worker.sessions == 0


# 旧会话未知错误同样保留 socket 调用方的异常边界
def test_lan_unknown_connection_becomes_oserror(handles):
    _, worker = handles
    worker.channel.call.side_effect = RpcError(
        protocol.ERROR_OPERATION_UNKNOWN, "unknown connection"
    )
    connection = runtime.RuntimeLanConnection(worker, "s", "c", ())
    with pytest.raises(OSError):
        connection.send_bytes(b"data")
