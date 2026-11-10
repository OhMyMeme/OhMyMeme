"""密钥加密/解密工具 - Fernet (AES-128-CBC + HMAC)"""

import base64
import binascii
import os

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from .machine_key import get_machine_id


def _derive_key(machine_id: str, salt: bytes) -> bytes:
    """从机器ID派生加密密钥，确保密钥不落盘"""
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=600000,
    )
    return base64.urlsafe_b64encode(kdf.derive(machine_id.encode()))


def encrypt_data(plaintext: str, machine_id: str = None) -> str:
    """加密字符串，返回 base64 密文"""
    if not plaintext:
        return ""
    if machine_id is None:
        machine_id = get_machine_id()
    salt = os.urandom(16)
    key = _derive_key(machine_id, salt)
    token = Fernet(key).encrypt(plaintext.encode())
    return base64.b64encode(salt + token).decode()


def decrypt_data(ciphertext_b64: str, machine_id: str = None) -> str:
    """解密 base64 密文，返回明文字符串"""
    if not ciphertext_b64:
        return ""
    if machine_id is None:
        machine_id = get_machine_id()
    try:
        raw = base64.b64decode(ciphertext_b64, validate=True)
    except (binascii.Error, ValueError):
        return ""
    salt, token = raw[:16], raw[16:]
    if len(salt) != 16:
        return ""
    if not token.startswith(b"gAAAA"):
        raise ValueError("legacy_data_requires_migration")
    key = _derive_key(machine_id, salt)
    try:
        return Fernet(key).decrypt(token).decode()
    except (InvalidToken, UnicodeDecodeError):
        return ""
