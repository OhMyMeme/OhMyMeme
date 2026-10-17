import hashlib
import struct
from io import BytesIO
from pathlib import Path

_LOCAL_KEY = bytes(range(256))
_KEY_SALT = hashlib.sha256(b"ohmymeme-telegram-fixture-key-salt-v1").digest()
_TDEF_SALT = hashlib.sha512(b"ohmymeme-telegram-fixture-ctr-salt-v1").digest()
_MARKER = b"OhMyMeme generated account-free Telegram fixture v1\n"
_PIXELS = ((255, 0, 0, 255), (0, 255, 0, 128), (0, 0, 255, 0), (17, 33, 65, 255))
_CTR_PIXELS = ((9, 19, 29, 255), (240, 80, 20, 64), (33, 77, 121, 255), (0, 0, 0, 0))


def _webp(pixels):
    # 从固定像素新编码，不读取图片文件或生产插件。
    from PIL import Image

    output = BytesIO()
    with Image.new("RGBA", (2, 2)) as image:
        image.putdata(pixels)
        image.save(output, format="WEBP", lossless=True, exact=True)
    return output.getvalue()


def _qbytearray(data):
    # Qt QByteArray 使用大端长度，不与本地明文长度的小端混用。
    return struct.pack(">I", len(data)) + data


def _tdf(payload):
    # TDF$ 校验覆盖载荷、载荷长度、版本与魔数。
    version = struct.pack("<I", 4009000)
    checksum = hashlib.md5(
        payload + struct.pack("<I", len(payload)) + version + b"TDF$"
    ).digest()
    return b"TDF$" + version + payload + checksum


def _encrypt_local(payload, key):
    # 独立按 oldmtp 接收方向偏移 8 组装 AES-IGE 密钥与 IV。
    import tgcrypto

    plaintext = struct.pack("<I", len(payload) + 4) + payload
    plaintext += b"\xa5" * (-len(plaintext) % 16)
    message_key = hashlib.sha1(plaintext).digest()[:16]
    a = hashlib.sha1(message_key + key[8:40]).digest()
    b = hashlib.sha1(key[40:56] + message_key + key[56:72]).digest()
    c = hashlib.sha1(key[72:104] + message_key).digest()
    d = hashlib.sha1(message_key + key[104:136]).digest()
    aes_key = a[:8] + b[8:20] + c[4:16]
    aes_iv = a[8:20] + b[:8] + c[16:20] + d[:8]
    return message_key + tgcrypto.ige256_encrypt(plaintext, aes_key, aes_iv)


def _write_new(path, data):
    # 夹具不覆盖已有文件，避免将调用方目录当作可清空的数据。
    with path.open("xb") as output:
        output.write(data)


def make_tdata(root, passcode="fixture-only"):
    """在调用方指定空目录生成仅含一张 TDF$ WebP 的假 tdata。"""
    if not isinstance(passcode, str):
        raise TypeError("fixture_passcode_must_be_string")
    root = Path(root).absolute()
    if root.is_symlink() or (
        root.exists() and (not root.is_dir() or any(root.iterdir()))
    ):
        raise ValueError("fixture_root_must_be_empty_directory")
    image = _webp(_PIXELS)
    password = passcode.encode("utf-8")
    seed = hashlib.sha512(_KEY_SALT + password + _KEY_SALT).digest()
    derived_key = hashlib.pbkdf2_hmac(
        "sha512", seed, _KEY_SALT, 100000 if password else 1, 256
    )
    key_payload = b"".join(
        _qbytearray(chunk)
        for chunk in (
            _KEY_SALT,
            _encrypt_local(_LOCAL_KEY, derived_key),
            _encrypt_local(struct.pack(">I", 0), _LOCAL_KEY),
        )
    )
    encrypted_image = _encrypt_local(image, _LOCAL_KEY)
    cache_payload = _qbytearray(encrypted_image)
    root.mkdir(parents=True, exist_ok=True)
    cache = root / "user_data" / "cache"
    cache.mkdir(parents=True)
    _write_new(root / "key_datas", _tdf(key_payload))
    _write_new(cache / "item", _tdf(cache_payload))
    _write_new(root / "RUNTIME_FIXTURE_ONLY", _MARKER)
    return {
        "path": str(root),
        "expected_image_bytes": image,
        "expectedhash": hashlib.sha256(image).hexdigest(),
    }


def add_tdef_cache(root):
    """给 make_tdata 目录追加第二张独立像素的 TDEF CTR WebP。"""
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    root = Path(root).absolute()
    marker = root / "RUNTIME_FIXTURE_ONLY"
    if not marker.is_file() or marker.read_bytes() != _MARKER:
        raise ValueError("not_generated_runtime_fixture")
    image = _webp(_CTR_PIXELS)
    header_prefix = bytes(range(16, 32))
    header = (
        header_prefix + hashlib.sha256(_LOCAL_KEY + _TDEF_SALT + header_prefix).digest()
    )
    aes_key = hashlib.sha256(_LOCAL_KEY[:128] + _TDEF_SALT[:32]).digest()
    iv = hashlib.sha256(_LOCAL_KEY[128:] + _TDEF_SALT[32:]).digest()[:16]
    encryptor = Cipher(algorithms.AES(aes_key), modes.CTR(iv)).encryptor()
    ciphertext = encryptor.update(header + image) + encryptor.finalize()
    path = root / "user_data" / "cache" / "item-ctr"
    _write_new(path, b"TDEF" + _TDEF_SALT + ciphertext)
    return {
        "path": str(path),
        "expected_image_bytes": image,
        "expectedhash": hashlib.sha256(image).hexdigest(),
    }
