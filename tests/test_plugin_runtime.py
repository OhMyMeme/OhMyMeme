"""隔离扩展共用的纯 JSON 帧传输单元。"""

import io

import pytest

from ohmymeme.adapters.plugins.runtime import protocol


def test_frame_round_trip():
    # 帧编码保留通用 JSON 内容和 Unicode。
    payload = {"jsonrpc": "2.0", "id": 1, "result": {"text": "中文"}}
    assert protocol.read_frame(io.BytesIO(protocol.encode_frame(payload))) == payload


def test_frame_eof():
    # 正常流结束不合成协议内容。
    assert protocol.read_frame(io.BytesIO(b"")) is None


def test_frame_bad_header():
    # 无效长度仍由共用传输层拒绝。
    with pytest.raises(protocol.ProtocolError):
        protocol.read_frame(io.BytesIO(b"Content-Length: x\r\n\r\n{}"))
