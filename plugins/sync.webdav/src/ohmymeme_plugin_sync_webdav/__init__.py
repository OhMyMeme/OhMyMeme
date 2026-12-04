import base64
import logging
import os
import shutil
import ssl
import threading
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from urllib.parse import quote, unquote, urldefrag, urljoin, urlparse, urlsplit

from .config import Plugin, SyncError, protect_backend, validate_sync_config

logger = logging.getLogger(__name__)
_REDIRECT_METHODS = frozenset({"GET", "HEAD", "PROPFIND", "MKCOL", "DELETE"})
_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})
_MAX_REDIRECTS = 5


class _NoAutomaticRedirect(urllib.request.HTTPRedirectHandler):
    def http_error_302(self, req, fp, code, msg, headers):
        # All redirects must pass the WebDAV request policy, including GET.
        return None

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _origin(url):
    # Origin includes the effective port and excludes URL credentials.
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    port = parsed.port
    if port is None:
        port = 443 if parsed.scheme == "https" else 80
    return parsed.scheme, parsed.hostname, port


def _redirect_target(url, location, origin):
    # Reject ambiguous URLs before building an authenticated request.
    if not location or any(ord(char) < 32 or char == "\\" for char in location):
        return None
    try:
        target = urldefrag(urljoin(url, location)).url
        if origin is not None and _origin(target) == origin:
            return target
    except ValueError:
        pass
    return None


def quote_path(path):
    # Encode path segments without encoding their separators.
    return "/".join(quote(part, safe="") for part in path.split("/"))


@protect_backend
class WebDAVBackend:
    def __init__(self, config, secrets):
        # Configuration is a narrow immutable record, never the host Config.
        self.config = validate_sync_config("sync.webdav", config)
        self.secrets = secrets
        self.base_url = ""
        self.auth_header = ""
        self.timeout = config.timeout
        self._opener = None
        self._dav_dirs = set()
        self._dav_dirs_lock = threading.Lock()

    def connect(self):
        # Preserve encoded URL segments and per-connection CA verification.
        self.clear_directory_cache()
        parsed = urlparse(self.config.url)
        self.base_url = "%s://%s%s" % (
            parsed.scheme,
            parsed.netloc,
            quote(parsed.path, safe="/%").rstrip("/"),
        )
        https = urllib.request.HTTPSHandler()
        if parsed.scheme == "https" and self.config.ca_file:
            https = urllib.request.HTTPSHandler(
                context=ssl.create_default_context(cafile=self.config.ca_file)
            )
        self._opener = urllib.request.build_opener(_NoAutomaticRedirect(), https)
        self.auth_header = ""
        if self.config.user:
            password = self.secrets.get("password") or ""
            token = base64.b64encode(
                ("%s:%s" % (self.config.user, password)).encode("utf-8")
            ).decode("ascii")
            self.auth_header = "Basic %s" % token

    def _url(self, remote_path, include_root=True):
        # Remote paths retain the old per-segment escaping rules.
        root = self.config.path.strip("/") if include_root else ""
        relative = "/".join(filter(None, (root,
                                          remote_path.lstrip("/"))))
        encoded = quote_path(relative)
        return self.base_url.rstrip("/") + ("/" + encoded if encoded else "")

    def _request(self, method, url, data=None, headers=None):
        # Preserve the method and headers for bodyless requests within one origin.
        origin = _origin(url)
        visited = {url}
        for hop in range(_MAX_REDIRECTS + 1):
            request = urllib.request.Request(url, data=data, method=method)
            request.add_header("User-Agent", "OhMyMeme")
            if self.auth_header:
                request.add_header("Authorization", self.auth_header)
            for key, value in (headers or {}).items():
                request.add_header(key, value)
            try:
                return self._opener.open(request, timeout=self.timeout)
            except urllib.error.HTTPError as error:
                if error.code not in _REDIRECT_CODES:
                    raise
                error.close()
                if data is not None or method not in _REDIRECT_METHODS:
                    raise
                if error.code == 303 and method not in ("GET", "HEAD"):
                    raise
                target = _redirect_target(url, error.headers.get("Location"), origin)
                if not target or target in visited or hop == _MAX_REDIRECTS:
                    raise
            url = target
            visited.add(url)

    def clear_directory_cache(self):
        # 每个会话独立去重；宿主每个 run 调此端口重新检查远端目录。
        with self._dav_dirs_lock:
            self._dav_dirs.clear()

    def ensure_remote_dir(self, path):
        # Cache checks and MKCOL share one lock so concurrent workers issue it once.
        relative = ""
        parts = "/".join((self.config.path.strip("/"), path.strip("/")))
        for part in filter(None, parts.split("/")):
            relative += "/" + part
            url = self._url(relative, include_root=False)
            with self._dav_dirs_lock:
                if url in self._dav_dirs:
                    continue
                try:
                    with self._request("MKCOL", url):
                        pass
                    self._dav_dirs.add(url)
                    continue
                except urllib.error.HTTPError as error:
                    if error.code == 405:
                        self._dav_dirs.add(url)
                        continue
                    if (
                        300 <= error.code < 400
                        and not error.headers.get("Location")
                        and self._exists_url(url)
                    ):
                        self._dav_dirs.add(url)
                        continue
                    raise SyncError(
                        "MKCOL %s 失败: HTTP %d" % (url, error.code)
                    ) from error
                except Exception as error:
                    raise SyncError("MKCOL %s 失败: %s" % (url, error)) from error
        return True

    def upload_file(self, local_path, remote_path):
        # Stream a host-owned staging file; do not interpret media or metadata.
        try:
            size = local_path.stat().st_size
            with open(local_path, "rb") as stream:
                with self._request(
                    "PUT",
                    self._url(remote_path),
                    data=stream,
                    headers={
                        "Content-Length": str(size),
                        "Content-Type": "application/octet-stream",
                    },
                ) as response:
                    return 200 <= response.status < 300
        except Exception:
            logger.warning("WebDAV 上传失败")
            return False

    def download_file(self, remote_path, local_path):
        # Failed downloads never replace the destination staging file.
        temporary = local_path.with_suffix(local_path.suffix + ".tmp")
        try:
            local_path.parent.mkdir(parents=True, exist_ok=True)
            with self._request("GET", self._url(remote_path)) as response:
                with temporary.open("wb") as stream:
                    shutil.copyfileobj(response, stream, length=1024 * 1024)
            os.replace(temporary, local_path)
            return True
        except Exception:
            temporary.unlink(missing_ok=True)
            logger.warning("WebDAV 下载失败")
            return False

    def file_exists(self, path):
        # 连接根只拼接一次，集合复核使用同一 URL 级实现。
        return self._exists_url(self._url(path))

    def _exists_url(self, url):
        # Only unsupported PROPFIND can fall back to HEAD on the same provider.
        try:
            with self._request(
                "PROPFIND", url, headers={"Depth": "0"}
            ) as r:
                return r.status in (200, 207)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return False
            if error.code in (405, 501):
                try:
                    with self._request("HEAD", url) as response:
                        return response.status in (200, 204)
                except urllib.error.HTTPError as fallback:
                    if fallback.code == 404:
                        return False
                    raise SyncError(
                        "WebDAV HEAD fallback failed: HTTP %d" % fallback.code
                    ) from fallback
                except Exception as fallback:
                    raise SyncError(
                        "WebDAV HEAD fallback failed: %s" % fallback
                    ) from fallback
            raise SyncError("WebDAV PROPFIND failed: HTTP %d" % error.code) from error
        except Exception as error:
            raise SyncError("WebDAV file_exists failed: %s" % error) from error

    def test_connection(self):
        # Keep the existing permission/network probe and its public diagnostics.
        url = self._url("") + "/"
        try:
            with self._request("PROPFIND", url, headers={"Depth": "0"}) as response:
                if response.status not in (200, 207):
                    raise SyncError(
                        "WebDAV PROPFIND returned HTTP %d" % response.status
                    )
        except urllib.error.HTTPError as error:
            if error.code == 404:
                raise SyncError(
                    "WebDAV 目录不存在（HTTP 404），首次上传将自动创建"
                ) from error
            if error.code in (401, 403):
                raise SyncError("WebDAV 鉴权失败（HTTP %d）" % error.code) from error
            if error.code in (405, 501):
                raise SyncError(
                    "WebDAV 服务器不支持 PROPFIND（HTTP %d）" % error.code
                ) from error
            raise SyncError("WebDAV 连接测试失败: HTTP %d" % error.code) from error
        except (urllib.error.URLError, OSError, TimeoutError) as error:
            raise SyncError("WebDAV 网络不可达: %s" % error) from error

    def delete_file(self, path):
        # WebDAV 404 is not a confirmed removal and remains false.
        try:
            with self._request("DELETE", self._url(path)) as response:
                return response.status in (200, 204)
        except Exception:
            return False

    def list_files(self, path):
        # Parse the original Depth-1 DAV representation, preserving error results.
        url = self._url(path) + "/"
        try:
            with self._request("PROPFIND", url, headers={"Depth": "1"}) as response:
                raw = response.read().decode("utf-8", errors="replace")
                url = response.geturl() or url
        except urllib.error.HTTPError as error:
            if error.code in (405, 501):
                raise SyncError(
                    "WebDAV 服务器不支持 PROPFIND（HTTP %d）" % error.code
                ) from error
            raise SyncError("WebDAV list_files failed: HTTP %d" % error.code) from error
        except Exception as error:
            raise SyncError("WebDAV list_files failed: %s" % error) from error
        requested = urlparse(url).path.rstrip("/") or "/"
        try:
            root = ET.fromstring(raw)
        except ET.ParseError as error:
            raise SyncError("WebDAV PROPFIND 响应不是合法 XML: %s" % error) from error
        files = []
        for response in root.findall("{DAV:}response"):
            href_element = response.find("{DAV:}href")
            if href_element is None or href_element.text is None:
                continue
            href = href_element.text.strip()
            if href.endswith("/"):
                continue
            href_path = urlparse(href).path if "://" in href else href
            href_path = href_path.rstrip("/") or "/"
            if href_path == requested:
                continue
            prefix = requested.rstrip("/") + "/"
            name = (
                href_path[len(prefix) :]
                if href_path.startswith(prefix)
                else href_path.split("/")[-1]
            )
            name = unquote(name)
            if name:
                files.append(name)
        return files

    def close(self):
        # Drop derived authentication as soon as the operation closes.
        self.auth_header = ""
        self.clear_directory_cache()
        if isinstance(self.secrets, dict):
            self.secrets.clear()


def create_plugin():
    # No host network implementation is imported by the factory.
    return Plugin(WebDAVBackend)
