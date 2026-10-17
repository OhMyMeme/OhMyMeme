import io
import json
import re
import socket
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import ohmymeme_plugin_douyin as dy
import pytest
from ohmymeme_plugin_douyin import cli
from ohmymeme_plugin_douyin.abogus import ABogus
from ohmymeme_plugin_sdk import (
    PluginContext,
    Registrar,
    TaskCancelled,
    ValidationError,
    load_descriptor,
    validate_value,
)
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]


class Context(PluginContext):
    # 公共 service 桩；Cookie 不进入 settings 或任何存储。
    def __init__(self, workspace, cancelled=None):
        self.workspace = workspace
        self.settings = {}
        self.events, self.calls = [], []
        self.import_result = {"imported_ids": [101], "rejected": 0}
        super().__init__(
            "fixture", self.dispatch, report=self.events.append,
            cancelled=cancelled, uses=("library.import@1",),
        )

    def dispatch(self, service, method, arguments, timeout=None):
        # 真正检查相对 workfiles 已落盘，不只是工厂注册探针。
        self.calls.append((service, method, arguments))
        assert (service, method) == ("library.import@1", "import_batch")
        for item in arguments["items"]:
            assert not Path(item["path"]).is_absolute()
            assert (self.workspace / item["path"]).is_file()
        return self.import_result


class Cookies(dict):
    # 与 curl cookie setter 相同的最小接口。
    def set(self, key, value, **kwargs):
        self[key] = value


class Session:
    # 不持有真实 HTTP 连接，记录 close 及构造选项。
    def __init__(self):
        self.headers, self.cookies = {}, Cookies()
        self.closed = False

    def close(self):
        self.closed = True


def image_bytes():
    # 小图真实编码，验证 WebP/PNG 内容路径不靠 URL 扩展名。
    data = io.BytesIO()
    Image.new("RGB", (2, 2), "blue").save(data, "PNG")
    return data.getvalue()


def test_descriptor_registration_secrets_and_no_host_dependency():
    descriptor = load_descriptor(ROOT)
    registrar = Registrar(descriptor["actions"], descriptor["services"])
    dy.create_plugin().register(registrar)
    registrar.freeze()
    action = descriptor["actions"][0]
    assert action["input_schema"]["properties"]["cookie"]["x-secret"] is True
    assert descriptor["settings"]["schema"].get("properties", {}) == {}
    with pytest.raises(ValidationError):
        validate_value({"cookie": "must-not-save"}, descriptor["settings"]["schema"])
    assert descriptor["migrations"] == []
    assert all(
        not (ROOT / p["root"]).exists() for p in descriptor["runtime"]["payloads"]
    )
    assert "ohmymeme." not in Path(dy.__file__).read_text(encoding="utf-8")


def test_abogus_init_browser_and_dimensions():
    # 保留原 test_abogus 的默认寄存器/UA/平台/17 段浏览器断言。
    ab = ABogus()
    assert len(ab.ua_code) == 32 and ab.reg[0] == 1937774191
    assert ABogus(platform="Win32").browser.endswith("Win32")
    fields = ab.browser.split("|")
    assert len(fields) == 17 and fields[16] == "MacIntel"
    assert int(fields[2]) >= int(fields[0]) and int(fields[3]) >= int(fields[1])


def test_sm3_vectors_and_input_difference():
    result = ABogus.sm3_to_array("hello")
    assert isinstance(result, list) and len(result) == 32
    assert all(0 <= x <= 255 for x in result)
    assert ABogus.sm3_to_array("test_params") == ABogus.sm3_to_array("test_params")
    assert ABogus.sm3_to_array("input_a") != ABogus.sm3_to_array("input_b")


def test_rc4_roundtrip_and_empty():
    plain = "Hello, World! 12345"
    assert ABogus.rc4_encrypt(ABogus.rc4_encrypt(plain, "testkey"), "testkey") == plain
    assert ABogus.rc4_encrypt("", "key") == ""


@pytest.mark.parametrize("params,method", [
    ({"aid": "1128", "device_platform": "webapp"}, "GET"),
    ({"aid": "1128"}, "POST"), ("aid=1128&device_platform=webapp", "GET"),
])
def test_abogus_signature_formats(params, method):
    result = ABogus().get_value(params, method)
    assert isinstance(result, str) and result
    assert re.fullmatch(r"[A-Za-z0-9+/=_-]+", result)


def test_abogus_params_helpers_and_check_number():
    assert ABogus().get_value({"aid": "1128"}, "GET") != ABogus().get_value(
        {"aid": "6383"}, "GET"
    )
    assert len(ABogus.generate_string_1()) == 12
    assert ABogus.char_code_at("ABC") == [65, 66, 67]
    assert ABogus.end_check_num([1, 2, 3]) == 0
    assert ABogus.end_check_num([255, 0]) == 255


def test_cli_random_and_fingerprint_regressions():
    # 保留默认/自定义长度、字符集、UUID 分段、版本位及唯一性。
    assert len(cli.gen_random_str()) == 126
    assert len(cli.gen_random_str(50)) == 50
    assert cli.gen_random_str(100).isalnum()
    first, second = cli.gen_verify_fp(), cli.gen_verify_fp()
    assert first.startswith("verify_") and first != second
    uuid = first[-36:]
    assert uuid[14] == "4" and all(uuid[index] == "_" for index in (8, 13, 18, 23))
    assert [len(part) for part in uuid.split("_")] == [8, 4, 4, 4, 12]


def test_cli_shared_algorithm_forwarding(monkeypatch):
    random = Mock(return_value="shared")
    fingerprint = Mock(return_value="verify_shared")
    sign = Mock(return_value="shared-url")
    monkeypatch.setattr(dy, "_gen_random_str", random)
    monkeypatch.setattr(dy, "_gen_verify_fp", fingerprint)
    monkeypatch.setattr(dy, "_sign_url", sign)
    params = {"aid": "1128", "text": "a&中文"}
    assert cli.gen_random_str(17) == "shared"
    assert cli.gen_verify_fp() == "verify_shared"
    assert cli.sign_url("https://example.com", params, "POST") == "shared-url"
    random.assert_called_once_with(17)
    fingerprint.assert_called_once_with()
    sign.assert_called_once_with("https://example.com", params, "POST")
    assert params == {"aid": "1128", "text": "a&中文"}


def test_real_signing_url_params_and_no_mutation():
    params = {"aid": "1128", "device_platform": "webapp"}
    result = cli.sign_url("https://example.com/api", params)
    assert "aid=1128" in result and "device_platform=webapp" in result
    assert "msToken=" in result
    assert len(result.split("a_bogus=")[1]) > 10
    assert params == {"aid": "1128", "device_platform": "webapp"}
    other = cli.sign_url("https://example.com/api", {"aid": "6383"})
    assert result.split("a_bogus=")[1] != other.split("a_bogus=")[1]


def test_cli_forwards_download_limit(monkeypatch):
    provider = Mock()
    provider._fetch_sticker_list.return_value = [{"id": str(i)} for i in range(5)]
    monkeypatch.setattr(
        cli, "_plugin", lambda: SimpleNamespace(create_plugin=lambda: provider)
    )
    session = object()
    assert len(cli.fetch_sticker_list(session, 3)) == 3
    provider._fetch_sticker_list.assert_called_once_with(session, limit=3)
    assert cli.fetch_sticker_list(session, 0) == []


def test_cli_module_definition_is_lazy_and_missing_package_explained(monkeypatch):
    # 保留旧 CLI 独立模块加载不激活来源/HTTP 的断言。
    spec = spec_from_file_location("douyin_cli_import_probe", cli.__file__)
    module = module_from_spec(spec)
    load = Mock(side_effect=AssertionError("eager import"))
    monkeypatch.setattr(cli.importlib, "import_module", load)
    spec.loader.exec_module(module)
    load.assert_not_called()
    monkeypatch.setattr(
        cli.importlib, "import_module", Mock(side_effect=ModuleNotFoundError())
    )
    with pytest.raises(RuntimeError, match="plugins/source.douyin/src"):
        cli.sign_url("https://example.com", {})


def page(more=True, cursor=100):
    # 保留动画优先与 origin URL 选择的分页输入。
    sticker = {
        "id_str": "one",
        "static_url": {"url_list": ["https://example.com/static.png"]},
        "animate_url": {"url_list": [
            "https://example.com/preview.webp", "https://example.com/origin.webp"
        ]},
    }
    return {"custom_sticker_page_list": {
        "resources": [{"stickers": [sticker]}],
        "has_more": more, "next_cursor": cursor,
    }}


def test_shared_pagination_stops_at_limit_and_prefers_animated_origin(monkeypatch):
    request = Mock(return_value=SimpleNamespace(
        status_code=200, content=json.dumps(page()).encode()
    ))
    monkeypatch.setattr(dy, "_policy_request", request)
    result = dy.create_plugin()._fetch_sticker_list(object(), limit=1)
    assert result == [{"id": "one", "url": "https://example.com/origin.webp"}]
    request.assert_called_once()


def test_403_keeps_sign_failed_sentinel(monkeypatch):
    monkeypatch.setattr(
        dy, "_policy_request", Mock(return_value=SimpleNamespace(status_code=403))
    )
    assert dy.create_plugin()._fetch_sticker_list(object()) is None


@pytest.mark.parametrize("cursor", [0, 100])
def test_pagination_terminates_repeated_cursor(monkeypatch, cursor):
    response = SimpleNamespace(
        status_code=200, content=json.dumps(page(cursor=cursor)).encode()
    )
    request = Mock(return_value=response)
    monkeypatch.setattr(dy, "_policy_request", request)
    assert dy.create_plugin()._fetch_sticker_list(object())
    assert request.call_count == (1 if cursor == 0 else 2)


@pytest.mark.parametrize("phase", ["headers", "ttwid", "fingerprint", "cookie"])
@pytest.mark.parametrize("close_raises", [False, True])
def test_session_initialization_failure_closes_without_masking(
    monkeypatch, phase, close_raises
):
    # 旧回归中每个初始化阶段及二次 close 异常均保留。
    session = Session()
    failure = ValueError("initialization failed " + phase)
    close = session.close
    def closing_session():
        close()
        if close_raises:
            raise RuntimeError("secondary close failure")
    session.close = Mock(side_effect=closing_session)
    class BrokenCookies(Cookies):
        def set(self, key, value, **kwargs):
            super().set(key, value, **kwargs)
            if (phase, key) in (("ttwid", "ttwid"), ("cookie", "sessionid")):
                raise failure
    session.cookies = BrokenCookies()
    if phase == "headers":
        session.headers = Mock(update=Mock(side_effect=failure))
    if phase == "fingerprint":
        monkeypatch.setattr(dy, "_gen_verify_fp", Mock(side_effect=failure))
    monkeypatch.setattr(dy, "_get_ttwid", lambda session: "fixture-ttwid")
    monkeypatch.setattr(dy.requests, "Session", lambda **kwargs: session)
    with pytest.raises(ValueError) as error:
        dy._build_session("sessionid=fixture-value")
    assert error.value is failure
    assert session.closed and session.close.call_count == 1


def test_session_success_transfers_ownership(monkeypatch):
    session = Session()
    factory = Mock(return_value=session)
    monkeypatch.setattr(dy.requests, "Session", factory)
    monkeypatch.setattr(dy, "_get_ttwid", lambda session: "ttwid")
    assert dy._build_session("sessionid=fixture; csrftoken=other") is session
    assert not session.closed and session.cookies["sessionid"] == "fixture"
    assert session.cookies["csrftoken"] == "other"
    factory.assert_called_once_with(impersonate="chrome124")


@pytest.mark.parametrize("failed_key", ["sessionid", "csrftoken"])
def test_cookie_component_errors_never_escape(tmp_path, monkeypatch, failed_key):
    session = Session()
    tokens = {"sessionid": "wave-session-secret", "csrftoken": "wave-csrf-secret"}
    class BrokenCookies(Cookies):
        def set(self, key, value, **kwargs):
            super().set(key, value, **kwargs)
            if key == failed_key:
                raise ValueError("Cookie rejected: " + value)
    session.cookies = BrokenCookies()
    monkeypatch.setattr(dy.requests, "Session", lambda **kwargs: session)
    monkeypatch.setattr(dy, "_get_ttwid", lambda session: "fixture")
    context = Context(tmp_path)
    cookie = "; ".join(f"{key} = {value} " for key, value in tokens.items())
    result = dy.create_plugin().run_import(context, {"cookie": cookie})
    assert result["error_code"] == "exception" and session.closed
    output = json.dumps([result, context.events, context.calls, context.settings])
    assert cookie not in output
    assert all(value not in output for value in tokens.values())


@pytest.mark.parametrize("case", [
    "happy", "login-failed", "sign-failed", "empty", "download-failed",
    "invalid-sink", "exception",
])
def test_sdk_task_to_sink_and_failures(tmp_path, monkeypatch, case):
    context = Context(tmp_path)
    session = Session()
    if case == "exception":
        monkeypatch.setattr(
            dy, "_build_session", Mock(side_effect=RuntimeError("sessionid=secret"))
        )
    else:
        monkeypatch.setattr(dy, "_build_session", lambda cookie: session)
    monkeypatch.setattr(dy, "_check_login", lambda session: case != "login-failed")
    stickers = (
        None if case == "sign-failed" else (
            [] if case == "empty" else [
                {"id": "one", "url": "https://example.com/meme"}
            ]
        )
    )
    monkeypatch.setattr(
        dy.DouyinProvider, "_fetch_sticker_list", lambda *args: stickers
    )
    def download(url, directory, session, sticker_id):
        # 仅写任务目录假图；拒绝测试不写任何文件。
        if case == "download-failed":
            raise RuntimeError("secret")
        path = Path(directory) / "fixture.png"
        path.write_bytes(image_bytes())
        return str(path)
    monkeypatch.setattr(dy, "_download_sticker", download)
    if case == "invalid-sink":
        context.import_result = {"imported_ids": [True], "rejected": -1}
    descriptor = load_descriptor(ROOT)
    registrar = Registrar(descriptor["actions"], descriptor["services"])
    provider = dy.create_plugin()
    provider.register(registrar)
    registrar.freeze()
    result = registrar.dispatch("import", context, {"cookie": "sessionid=secret"})
    assert "secret" not in json.dumps([
        result, context.events, context.calls, context.settings
    ])
    assert provider._context is None
    if case != "exception":
        assert session.closed
    if case == "happy":
        assert result["status"] == "done" and result["imported"] == 1
    elif case == "download-failed":
        assert result["download_failed"] == 1 and result["imported"] == 0
    else:
        assert result["error_code"] == {
            "login-failed": "login_failed", "sign-failed": "sign_failed",
            "empty": "no_stickers", "invalid-sink": "exception",
            "exception": "exception",
        }[case]


def test_cancel_after_download_closes_and_never_submits(tmp_path, monkeypatch):
    cancelled = False
    context = Context(tmp_path, cancelled=lambda: cancelled)
    session = Session()
    monkeypatch.setattr(dy, "_build_session", lambda cookie: session)
    monkeypatch.setattr(dy, "_check_login", lambda session: True)
    monkeypatch.setattr(
        dy.DouyinProvider, "_fetch_sticker_list",
        lambda *args: [{"id": "one", "url": "fixture"}],
    )
    def download(*args):
        nonlocal cancelled
        cancelled = True
        path = tmp_path / "douyin/fixture.png"
        path.write_bytes(image_bytes())
        return str(path)
    monkeypatch.setattr(dy, "_download_sticker", download)
    with pytest.raises(TaskCancelled):
        dy.create_plugin().run_import(context, {"cookie": "secret"})
    assert session.closed and not context.calls
    assert context.events[-1]["status"] == "cancelled"


def test_pre_cancel_does_not_construct_session(tmp_path, monkeypatch):
    build = Mock()
    monkeypatch.setattr(dy, "_build_session", build)
    with pytest.raises(TaskCancelled):
        dy.create_plugin().run_import(
            Context(tmp_path, cancelled=lambda: True), {"cookie": "secret"}
        )
    build.assert_not_called()


def test_policy_request_pins_dns_disables_proxy_and_checks_redirect(monkeypatch):
    session = Mock()
    session.request.side_effect = [
        SimpleNamespace(
            status_code=302, headers={"Location": "https://127.0.0.1/private"}
        ),
        SimpleNamespace(status_code=200),
    ]
    # 对第二跳私网 DNS 的拒绝发生在第二次 HTTP 调用之前。
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *args: [
        (socket.AF_INET, 1, 6, "", (
            "127.0.0.1" if host == "127.0.0.1" else "93.184.216.34", 443
        ))
    ])
    with pytest.raises(dy.FetchRejected):
        dy._policy_request(session, "GET", "https://example.com/meme")
    assert session.request.call_count == 1
    kwargs = session.request.call_args.kwargs
    assert kwargs["allow_redirects"] is False and kwargs["proxies"] == {}
    assert kwargs["resolve"] == ["example.com:443:93.184.216.34"]
    assert kwargs["headers"]["Host"] == "example.com"


def test_download_decodes_before_write_and_keeps_format(tmp_path, monkeypatch):
    data = image_bytes()
    response = SimpleNamespace(content=data, raise_for_status=lambda: None)
    monkeypatch.setattr(dy, "_policy_request", Mock(return_value=response))
    path = Path(dy._download_sticker(
        "https://example.com/a.gif", str(tmp_path), object()
    ))
    assert path.suffix == ".png" and path.read_bytes() == data
    response.content = b"invalid bytes"
    with pytest.raises(dy.FetchRejected):
        dy._download_sticker("https://example.com/a.png", str(tmp_path), object())
    assert len(list(tmp_path.iterdir())) == 1
