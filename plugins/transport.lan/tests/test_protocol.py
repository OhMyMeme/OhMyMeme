import builtins
import hashlib
import importlib.util
import json
import struct
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidTag
from lan_fixtures import Context, MemoryConnection
from ohmymeme_plugin_lan import protocol
from ohmymeme_plugin_lan.server import LanServer


def decode(frame, encrypted=False, key=b"k" * 32):
    # 内存 read_exact 保留截断错误，不访问 socket。
    data = bytearray(frame)
    def read(size):
        if len(data) < size:
            raise OSError("连接关闭")
        value = bytes(data[:size])
        del data[:size]
        return value
    return (
        protocol.decode_frame(read, key) if encrypted else
        protocol.decode_plain(read)
    )


def test_plain_oracle_and_protocol_constants():
    assert protocol.PROTOCOL_VERSION == 1
    assert protocol.MAX_FRAME == 64 * 1024 * 1024
    assert protocol.IV_LEN == 12 and protocol.TAG_LEN == 16
    frame = protocol.encode_plain({"t": "ok"})
    assert frame == b'\x00\x00\x00\x0b{"t": "ok"}'
    assert decode(frame) == {"t": "ok"}
    oracle = json.loads(
        Path(__file__).with_name("lan-v1-oracle.json").read_text(encoding="utf-8")
    )
    assert oracle["secret_handshake"] == ["challenge", "proof", "ok"]
    assert oracle["discovery_response_fields"] == [
        "t", "name", "os", "ver", "need_secret"
    ]


@pytest.mark.parametrize("encrypted,length", [
    (False, protocol.MAX_FRAME + 1), (True, protocol.MAX_FRAME + 1),
    (True, protocol.IV_LEN + protocol.TAG_LEN - 1),
])
def test_frame_boundaries_reject_before_body_read(encrypted, length):
    reads = []
    def read(size):
        reads.append(size)
        return struct.pack(">I", length)
    with pytest.raises(ValueError):
        if encrypted:
            protocol.decode_frame(read, b"k" * 32)
        else:
            protocol.decode_plain(read)
    assert reads == [4]


@pytest.mark.parametrize("encrypted", [False, True])
def test_truncated_frames(encrypted):
    frame = (
        protocol.encode_frame(b"k" * 32, {"cmd": "ping"}) if encrypted else
        protocol.encode_plain({"cmd": "ping"})
    )
    with pytest.raises(OSError, match="连接关闭"):
        decode(frame[:-2], encrypted)


def test_encrypted_roundtrip_and_tamper(monkeypatch):
    monkeypatch.setattr(protocol.os, "urandom", lambda size: b"i" * size)
    frame = bytearray(protocol.encode_frame(b"k" * 32, {"cmd": "ping"}))
    value, identity = decode(frame, True)
    assert value == {"cmd": "ping"}
    assert identity == hashlib.sha256(frame[4:]).digest()
    frame[-1] ^= 1
    with pytest.raises(InvalidTag):
        decode(frame, True)


def test_key_and_proof_match_independent_v1_client():
    with pytest.raises(ValueError):
        protocol.derive_key("")
    expected = hashlib.pbkdf2_hmac(
        "sha256", b"secret", b"ohmy-meme-lan", 100000, dklen=32
    )
    assert protocol.derive_key("secret") == expected
    import hmac
    assert protocol.proof("secret", "nonce") == hmac.new(
        b"secret", b"nonce", hashlib.sha256
    ).hexdigest()


@pytest.mark.parametrize("mode", ["empty", "good", "wrong", "malformed"])
def test_handshake_requires_secret_and_enforces_retry_limit(tmp_path, monkeypatch, mode):
    server = LanServer(Context(tmp_path), "0.1.0")
    server._secret = "" if mode == "empty" else "secret"
    monkeypatch.setattr(protocol.os, "urandom", lambda size: b"n" * size)
    nonce = (b"n" * 16).hex()
    reply = {"t": "proof", "mac": protocol.proof("secret", nonce)}
    if mode == "wrong":
        reply["mac"] = "0" * 64
    if mode == "malformed":
        reply["mac"] = []
    wire = MemoryConnection(protocol.encode_plain(reply) * 3)
    result = server._handshake(wire)
    responses = [decode(frame) for frame in wire.sent]
    if mode == "empty":
        assert responses == [] and result is None
    elif mode == "good":
        assert responses[0] == {"t": "challenge", "nonce": nonce}
        assert responses[1] == {"t": "ok"}
        assert result == protocol.derive_key("secret")
    else:
        assert result is None
        assert [item["t"] for item in responses] == ["challenge", "no", "no", "no"]


def test_replay_cache_scopes_capacity_direction_command_and_ttl():
    now = [100.0]
    cache = protocol.ReplayCache(2, 600, clock=lambda: now[0])
    assert not cache.check_and_record("a", "in", b"one", "push_file")
    assert not cache.check_and_record("b", "in", b"one", "push_file")
    assert not cache.check_and_record("a", "out", b"one", "push_file")
    assert len(cache) == 2
    assert not cache.check_and_record("a", "in", b"one", "push_file")
    now[0] = 200
    assert cache.check_and_record("a", "in", b"one", "push_file")
    now[0] = 801
    assert not cache.check_and_record("a", "in", b"one", "push_file")
    assert not cache.check_and_record("a", "in", b"one", "send_config")


def test_missing_crypto_is_fail_closed_without_socket(tmp_path, monkeypatch):
    original = builtins.__import__
    def no_crypto(name, *args, **kwargs):
        if name == "cryptography" or name.startswith("cryptography."):
            raise ModuleNotFoundError("fixture cryptography unavailable")
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", no_crypto)
    spec = importlib.util.spec_from_file_location("lan_crypto_probe", protocol.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.AESGCM is None
    chunks = iter([b"\0\0\0\x02", b"{}"])
    assert module.decode_plain(lambda size: next(chunks)) == {}
    for operation in ("encode", "decode"):
        with pytest.raises(RuntimeError, match="缺少 cryptography"):
            if operation == "encode":
                module.encode_frame(bytes(32), {})
            else:
                module.decode_frame(lambda size: pytest.fail("no read"), bytes(32))
    monkeypatch.setattr(protocol, "AESGCM", None)
    context = Context(tmp_path)
    context.settings["secret"] = "secret"
    with pytest.raises(RuntimeError, match="缺少 cryptography"):
        LanServer(context, "0.1.0").serve()


def test_serve_rejects_empty_secret_before_opening_transport(tmp_path):
    with pytest.raises(ValueError, match="invalid LAN settings"):
        LanServer(Context(tmp_path, settings={"secret": ""}), "0.1.0").serve()
