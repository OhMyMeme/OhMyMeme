import hashlib
import ipaddress
import os
import socket
from contextlib import contextmanager
from io import BytesIO
from threading import RLock
from types import SimpleNamespace
from urllib.parse import urlsplit

MAX_FETCH_BYTES = 20 * 1024 * 1024
_PROXY_LOCK = RLock()
_PROXIES = (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"
)


class FetchError(RuntimeError):
    pass


class FetchRejected(FetchError):
    pass


@contextmanager
def proxy_bypass():
    # curl 已显式禁用代理，仍屏蔽环境代理并在初始化异常时恢复。
    with _PROXY_LOCK:
        saved = {key: os.environ.pop(key, None) for key in _PROXIES}
        try:
            yield
        finally:
            for key, value in saved.items():
                if value is not None:
                    os.environ[key] = value


def validate_image_bytes(data):
    # WebP/GIF 保留原格式，真实解码验证后才写入任务目录。
    from PIL import Image

    extension = ""
    for magic, ext in (
        (b"\x89PNG\r\n\x1a\n", ".png"), (b"\xff\xd8\xff", ".jpg"),
        (b"GIF87a", ".gif"), (b"GIF89a", ".gif"), (b"BM", ".bmp"),
    ):
        if data.startswith(magic):
            extension = ext
            break
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        extension = ".webp"
    if not extension:
        raise FetchRejected("image magic rejected")
    try:
        with Image.open(BytesIO(data)) as image:
            image.verify()
        with Image.open(BytesIO(data)) as image:
            if min(image.size) <= 0 or max(image.size) > 2560:
                raise FetchRejected("image dimensions rejected")
    except (OSError, ValueError, SyntaxError) as error:
        raise FetchRejected("image decode rejected") from error
    return extension


class FetchPolicy:
    # DNS 校验在插件执行，curl 通过 resolve 固定目标 IP。
    def prepare(self, url, trusted_hosts=()):
        if not isinstance(url, str) or len(url) > 8192 or any(ord(c) < 32 for c in url):
            raise FetchRejected("url rejected")
        try:
            parts = urlsplit(url)
            host = parts.hostname
            port = parts.port or (443 if parts.scheme == "https" else 80)
        except ValueError as error:
            raise FetchRejected("malformed url") from error
        if (
            parts.scheme not in ("http", "https") or not host
            or parts.username is not None or parts.password is not None
            or parts.fragment or port not in (80, 443)
        ):
            raise FetchRejected("url rejected")
        if trusted_hosts and (
            host.lower() not in trusted_hosts
            or parts.scheme != "https" or port != 443
        ):
            raise FetchRejected("untrusted host")
        try:
            answers = socket.getaddrinfo(
                host, port, socket.AF_UNSPEC, socket.SOCK_STREAM, socket.IPPROTO_TCP
            )
        except OSError as error:
            raise FetchRejected("DNS failed") from error
        selected = None
        for family, _, _, _, address in answers:
            ip = ipaddress.ip_address(address[0])
            fake_ip = ip.version == 4 and ip in ipaddress.ip_network("198.18.0.0/15")
            if (
                (not ip.is_global and not fake_ip) or ip.is_multicast
                or ip.is_reserved or (ip.version == 6 and ip.ipv4_mapped)
            ):
                raise FetchRejected("unsafe address")
            if selected is None and family in (socket.AF_INET, socket.AF_INET6):
                selected = SimpleNamespace(family=family, sockaddr=address, ip=str(ip))
        if selected is None:
            raise FetchRejected("no address")
        return SimpleNamespace(
            hostname=host, port=port, scheme=parts.scheme, authority=parts.netloc
        ), selected

    def validate_bytes(
        self, data, image=False, max_bytes=MAX_FETCH_BYTES, expected_sha256=None
    ):
        # JSON 与图片使用相同的下载大小边界。
        if len(data) > max_bytes:
            raise FetchRejected("response too large")
        if (
            expected_sha256 is not None
            and hashlib.sha256(data).hexdigest() != expected_sha256
        ):
            raise FetchRejected("hash mismatch")
        if image:
            validate_image_bytes(data)
        return data
