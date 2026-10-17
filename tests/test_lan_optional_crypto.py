import builtins
import importlib
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


# 在当前进程中阻断可选 crypto 导入，避免依赖隔离子进程。
def _load_without_crypto(monkeypatch, filename):
    importlib.import_module("ohmymeme.services.lan")
    original = builtins.__import__

    def import_without_crypto(name, *args, **kwargs):
        if name == "cryptography" or name.startswith("cryptography."):
            raise ModuleNotFoundError(
                "cryptography is unavailable", name="cryptography"
            )
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_without_crypto)
    name = f"_ohmymeme_optional_crypto_{filename}"
    path = ROOT / "src/ohmymeme/services/lan" / f"{filename}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


# 协议模块缺少 crypto 时仍可导入并处理原有明文帧。
def test_protocol_import_without_crypto(monkeypatch):
    protocol = _load_without_crypto(monkeypatch, "protocol")
    assert protocol.AESGCM is None
    frame = protocol.encode_plain({"ping": True})
    chunks = iter((frame[:4], frame[4:]))
    assert protocol.decode_plain(lambda size: next(chunks)) == {"ping": True}


# 加密帧缺少 crypto 时必须明确拒绝，且不读取连接。
@pytest.mark.parametrize("method", ["encode_frame", "decode_frame"])
def test_encrypted_frames_require_crypto(monkeypatch, method):
    protocol = _load_without_crypto(monkeypatch, "protocol")
    with pytest.raises(RuntimeError, match="LAN 已禁用：缺少 cryptography"):
        if method == "encode_frame":
            protocol.encode_frame(b"0" * 32, {})
        else:
            protocol.decode_frame(lambda size: pytest.fail("must not read"), b"0" * 32)


# 服务模块缺少 crypto 仍能导入，启动门控在创建任何 socket 前拒绝 LAN。
def test_server_import_without_crypto_disables_lan(monkeypatch):
    server = _load_without_crypto(monkeypatch, "server")
    monkeypatch.setattr(server, "_lan_state", dict(server._lan_state))
    assert server.HAS_AESGCM is False
    monkeypatch.setattr(
        server.socket,
        "socket",
        lambda *args, **kwargs: pytest.fail("must not open socket"),
    )
    instance = server.LanServer(registry=object(), coordinator=object())
    assert instance.start(12345, "test-secret") is False
    assert "缺少 cryptography" in server._lan_state["last_error"]
