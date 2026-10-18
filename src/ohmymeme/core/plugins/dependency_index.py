import html.parser
import json
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from ohmymeme.core.plugins.dependency_materializer import (
    DependencyError,
    fetch_verified,
)

DEFAULT_INDEXES = (
    {"id": "pypi", "name": "PyPI", "url": "https://pypi.org"},
    {
        "id": "tuna",
        "name": "清华 TUNA",
        "url": "https://pypi.tuna.tsinghua.edu.cn",
    },
    {
        "id": "aliyun",
        "name": "阿里云",
        "url": "https://mirrors.aliyun.com/pypi",
    },
    {
        "id": "ustc",
        "name": "中科大 USTC",
        "url": "https://pypi.mirrors.ustc.edu.cn",
    },
)
OFFICIAL_INDEX = {"id": "pypi", "name": "PyPI", "url": "https://pypi.org"}
USER_AGENT = "OhMyMeme-dependency/1"
MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_PROBE_BYTES = 4096
MAX_PROBE_WORKERS = 8
MAX_REDIRECTS = 5
LOCAL_HOSTS = ("127.0.0.1", "localhost")
# 仅内部用于区分 404 与网络错误，不会作为 fetch 的最终错误码。
NOT_FOUND = "not_found"
_SHA256 = re.compile(r"[0-9a-f]{64}")


# 只允许 https，或测试与本地镜像使用的本机 http。
def _transport_allowed(url):
    if not isinstance(url, str):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    if parts.username is not None or parts.password is not None:
        return False
    if not parts.hostname:
        return False
    if parts.scheme == "https":
        return port is None or port > 0
    if parts.scheme == "http":
        return parts.hostname.lower() in LOCAL_HOSTS
    return False


# 规范化单个镜像基址，拒绝账号、查询串、片段与非安全传输。
def _normalize_url(url):
    try:
        parts = urllib.parse.urlsplit(url.strip())
        port = parts.port
    except (AttributeError, ValueError) as error:
        raise DependencyError("lock_invalid", str(url)) from error
    if parts.username is not None or parts.password is not None:
        raise DependencyError("lock_invalid", "credentials")
    if parts.query or parts.fragment:
        raise DependencyError("lock_invalid", str(url))
    host = (parts.hostname or "").lower()
    if not host:
        raise DependencyError("lock_invalid", str(url))
    if port is not None and port <= 0:
        raise DependencyError("lock_invalid", str(url))
    if parts.scheme == "https" or (parts.scheme == "http" and host in LOCAL_HOSTS):
        pass
    else:
        raise DependencyError("lock_invalid", str(url))
    name = host
    if ":" in host:
        name = "[" + host + "]"
    netloc = name if port is None else "%s:%d" % (name, port)
    path = parts.path.rstrip("/")
    return urllib.parse.urlunsplit((parts.scheme, netloc, path, "", ""))


# 校验单个配置项并补齐 id/name。
def _checked_index(item):
    if not isinstance(item, dict):
        raise DependencyError("lock_invalid", str(item))
    url = item.get("url")
    if not isinstance(url, str):
        raise DependencyError("lock_invalid", "index url")
    normalized = _normalize_url(url)
    identifier = item.get("id")
    name = item.get("name")
    if identifier is not None and (
        not isinstance(identifier, str) or not identifier.strip()
    ):
        raise DependencyError("lock_invalid", "index id")
    if name is not None and not isinstance(name, str):
        raise DependencyError("lock_invalid", "index name")
    return {
        "id": identifier or normalized,
        "name": name or identifier or normalized,
        "url": normalized,
    }


# 字符串与字典两种配置项统一成 {id,name,url}。
def _index_entry(item):
    if isinstance(item, str):
        return _checked_index({"url": item})
    return _checked_index(item)


# 校验并规范化宿主配置的镜像列表，官方 pypi 始终最后回退。
def normalize_indexes(configured):
    if configured is None:
        return [dict(item) for item in DEFAULT_INDEXES]
    if isinstance(configured, str) or not isinstance(configured, (list, tuple)):
        raise DependencyError("lock_invalid", "dependency_index")
    if not configured:
        return [dict(item) for item in DEFAULT_INDEXES]
    entries = []
    seen = set()
    for item in configured:
        entry = _index_entry(item)
        key = entry["url"].lower()
        if key in seen:
            continue
        seen.add(key)
        entries.append(entry)
    for item in DEFAULT_INDEXES:
        key = item["url"].lower()
        if key in seen:
            continue
        seen.add(key)
        entries.append(dict(item))
    official = None
    ordered = []
    for entry in entries:
        if entry["url"] == OFFICIAL_INDEX["url"]:
            official = entry
        else:
            ordered.append(entry)
    ordered.append(dict(OFFICIAL_INDEX) if official is None else official)
    return ordered


# 构造来源条目，只做格式转换，不注入默认镜像。
def _index_entries(indexes):
    if indexes is None:
        return [dict(item) for item in DEFAULT_INDEXES]
    if isinstance(indexes, str) or not isinstance(indexes, (list, tuple)):
        raise DependencyError("lock_invalid", "indexes")
    entries = []
    for item in indexes:
        if isinstance(item, str):
            url = item.rstrip("/")
            entries.append({"id": url, "name": url, "url": url})
        elif isinstance(item, dict) and isinstance(item.get("url"), str):
            entry = dict(item)
            entry["url"] = entry["url"].rstrip("/")
            entry.setdefault("id", entry["url"])
            entry.setdefault("name", entry["id"])
            entries.append(entry)
        else:
            raise DependencyError("lock_invalid", str(item))
    if not entries:
        return [dict(item) for item in DEFAULT_INDEXES]
    return entries


# 重定向处理器：限制跳转次数并拒绝降级到非 https（本机 http 例外）。
class _GuardedRedirectHandler(urllib.request.HTTPRedirectHandler):
    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _transport_allowed(newurl):
            fp.close()
            raise DependencyError("network_failed", "redirect " + newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER_LOCK = threading.Lock()
_OPENER = None


# 懒加载共享 opener，默认执行 HTTPS 证书校验。
def _shared_opener():
    global _OPENER
    with _OPENER_LOCK:
        if _OPENER is None:
            _OPENER = urllib.request.build_opener(
                _GuardedRedirectHandler(),
                urllib.request.HTTPSHandler(context=ssl.create_default_context()),
            )
        return _OPENER


# 默认 opener 接受 request 与超时并返回响应对象。
def _default_opener(request, timeout):
    return _shared_opener().open(request, timeout=timeout)


# 显式取消检查，避免把取消当作普通来源失败。
def _check_cancelled(cancelled):
    if cancelled is not None and cancelled():
        raise DependencyError("cancelled")


# 读取响应状态码，缺少时按成功处理。
def _status(response):
    value = getattr(response, "status", None)
    return value if isinstance(value, int) else 200


# 构造最小请求并经 opener 发送，拒绝非安全传输与 4xx/5xx。
def _request(opener, url, method, timeout, cancelled=None):
    _check_cancelled(cancelled)
    if not _transport_allowed(url):
        raise DependencyError("network_failed", "blocked " + url)
    request = urllib.request.Request(
        url, method=method, headers={"User-Agent": USER_AGENT}
    )
    try:
        response = opener(request, timeout)
    except DependencyError:
        raise
    except urllib.error.HTTPError as error:
        code = getattr(error, "code", 0)
        error.close()
        if code in (404, 410):
            raise DependencyError(NOT_FOUND, url) from error
        raise DependencyError("network_failed", "%s %s" % (code, url)) from error
    except Exception as error:
        raise DependencyError("network_failed", url) from error
    status = _status(response)
    if status >= 400:
        response.close()
        if status in (404, 410):
            raise DependencyError(NOT_FOUND, url)
        raise DependencyError("network_failed", "%s %s" % (status, url))
    return response


# 读取有限大小的响应体，超限即失败。
def _read_capped(response, limit, cancelled=None):
    chunks = []
    total = 0
    while True:
        _check_cancelled(cancelled)
        chunk = response.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise DependencyError("network_failed", "response too large")
        chunks.append(chunk)
    return b"".join(chunks)


# 从 wheel 文件名取分发名并按 PEP 503 规范化。
def _distribution(filename):
    return re.sub(r"[-_.]+", "-", filename.split("-", 1)[0]).lower()


# wheel 名称必须是单段 .whl 文件名。
def _check_wheel(filename):
    if (
        not isinstance(filename, str)
        or not filename.lower().endswith(".whl")
        or len(filename) > 255
        or ".." in filename
        or any(char in filename for char in "/\\:\x00")
    ):
        raise DependencyError("wheel_unsafe", str(filename))


# 摘要必须是 64 位小写十六进制。
def _check_digest(sha256):
    if not isinstance(sha256, str) or _SHA256.fullmatch(sha256) is None:
        raise DependencyError("lock_invalid", str(sha256))


# 去重并保持先后顺序。
def _unique(values):
    seen = set()
    result = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


# 收集 simple 页面里的 a 链接。
class _LinkParser(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        for name, value in attrs:
            if name == "href" and isinstance(value, str):
                self.hrefs.append(value)


# 探测单个索引，HEAD 失败时回退 GET 且只读首块。
def _probe_one(entry, timeout, opener, cancelled):
    url = entry["url"].rstrip("/") + "/simple/"
    started = time.perf_counter()
    try:
        _check_cancelled(cancelled)
        try:
            response = _request(opener, url, "HEAD", timeout, cancelled)
        except DependencyError as error:
            if error.reason == "cancelled":
                raise
            response = _request(opener, url, "GET", timeout, cancelled)
        try:
            response.read(MAX_PROBE_BYTES)
        finally:
            response.close()
    except DependencyError as error:
        result = dict(entry)
        result["error"] = error.reason
        return result
    except Exception:
        result = dict(entry)
        result["error"] = "network_failed"
        return result
    result = dict(entry)
    result["latency"] = round(time.perf_counter() - started, 4)
    return result


# 并发探测各索引的 /simple/ 可达性与首包延迟。
def probe_indexes(indexes, timeout=5.0, opener=None, cancelled=None):
    entries = _index_entries(indexes)
    opener = opener or _default_opener
    _check_cancelled(cancelled)
    workers = max(1, min(len(entries), MAX_PROBE_WORKERS))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(_probe_one, entry, timeout, opener, cancelled)
            for entry in entries
        ]
        results = [future.result() for future in futures]
    reachable = sorted(
        [item for item in results if "error" not in item],
        key=lambda item: item["latency"],
    )
    unreachable = [item for item in results if "error" in item]
    return reachable + unreachable


class IndexWheelSource:
    # 记录镜像列表、传输实现与结果回调。
    def __init__(self, indexes, opener=None, timeout=30.0, on_event=None):
        self.indexes = _index_entries(indexes)
        self.opener = opener or _default_opener
        self.timeout = timeout
        self.on_event = on_event

    # 依次尝试各索引下载 wheel 并按锁摘要校验。
    def fetch(self, filename, sha256, dest_dir, cancelled=None):
        _check_wheel(filename)
        _check_digest(sha256)
        distribution = _distribution(filename)
        hash_seen = False
        other_seen = False
        for entry in self.indexes:
            _check_cancelled(cancelled)
            label = entry.get("id") or entry["url"]
            try:
                path = self._fetch_from(
                    entry, filename, sha256, distribution, dest_dir, cancelled
                )
            except DependencyError as error:
                if error.reason == "cancelled":
                    raise
                if error.reason == "hash_mismatch":
                    hash_seen = True
                elif error.reason not in (NOT_FOUND, "wheel_missing"):
                    other_seen = True
                reason = "wheel_missing" if error.reason == NOT_FOUND else error.reason
                self._emit(label, "failed", reason)
                continue
            except Exception:
                other_seen = True
                self._emit(label, "failed", "network_failed")
                continue
            self._emit(label, "ok", None)
            return path
        if hash_seen:
            raise DependencyError("hash_mismatch", filename)
        if other_seen:
            raise DependencyError("network_failed", filename)
        raise DependencyError("wheel_missing", filename)

    # 从单个索引解析候选地址并依次尝试下载。
    def _fetch_from(self, entry, filename, sha256, distribution, dest_dir, cancelled):
        urls = self._candidates(entry["url"], distribution, filename, cancelled)
        if not urls:
            raise DependencyError("wheel_missing", filename)
        failure = None
        for url in urls:
            _check_cancelled(cancelled)
            if not _transport_allowed(url):
                continue

            # 延迟打开响应，交由 fetch_verified 边下载边校验。
            def stream(name, target=url):
                return self._stream(target, cancelled)

            try:
                return fetch_verified(
                    stream,
                    dest_dir,
                    filename,
                    sha256,
                    cancelled=cancelled,
                )
            except DependencyError as error:
                if error.reason == "cancelled":
                    raise
                if error.reason == "hash_mismatch":
                    raise
                failure = failure or error
            except Exception:
                failure = failure or DependencyError("network_failed", url)
        if failure is not None:
            raise failure
        raise DependencyError("wheel_missing", filename)

    # 打开下载链接并按块产出响应体，结束或异常时关闭响应。
    def _stream(self, url, cancelled):
        response = _request(self.opener, url, "GET", self.timeout, cancelled)
        try:
            while True:
                _check_cancelled(cancelled)
                chunk = response.read(262144)
                if not chunk:
                    break
                yield chunk
        finally:
            response.close()

    # JSON API 优先，失败或无匹配时回退 simple 页面。
    def _candidates(self, base, distribution, filename, cancelled):
        json_error = None
        try:
            urls = self._json_candidates(base, distribution, filename, cancelled)
        except DependencyError as error:
            if error.reason == "cancelled":
                raise
            json_error = error
            urls = []
        if urls:
            return urls
        try:
            urls = self._simple_candidates(
                base, distribution, filename, cancelled
            )
        except DependencyError as error:
            if error.reason == "cancelled":
                raise
            if json_error is not None and json_error.reason != NOT_FOUND:
                raise json_error from error
            raise
        if urls:
            return urls
        if json_error is not None and json_error.reason != NOT_FOUND:
            raise json_error
        return []

    # 从 PyPI JSON API 的 urls 与 releases 中按文件名匹配下载地址。
    def _json_candidates(self, base, distribution, filename, cancelled):
        url = base + "/pypi/" + distribution + "/json"
        response = _request(self.opener, url, "GET", self.timeout, cancelled)
        try:
            raw = _read_capped(response, MAX_JSON_BYTES, cancelled)
        finally:
            response.close()
        try:
            document = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as error:
            raise DependencyError("network_failed", "json " + url) from error
        if not isinstance(document, dict):
            raise DependencyError("network_failed", "json " + url)
        rows = []
        urls = document.get("urls")
        if isinstance(urls, list):
            rows.extend(urls)
        releases = document.get("releases")
        if isinstance(releases, dict):
            for value in releases.values():
                if isinstance(value, list):
                    rows.extend(value)
        found = []
        for row in rows:
            if not isinstance(row, dict) or row.get("filename") != filename:
                continue
            target = row.get("url")
            if isinstance(target, str) and target:
                found.append(urllib.parse.urljoin(url, target))
        return _unique(found)

    # 解析 simple 页面，命中文件名的 href 去掉片段后作为候选。
    def _simple_candidates(self, base, distribution, filename, cancelled):
        url = base + "/simple/" + distribution + "/"
        response = _request(self.opener, url, "GET", self.timeout, cancelled)
        try:
            raw = _read_capped(response, MAX_JSON_BYTES, cancelled)
        finally:
            response.close()
        parser = _LinkParser()
        try:
            parser.feed(raw.decode("utf-8", "replace"))
            parser.close()
        except Exception as error:
            raise DependencyError("network_failed", "simple " + url) from error
        found = []
        for href in parser.hrefs:
            absolute = urllib.parse.urljoin(url, href)
            parts = urllib.parse.urlsplit(absolute)
            segment = urllib.parse.unquote(
                parts.path.rstrip("/").rsplit("/", 1)[-1]
            )
            if segment != filename:
                continue
            found.append(
                urllib.parse.urlunsplit(
                    (parts.scheme, parts.netloc, parts.path, parts.query, "")
                )
            )
        return _unique(found)

    # 上报单个索引的结果，回调异常不影响下载。
    def _emit(self, index, result, reason):
        if self.on_event is None:
            return
        try:
            self.on_event({"index": index, "result": result, "reason": reason})
        except Exception:
            pass
