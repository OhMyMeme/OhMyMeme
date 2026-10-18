import hashlib
import json
import threading
import time
import urllib.error
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from ohmymeme.core.plugins.dependency_index import (
    DEFAULT_INDEXES,
    IndexWheelSource,
    normalize_indexes,
    probe_indexes,
)
from ohmymeme.core.plugins.dependency_materializer import (
    DependencyError,
    materialize,
)

WHEEL_NAME = "demo-1.0-py3-none-any.whl"


# 计算测试文件摘要。
def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# 生成最小合规的 wheel 成员集合。
def wheel_members(distribution="demo", version="1.0", module="demo"):
    dist_info = f"{distribution}-{version}.dist-info"
    return {
        f"{module}/__init__.py": "VALUE = 1\n",
        f"{dist_info}/METADATA": (
            f"Metadata-Version: 2.1\nName: {distribution}\nVersion: {version}\n"
        ),
        f"{dist_info}/WHEEL": (
            "Wheel-Version: 1.0\nGenerator: test\n"
            "Root-Is-Purelib: true\nTag: py3-none-any\n"
        ),
        f"{dist_info}/RECORD": "",
    }


# 写入合成 wheel 并返回路径。
def build_wheel(directory, filename=None):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    filename = filename or WHEEL_NAME
    path = directory / filename
    with zipfile.ZipFile(path, "w") as archive:
        for name, value in wheel_members().items():
            archive.writestr(name, value)
    return path


# 生成锁条目。
def lock_row(path, tag="py3-none-any"):
    return {
        "distribution": "demo",
        "version": "1.0",
        "filename": Path(path).name,
        "sha256": digest(path),
        "tag": tag,
    }


# 写入依赖锁。
def write_lock(path, rows):
    raw = json.dumps({"schema_version": 1, "wheels": rows}).encode("utf-8")
    Path(path).write_bytes(raw)
    return raw


# 列出只可能由物化产生的临时目录残留。
def leftovers(parent):
    return sorted(
        path.name
        for path in Path(parent).iterdir()
        if ".tmp-" in path.name or ".wheels-" in path.name
    )


# 从 wheel 文件名取规范化分发名。
def distribution(filename):
    return filename.split("-", 1)[0].lower()


# 模拟 opener 返回的最小响应对象。
class FakeResponse:
    # 保存响应体、状态与地址。
    def __init__(self, body=b"", status=200, url=""):
        self.body = body
        self.status = status
        self.url = url
        self.closed = False

    # 按需返回最多 size 字节并在结束时返回空块。
    def read(self, size=None):
        if size is None:
            data, self.body = self.body, b""
            return data
        data, self.body = self.body[:size], self.body[size:]
        return data

    # 标记响应已关闭。
    def close(self):
        self.closed = True

    # 返回最终地址。
    def geturl(self):
        return self.url


class Mirror:
    # 本机镜像桩，按模式返回 JSON、simple 页面与 wheel 字节。
    def __init__(
        self,
        wheel=b"",
        filename=WHEEL_NAME,
        mode="ok",
        json_mode="ok",
        simple_mode="ok",
        delay=0.0,
        redirect=None,
        probe_status=200,
    ):
        self.wheel = wheel
        self.filename = filename
        self.mode = mode
        self.json_mode = json_mode
        self.simple_mode = simple_mode
        self.delay = delay
        self.redirect = redirect
        self.probe_status = probe_status
        self.requests = []
        self.address = None
        self.server = None
        self.thread = None

    # 返回该镜像的服务基址。
    @property
    def base(self):
        host, port = self.address
        return "http://%s:%d" % (host, port)

    # 启动后台服务线程。
    def start(self):
        mirror = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, format, *args):
                pass

            def do_HEAD(self):
                mirror.handle(self, True)

            def do_GET(self):
                mirror.handle(self, False)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.address = self.server.server_address[:2]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    # 关闭服务并回收线程。
    def stop(self):
        if self.server is None:
            return
        server = self.server
        thread = self.thread
        self.server = None
        self.thread = None
        server.shutdown()
        server.server_close()
        if thread is not None:
            thread.join(5)

    # 按路径分派请求，HEAD 不写响应体。
    def handle(self, handler, head):
        time.sleep(self.delay)
        path = urllib.parse.urlsplit(handler.path).path
        self.requests.append(path)
        name = distribution(self.filename)
        if path == "/simple/":
            if self.probe_status != 200:
                self.reply(handler, self.probe_status, b"", head)
                return
            self.reply(handler, 200, b"<html></html>", head)
            return
        if path == "/pypi/" + name + "/json":
            if self.json_mode != "ok":
                self.reply(handler, 404, b"", head)
                return
            body = json.dumps(
                {
                    "urls": [
                        {
                            "filename": self.filename,
                            "url": self.base + "/files/" + self.filename,
                        }
                    ],
                    "releases": {},
                }
            ).encode("utf-8")
            self.reply(handler, 200, body, head, "application/json")
            return
        if path == "/simple/" + name + "/":
            if self.redirect is not None:
                self.reply(handler, 302, b"", head, redirect=self.redirect)
                return
            if self.simple_mode != "ok":
                self.reply(handler, 404, b"", head)
                return
            href = self.base + "/files/" + self.filename + "#sha256=" + "0" * 64
            body = (
                '<html><body><a href="%s">%s</a></body></html>'
                % (href, self.filename)
            ).encode("utf-8")
            self.reply(handler, 200, body, head)
            return
        if path == "/files/" + self.filename:
            data = self.wheel if self.mode == "ok" else self.wheel + b"tampered"
            self.reply(handler, 200, data, head, "application/octet-stream")
            return
        self.reply(handler, 404, b"", head)

    # 写回状态、长度与可选的 Location。
    def reply(
        self,
        handler,
        status,
        body,
        head,
        content_type="text/html",
        redirect=None,
    ):
        handler.send_response(status)
        handler.send_header("Content-Type", content_type)
        handler.send_header("Content-Length", str(len(body)))
        if redirect is not None:
            handler.send_header("Location", redirect)
        handler.end_headers()
        if not head:
            handler.wfile.write(body)


# 创建镜像并在用例结束时统一 shutdown。
@pytest.fixture
def mirror_factory():
    started = []

    def create(**kwargs):
        mirror = Mirror(**kwargs).start()
        started.append(mirror)
        return mirror

    yield create
    for mirror in started:
        mirror.stop()


# 镜像 A 缺包、B 篡改、C 正常时依次回退并记录事件。
def test_fallback_to_working_mirror(tmp_path, mirror_factory):
    wheel = build_wheel(tmp_path / "wheels")
    data = wheel.read_bytes()
    missing = mirror_factory(json_mode="missing", simple_mode="missing")
    tampered = mirror_factory(wheel=data, mode="tamper")
    good = mirror_factory(wheel=data)
    events = []
    source = IndexWheelSource(
        [
            {"id": "a", "url": missing.base},
            {"id": "b", "url": tampered.base},
            {"id": "c", "url": good.base},
        ],
        on_event=events.append,
    )
    path = source.fetch(WHEEL_NAME, digest(wheel), tmp_path / "downloads")
    assert path.read_bytes() == data
    assert [(event["index"], event["result"]) for event in events] == [
        ("a", "failed"),
        ("b", "failed"),
        ("c", "ok"),
    ]
    assert events[0]["reason"] == "wheel_missing"
    assert events[1]["reason"] == "hash_mismatch"
    assert events[2]["reason"] is None
    assert missing.requests == ["/pypi/demo/json", "/simple/demo/"]


# 全部镜像篡改时报哈希不符。
def test_all_tampered_raises_hash_mismatch(tmp_path, mirror_factory):
    wheel = build_wheel(tmp_path / "wheels")
    data = wheel.read_bytes()
    mirrors = [mirror_factory(wheel=data, mode="tamper") for _ in range(3)]
    events = []
    source = IndexWheelSource(
        [{"id": "m%d" % index, "url": item.base} for index, item in enumerate(mirrors)],
        on_event=events.append,
    )
    with pytest.raises(DependencyError) as error:
        source.fetch(WHEEL_NAME, digest(wheel), tmp_path / "downloads")
    assert error.value.reason == "hash_mismatch"
    assert [event["result"] for event in events] == ["failed"] * 3
    assert [event["reason"] for event in events] == ["hash_mismatch"] * 3


# 全部镜像缺包时报 wheel_missing。
def test_all_missing_raises_wheel_missing(tmp_path, mirror_factory):
    wheel = build_wheel(tmp_path / "wheels")
    mirrors = [
        mirror_factory(json_mode="missing", simple_mode="missing") for _ in range(3)
    ]
    events = []
    source = IndexWheelSource(
        [{"id": "m%d" % index, "url": item.base} for index, item in enumerate(mirrors)],
        on_event=events.append,
    )
    with pytest.raises(DependencyError) as error:
        source.fetch(WHEEL_NAME, digest(wheel), tmp_path / "downloads")
    assert error.value.reason == "wheel_missing"
    assert [event["reason"] for event in events] == ["wheel_missing"] * 3


# 镜像服务关闭后连接失败报 network_failed。
def test_closed_server_raises_network_failed(tmp_path, mirror_factory):
    wheel = build_wheel(tmp_path / "wheels")
    server = mirror_factory(wheel=wheel.read_bytes())
    base = server.base
    server.stop()
    source = IndexWheelSource([{"id": "gone", "url": base}], timeout=2.0)
    with pytest.raises(DependencyError) as error:
        source.fetch(WHEEL_NAME, digest(wheel), tmp_path / "downloads")
    assert error.value.reason == "network_failed"


# 探测结果按延迟升序且不可达项带 error 排在末尾。
def test_probe_orders_by_latency(tmp_path, mirror_factory):
    fast = mirror_factory()
    slow = mirror_factory(delay=0.15)
    result = probe_indexes(
        [
            {"id": "slow", "url": slow.base},
            {"id": "fast", "url": fast.base},
            {"id": "dead", "url": "http://127.0.0.1:1"},
        ]
    )
    assert [item["id"] for item in result] == ["fast", "slow", "dead"]
    assert result[0]["latency"] <= result[1]["latency"]
    assert "error" not in result[0]
    assert "error" in result[2]
    assert "latency" not in result[2]
    assert fast.requests == ["/simple/"]


# HEAD 被拒绝时探测回退 GET 并只读首块。
def test_probe_falls_back_to_get():
    methods = []

    def opener(request, timeout):
        methods.append(request.get_method())
        if request.get_method() == "HEAD":
            raise urllib.error.HTTPError(request.full_url, 405, "no", {}, None)
        return FakeResponse(b"x" * 10000, 200, request.full_url)

    result = probe_indexes(
        [{"id": "one", "url": "https://mirror.invalid"}], opener=opener
    )
    assert methods == ["HEAD", "GET"]
    assert result[0]["id"] == "one"
    assert result[0]["latency"] >= 0


# 空配置返回默认副本，且修改结果不影响模块常量。
def test_normalize_defaults_are_copied():
    assert isinstance(DEFAULT_INDEXES, tuple)
    assert [item["url"] for item in DEFAULT_INDEXES] == [
        "https://pypi.org",
        "https://pypi.tuna.tsinghua.edu.cn",
        "https://mirrors.aliyun.com/pypi",
        "https://pypi.mirrors.ustc.edu.cn",
    ]
    assert not any(item["url"].endswith("/simple") for item in DEFAULT_INDEXES)
    result = normalize_indexes(None)
    assert [item["id"] for item in result] == ["pypi", "tuna", "aliyun", "ustc"]
    result[0]["url"] = "https://changed.invalid"
    assert DEFAULT_INDEXES[0]["url"] == "https://pypi.org"
    assert normalize_indexes([]) == normalize_indexes(None)


# 自定义项排在最前且官方 pypi 固定最后回退。
def test_normalize_custom_first_official_last():
    result = normalize_indexes([{"id": "corp", "url": "https://corp.example/simple"}])
    assert result[0] == {
        "id": "corp",
        "name": "corp",
        "url": "https://corp.example/simple",
    }
    assert result[-1]["url"] == "https://pypi.org"
    assert [item["id"] for item in result] == [
        "corp",
        "tuna",
        "aliyun",
        "ustc",
        "pypi",
    ]
    text = normalize_indexes(["https://mirror.example.cn/simple/"])
    assert text[0]["url"] == "https://mirror.example.cn/simple"


# 去尾斜杠与重复项。
def test_normalize_dedupes_and_strips_slash():
    result = normalize_indexes(["https://pypi.org/", "https://pypi.org"])
    urls = [item["url"] for item in result]
    assert urls.count("https://pypi.org") == 1
    assert urls[-1] == "https://pypi.org"


@pytest.mark.parametrize(
    "value",
    [
        "http://example.com/pypi",
        "https://user:secret@example.com/simple",
        "https://example.com/simple?x=1",
        "https://example.com/simple#frag",
        "ftp://example.com/simple",
        123,
        {"url": "https://example.com", "id": 5},
        {"id": "x"},
    ],
)
# 非本机 http、账号、查询串、片段与非法类型统一拒绝。
def test_normalize_rejects_invalid_entries(value):
    with pytest.raises(DependencyError) as error:
        normalize_indexes([value])
    assert error.value.reason == "lock_invalid"


# 本机 http 允许用于测试镜像。
def test_normalize_accepts_local_http():
    result = normalize_indexes(
        ["http://127.0.0.1:8000/mirror/", "http://localhost/m"]
    )
    assert result[0]["url"] == "http://127.0.0.1:8000/mirror"
    assert result[1]["url"] == "http://localhost/m"


# 开始前取消直接报 cancelled 且不发起请求。
def test_fetch_cancelled_before_request(tmp_path):
    source = IndexWheelSource([{"id": "a", "url": "https://mirror.invalid"}])
    with pytest.raises(DependencyError) as error:
        source.fetch(WHEEL_NAME, "0" * 64, tmp_path, cancelled=lambda: True)
    assert error.value.reason == "cancelled"
    with pytest.raises(DependencyError) as probe_error:
        probe_indexes(
            [{"id": "a", "url": "https://mirror.invalid"}], cancelled=lambda: True
        )
    assert probe_error.value.reason == "cancelled"


# 下载过程中每块检查取消。
def test_fetch_cancelled_mid_download(tmp_path, mirror_factory):
    wheel = build_wheel(tmp_path / "wheels")
    server = mirror_factory(wheel=wheel.read_bytes())
    state = {"calls": 0}

    def cancelled():
        state["calls"] += 1
        return state["calls"] > 5

    source = IndexWheelSource([{"id": "m", "url": server.base}])
    with pytest.raises(DependencyError) as error:
        source.fetch(WHEEL_NAME, digest(wheel), tmp_path / "d", cancelled=cancelled)
    assert error.value.reason == "cancelled"


# 重定向到非 https 且非本机 http 时被拒绝。
def test_redirect_to_plain_http_is_rejected(tmp_path, mirror_factory):
    wheel = build_wheel(tmp_path / "wheels")
    server = mirror_factory(
        wheel=wheel.read_bytes(),
        json_mode="missing",
        redirect="http://example.com/evil.whl",
    )
    events = []
    source = IndexWheelSource(
        [{"id": "r", "url": server.base}], timeout=2.0, on_event=events.append
    )
    with pytest.raises(DependencyError) as error:
        source.fetch(WHEEL_NAME, digest(wheel), tmp_path / "downloads")
    assert error.value.reason == "network_failed"
    assert events[0]["reason"] == "network_failed"
    assert "/files/" + WHEEL_NAME not in server.requests


# simple 页面 href 的 sha256 片段被去掉。
def test_simple_page_fragment_is_stripped(tmp_path):
    wheel = build_wheel(tmp_path / "wheels")
    data = wheel.read_bytes()
    host = "https://mirror.invalid"
    page = (
        '<a href="%s/files/%s#sha256=%s">%s</a>'
        % (host, WHEEL_NAME, "f" * 64, WHEEL_NAME)
    ).encode("utf-8")
    seen = []

    def opener(request, timeout):
        seen.append(request.full_url)
        if request.full_url == host + "/pypi/demo/json":
            raise urllib.error.HTTPError(request.full_url, 404, "no", {}, None)
        if request.full_url == host + "/simple/demo/":
            return FakeResponse(page, 200, request.full_url)
        if request.full_url == host + "/files/" + WHEEL_NAME:
            return FakeResponse(data, 200, request.full_url)
        raise AssertionError(request.full_url)

    source = IndexWheelSource([{"id": "x", "url": host}], opener=opener)
    path = source.fetch(WHEEL_NAME, digest(wheel), tmp_path / "downloads")
    assert path.read_bytes() == data
    assert host + "/files/" + WHEEL_NAME in seen
    assert all("#" not in url for url in seen)


# 请求只带固定 User-Agent，不带 cookie 或认证头。
def test_requests_carry_only_fixed_user_agent(tmp_path):
    wheel = build_wheel(tmp_path / "wheels")
    data = wheel.read_bytes()
    host = "https://mirror.invalid"
    requests = []

    def opener(request, timeout):
        requests.append(request)
        if request.full_url == host + "/pypi/demo/json":
            body = json.dumps(
                {
                    "urls": [
                        {
                            "filename": WHEEL_NAME,
                            "url": host + "/files/" + WHEEL_NAME,
                        }
                    ]
                }
            ).encode("utf-8")
            return FakeResponse(body, 200, request.full_url)
        if request.full_url == host + "/files/" + WHEEL_NAME:
            return FakeResponse(data, 200, request.full_url)
        raise AssertionError(request.full_url)

    source = IndexWheelSource([{"id": "x", "url": host}], opener=opener)
    source.fetch(WHEEL_NAME, digest(wheel), tmp_path / "downloads")
    assert len(requests) == 2
    for request in requests:
        assert request.get_header("User-agent") == "OhMyMeme-dependency/1"
        assert not any(name.lower() == "cookie" for name in request.headers)
        assert not any(name.lower() == "authorization" for name in request.headers)


# 该来源可与 materialize 组合完成端到端物化。
def test_materialize_with_index_source(tmp_path, mirror_factory):
    wheel = build_wheel(tmp_path / "wheels")
    server = mirror_factory(wheel=wheel.read_bytes())
    lock = tmp_path / "dependencies.lock"
    write_lock(lock, [lock_row(wheel)])
    target = tmp_path / "payloads" / "py3-none-any"
    source = IndexWheelSource([{"id": "local", "url": server.base}])
    result = materialize(lock, "py3-none-any", target, [source])
    assert result == {
        "tag": "py3-none-any",
        "lock_sha256": hashlib.sha256(lock.read_bytes()).hexdigest(),
        "root": target,
    }
    assert (target / "site-packages" / "demo" / "__init__.py").read_text(
        "utf-8"
    ) == "VALUE = 1\n"
    assert leftovers(tmp_path / "payloads") == []
