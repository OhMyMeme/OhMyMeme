import http.server
import os
import threading
from dataclasses import dataclass
from pathlib import Path

import pytest
from PIL import Image

from ohmymeme.adapters.network import fetch_policy as fetch_module
from ohmymeme.adapters.network import releases
from ohmymeme.adapters.network.fetch_policy import (
    FetchLimitError,
    FetchPolicy,
    FetchRejected,
    validate_image_bytes,
)


@dataclass
class FakeResponse:
    status: int
    body: bytes
    headers: dict[str, str]

    def read(self, size=-1):
        if size < 0:
            size = len(self.body)
        chunk, self.body = self.body[:size], self.body[size:]
        return chunk

    def close(self):
        return None


class FakeResolver:
    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def resolve(self, hostname, port):
        self.calls.append((hostname, port))
        return self.answers.pop(0)


class FakeConnector:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.proxy_values = []

    def open(self, target, address, timeout, headers):
        self.calls.append((target, address, timeout, dict(headers)))
        self.proxy_values.append(
            tuple(
                os.environ.get(name)
                for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
            )
        )
        return self.responses.pop(0)


class FakeRedirect:
    def __init__(self, locations):
        self.locations = list(locations)

    def next_url(self, current_url, response):
        return self.locations.pop(0) if self.locations else None


def _png_bytes():
    output = __import__("io").BytesIO()
    Image.new("RGBA", (2, 2), (255, 0, 0, 255)).save(output, "PNG")
    return output.getvalue()


def test_policy_rejects_private_and_mapped_addresses():
    resolver = FakeResolver([["127.0.0.1"], ["::ffff:8.8.8.8"]])
    policy = FetchPolicy(resolver=resolver)

    with pytest.raises(FetchRejected):
        policy.fetch_bytes("https://public.example/image.png")
    with pytest.raises(FetchRejected):
        policy.fetch_bytes("https://public.example/image.png")


def test_policy_rejects_a_mixed_public_and_private_answer_set():
    resolver = FakeResolver([["93.184.216.34", "10.0.0.8"]])
    policy = FetchPolicy(resolver=resolver)

    with pytest.raises(FetchRejected):
        policy.fetch_bytes("https://public.example/image.png")


@pytest.mark.parametrize(
    "address",
    ["169.254.1.1", "224.0.0.1", "0.0.0.0", "192.0.2.1", "::1", "fe80::1"],
)
def test_policy_rejects_non_global_address_classes(address):
    policy = FetchPolicy(resolver=FakeResolver([[address]]))

    with pytest.raises(FetchRejected):
        policy.fetch_bytes("https://public.example/image.png")


def test_policy_rejects_loopback_before_real_local_http_server_receives_request():
    class Handler(http.server.BaseHTTPRequestHandler):
        request_count = 0

        def do_GET(self):
            type(self).request_count += 1
            self.send_response(200)
            self.end_headers()

        def log_message(self, format, *args):
            return None

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        policy = FetchPolicy(resolver=FakeResolver([["127.0.0.1"]]))

        with pytest.raises(FetchRejected):
            policy.fetch_bytes("https://public.example/image.png")

        assert Handler.request_count == 0
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def test_policy_requires_exact_trusted_cdn_host_and_https_443():
    resolver = FakeResolver([["93.184.216.34"]])
    connector = FakeConnector([FakeResponse(200, _png_bytes(), {})])
    policy = FetchPolicy(resolver=resolver, connector=connector)

    assert (
        policy.fetch_bytes(
            "https://cdn.example/image",
            trusted_hosts={"cdn.example"},
            image=True,
        )
        == _png_bytes()
    )
    with pytest.raises(FetchRejected):
        policy.fetch_bytes(
            "http://cdn.example/image", trusted_hosts={"cdn.example"}
        )
    with pytest.raises(FetchRejected):
        policy.fetch_bytes(
            "https://evil.cdn.example/image",
            trusted_hosts={"cdn.example"},
        )


def test_policy_rejects_credentials_and_nonstandard_ports():
    policy = FetchPolicy(resolver=FakeResolver([["93.184.216.34"]]))

    with pytest.raises(FetchRejected):
        policy.fetch_bytes("https://user:pass@public.example/image.png")
    with pytest.raises(FetchRejected):
        policy.fetch_bytes("https://public.example:8443/image.png")


def test_policy_overrides_caller_host_header_with_approved_authority():
    resolver = FakeResolver([["93.184.216.34"]])
    connector = FakeConnector([FakeResponse(200, _png_bytes(), {})])
    policy = FetchPolicy(resolver=resolver, connector=connector)

    policy.fetch_bytes(
        "https://public.example/image.png",
        headers={"Host": "evil.example"},
    )

    assert connector.calls[0][3]["Host"] == "public.example"


def test_policy_uses_one_total_deadline_for_connect_and_read(monkeypatch):
    resolver = FakeResolver([["93.184.216.34"]])
    connector = FakeConnector([FakeResponse(200, b"ok", {})])
    policy = FetchPolicy(resolver=resolver, connector=connector)
    ticks = iter((100.0, 100.0, 129.0, 131.0))
    monkeypatch.setattr(fetch_module.time, "monotonic", lambda: next(ticks))

    with pytest.raises(fetch_module.FetchTimeout):
        policy.fetch_bytes("https://public.example/data")


def test_original_image_download_ignores_legacy_disabled_setting(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from ohmymeme.adapters.config_store import Config
    from ohmymeme.composition.container import Container

    config_path = tmp_path / "config.json"
    config_path.write_text('{"try_original_image": false}', encoding="utf-8")
    config = Config(config_path)
    image = _png_bytes()
    resolver = FakeResolver([["93.184.216.34"]])
    connector = FakeConnector([FakeResponse(200, image, {})])
    container = SimpleNamespace(
        config=config,
        fetch_policy=FetchPolicy(resolver=resolver, connector=connector),
    )
    imported = []

    def import_paths(paths):
        imported.extend(Path(path) for path in paths)
        assert imported[0].read_bytes() == image
        return {"ids": [7], "rejected": 0}

    controller = Container.create_import_controller(
        container, Mock(), import_paths, Mock(), "main"
    )
    result = controller.download_original_image(
        " https://public.example/image.png@preview?size=large "
    )

    assert result == {"ok": True, "id": 7}
    assert resolver.calls == [("public.example", 443)]
    assert len(connector.calls) == 1
    assert connector.calls[0][0].request_target == "/image.png?size=large"
    assert len(imported) == 1
    assert not imported[0].exists()
    assert "try_original_image" not in config.to_dict()
    config.save()
    assert "try_original_image" not in config_path.read_text(encoding="utf-8")


def test_updater_download_seam_uses_atomic_policy_destination(tmp_path, monkeypatch):
    class Policy:
        def download_to(self, url, destination, **kwargs):
            destination.write_bytes(b"release")
            if kwargs["progress"]:
                kwargs["progress"](7, 7)

    progress = []
    monkeypatch.setattr(releases, "MIRRORS", ())

    releases.ReleaseClient(Policy()).download(
        "https://public.example/release.bin",
        str(tmp_path / "release.bin"),
        lambda done, size, total: progress.append((done, size, total)),
        "a" * 64,
        lambda: False,
    )
    assert (tmp_path / "release.bin").read_bytes() == b"release"
    assert progress == [(0, 8192, 7)]
    assert not (tmp_path / "release.bin.fetching").exists()


def test_policy_pins_socket_peer_and_re_resolves_each_redirect():
    resolver = FakeResolver([["93.184.216.34"], ["93.184.216.35"]])
    connector = FakeConnector(
        [
            FakeResponse(302, b"", {"Location": "https://cdn.example/image.png"}),
            FakeResponse(200, _png_bytes(), {"Content-Length": "74"}),
        ]
    )
    policy = FetchPolicy(
        resolver=resolver,
        connector=connector,
        redirect=FakeRedirect(["https://cdn.example/image.png"]),
    )

    result = policy.fetch_bytes("https://public.example/image.png", image=True)

    assert result == _png_bytes()
    assert [call[1].ip for call in connector.calls] == [
        "93.184.216.34",
        "93.184.216.35",
    ]
    assert resolver.calls == [("public.example", 443), ("cdn.example", 443)]
    assert all(
        call[0].hostname in ("public.example", "cdn.example")
        for call in connector.calls
    )


def test_default_connectors_use_numeric_peer_and_original_tls_hostname(monkeypatch):
    class FakeSocket:
        def __init__(self):
            self.peer = None
            self.timeout = None

        def settimeout(self, value):
            self.timeout = value

        def connect(self, peer):
            self.peer = peer

        def close(self):
            return None

    class FakeContext:
        def __init__(self):
            self.hostname = None

        def wrap_socket(self, sock, server_hostname):
            self.hostname = server_hostname
            return sock

    http_socket = FakeSocket()
    monkeypatch.setattr(fetch_module.socket, "socket", lambda *args: http_socket)
    http_target = fetch_module.FetchTarget(
        "http", "public.example", 80, "public.example", "/"
    )
    http_address = fetch_module.ResolvedAddress(
        2, ("93.184.216.34", 80), "93.184.216.34"
    )
    http_connection = fetch_module._PinnedHTTPConnection(http_target, http_address, 10)
    http_connection.connect()
    assert http_socket.peer == ("93.184.216.34", 80)

    https_socket = FakeSocket()
    monkeypatch.setattr(fetch_module.socket, "socket", lambda *args: https_socket)
    https_target = fetch_module.FetchTarget(
        "https", "public.example", 443, "public.example", "/"
    )
    https_address = fetch_module.ResolvedAddress(
        2, ("93.184.216.35", 443), "93.184.216.35"
    )
    https_connection = fetch_module._PinnedHTTPSConnection(
        https_target, https_address, 10
    )
    context = FakeContext()
    https_connection._context = context
    https_connection.connect()
    assert https_socket.peer == ("93.184.216.35", 443)
    assert context.hostname == "public.example"


def test_direct_connector_reaches_real_local_http_server_with_authority_header():
    class Handler(http.server.BaseHTTPRequestHandler):
        request_count = 0
        received_host = ""

        def do_GET(self):
            type(self).request_count += 1
            type(self).received_host = self.headers.get("Host", "")
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"local-ok")

        def log_message(self, format, *args):
            return None

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        port = server.server_address[1]
        target = fetch_module.FetchTarget(
            "http", "127.0.0.1", port, f"127.0.0.1:{port}", "/"
        )
        address = fetch_module.ResolvedAddress(
            fetch_module.socket.AF_INET, ("127.0.0.1", port), "127.0.0.1"
        )
        response = fetch_module._DirectConnector().open(
            target, address, 10, {"Host": "evil.example"}
        )
        try:
            assert response.read() == b"local-ok"
        finally:
            response.close()
        assert Handler.request_count == 1
        assert Handler.received_host == f"127.0.0.1:{port}"
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def test_policy_ignores_proxy_environment_during_connector(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9")
    resolver = FakeResolver([["93.184.216.34"]])
    connector = FakeConnector([FakeResponse(200, _png_bytes(), {})])
    policy = FetchPolicy(resolver=resolver, connector=connector)

    policy.fetch_bytes("https://public.example/image.png", image=True)

    assert connector.proxy_values == [(None, None, None)]
    assert os.environ["HTTP_PROXY"] == "http://127.0.0.1:9"


def test_download_to_accepts_a_wider_limit_and_still_rejects_oversize(tmp_path):
    # 更新包超过默认 20MiB 边界；显式上限放宽后成功，超限仍抛 FetchLimitError。
    body = b"x" * (21 * 1024 * 1024)
    resolver = FakeResolver([["93.184.216.34"], ["93.184.216.34"]])
    connector = FakeConnector(
        [FakeResponse(200, body, {}), FakeResponse(200, body, {})]
    )
    policy = FetchPolicy(resolver=resolver, connector=connector)

    destination = policy.download_to(
        "https://public.example/release.bin",
        tmp_path / "release.bin",
        max_bytes=64 * 1024 * 1024,
    )
    assert destination.read_bytes() == body

    with pytest.raises(FetchLimitError):
        policy.download_to(
            "https://public.example/release.bin",
            tmp_path / "oversize.bin",
            max_bytes=1024,
        )
    assert not (tmp_path / "oversize.bin").exists()


def test_policy_rejects_oversize_and_bad_image_without_partial_result():
    resolver = FakeResolver([["93.184.216.34"], ["93.184.216.34"]])
    connector = FakeConnector(
        [
            FakeResponse(200, b"x" * (20 * 1024 * 1024 + 1), {}),
            FakeResponse(200, b"not an image", {}),
        ]
    )
    policy = FetchPolicy(resolver=resolver, connector=connector)

    with pytest.raises(FetchLimitError):
        policy.fetch_bytes("https://public.example/a.bin")
    with pytest.raises(FetchRejected):
        policy.fetch_bytes("https://public.example/a.png", image=True)


def test_validate_image_bytes_rejects_zero_dimension_and_accepts_magic():
    assert validate_image_bytes(_png_bytes()) == ".png"
    with pytest.raises(FetchRejected):
        validate_image_bytes(b"RIFF0000WEBP", max_pixels=2560)


def test_fake_ip_proxy_range_is_allowed_but_other_private_ranges_are_not():
    # Clash/Surge fake-IP 解析到 RFC 2544 基准网段时放行更新检查
    from ohmymeme.adapters.network import fetch_policy_validation as validation

    assert validation._safe_ip("198.18.0.7") is True
    assert validation._safe_ip("198.19.255.254") is True
    assert validation._safe_ip("8.8.8.8") is True
    assert validation._safe_ip("192.168.1.1") is False
    assert validation._safe_ip("10.0.0.1") is False
    assert validation._safe_ip("127.0.0.1") is False
    assert validation._safe_ip("169.254.1.1") is False
    assert validation._safe_ip("::ffff:198.18.0.7") is False
