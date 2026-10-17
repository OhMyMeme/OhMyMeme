import hashlib
import http.client
import ipaddress
import socket
import ssl
import time
from io import BytesIO
from types import SimpleNamespace
from urllib.parse import urljoin, urlsplit

MAX_FETCH_BYTES = 20 * 1024 * 1024


class FetchError(RuntimeError):
    pass


class FetchRejected(FetchError):
    pass


def validate_image_bytes(data):
    # 验证真实解码与尺寸，不仅相信 URL 后缀或文件魔数。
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
    # 插件自持 DNS 校验、连接 pin、逐跳重定向和读取上限。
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
            raise FetchRejected("untrusted CDN")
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
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        return SimpleNamespace(
            hostname=host, port=port, scheme=parts.scheme,
            authority=parts.netloc, request_target=path,
        ), selected

    def validate_bytes(
        self, data, image=False, max_bytes=MAX_FETCH_BYTES, expected_sha256=None
    ):
        # 统一内容大小与精确摘要边界。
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

    def fetch_bytes(
        self, url, headers=None, trusted_hosts=(),
        max_bytes=MAX_FETCH_BYTES, expected_sha256=None,
    ):
        # 直连已批准地址，HTTPS SNI 与证书仍使用原主机名。
        deadline = time.monotonic() + 30
        original_scheme = urlsplit(url).scheme
        for _ in range(6):
            target, address = self.prepare(url, trusted_hosts)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise FetchError("fetch timeout")
            connection = http.client.HTTPConnection(
                target.hostname, target.port, timeout=min(10, remaining)
            )
            sock = socket.socket(address.family, socket.SOCK_STREAM, socket.IPPROTO_TCP)
            try:
                sock.settimeout(min(10, remaining))
                sock.connect(address.sockaddr)
                if target.scheme == "https":
                    sock = ssl.create_default_context().wrap_socket(
                        sock, server_hostname=target.hostname
                    )
                connection.sock = sock
                connection.request(
                    "GET", target.request_target,
                    headers={**(headers or {}), "Host": target.authority},
                )
                response = connection.getresponse()
                if response.status in (301, 302, 303, 307, 308):
                    location = response.getheader("Location")
                    if not location:
                        raise FetchRejected("redirect without location")
                    url = urljoin(url, location)
                    if original_scheme == "https" and urlsplit(url).scheme != "https":
                        raise FetchRejected("HTTPS downgrade")
                    continue
                if response.status >= 400:
                    raise FetchError("HTTP failed")
                length = response.getheader("Content-Length", "")
                if length.isdigit() and int(length) > max_bytes:
                    raise FetchRejected("response too large")
                output = bytearray()
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise FetchError("read timeout")
                    sock.settimeout(min(10, remaining))
                    chunk = response.read(min(65536, max_bytes - len(output) + 1))
                    if not chunk:
                        break
                    output.extend(chunk)
                    if len(output) > max_bytes:
                        raise FetchRejected("response too large")
                return self.validate_bytes(
                    bytes(output), max_bytes=max_bytes, expected_sha256=expected_sha256
                )
            except (OSError, http.client.HTTPException) as error:
                raise FetchError("network failed") from error
            finally:
                connection.close()
                sock.close()
        raise FetchRejected("too many redirects")
