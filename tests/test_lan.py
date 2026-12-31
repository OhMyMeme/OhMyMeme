"""局域网互联测试 - pytest风格（回环 socket）"""

import hashlib
import hmac
import json
import os
import socket
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["OHMYMEME_TEST"] = "1"

import pytest

import src.config as config_module
import src.database as database
import src.lan as lan
from src.config import Config
from src.database import MemeDB

TEST_PORT = 17990
_IV_LEN = 12

# 1x1 透明 PNG（合法图片，PIL 可解码，宽高 1x1）
TINY_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c626001000000ffff03000006000557bfabd40000000049"
    "454e44ae426082"
)


def _valid_png(w=1, h=1):
    """构造合法小 PNG 字节"""
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (w, h), (255, 0, 0)).save(buf, "PNG")
    return buf.getvalue()


# --- 协议客户端辅助 ---


def _recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("closed")
        buf += chunk
    return buf


def _recv_plain(sock):
    (ln,) = struct.unpack(">I", _recv_exact(sock, 4))
    return json.loads(_recv_exact(sock, ln).decode("utf-8"))


def _send_plain(sock, obj):
    data = json.dumps(obj).encode("utf-8")
    sock.sendall(struct.pack(">I", len(data)) + data)


def _derive_client_key(secret):
    if not secret:
        return b"\x00" * 32
    return hashlib.pbkdf2_hmac(
        "sha256", secret.encode(), b"ohmy-meme-lan", 100000, dklen=32
    )


def _recv_frame(sock, key):
    (ln,) = struct.unpack(">I", _recv_exact(sock, 4))
    body = _recv_exact(sock, ln)
    iv, ct = body[:_IV_LEN], body[_IV_LEN:]
    plain = lan.AESGCM(key).decrypt(iv, ct, None)
    return json.loads(plain.decode("utf-8"))


def _send_frame(sock, key, obj):
    from os import urandom

    plain = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    iv = urandom(_IV_LEN)
    ct = lan.AESGCM(key).encrypt(iv, plain, None)
    sock.sendall(struct.pack(">I", _IV_LEN + len(ct)) + iv + ct)


def _handshake(sock, secret):
    """作为客户端完成握手，返回会话密钥"""
    msg = _recv_plain(sock)
    assert msg["t"] == "challenge"
    mac = hmac.new(secret.encode(), msg["nonce"].encode(), hashlib.sha256).hexdigest()
    _send_plain(sock, {"t": "proof", "mac": mac})
    assert _recv_plain(sock)["t"] == "ok"
    return _derive_client_key(secret)


def _connect(port=TEST_PORT):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(5)
    sock.connect(("127.0.0.1", port))
    return sock


@pytest.fixture()
def lan_env(tmp_path, monkeypatch):
    """隔离 config/db/cache 并启动 lan 服务"""
    cfg = Config(tmp_path / "config.json")
    cfg.set("cache_dir", str(tmp_path / "cache"))
    cfg.set("lan_port", TEST_PORT)
    db = MemeDB(tmp_path / "test.db")

    # data_dir 是属性，每次读取都调用 _get_data_dir()；不 patch 会指向真实
    # LOCALAPPDATA，manifest.build()（如 pull_manifest）会覆盖真实 meme-index.json
    monkeypatch.setattr(config_module, "_get_data_dir", lambda: tmp_path / "data")

    old_cfg = config_module._config
    old_db = database._db
    old_cb = lan.set_confirm_callback(None)
    config_module._config = cfg
    database._db = db

    lan.stop()
    lan.set_allow_secret_config(False)
    _reset_transfer_state()
    assert lan.start(TEST_PORT, "test-secret")
    yield cfg, db, tmp_path

    lan.stop()
    lan.set_confirm_callback(old_cb)
    lan.set_allow_secret_config(False)
    _reset_transfer_state()
    config_module._config = old_cfg
    database._db = old_db


def _reset_transfer_state():
    """清空传输进度状态（隔离测试间污染）"""
    with lan._transfer_lock:
        lan._transfer_state.update(
            active=False,
            direction="",
            current_file="",
            files_done=0,
            files_total=0,
            bytes_done=0,
            bytes_total=0,
            start_time=0.0,
            updated=0.0,
        )


# --- 测试 ---


def test_record_device_dedup_by_ip(lan_env):
    """互联设备列表：按 IP 去重、更新名称/系统与最近配对时间，持久化可重读"""
    cfg, db, tmp = lan_env
    lan.record_device(
        "192.168.1.20",
        {"name": "Pixel 8", "model": "Pixel 8", "os": "Android 15", "ver": "0.6.0"},
    )
    lan.record_device(
        "192.168.1.20",
        {
            "name": "Pixel 8 Pro",
            "model": "Pixel 8 Pro",
            "os": "Android 15",
            "ver": "0.6.1",
        },
    )
    devices = lan.load_devices()
    assert len(devices) == 1
    assert devices[0]["ip"] == "192.168.1.20"
    assert devices[0]["name"] == "Pixel 8 Pro"
    assert devices[0]["ver"] == "0.6.1"
    assert devices[0]["last_seen"] > 0
    # 文件落在隔离后的 data_dir，下次启动仍可读到
    assert (tmp / "data" / "lan_devices.json").is_file()


def test_devices_snapshot_marks_online(lan_env):
    """设备列表按当前连接标记在线；get_status 一并下发"""
    cfg, db, tmp = lan_env
    lan.record_device("10.0.0.5", {"name": "Phone", "os": "Android 14", "ver": "0.6.0"})
    lan.record_device(
        "10.0.0.6", {"name": "Tablet", "os": "Android 14", "ver": "0.6.0"}
    )
    with lan._lan_lock:
        lan._lan_state["clients"] = [{"addr": "10.0.0.5:41000", "connected_at": 1}]
    devices = {d["ip"]: d for d in lan.get_status()["devices"]}
    assert devices["10.0.0.5"]["online"] is True
    assert devices["10.0.0.6"]["online"] is False
    # 清理，避免影响后续“已连接设备”断言
    with lan._lan_lock:
        lan._lan_state["clients"] = []


def test_record_device_ignores_empty_ip(lan_env):
    """缺少对端地址时不写入列表"""
    cfg, db, tmp = lan_env
    lan.record_device("", {"name": "Ghost"})
    assert lan.load_devices() == []


def test_udp_discovery(lan_env):
    cfg, db, tmp = lan_env
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.settimeout(5)
    udp.sendto(b'{"t":"discover"}', ("127.0.0.1", TEST_PORT))
    data, _ = udp.recvfrom(2048)
    udp.close()
    reply = json.loads(data.decode("utf-8"))
    assert reply["t"] == "hello"
    assert reply["need_secret"] is True
    assert reply["ver"]


def test_pktinfo_extract_linux_layout(monkeypatch):
    """Linux in_pktinfo 布局 (ifindex, spec_dst, addr) 解析"""
    monkeypatch.setattr(lan.socket, "IP_PKTINFO", 8, raising=False)
    monkeypatch.setattr(lan.sys, "platform", "linux")
    srv = lan.LanServer()
    cdata = struct.pack(
        "i4s4s",
        1,
        socket.inet_aton("192.168.1.5"),
        socket.inet_aton("255.255.255.255"),
    )
    anc = [(socket.IPPROTO_IP, getattr(socket, "IP_PKTINFO", 8), cdata)]
    assert srv._extract_pktinfo_src(anc) == ("ip", "192.168.1.5")


def test_pktinfo_extract_windows_layout(monkeypatch):
    """Windows in_pktinfo 仅 8 字节 (ipi_addr, ipi_ifindex)，返回接口索引"""
    monkeypatch.setattr(lan.socket, "IP_PKTINFO", 8, raising=False)
    monkeypatch.setattr(lan.sys, "platform", "win32")
    srv = lan.LanServer()
    cdata = struct.pack("4sI", socket.inet_aton("255.255.255.255"), 7)
    anc = [(socket.IPPROTO_IP, getattr(socket, "IP_PKTINFO", 8), cdata)]
    assert srv._extract_pktinfo_src(anc) == ("ifindex", 7)


def test_pktinfo_extract_windows_zero_ifindex(monkeypatch):
    """Windows 接口索引为 0（不可用）时返回 None"""
    monkeypatch.setattr(lan.socket, "IP_PKTINFO", 8, raising=False)
    monkeypatch.setattr(lan.sys, "platform", "win32")
    srv = lan.LanServer()
    cdata = struct.pack("4sI", socket.inet_aton("255.255.255.255"), 0)
    anc = [(socket.IPPROTO_IP, getattr(socket, "IP_PKTINFO", 8), cdata)]
    assert srv._extract_pktinfo_src(anc) is None


@pytest.mark.skipif(
    not hasattr(socket, "IP_PKTINFO") or not hasattr(socket.socket, "recvmsg"),
    reason="平台不支持 IP_PKTINFO 或 recvmsg（pktinfo 源地址钉定依赖 recvmsg）",
)
def test_udp_reply_pins_source_interface(lan_env):
    """回包源 IP 钉在广播到达的接口上（虚拟网卡环境发现可达）"""
    cfg, db, tmp = lan_env
    srv = lan._server
    assert srv is not None and srv._udp_pktinfo
    cli = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    cli.settimeout(5)
    cli.sendto(b'{"t":"discover"}', ("127.0.0.1", TEST_PORT))
    data, src = cli.recvfrom(2048)
    cli.close()
    assert json.loads(data.decode("utf-8"))["t"] == "hello"
    assert src[0] == "127.0.0.1"


def test_pktinfo_extract_ignores_other_cmsg(monkeypatch):
    """非 IP_PKTINFO 控制消息被忽略并返回 None"""
    monkeypatch.setattr(lan.socket, "IP_PKTINFO", 8, raising=False)
    srv = lan.LanServer()
    anc = [
        (socket.SOL_SOCKET, socket.SO_REUSEADDR, b"\x00\x00\x00\x00"),
        (socket.IPPROTO_TCP, socket.IP_TTL, b"\x00" * 4),
    ]
    assert srv._extract_pktinfo_src(anc) is None


def test_pktinfo_extract_short_cdata(monkeypatch):
    """cdata 过短时解析失败返回 None 而非抛异常"""
    monkeypatch.setattr(lan.socket, "IP_PKTINFO", 8, raising=False)
    srv = lan.LanServer()
    anc = [(socket.IPPROTO_IP, 8, b"\x00")]
    assert srv._extract_pktinfo_src(anc) is None


class _FakeUdpSock:
    """记录 sendmsg/sendto 调用的假 UDP socket"""

    def __init__(self):
        self.sendmsg_calls = []
        self.sendto_calls = []

    def sendmsg(self, buffers, ancdata, flags=0, address=None):
        self.sendmsg_calls.append(
            {"buffers": buffers, "ancdata": ancdata, "address": address}
        )

    def sendto(self, data, address=None):
        self.sendto_calls.append({"data": data, "address": address})


def test_send_udp_reply_uses_sendmsg_with_pktinfo(monkeypatch):
    """Linux 路径 sendmsg 的 ancdata 携带 IP_PKTINFO（源地址 = 接收接口）"""
    monkeypatch.setattr(lan.socket, "IP_PKTINFO", 8, raising=False)
    srv = lan.LanServer()
    sock = _FakeUdpSock()
    srv._udp_sock = sock
    srv._udp_pktinfo = True
    srv._send_udp_reply(b'{"t":"hello"}', ("192.168.0.1", 12345), ("ip", "192.168.1.5"))
    assert not sock.sendto_calls
    assert len(sock.sendmsg_calls) == 1
    call = sock.sendmsg_calls[0]
    assert call["address"] == ("192.168.0.1", 12345)
    level, ctype, cdata = call["ancdata"][0]
    assert level == socket.IPPROTO_IP and ctype == 8
    _, spec_dst, _ = struct.unpack("i4s4s", cdata)
    assert socket.inet_ntoa(spec_dst) == "192.168.1.5"


def test_send_udp_reply_windows_sendmsg_pins_ifindex(monkeypatch):
    """Windows 路径 sendmsg 的 ancdata 源地址填 ipi_addr、接口填 ipi_ifindex"""
    monkeypatch.setattr(lan.socket, "IP_PKTINFO", 8, raising=False)
    monkeypatch.setattr(lan.sys, "platform", "win32")
    srv = lan.LanServer()
    sock = _FakeUdpSock()
    srv._udp_sock = sock
    srv._udp_pktinfo = True
    monkeypatch.setattr(srv, "_win_ifindex_source_ip", lambda ifindex, peer: "10.0.0.5")
    srv._send_udp_reply(b'{"t":"hello"}', ("192.168.0.1", 12345), ("ifindex", 7))
    assert not sock.sendto_calls
    assert len(sock.sendmsg_calls) == 1
    level, ctype, cdata = sock.sendmsg_calls[0]["ancdata"][0]
    assert level == socket.IPPROTO_IP and ctype == 8
    ipi_addr, ipi_ifindex = struct.unpack("4sI", cdata)
    assert socket.inet_ntoa(ipi_addr) == "10.0.0.5"
    assert ipi_ifindex == 7


def test_win_ifindex_source_ip_sets_unicast_if(monkeypatch):
    """Windows 反查接口 IP：用 IP_UNICAST_IF（网络字节序）钉接口并 connect"""
    monkeypatch.setattr(lan.sys, "platform", "win32")
    captured = {}

    class _FakeProbeSock:
        def setsockopt(self, level, optname, value):
            captured["opt"] = (level, optname, value)

        def connect(self, addr):
            captured["addr"] = addr

        def getsockname(self):
            return ("10.0.0.5", 0)

        def close(self):
            pass

    monkeypatch.setattr(lan.socket, "socket", lambda *a, **k: _FakeProbeSock())
    srv = lan.LanServer()
    assert srv._win_ifindex_source_ip(7, ("192.168.0.1", 12345)) == "10.0.0.5"
    level, optname, value = captured["opt"]
    assert level == socket.IPPROTO_IP
    assert optname == getattr(socket, "IP_UNICAST_IF", 31)
    assert value == struct.pack("!I", 7)
    assert captured["addr"] == ("192.168.0.1", 12345)


def test_win_ifindex_source_ip_oserror(monkeypatch):
    """Windows 反查失败（OSError）时返回 None"""
    monkeypatch.setattr(lan.sys, "platform", "win32")

    class _FakeProbeSock:
        def setsockopt(self, level, optname, value):
            raise OSError("no such interface")

        def connect(self, addr):
            pass

        def getsockname(self):
            return ("10.0.0.5", 0)

        def close(self):
            pass

    monkeypatch.setattr(lan.socket, "socket", lambda *a, **k: _FakeProbeSock())
    srv = lan.LanServer()
    assert srv._win_ifindex_source_ip(7, ("192.168.0.1", 12345)) is None


def test_handshake_success(lan_env):
    sock = _connect()
    key = _handshake(sock, "test-secret")
    _send_frame(sock, key, {"cmd": "ping"})
    assert _recv_frame(sock, key)["ok"] is True
    sock.close()


def test_handshake_wrong_secret(lan_env):
    sock = _connect()
    msg = _recv_plain(sock)
    bad = hmac.new(b"wrong", msg["nonce"].encode(), hashlib.sha256).hexdigest()
    _send_plain(sock, {"t": "proof", "mac": bad})
    assert _recv_plain(sock)["t"] == "no"
    sock.close()


def test_handshake_retry_limit(lan_env):
    sock = _connect()
    challenge = _recv_plain(sock)
    assert challenge["t"] == "challenge"
    for _ in range(3):
        bad = hmac.new(b"x", challenge["nonce"].encode(), hashlib.sha256).hexdigest()
        _send_plain(sock, {"t": "proof", "mac": bad})
        assert _recv_plain(sock)["t"] == "no"
    sock.settimeout(2)
    closed = False
    try:
        while True:
            data = sock.recv(1)
            if not data:
                closed = True
                break
    except (ConnectionError, socket.timeout, OSError):
        closed = True
    assert closed
    sock.close()


def test_pull_manifest(lan_env):
    cfg, db, tmp = lan_env
    sock = _connect()
    key = _handshake(sock, "test-secret")
    _send_frame(sock, key, {"cmd": "pull_manifest"})
    resp = _recv_frame(sock, key)
    assert resp["ok"] is True
    assert "manifest" in resp
    assert isinstance(resp["manifest"].get("memes"), list)
    sock.close()


def test_push_pull_file(lan_env):
    cfg, db, tmp = lan_env
    import base64

    sock = _connect()
    key = _handshake(sock, "test-secret")
    png = _valid_png()
    png_b64 = base64.b64encode(png).decode()
    sha256 = hashlib.sha256(png).hexdigest()
    _send_frame(
        sock,
        key,
        {"cmd": "push_file", "filename": "test.png", "data": png_b64, "sha256": sha256},
    )
    resp = _recv_frame(sock, key)
    assert resp["ok"] is True

    sock2 = _connect()
    key2 = _handshake(sock2, "test-secret")
    _send_frame(sock2, key2, {"cmd": "pull_file", "filename": resp["filename"]})
    resp2 = _recv_frame(sock2, key2)
    assert resp2["ok"] is True

    assert base64.b64decode(resp2["data"]) == png
    sock.close()
    sock2.close()


def test_push_file_bad_hash(lan_env):
    cfg, db, tmp = lan_env
    import base64

    sock = _connect()
    key = _handshake(sock, "test-secret")
    png = _valid_png()
    _send_frame(
        sock,
        key,
        {
            "cmd": "push_file",
            "filename": "test.png",
            "data": base64.b64encode(png).decode(),
            "sha256": "0" * 64,
        },
    )
    resp = _recv_frame(sock, key)
    assert resp["ok"] is False
    assert "哈希" in resp["error"]
    assert not list((cfg.cache_dir).iterdir())
    sock.close()


def test_push_file_non_image(lan_env):
    """非图片字节不得落盘（杜绝孤儿文件）"""
    cfg, db, tmp = lan_env
    import base64

    sock = _connect()
    key = _handshake(sock, "test-secret")
    junk = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100  # 只有 PNG 魔数，无有效图像数据
    _send_frame(
        sock,
        key,
        {
            "cmd": "push_file",
            "filename": "fake.png",
            "data": base64.b64encode(junk).decode(),
        },
    )
    resp = _recv_frame(sock, key)
    assert resp["ok"] is False
    assert not list((cfg.cache_dir).iterdir())
    assert not db.search("", 0)
    sock.close()


def test_push_file_oversize(lan_env):
    """超过大小上限的文件被拒绝且不落盘（帧上限会先于该检查生效，故直接测处理器）"""
    cfg, db, tmp = lan_env
    import base64

    server = lan.LanServer()
    big = b"\x00" * (lan.MAX_FILE_SIZE + 1)
    resp = server._cmd_push_file(
        {"filename": "big.png", "data": base64.b64encode(big).decode()}
    )
    assert resp["ok"] is False
    assert not list((cfg.cache_dir).iterdir())


def test_push_file_bad_filename(lan_env):
    cfg, db, tmp = lan_env
    import base64

    sock = _connect()
    key = _handshake(sock, "test-secret")
    png = _valid_png()
    _send_frame(
        sock,
        key,
        {
            "cmd": "push_file",
            "filename": "../evil.png",
            "data": base64.b64encode(png).decode(),
        },
    )
    resp = _recv_frame(sock, key)
    assert resp["ok"] is False
    assert not list((cfg.cache_dir).iterdir())
    sock.close()


@pytest.mark.parametrize("allow_secret", [False, True])
def test_grid_zoom_stays_local(tmp_path, monkeypatch, allow_secret):
    """局域网和 USB 共用的配置收发始终跳过本机缩放"""
    cfg = Config(tmp_path / "config.json")
    cfg.set_and_save("grid_zoom", 2, 0)
    monkeypatch.setattr(lan, "get_config", lambda: cfg)
    monkeypatch.setitem(lan._lan_state, "allow_secret_config", allow_secret)
    server = lan.LanServer()
    assert "grid_zoom" not in server._cmd_get_config({})["config"]
    msg = {"config": {"grid_zoom": -3, "theme": "light"}}
    assert server._cmd_send_config(msg)["ok"]
    assert cfg.get("theme") == "light"
    assert cfg.get("grid_zoom") == 2
    assert Config(tmp_path / "config.json").get("grid_zoom") == 2


def test_get_config_no_secrets(lan_env):
    cfg, db, tmp = lan_env
    cfg.set("ftp_password", "hunter2")
    sock = _connect()
    key = _handshake(sock, "test-secret")
    _send_frame(sock, key, {"cmd": "get_config"})
    resp = _recv_frame(sock, key)
    assert resp["ok"] is True
    assert "ftp_password" not in resp["config"]
    assert resp["config"]["lan_port"] == TEST_PORT
    sock.close()


def test_send_config_filters_secrets(lan_env):
    """allow_secret_config 关闭时 send_config 忽略密钥字段"""
    cfg, db, tmp = lan_env
    sock = _connect()
    key = _handshake(sock, "test-secret")
    _send_frame(
        sock,
        key,
        {"cmd": "send_config", "config": {"ftp_password": "evil", "theme": "light"}},
    )
    resp = _recv_frame(sock, key)
    assert resp["ok"] is True
    assert cfg.get("theme") == "light"
    assert cfg.get("ftp_password") != "evil"
    sock.close()


def test_send_config_ignores_removed_settings(lan_env):
    cfg, db, tmp = lan_env
    sock = _connect()
    key = _handshake(sock, "test-secret")
    _send_frame(
        sock,
        key,
        {"cmd": "send_config", "config": {"auto_paste_meme": True}},
    )
    resp = _recv_frame(sock, key)

    assert resp["ok"] is True
    assert "auto_paste_meme" not in cfg.to_dict()
    sock.close()


def test_send_config_with_secrets(lan_env):
    """allow_secret_config 开启时 send_config 应用密钥字段"""
    cfg, db, tmp = lan_env
    lan.set_allow_secret_config(True)
    try:
        sock = _connect()
        key = _handshake(sock, "test-secret")
        _send_frame(
            sock,
            key,
            {
                "cmd": "send_config",
                "config": {"ftp_password": "evil", "theme": "light"},
            },
        )
        resp = _recv_frame(sock, key)
        assert resp["ok"] is True
        assert cfg.get("theme") == "light"
        assert cfg.get("ftp_password") == "evil"
        sock.close()
    finally:
        lan.set_allow_secret_config(False)


def test_get_config_with_secrets(lan_env):
    """allow_secret_config 开启时 get_config 包含密钥字段"""
    cfg, db, tmp = lan_env
    cfg.set("ftp_password", "hunter2")
    lan.set_allow_secret_config(True)
    try:
        sock = _connect()
        key = _handshake(sock, "test-secret")
        _send_frame(sock, key, {"cmd": "get_config"})
        resp = _recv_frame(sock, key)
        assert resp["config"]["ftp_password"] == "hunter2"
        sock.close()
    finally:
        lan.set_allow_secret_config(False)


def test_device_info_approved(lan_env):
    """设备描述经确认后放行，响应携带 allow_secret_config"""
    cfg, db, tmp = lan_env
    called = []

    def cb(device):
        called.append(device)
        lan.confirm_device(True)

    old = lan.set_confirm_callback(cb)
    try:
        sock = _connect()
        key = _handshake(sock, "test-secret")
        _send_frame(
            sock,
            key,
            {
                "cmd": "device_info",
                "name": "Pixel",
                "model": "Pixel 8",
                "os": "Android 15",
                "ver": "0.4.1",
            },
        )
        resp = _recv_frame(sock, key)
        assert resp["ok"] is True
        assert resp["approved"] is True
        assert resp["allow_secret_config"] is False
        assert called and called[0]["name"] == "Pixel"
        # 确认后其他命令正常放行
        _send_frame(sock, key, {"cmd": "ping"})
        assert _recv_frame(sock, key)["ok"] is True
        sock.close()
    finally:
        lan.set_confirm_callback(old)


def test_device_info_rejected(lan_env):
    """设备描述被拒绝则 approved=False"""
    cfg, db, tmp = lan_env

    def cb(device):
        lan.confirm_device(False)

    old = lan.set_confirm_callback(cb)
    try:
        sock = _connect()
        key = _handshake(sock, "test-secret")
        _send_frame(
            sock,
            key,
            {"cmd": "device_info", "name": "Evil", "os": "Android 14"},
        )
        resp = _recv_frame(sock, key)
        assert resp["ok"] is True
        assert resp["approved"] is False
        sock.close()
    finally:
        lan.set_confirm_callback(old)


def test_device_info_no_callback_auto_approve(lan_env):
    """无确认回调（测试/无 UI）时自动放行"""
    cfg, db, tmp = lan_env
    sock = _connect()
    key = _handshake(sock, "test-secret")
    _send_frame(
        sock,
        key,
        {"cmd": "device_info", "name": "Device", "os": "Android"},
    )
    resp = _recv_frame(sock, key)
    assert resp["ok"] is True
    assert resp["approved"] is True
    sock.close()


def test_unknown_cmd(lan_env):
    sock = _connect()
    key = _handshake(sock, "test-secret")
    _send_frame(sock, key, {"cmd": "nope"})
    resp = _recv_frame(sock, key)
    assert resp["ok"] is False
    sock.close()


def test_no_secret_server(tmp_path):
    """无密钥时直接放行"""
    cfg = Config(tmp_path / "config.json")
    cfg.set("cache_dir", str(tmp_path / "cache"))
    db = MemeDB(tmp_path / "test.db")
    old_cfg = config_module._config
    old_db = database._db
    config_module._config = cfg
    database._db = db
    lan.stop()
    assert lan.start(TEST_PORT, "")
    try:
        sock = _connect()
        msg = _recv_plain(sock)
        assert msg["t"] == "ok"
        key = _derive_client_key("")
        _send_frame(sock, key, {"cmd": "ping"})
        assert _recv_frame(sock, key)["ok"] is True
        sock.close()
    finally:
        lan.stop()
        config_module._config = old_cfg
        database._db = old_db


def test_stop_status(lan_env):
    assert lan.get_status()["status"] == "running"
    lan.stop()
    assert lan.get_status()["status"] == "stopped"
    lan.start(TEST_PORT, "test-secret")


# --- 传输进度（transfer） ---


def test_pull_file_updates_transfer_with_meta(lan_env):
    """pull_file 携带手机 meta 时累计本端收发量并采用声明总量"""
    cfg, db, tmp = lan_env
    import base64

    sock = _connect()
    key = _handshake(sock, "test-secret")
    png = _valid_png()
    png_b64 = base64.b64encode(png).decode()
    sha256 = hashlib.sha256(png).hexdigest()
    _send_frame(
        sock,
        key,
        {"cmd": "push_file", "filename": "a.png", "data": png_b64, "sha256": sha256},
    )
    pushed = _recv_frame(sock, key)
    assert pushed["ok"] is True
    _reset_transfer_state()

    _send_frame(
        sock,
        key,
        {
            "cmd": "pull_file",
            "filename": pushed["filename"],
            "meta": {"files_total": 3, "bytes_total": 900},
        },
    )
    resp = _recv_frame(sock, key)
    assert resp["ok"] is True

    st = lan.get_status()["transfer"]
    assert st["active"] is True  # 1/3 未完成
    assert st["direction"] == "send"
    assert st["files_done"] == 1
    assert st["files_total"] == 3
    assert st["bytes_done"] == len(png)
    assert st["bytes_total"] == 900
    assert st["current_file"] == pushed["filename"]
    assert st["start_time"] > 0
    sock.close()


def test_push_file_updates_transfer_receive(lan_env):
    """push_file 计入电脑接收量"""
    cfg, db, tmp = lan_env
    import base64

    sock = _connect()
    key = _handshake(sock, "test-secret")
    png = _valid_png()
    _send_frame(
        sock,
        key,
        {
            "cmd": "push_file",
            "filename": "b.png",
            "data": base64.b64encode(png).decode(),
            "sha256": hashlib.sha256(png).hexdigest(),
            "meta": {"files_total": 2, "bytes_total": 500},
        },
    )
    resp = _recv_frame(sock, key)
    assert resp["ok"] is True

    st = lan.get_status()["transfer"]
    assert st["active"] is True
    assert st["direction"] == "receive"
    assert st["files_done"] == 1
    assert st["files_total"] == 2
    assert st["bytes_done"] == len(png)
    sock.close()


def test_transfer_completes_when_all_files_done(lan_env):
    """files_done 达到 files_total 时快照立即标记传输结束"""
    cfg, db, tmp = lan_env
    import base64

    sock = _connect()
    key = _handshake(sock, "test-secret")
    png = _valid_png()
    _send_frame(
        sock,
        key,
        {
            "cmd": "push_file",
            "filename": "c.png",
            "data": base64.b64encode(png).decode(),
        },
    )
    pushed = _recv_frame(sock, key)
    assert pushed["ok"] is True
    _reset_transfer_state()

    _send_frame(
        sock,
        key,
        {
            "cmd": "pull_file",
            "filename": pushed["filename"],
            "meta": {"files_total": 1, "bytes_total": 10},
        },
    )
    _recv_frame(sock, key)
    st = lan.get_status()["transfer"]
    assert st["active"] is False
    assert st["files_done"] == 1
    assert st["files_total"] == 1
    sock.close()


def test_transfer_without_meta_degrades(lan_env):
    """旧版手机不带 meta：总量为 0，仅累计文件数"""
    cfg, db, tmp = lan_env
    import base64

    sock = _connect()
    key = _handshake(sock, "test-secret")
    png = _valid_png()
    _send_frame(
        sock,
        key,
        {
            "cmd": "push_file",
            "filename": "d.png",
            "data": base64.b64encode(png).decode(),
        },
    )
    pushed = _recv_frame(sock, key)
    assert pushed["ok"] is True
    _reset_transfer_state()

    _send_frame(sock, key, {"cmd": "pull_file", "filename": pushed["filename"]})
    _recv_frame(sock, key)
    st = lan.get_status()["transfer"]
    assert st["active"] is True
    assert st["files_total"] == 0
    assert st["bytes_total"] == 0
    assert st["files_done"] == 1
    assert st["bytes_done"] == len(png)
    sock.close()


def test_config_commands_count_transfer(lan_env):
    """get_config/send_config 计入传输进度"""
    cfg, db, tmp = lan_env
    sock = _connect()
    key = _handshake(sock, "test-secret")

    _send_frame(
        sock,
        key,
        {"cmd": "get_config", "meta": {"files_total": 1, "bytes_total": 0}},
    )
    resp = _recv_frame(sock, key)
    assert resp["ok"] is True
    st = lan.get_status()["transfer"]
    assert st["direction"] == "send"
    assert st["files_done"] == 1
    assert st["files_total"] == 1
    assert st["active"] is False  # 1/1 完成

    _send_frame(
        sock,
        key,
        {
            "cmd": "send_config",
            "config": {"theme": "dark"},
            "meta": {"files_total": 1, "bytes_total": 42},
        },
    )
    resp = _recv_frame(sock, key)
    assert resp["ok"] is True
    st = lan.get_status()["transfer"]
    assert st["direction"] == "receive"
    assert st["files_done"] == 1
    assert st["active"] is False
    sock.close()


def test_transfer_idle_timeout(lan_env):
    """长时间无更新后快照标记非活动，下次操作重置计数"""
    import time as time_mod

    cfg, db, tmp = lan_env
    with lan._transfer_lock:
        lan._transfer_state["active"] = True
        lan._transfer_state["files_done"] = 2
        lan._transfer_state["bytes_done"] = 123
        lan._transfer_state["updated"] = time_mod.time() - lan._TRANSFER_IDLE - 1
    st = lan.get_status()["transfer"]
    assert st["active"] is False

    lan._transfer_update("send", "x.png", 10, None)
    with lan._transfer_lock:
        st = dict(lan._transfer_state)
    assert st["files_done"] == 1  # 陈旧状态已重置
    assert st["bytes_done"] == 10


def test_get_status_exposes_pending_confirm(lan_env):
    """确认等待期间 get_status 暴露设备信息，结束后清空"""
    cfg, db, tmp = lan_env
    seen = {}

    def cb(device):
        seen["status"] = lan.get_status()["pending_confirm"]
        lan.confirm_device(True)

    old = lan.set_confirm_callback(cb)
    try:
        assert lan.get_status()["pending_confirm"] is None
        sock = _connect()
        key = _handshake(sock, "test-secret")
        _send_frame(
            sock,
            key,
            {"cmd": "device_info", "name": "Pixel", "os": "Android 15"},
        )
        resp = _recv_frame(sock, key)
        assert resp["approved"] is True
        assert seen["status"]["name"] == "Pixel"
        assert seen["status"]["os"] == "Android 15"
        assert lan.get_status()["pending_confirm"] is None
        sock.close()
    finally:
        lan.set_confirm_callback(old)


class _ManifestDb:
    """push_manifest 的最小 DB 桩：记录成员增删、改名与排序"""

    def __init__(self):
        self.ids = {"a.png": 11, "b.png": 12}
        self.names = {"a.png": "旧名A", "b.png": "b"}
        self.members = {5: {11, 12}, 6: set()}
        self.added = []
        self.removed = []
        self.renamed = []
        self.reordered = []
        self.next_cid = 5

    def get_by_filename(self, filename):
        mid = self.ids.get(filename)
        if not mid:
            return None
        return {"id": mid, "original_name": self.names.get(filename, "")}

    def create_collection(self, name, parent_id=None):
        cid = self.next_cid
        self.next_cid += 1
        self.members.setdefault(cid, set())
        return cid

    def add_to_collection(self, meme_id, collection_id):
        self.members.setdefault(collection_id, set()).add(meme_id)
        self.added.append((meme_id, collection_id))

    def remove_from_collection(self, meme_id, collection_id):
        self.members.setdefault(collection_id, set()).discard(meme_id)
        self.removed.append((meme_id, collection_id))

    def search(self, collection_id=None, limit=0, **kwargs):
        names = {v: k for k, v in self.ids.items()}
        return [
            {"id": mid, "filename": names[mid]}
            for mid in sorted(self.members.get(collection_id, set()))
        ]

    def reorder_memes(self, meme_ids):
        self.reordered = list(meme_ids)

    def set_original_name(self, meme_id, name):
        self.renamed.append((meme_id, name))

    def count(self):
        return len(self.ids)


def test_push_manifest_applies_names_and_moves(monkeypatch):
    """手机推清单：改名生效、移出分组的成员按远端差集移除、重建本地清单"""
    import src.sync as sync_module

    db = _ManifestDb()
    built = []
    monkeypatch.setattr(lan, "get_db", lambda: db)
    monkeypatch.setattr(lan, "build_manifest", lambda: built.append(1))
    monkeypatch.setattr(sync_module, "get_db", lambda: db)

    manifest = {
        "version": 3,
        "memes": [
            {"filename": "a.png", "name": "新名A"},
            {"filename": "b.png", "name": "b"},
        ],
        "collections": [
            {
                "name": "G",
                "filenames": ["a.png"],
                "children": [{"name": "子", "filenames": []}],
            }
        ],
    }

    result = lan.LanServer()._cmd_push_manifest(manifest)

    assert result == {"ok": True, "local_count": 2}
    assert db.added == [(11, 5)]
    assert db.removed == [(12, 5)]
    assert db.renamed == [(11, "新名A")]
    assert built == [1]


# --- USB 互联（adb 端口转发） ---


class _FakeAdbResult:
    """adb 命令结果替身"""

    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _usb_stub_adb(monkeypatch, devices_output=""):
    """打桩 adb_util：模拟 devices 列表与 reverse 注册表，返回 (calls, holder)"""
    import src.adb_util as adb_util_module

    calls = []
    holder = {"output": devices_output, "reverses": {}}

    def _fake_run_adb(path, args, timeout=30):
        calls.append(list(args))
        if args[:2] == ["devices", "-l"]:
            return _FakeAdbResult(0, holder["output"])
        if args[:2] == ["reverse", "--list"]:
            lines = ["UsbFfs %s %s" % (s, s) for s in holder["reverses"]]
            return _FakeAdbResult(0, "\n".join(lines))
        if args[0] == "-s" and len(args) >= 3 and args[2] == "reverse":
            spec = args[-1]
            if args[3] == "--remove":
                if spec in holder["reverses"]:
                    del holder["reverses"][spec]
                    return _FakeAdbResult(0)
                return _FakeAdbResult(1, stderr="no such listener")
            if spec in holder["reverses"]:
                port = spec.split(":")[1]
                return _FakeAdbResult(
                    1,
                    stderr="error: cannot bind listener: (10048) on %s" % port,
                )
            holder["reverses"][spec] = args[1]
            return _FakeAdbResult(0, spec.split(":")[1])
        if args[:2] == ["reverse", "--remove"]:
            if args[2] in holder["reverses"]:
                del holder["reverses"][args[2]]
                return _FakeAdbResult(0)
            return _FakeAdbResult(1, stderr="no such listener")
        return _FakeAdbResult(0)

    monkeypatch.setattr(adb_util_module, "ensure_adb", lambda: "adb-fake")
    monkeypatch.setattr(adb_util_module, "detect_adb", lambda: "adb-fake")
    monkeypatch.setattr(adb_util_module, "_run_adb", _fake_run_adb)
    return calls, holder


def test_usb_parse_devices():
    """解析 adb devices -l 输出（model 下划线转空格，跳过 daemon 行）"""
    out = (
        "List of devices attached\n"
        "emulator-5554\t\tdevice model:sdk_gphone64_x86_64 transport_id:1\n"
        "AAAA1234\t\toffline\n"
        "* daemon started successfully *\n"
    )
    assert lan._usb_parse_devices(out) == [
        {"serial": "emulator-5554", "model": "sdk gphone64 x86 64", "state": "device"},
        {"serial": "AAAA1234", "model": "", "state": "offline"},
    ]
    assert lan._usb_parse_devices("") == []
    empty = "List of devices attached\n* daemon started successfully *\n"
    assert lan._usb_parse_devices(empty) == []


def test_usb_only_binds_loopback(lan_env, monkeypatch):
    """仅 USB：服务绑 127.0.0.1、无 UDP 发现，回环握手仍可用"""
    _usb_stub_adb(monkeypatch)
    try:
        lan.stop_lan()
        assert lan.set_usb_enabled(True, TEST_PORT, "test-secret")
        st = lan.get_status()
        assert st["status"] == "running"
        assert st["lan_on"] is False
        assert st["usb_on"] is True
        assert st["iface"] == "127.0.0.1"
        srv = lan._server
        assert srv is not None
        assert srv._udp_sock is None
        assert srv._tcp_sock.getsockname()[0] == "127.0.0.1"
        sock = _connect()
        key = _handshake(sock, "test-secret")
        _send_frame(sock, key, {"cmd": "ping"})
        assert _recv_frame(sock, key)["ok"] is True
        sock.close()
    finally:
        lan.stop()


def test_switch_between_modes(lan_env, monkeypatch):
    """双开关重算绑定：LAN 开 0.0.0.0+发现，关 LAN 回落 127.0.0.1，全关停服"""
    _usb_stub_adb(monkeypatch)
    lan.stop_lan()
    try:
        assert lan.set_usb_enabled(True, TEST_PORT, "test-secret")
        assert lan._server._tcp_sock.getsockname()[0] == "127.0.0.1"
        assert lan._server._udp_sock is None
        assert lan.start(TEST_PORT, "test-secret")
        assert lan._server._tcp_sock.getsockname()[0] == "0.0.0.0"
        assert lan._server._udp_sock is not None
        lan.stop_lan()
        assert lan._server._tcp_sock.getsockname()[0] == "127.0.0.1"
        assert lan._server._udp_sock is None
    finally:
        lan.stop()
    assert lan.get_status()["status"] == "stopped"
    assert lan.get_status()["usb_on"] is False


def test_usb_poll_once_forward_management(lan_env, monkeypatch):
    """轮询转发管理：上线建转发、离线移除、目标切换、收尾清理"""
    import src.adb_util as adb_util_module

    spec = "tcp:%d" % TEST_PORT
    calls, holder = _usb_stub_adb(
        monkeypatch,
        "List of devices attached\nSERIAL1\t\tdevice model:Pixel_7 transport_id:1\n",
    )
    lan._usb_active = ""
    lan._usb_poll_once(adb_util_module, "adb-fake")
    assert lan._usb_active == "SERIAL1"
    assert ["-s", "SERIAL1", "reverse", spec, spec] in calls
    with lan._usb_lock:
        devs = [dict(d) for d in lan._usb_state["devices"]]
    assert devs == [
        {"serial": "SERIAL1", "model": "Pixel 7", "state": "device", "forwarded": True}
    ]

    holder["output"] = "List of devices attached\nSERIAL1\t\toffline\n"
    calls.clear()
    lan._usb_poll_once(adb_util_module, "adb-fake")
    assert ["reverse", "--remove", spec] in calls
    assert lan._usb_active == ""

    holder["output"] = (
        "List of devices attached\nSERIAL2\t\tdevice model:Pixel_7 transport_id:2\n"
    )
    calls.clear()
    lan._usb_poll_once(adb_util_module, "adb-fake")
    assert lan._usb_active == "SERIAL2"
    assert ["-s", "SERIAL2", "reverse", spec, spec] in calls

    calls.clear()
    lan._usb_teardown()
    assert ["-s", "SERIAL2", "reverse", "--remove", spec] in calls
    assert lan._usb_active == ""


def test_usb_enable_disable(lan_env, monkeypatch):
    """set_usb_enabled 启停：管理线程上线、转发建立、关闭后转发移除"""
    calls, _holder = _usb_stub_adb(
        monkeypatch,
        "List of devices attached\nSERIAL1\t\tdevice model:Pixel_7 transport_id:1\n",
    )
    lan.stop_lan()
    try:
        assert lan.set_usb_enabled(True, TEST_PORT, "test-secret") is True
        assert lan.get_status()["usb_on"] is True
        deadline = time.time() + 5
        while time.time() < deadline:
            with lan._usb_lock:
                ok = lan._usb_state["adb_ok"]
            if ok:
                break
            time.sleep(0.05)
        assert ok, "USB 管理线程未在 5s 内报告 ADB 就绪"
        deadline = time.time() + 5
        devs = []
        while time.time() < deadline:
            with lan._usb_lock:
                devs = [dict(d) for d in lan._usb_state["devices"]]
            if devs and devs[0]["forwarded"]:
                break
            time.sleep(0.05)
        assert devs == [
            {
                "serial": "SERIAL1",
                "model": "Pixel 7",
                "state": "device",
                "forwarded": True,
            }
        ]
    finally:
        lan.stop()
    assert lan.get_status()["usb_on"] is False
    assert [
        "-s",
        "SERIAL1",
        "reverse",
        "--remove",
        "tcp:%d" % TEST_PORT,
    ] in calls
