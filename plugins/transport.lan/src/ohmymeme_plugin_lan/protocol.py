import hashlib
import hmac
import json
import os
import struct
import time
from collections import OrderedDict
from threading import Lock

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ImportError:
    AESGCM = None

PROTOCOL_VERSION = 1
MAX_FRAME = 64 * 1024 * 1024
IV_LEN = 12
TAG_LEN = 16


class ReplayCache:
    # v1 wire 不增加字段，保持会话/方向/帧摘要/命令四元重放身份。
    def __init__(self, capacity=4096, ttl_seconds=600, clock=time.monotonic):
        self._capacity = capacity
        self._ttl_seconds = ttl_seconds
        self._clock = clock
        self._lock = Lock()
        self._entries = OrderedDict()

    def __len__(self):
        # 容量只在锁内读取。
        with self._lock:
            return len(self._entries)

    def check_and_record(self, session_id, direction, sequence, command):
        # 过期回收和 FIFO 上限保持原 v1 服务策略。
        with self._lock:
            now = self._clock()
            while self._entries:
                _, seen = next(iter(self._entries.items()))
                if now - seen < self._ttl_seconds:
                    break
                self._entries.popitem(last=False)
            key = (session_id, direction, sequence, command)
            if key in self._entries:
                return True
            self._entries[key] = now
            while len(self._entries) > self._capacity:
                self._entries.popitem(last=False)
            return False


def derive_key(secret):
    # 非空密钥保持 LAN v1 的派生参数，不支持历史零密钥。
    if not isinstance(secret, str) or not secret:
        raise ValueError("LAN secret required")
    return hashlib.pbkdf2_hmac(
        "sha256", secret.encode(), b"ohmy-meme-lan", 100000, dklen=32
    )


def proof(secret, nonce):
    # 保持十六进制 HMAC challenge proof。
    return hmac.new(secret.encode(), nonce.encode(), hashlib.sha256).hexdigest()


def encode_plain(obj):
    # v1 四字节网络序长度和 UTF-8 JSON。
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    if len(data) > MAX_FRAME:
        raise ValueError("帧过大")
    return struct.pack(">I", len(data)) + data


def decode_plain(recv_exact):
    # 先检查帧长，拒绝后不继续读取 body。
    (length,) = struct.unpack(">I", recv_exact(4))
    if length > MAX_FRAME:
        raise ValueError("帧过大")
    return json.loads(recv_exact(length).decode("utf-8"))


def encode_frame(key, obj):
    # 保持 12B IV + AES-GCM ciphertext/tag 的 v1 外形。
    if AESGCM is None:
        raise RuntimeError("LAN 已禁用：缺少 cryptography 依赖")
    plain = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    if len(plain) + IV_LEN + TAG_LEN > MAX_FRAME:
        raise ValueError("帧长度非法")
    iv = os.urandom(IV_LEN)
    body = iv + AESGCM(key).encrypt(iv, plain, None)
    return struct.pack(">I", len(body)) + body


def decode_frame(recv_exact, key):
    # 帧摘要仍在服务端重放缓存，不改变手机协议。
    if AESGCM is None:
        raise RuntimeError("LAN 已禁用：缺少 cryptography 依赖")
    (length,) = struct.unpack(">I", recv_exact(4))
    if length > MAX_FRAME or length < IV_LEN + TAG_LEN:
        raise ValueError("帧长度非法")
    body = recv_exact(length)
    plain = AESGCM(key).decrypt(body[:IV_LEN], body[IV_LEN:], None)
    return json.loads(plain.decode("utf-8")), hashlib.sha256(body).digest()
