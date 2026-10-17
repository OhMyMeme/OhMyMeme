import os
import sys
from importlib import metadata
from pathlib import Path

LOCAL_INVENTORY_GLOBS = (
    "boto3", "boto3-*.dist-info", "botocore", "botocore-*.dist-info",
    "s3transfer", "s3transfer-*.dist-info", "jmespath", "jmespath-*.dist-info",
    "dateutil", "python_dateutil-*.dist-info", "six.py", "six-*.dist-info",
    "urllib3", "urllib3-*.dist-info",
)
FAKE_BUCKET = "runtime-probe-bucket"
FAKE_PREFIX = "probe/"
FAKE_RESPONSE = {
    "IsTruncated": False, "Name": FAKE_BUCKET, "Prefix": FAKE_PREFIX,
    "MaxKeys": 1, "KeyCount": 1,
    "Contents": [{"Key": "probe/image.png", "Size": 7, "ETag": '"probe-etag"'}],
}


# 即使 Stubber 接线错误也禁止发送 HTTP 请求。
def _deny_network(*args, **kwargs):
    raise RuntimeError("runtime probe forbids network")


# 记录 distribution 的实际版本和元数据位置，不借用宿主版本表。
def _distributions(names, distribution=metadata.distribution):
    result = {}
    for name in names:
        installed = distribution(name)
        entry = next((item for item in installed.files or ()
                      if item.name == "METADATA" and item.parent.name.endswith(".dist-info")), None)
        if entry is None:
            raise RuntimeError("distribution METADATA missing: " + name)
        result[name] = {"version": installed.version,
                        "metadata": str(Path(installed.locate_file(entry)).resolve())}
    return result


# R2 使用独立 payload 的 S3 SDK，不引用相邻 provider 或真实账户。
def run(context, arguments):
    if type(arguments) is not dict or arguments:
        raise ValueError("probe accepts only an empty object")
    context.check_cancelled()
    import boto3
    import botocore
    import botocore.session
    import s3transfer
    import jmespath
    import dateutil
    import six
    import urllib3
    from botocore.config import Config
    from botocore.loaders import Loader
    from botocore.stub import Stubber

    data_root = Path(botocore.__file__).resolve().parent / "data"
    loader = Loader(extra_search_paths=[str(data_root)], include_default_search_paths=False)
    session = botocore.session.Session(session_vars={
        "profile": (None, None, None, None),
        "config_file": (None, None, os.devnull, None),
        "credentials_file": (None, None, os.devnull, None),
        "data_path": (None, None, None, None),
    })
    session.register_component("data_loader", loader)
    boto = boto3.session.Session(
        aws_access_key_id="probe-access-key", aws_secret_access_key="probe-secret-key",
        aws_session_token="probe-token", region_name="auto", botocore_session=session,
    )
    client = boto.client(
        "s3", endpoint_url="https://runtime-probe.invalid",
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"},
                      retries={"max_attempts": 0}, proxies={}),
    )
    client.meta.events.register_first("before-send.s3", _deny_network)
    client._endpoint.http_session.send = _deny_network
    try:
        with Stubber(client) as stubber:
            stubber.add_response("list_objects_v2", FAKE_RESPONSE, {
                "Bucket": FAKE_BUCKET, "Prefix": FAKE_PREFIX, "MaxKeys": 1,
            })
            response = client.list_objects_v2(Bucket=FAKE_BUCKET, Prefix=FAKE_PREFIX, MaxKeys=1)
            stubber.assert_no_pending_responses()
        if response != FAKE_RESPONSE:
            raise RuntimeError("stubbed list_objects_v2 response mismatch")
        context.check_cancelled()
        model_version = client.meta.service_model.api_version
    finally:
        client.close()
    context.report({"phase": "stubbed-object-store", "message": "R2 独立 SDK 模型和固定响应已校验"})
    modules = {"boto3": boto3, "botocore": botocore, "s3transfer": s3transfer,
               "jmespath": jmespath, "dateutil": dateutil, "six": six, "urllib3": urllib3}
    return {
        "ok": True, "scope": "r2-stubbed-primitives-only", "network_used": False,
        "production_provider_verified": False, "release_payload_verified": False,
        "checks": {"list_objects_v2": response},
        "modules": {name: str(Path(module.__file__).resolve()) for name, module in modules.items()},
        "data": {"loader_search_paths": list(loader.search_paths),
                 "service_model": str(data_root / "s3" / model_version),
                 "model_files": sorted(str(path) for path in (data_root / "s3" / model_version).glob("*.json*"))},
        "distributions": _distributions(("boto3", "botocore", "s3transfer", "jmespath", "python-dateutil", "six", "urllib3")),
        "environment": {"sys_path": list(sys.path), "site_loaded": "site" in sys.modules,
                        "isolated": bool(sys.flags.isolated), "no_site": bool(sys.flags.no_site),
                        "executable": sys.executable, "prefix": sys.prefix, "base_prefix": sys.base_prefix},
    }


class Probe:
    # 本插件自身入口，不 import 另一同步插件。
    def register(self, registrar):
        registrar.action("probe", run)


# 每次返回独立、尚未加载 boto 的探针实例。
def create_plugin():
    return Probe()


# 只验证入口和静态边界，不创建真实 client 或连接。
def test_unit_probe_contract():
    import ast
    from unittest.mock import Mock

    module = ast.parse(Path(__file__).read_text("utf-8"))
    allowed = {"os", "sys", "importlib", "pathlib"}
    for node in module.body:
        if isinstance(node, ast.Import):
            assert all(item.name.split(".")[0] in allowed for item in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.module.split(".")[0] in allowed
    registrar = Mock()
    first = create_plugin()
    assert first is not create_plugin()
    first.register(registrar)
    registrar.action.assert_called_once_with("probe", run)
    try:
        run(Mock(), {"unexpected": True})
    except ValueError:
        pass
    else:
        raise AssertionError("non-empty arguments accepted")


# helper 数据、元数据投影和禁止网络错误路径均使用纯标准库 mock。
def test_unit_response_and_network_guard():
    from pathlib import PurePosixPath
    from types import SimpleNamespace

    assert FAKE_RESPONSE["Contents"] == [{"Key": "probe/image.png", "Size": 7, "ETag": '"probe-etag"'}]
    entry = PurePosixPath("mock-1.dist-info/METADATA")
    fake = SimpleNamespace(files=[entry], version="1", locate_file=lambda path: path)
    assert _distributions(["mock"], lambda name: fake)["mock"]["version"] == "1"
    try:
        _deny_network()
    except RuntimeError as error:
        assert str(error) == "runtime probe forbids network"
    else:
        raise AssertionError("network guard did not fail")
