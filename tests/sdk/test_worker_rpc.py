import io
import sys
import threading
from pathlib import Path

import pytest

SDK = Path(__file__).resolve().parents[2] / "packages" / "plugin-sdk" / "src"
sys.path.insert(0, str(SDK))

from ohmymeme_plugin_sdk.rpc import (  # noqa: E402
    ChannelClosed,
    RpcChannel,
    RpcError,
    encode_frame,
    read_frame,
)


# 普通字节流允许分段读取，协议保持与宿主一致。
def test_worker_frame_round_trip_and_partial_reads():
    class Partial(io.BytesIO):
        # 模拟管道短读。
        def read(self, size=-1):
            return super().read(min(size, 2))

    value = {"jsonrpc": "2.0", "id": 1, "result": {"text": "中文"}}
    assert read_frame(Partial(encode_frame(value))) == value
    assert read_frame(io.BytesIO()) is None


@pytest.mark.parametrize("data", [
    b"Content-Length: -1\r\n\r\n",
    b"Content-Length: 999999999\r\n\r\n",
    b"X: 2\r\n\r\n{}",
    b"Content-Length: 2\r\n\r\n[",
    b"Content-Length: 2\r\n\r\n{}",
    b"X" * 300 + b"\n",
])
# 错误帧在边界拒绝，不交给插件。
def test_worker_invalid_frames(data):
    with pytest.raises(RpcError):
        read_frame(io.BytesIO(data))


# 关闭唤醒等待槽且不启动任何子进程。
def test_worker_channel_close_wakes_pending_call(monkeypatch):
    channel = RpcChannel(io.BytesIO(), io.BytesIO())
    sent = threading.Event()
    monkeypatch.setattr(channel, "_send", lambda _message: sent.set())
    outcomes = []

    # 捕获等待线程的关闭异常。
    def invoke():
        try:
            channel.call("action.invoke", timeout=2)
        except ChannelClosed as error:
            outcomes.append(error.code)

    thread = threading.Thread(target=invoke)
    thread.start()
    assert sent.wait(1)
    channel.close("test close")
    thread.join(2)
    assert not thread.is_alive()
    assert outcomes == ["channel_closed"]
    with pytest.raises(ChannelClosed):
        channel.call("task.cancel")


# 请求异常不把插件 traceback 或秘密写回协议。
def test_worker_channel_error_is_generic():
    writer = io.BytesIO()

    # 模拟包含秘密的业务异常。
    def fail(_method, _params):
        raise RuntimeError("operation-secret")

    channel = RpcChannel(io.BytesIO(), writer, on_request=fail)
    channel._handle({"jsonrpc": "2.0", "id": 1, "method": "action.invoke"})
    response = read_frame(io.BytesIO(writer.getvalue()))
    channel.close()
    assert response["error"]["code"] == -32603
    assert b"operation-secret" not in writer.getvalue()
