import ast
import json
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from ohmymeme_plugin_sdk import (
    HOST_API_VERSION,
    LIBRARY_EXPORT_PREVIEW,
    LIBRARY_PATCH_METADATA,
    LIBRARY_QUERY,
    ImportResult,
    PluginContext,
    Registrar,
    TaskCancelled,
    ValidationError,
    apply_defaults,
    descriptor_schema,
    load_descriptor,
    localize_descriptor,
    logged_action,
    normalize_descriptor,
    permission_for_call,
    validate_schema,
    validate_value,
)
from ohmymeme_plugin_sdk.descriptor import (
    host_api_matches,
    validate_action_arguments,
    validate_action_result,
)
from ohmymeme_plugin_sdk.worker import PluginWorker, WorkerContext


def test_library_features_and_host_version():
    assert HOST_API_VERSION == "3.2.0"
    for expression in (">=3,<4", ">=3.0,<4", ">=3.1,<4", ">=3.2,<4"):
        assert host_api_matches(expression)
    assert not host_api_matches(">=3.3,<4")
    assert not host_api_matches(">=3.1,<4", "3.0.0")
    for feature in (LIBRARY_QUERY, LIBRARY_EXPORT_PREVIEW, LIBRARY_PATCH_METADATA):
        service, method = feature.split("/")
        expected = "library.write" if method == "patch_metadata" else "library.read"
        assert permission_for_call(service, method) == expected


@pytest.mark.parametrize("expression,version,expected", [
    (">=3.0,<4", "3.1.0", True),
    (">=3.0,<4", "4.0", False),
    (">=3.1,<4", "3.0", False),
    ("==3", "3.0.0", True),
    (">=3.0.0,<4", "3.0.0-rc.1", False),
    (">=3.0.0-rc.1,<4", "3.0.0-rc.2+build.1", True),
])
def test_host_api_range(expression, version, expected):
    assert host_api_matches(expression, version) is expected


def test_extension_dependencies_have_valid_version_ranges():
    value = document()
    value["extension_dependencies"] = [{"id": "vendor.other", "version": ">=1.2,<2"}]
    assert normalize_descriptor(value)["extension_dependencies"] == value["extension_dependencies"]
    for dependencies in (["vendor.other"], [{"id": "vendor.other", "version": "*"}],
                         [{"id": value["id"], "version": ">=1"}],
                         [{"id": "vendor.other", "version": ">=1"}] * 2):
        changed = deepcopy(value)
        changed["extension_dependencies"] = dependencies
        with pytest.raises(ValidationError):
            normalize_descriptor(changed)


def test_context_host_snapshot_and_command_are_copied():
    host = {"host_api": "3.0", "features": ["events@1", "x-commands"]}
    ctx = PluginContext("t", lambda *a, **k: {}, host=host,
                        command=lambda name, args: {"name": name, "args": args})
    host["features"].clear()
    assert ctx.supports("events@1")
    ctx.host["features"].clear()
    assert ctx.supports("events@1")
    assert ctx.command("other.run", {"x": 1}) == {"name": "other.run", "args": {"x": 1}}


def test_v3_declarations_resolve_and_reject_bad_cross_references():
    raw = document()
    raw["locales"] = {"zh-CN": {"display_name": "来源", "settings": {"folder": "目录"}}}
    raw["contributes"][0]["commands"] = [{"id": "example.run", "action": "import"}]
    result = normalize_descriptor(raw)
    assert result["locales"]["zh-CN"]["settings"]["folder"] == "目录"
    localized = localize_descriptor(result, "zh-CN")
    assert localized["display_name"] == "来源"
    assert localized["settings"]["schema"]["properties"]["folder"]["title"] == "目录"
    assert result["contributes"][0]["commands"][0]["action"] == "import"
    for change in (
        lambda value: value["locales"]["zh-CN"]["settings"].update(missing="错误"),
        lambda value: value["contributes"][0]["commands"][0].update(action="missing"),
        lambda value: value["contributes"][0]["view"].update(assets_root="other"),
        lambda value: value.update(permissions={}),
        lambda value: value["services"][0].update(uses=["dialog@1"]),
    ):
        value = deepcopy(raw)
        change(value)
        with pytest.raises(ValidationError):
            normalize_descriptor(value)


@pytest.mark.parametrize("service,permission", [
    ("library.import@1", {"library": ["write"]}),
    ("library@1", {"library": ["read"]}),
    ("dialog@1", {"ui": ["dialog"]}),
    ("notify@1", {"ui": ["notify"]}),
    ("clipboard@1", {"ui": ["clipboard.write"]}),
])
def test_service_uses_require_corresponding_declared_permission(service, permission):
    value = document()
    value["actions"] = []
    value["contributes"] = []
    value["services"][0]["uses"] = [service]
    if service == "dialog@1":
        value["services"][0]["interaction"] = "dialog"
    value["permissions"] = permission
    normalize_descriptor(value)
    value["permissions"] = {}
    with pytest.raises(ValidationError, match="permission_not_declared"):
        normalize_descriptor(value)


def test_worker_context_checks_library_method_permission(tmp_path):
    import threading

    class Channel:
        def call(self, method, params, timeout=None):
            return {"method": params["method"]}

    ctx = WorkerContext(
        "task", Channel(), threading.Event(), ["library@1"],
        {"workspace": str(tmp_path)}, permissions={"library": ["read"]},
    )
    assert ctx.call("library@1", "snapshot", {}) == {"method": "snapshot"}
    with pytest.raises(ValueError, match="permission_not_declared"):
        ctx.call("library@1", "apply_metadata", {})
    assert permission_for_call("library.import@1", "import_batch") == "library.write"
    assert permission_for_call("library@1", "snapshot") == "library.read"
    assert permission_for_call("library@1", "apply_metadata") == "library.write"
    assert permission_for_call("storage@1", "get") is None


def test_path_grant_schema_and_callback(tmp_path):
    schema = {"type": "string", "default": "", "x-path-grant": {
        "kind": "directory", "mode": "read"}}
    validate_schema(schema)
    with pytest.raises(ValidationError):
        validate_schema({**schema, "default": "/legacy"})
    calls = []
    def callback(service, method, args, timeout=None):
        calls.append((service, method, args))
        return {"path": str(tmp_path)}
    ctx = PluginContext("task", callback, uses=["resource@1"])
    assert ctx.resolve_path("opaque-token", "read") == str(tmp_path)
    assert calls == [("resource@1", "path.resolve", {
        "grant_id": "opaque-token", "mode": "read"})]
    with pytest.raises(ValueError, match="migration_required"):
        ctx.resolve_path(str(tmp_path), "read")
    with pytest.raises(ValueError, match="migration_required"):
        ctx.resolve_path("C:\\legacy\\path", "read")


def test_dialog_interaction_and_scheduled_tasks_are_consistent():
    value = document()
    value["permissions"]["ui"] = ["dialog"]
    value["actions"][0]["uses"].append("dialog@1")
    with pytest.raises(ValidationError, match="interaction"):
        normalize_descriptor(value)
    value["actions"][0]["interaction"] = "dialog"
    normalize_descriptor(value)
    value["triggers"] = [{"id": "start", "type": "startup", "action": "import"}]
    with pytest.raises(ValidationError, match="trigger requires task"):
        normalize_descriptor(value)


def test_iframe_background_requires_cancellable_task():
    value = document()
    action = value["actions"][0]
    assert "background" not in normalize_descriptor(value)["actions"][0]
    action["background"] = True
    assert normalize_descriptor(value)["actions"][0]["background"] is True
    action["task"]["cancellable"] = False
    with pytest.raises(ValidationError, match="must be cancellable"):
        normalize_descriptor(value)
    action["execution"] = "request"
    with pytest.raises(ValidationError, match="requires task execution"):
        normalize_descriptor(value)


def test_unknown_point_is_validated_but_does_not_imply_host_support():
    value = document()
    value["contributes"][0]["point"] = "vendor.custom"
    assert normalize_descriptor(value)["contributes"][0]["point"] == "vendor.custom"
    value["contributes"][0]["action"] = "import"
    with pytest.raises(ValidationError, match="view or action"):
        normalize_descriptor(value)


def test_event_ack_only_after_success(tmp_path):
    worker = PluginWorker("example", tmp_path, tmp_path, "1")
    events = []
    registrar = Registrar([], [], ["library.changed"])
    registrar.event("library.changed", lambda value: events.append(value))
    worker._registrar = registrar.freeze()
    class Channel:
        def call(self, method, value):
            events.append((method, value))
    worker.channel = Channel()
    worker.handle_notification("event.deliver", {"event_id": "e1", "token": "t1", "topic": "library.changed", "payload": {}})
    assert events[-1] == ("event.ack", {"event_id": "e1", "token": "t1"})
    worker.handle_notification("event.deliver", {"event_id": "e2", "token": "t2", "topic": "unknown", "payload": {}})
    assert len(events) == 2
    worker.handle_notification("event.deliver", {"event_id": "e1", "topic": "library.changed", "payload": {}})
    assert len(events) == 2
    worker.handle_notification("event.deliver", {"event_id": "e1", "token": "t3", "topic": "library.changed", "payload": {}})
    assert events[-1] == ("event.ack", {"event_id": "e1", "token": "t3"})


def test_failed_event_handler_never_acknowledges(tmp_path):
    worker = PluginWorker("example", tmp_path, tmp_path, "1")
    registrar = Registrar([], [], ["library.changed"])
    def fail(event):
        raise ValueError("handler failed")
    registrar.event("library.changed", fail)
    worker._registrar = registrar.freeze()
    class Channel:
        def call(self, method, value):
            pytest.fail("failed handler must not acknowledge")
    worker.channel = Channel()
    worker.handle_notification("event.deliver", {"event_id": "e", "token": "t", "topic": "library.changed", "payload": {}})


def test_worker_negotiates_protocol_and_host_before_loading_plugin(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from ohmymeme_plugin_sdk.rpc import RpcError
    from ohmymeme_plugin_sdk import worker as worker_module

    raw = document()
    payload = tmp_path / "payload/python"
    (payload / "site-packages").mkdir(parents=True)
    (tmp_path / "plugin.json").write_text(json.dumps(raw), encoding="utf-8")
    class Plugin:
        def register(self, registrar):
            registrar.action("import", lambda ctx, args: {})
            registrar.service("storage", lambda ctx, args: None)
    original_import = worker_module.importlib.import_module
    monkeypatch.setattr(worker_module.importlib, "import_module", lambda name: SimpleNamespace(
        __file__=str(payload / "site-packages" / "entry.py"), create_plugin=Plugin,
    ) if name == "example_unknown" else original_import(name))
    params = {"plugin_id": raw["id"], "generation": "1", "protocol_version": 3,
              "host": {"host_api": "3.0", "features": ["events@1"]}}
    worker = PluginWorker(raw["id"], tmp_path, payload, "1")
    with pytest.raises(RpcError, match="protocol_mismatch"):
        worker.initialize({**params, "protocol_version": 2})
    with pytest.raises(RpcError, match="protocol_mismatch"):
        worker.initialize({**params, "host": {"host_api": "4.0", "features": []}})
    assert worker.initialize(params)["protocol_version"] == 3
    assert worker._host == params["host"] and worker._host is not params["host"]


# 构造没有任何宿主已知品牌或实现包的声明。
def document():
    return {
        "schema_version": 3,
        "id": "example.unknown",
        "version": "1.0.0",
        "display_name": "未知本地来源",
        "permissions": {"library": ["write"], "background": {"tasks": 1}},
        "engines": {"host_api": ">=3.0,<4"},
        "runtime": {
            "entry_point": {
                "group": "ohmymeme.plugins.v3",
                "name": "example.unknown",
                "value": "example_unknown:create_plugin",
            },
            "payloads": [{"tag": "py3-none-any", "root": "payload/python"}],
        },
        "settings": {
            "version": 1,
            "schema": {
                "type": "object",
                "properties": {"folder": {"type": "string", "default": ""}},
                "additionalProperties": False,
            },
        },
        "actions": [{
            "id": "import",
            "execution": "task",
            "input_schema": {"type": "object"},
            "result_schema": {
                "type": "object",
                "required": ["imported_ids", "rejected"],
                "properties": {
                    "imported_ids": {"type": "array", "items": {"type": "integer"}},
                    "rejected": {"type": "integer", "minimum": 0},
                },
                "additionalProperties": False,
            },
            "task": {
                "cancellable": True, "concurrency": "single",
                "resources": ["library.write"],
            },
            "uses": ["library.import@1"],
        }],
        "services": [{
            "id": "storage", "protocol": "object-store", "version": 1,
            "open_schema": {"type": "object"}, "uses": [],
        }],
        "contributes": [{
            "id": "entry", "point": "import.dialog", "label": "导入",
            "icon": "ui/icon.png",
            "view": {"kind": "iframe", "entry": "ui/index.html", "assets_root": "ui"},
            "actions": ["import"],
        }],
        "resources": [], "migrations": [],
    }


def test_transactional_library_access_is_an_explicit_task_resource():
    # 长驻任务只在回调期间写图库，不能被迫全程持有图库互斥。
    value = document()
    value["actions"][0]["task"]["resources"] = ["library.transaction"]
    assert normalize_descriptor(value)["actions"][0]["task"]["resources"] == ["library.transaction"]


def search_document():
    value = document()
    value["engines"]["host_api"] = ">=3.2,<4"
    value["actions"][0].update(
        uses=[],
        input_schema={
            "type": "object", "additionalProperties": False,
            "required": ["version", "query", "image_id", "limit"],
            "properties": {
                "version": {"type": "integer"}, "query": {"type": "string"},
                "image_id": {"type": "integer"}, "limit": {"type": "integer"},
            },
        },
        result_schema={
            "type": "object", "additionalProperties": False,
            "required": ["version", "hits", "error_code"],
            "properties": {
                "version": {"type": "integer"}, "error_code": {"type": "string"},
                "hits": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False,
                    "required": ["id", "score"],
                    "properties": {
                        "id": {"type": "integer"}, "score": {"type": "number"},
                    },
                }},
            },
        },
    )
    value["contributes"] = [{
        "id": "search", "point": "main.search_provider", "label": "搜索",
        "action": "import",
    }]
    return value


def test_search_provider_declaration_requires_cancellable_task_and_schema():
    value = search_document()
    normalize_descriptor(value)
    for change in (
        lambda action: action["task"].update(cancellable=False),
        lambda action: action.update(background=True),
        lambda action: action.update(input_schema={"type": "object"}),
        lambda action: action["result_schema"]["properties"]["hits"]["items"]
        ["properties"].update(score={"type": "string"}),
    ):
        changed = deepcopy(value)
        change(changed["actions"][0])
        with pytest.raises(ValidationError, match="search_provider"):
            normalize_descriptor(changed)
    action = value["actions"][0]
    action.pop("task")
    action["execution"] = "request"
    with pytest.raises(ValidationError, match="search_provider"):
        normalize_descriptor(value)


def test_search_provider_fixed_input_and_output_values():
    descriptor = normalize_descriptor(search_document())
    action = descriptor["actions"][0]
    text = {"version": 1, "query": "猫", "image_id": 0, "limit": 2}
    image = {**text, "query": "", "image_id": 5}
    for arguments in (text, image):
        assert validate_action_arguments(descriptor, action, arguments) == arguments
    for changes in (
        {"query": ""}, {"image_id": 1}, {"query": "x" * 501}, {"limit": 0},
        {"limit": 101}, {"version": 2}, {"image_id": -1}, {"limit": True},
        {"version": True}, {"query": None}, {"extra": 1},
        {"query": "  "}, {"query": " ", "image_id": 1},
        {"query": "", "image_id": 2**53},
    ):
        with pytest.raises(ValidationError):
            validate_action_arguments(descriptor, action, {**text, **changes})
    result = {"version": 1, "hits": [{"id": 5, "score": -0.5}], "error_code": ""}
    assert validate_action_result(descriptor, action, result, text) == result
    assert validate_action_result(
        descriptor, action, {**result, "hits": [], "error_code": "unavailable"}, text,
    )["error_code"] == "unavailable"
    for changes in (
        {"version": 2}, {"error_code": None}, {"hits": [{"id": 0, "score": 1}]},
        {"hits": [{"id": True, "score": 1}]},
        {"hits": [{"id": 2**53, "score": 1}]},
        {"hits": [{"id": 1, "score": True}]},
        {"hits": [{"id": 1, "score": float("inf")}]},
        {"hits": [{"id": 1, "score": 10 ** 400}]},
        {"hits": result["hits"] * 3}, {"extra": 1},
    ):
        with pytest.raises(ValidationError):
            validate_action_result(descriptor, action, {**result, **changes}, text)


def test_worker_search_provider_checks_fixed_protocol(tmp_path):
    from ohmymeme_plugin_sdk.rpc import RpcError

    descriptor = normalize_descriptor(search_document())
    worker = PluginWorker(descriptor["id"], tmp_path, tmp_path, 1)
    worker._descriptor = descriptor
    worker._registrar = Registrar(descriptor["actions"])
    calls = []
    result = {"version": 1, "hits": [{"id": 1, "score": 0.5}], "error_code": ""}

    def handler(_context, arguments):
        calls.append(arguments)
        return result

    worker._registrar.action("import", handler)
    worker._registrar.freeze()
    params = {
        "action": "import", "task_id": "search", "workspace": str(tmp_path),
        "arguments": {"version": 1, "query": "猫", "image_id": 0, "limit": 1},
    }
    with pytest.raises(RpcError, match="action_failed"):
        worker.invoke({**params, "arguments": {**params["arguments"], "image_id": 1}})
    assert calls == []
    assert worker.invoke(params) == result
    result["hits"].append({"id": 3, "score": 0.2})
    with pytest.raises(RpcError, match="action_failed"):
        worker.invoke(params)
    assert worker.drained.is_set()


# 基础类型、空值、typed enum 以及结构和数值界限必须严格。
@pytest.mark.parametrize("value,schema,valid", [
    (True, {"type": "integer"}, False),
    (True, {"type": "number"}, False),
    (1.0, {"type": "integer"}, False),
    (1, {"type": "number"}, True),
    (None, {"type": ["string", "null"]}, True),
    (2, {"type": ["string", "null"]}, False),
    (True, {"enum": [1]}, False),
    (1.0, {"enum": [1]}, False),
    ({"a": [True]}, {"enum": [{"a": [1]}]}, False),
    ({"a": [1]}, {"enum": [{"a": [1]}]}, True),
    ({}, {"type": "object", "required": ["a"]}, False),
    ({"a": 1}, {"type": "object", "additionalProperties": False}, False),
    ({"a": "x"}, {"additionalProperties": {"type": "integer"}}, False),
    ({"a": 1}, {"additionalProperties": {"type": "integer"}}, True),
    ([True], {"type": "array", "items": {"type": "integer"}}, False),
    ([1], {"type": "array", "minItems": 1, "maxItems": 1}, True),
    ([], {"minItems": 1}, False),
    ([1, 2], {"maxItems": 1}, False),
    ({}, {"minProperties": 1}, False),
    ({"x": 1}, {"maxProperties": 0}, False),
    ("a", {"minLength": 2}, False),
    ("aaa", {"maxLength": 2}, False),
    ("abc", {"pattern": "b"}, True),
    ("abc", {"pattern": "^b"}, False),
    (2, {"minimum": 2, "maximum": 2}, True),
    (2, {"exclusiveMinimum": 2}, False),
    (2, {"exclusiveMaximum": 2}, False),
    (float("nan"), {}, False),
    (float("inf"), {}, False),
    ({1: "x"}, {}, False),
    ((1, 2), {"type": "array"}, False),
])
def test_values(value, schema, valid):
    if valid:
        assert validate_value(value, schema) is value
    else:
        with pytest.raises(ValidationError):
            validate_value(value, schema)


# 未实现或错误的 schema 不得被默默接受。
@pytest.mark.parametrize("schema", [
    {"$ref": "#/definitions/a"}, {"$ref": "https://invalid.example/a.json"},
    {"oneOf": []}, {"format": "email"}, {"typo": True},
    {"type": "int"}, {"type": []}, {"type": ["null", "null"]},
    {"type": True}, {"required": ["x", "x"]}, {"required": [1]},
    {"minItems": True}, {"maxLength": -1}, {"minimum": True},
    {"minimum": float("inf")}, {"pattern": "["}, {"enum": []},
    {"enum": [1, 1]}, {"properties": {"a": {"unknown": 1}}},
    {"items": [{"type": "integer"}]}, {"additionalProperties": None},
    {"type": "integer", "default": True}, {"x-secret": "yes"},
    {"minLength": 4, "maxLength": 2},
])
def test_invalid_schemas(schema):
    with pytest.raises(ValidationError):
        validate_schema(schema)


# 默认值只在显式 API 中深复制补齐，校验 API 不添默认值。
def test_defaults_are_explicit_and_copied():
    child = {
        "type": "object", "properties": {"a": {"type": "array", "default": [1]}},
        "required": ["a"],
    }
    schema = {
        "type": "object",
        "properties": {
            "child": child,
            "optional": {"type": "object", "properties": {
                "a": {"type": "integer", "default": 2},
            }},
            "rows": {"type": "array", "items": child},
            "nullable": {"type": ["integer", "null"], "default": None},
        },
    }
    values = {"child": {}, "rows": [{}]}
    original = deepcopy(schema)
    with pytest.raises(ValidationError):
        validate_value(values, schema)
    result = apply_defaults(schema, values)
    assert result == {"child": {"a": [1]}, "rows": [{"a": [1]}], "nullable": None}
    result["child"]["a"].append(2)
    assert values == {"child": {}, "rows": [{}]}
    assert schema == original
    assert "optional" not in result
    with pytest.raises(ValidationError):
        apply_defaults(schema, [])


# 循环 Python 对象不能进入 JSON 边界。
def test_cycles_rejected():
    value = []
    value.append(value)
    with pytest.raises(ValidationError):
        validate_value(value, {})
    with pytest.raises(ValidationError):
        validate_schema({"default": value})


# 描述符结构 schema 与解析器共用同一 JSON 资产，原文独立保留。
def test_descriptor_and_raw_document():
    raw = document()
    normalized = normalize_descriptor(raw)
    assert normalized["raw_document"] == raw
    assert normalized["raw_document"] is not raw
    normalized["settings"]["schema"]["properties"]["folder"]["default"] = "changed"
    assert raw["settings"]["schema"]["properties"]["folder"]["default"] == ""
    assert normalized["raw_document"] == raw
    assert validate_value(raw, descriptor_schema()) is raw


# 文件 schema 展开但 raw_document 不丢失路径声明。
def test_schema_files(tmp_path):
    raw = document()
    schema = raw["settings"]["schema"]
    raw["settings"]["schema"] = "schemas/settings.json"
    (tmp_path / "schemas").mkdir()
    (tmp_path / "schemas/settings.json").write_text(json.dumps(schema), encoding="utf-8")
    (tmp_path / "plugin.json").write_text(json.dumps(raw), encoding="utf-8")
    result = load_descriptor(tmp_path)
    assert result["settings"]["schema"] == schema
    assert result["raw_document"] == raw
    with pytest.raises(ValidationError, match="requires root"):
        normalize_descriptor(raw)
    (tmp_path / "schemas/settings.json").write_text('{"type":"object","type":"string"}', encoding="utf-8")
    with pytest.raises(ValidationError, match="duplicate key"):
        load_descriptor(tmp_path)


# 不支持的扩展、重复 ID、错引用和错任务策略均拒绝。
@pytest.mark.parametrize("change", [
    lambda d: d.update(schema_version=True),
    lambda d: d.update(resources=[{"id": "helper"}]),
    lambda d: d.update(migrations=[{"from": "old"}]),
    lambda d: d["runtime"].update(command="run"),
    lambda d: d["runtime"]["entry_point"].update(name="other"),
    lambda d: d["runtime"]["entry_point"].update(value="pkg:other"),
    lambda d: d["engines"].update(host_api=">=4,<5"),
    lambda d: d["engines"].update(host_api="not a range"),
    lambda d: d["actions"].append(deepcopy(d["actions"][0])),
    lambda d: d["services"].append(deepcopy(d["services"][0])),
    lambda d: d["contributes"].append(deepcopy(d["contributes"][0])),
    lambda d: d["runtime"]["payloads"].append(deepcopy(d["runtime"]["payloads"][0])),
    lambda d: d["contributes"][0].update(actions=["not_declared"]),
    lambda d: d["actions"][0].pop("task"),
    lambda d: d["actions"][0].update(execution="request"),
    lambda d: d["actions"][0].update(uses=["helper.unknown"]),
    lambda d: d["actions"][0].update(uses=["library.import@1", "library.import@1"]),
    lambda d: d["actions"][0]["task"].update(resources=["private.special"]),
    lambda d: d["services"][0].update(protocol="future.protocol"),
    lambda d: d["services"][0].update(version=2),
    lambda d: d["settings"].update(schema={"type": "array"}),
    lambda d: d["actions"][0].update(input_schema={"$ref": "#/x"}),
])
def test_invalid_descriptors(change):
    raw = document()
    change(raw)
    with pytest.raises(ValidationError):
        normalize_descriptor(raw)


# 所有文件入口都必须位于插件包内。
@pytest.mark.parametrize("path", ["../x.json", "/x.json", "C:/x.json", "a\\x.json", "./x.json", "a//x", "a/../x", "a\nx"])
def test_paths_rejected(path, tmp_path):
    for target in ("schema", "payload", "view", "icon"):
        raw = document()
        if target == "schema":
            raw["settings"]["schema"] = path
        elif target == "payload":
            raw["runtime"]["payloads"][0]["root"] = path
        elif target == "view":
            raw["contributes"][0]["view"]["entry"] = path
        else:
            raw["contributes"][0]["icon"] = path
        with pytest.raises(ValidationError):
            normalize_descriptor(raw, tmp_path)


# 注册后只走显式映射；测试回调代表宿主图库端口而不是 SDK 内部假图库。
def test_registered_import_calls_library_port():
    descriptor = normalize_descriptor(document())
    calls = []

    def library(service, method, arguments, timeout=None):
        calls.append((service, method, arguments, timeout))
        return ImportResult((41,), 0).as_dict()

    class Plugin:
        # 用插件声明注册真实图库端口的调用方。
        def register(self, registrar):
            registrar.action("import", self.import_images)
            registrar.service("storage", lambda context, arguments: object())

        # 把 staging 相对文件交给宿主导入端口。
        def import_images(self, context, arguments):
            return context.call("library.import@1", "import_batch", {
                "items": [{"path": "out/image.png", "original_name": "image.png"}],
            })

    registrar = Registrar(descriptor["actions"], descriptor["services"])
    Plugin().register(registrar)
    registrar.freeze()
    context = PluginContext("task:1", library, uses=["library.import@1"])
    assert registrar.dispatch("import", context, {}) == {"imported_ids": [41], "rejected": 0}
    assert calls[0][:2] == ("library.import@1", "import_batch")
    assert calls[0][2]["items"][0]["path"] == "out/image.png"
    assert registrar.open_service("storage", context, {}) is not None
    for key in ("__dict__", "import_images", "unknown"):
        with pytest.raises(ValueError):
            registrar.dispatch(key, context, {})
    with pytest.raises(ValueError, match="frozen"):
        registrar.action("import", lambda context, args: {})


# 注册集合必须精确覆盖声明，输入输出 schema 均要执行。
def test_registration_boundaries():
    registrar = Registrar(["one"], ["store"])
    with pytest.raises(ValueError, match="not frozen"):
        registrar.dispatch("one", None, {})
    with pytest.raises(ValueError):
        registrar.action("other", lambda context, args: None)
    with pytest.raises(ValueError):
        registrar.action("one", None)
    registrar.action("one", lambda context, args: None)
    with pytest.raises(ValueError):
        registrar.action("one", lambda context, args: None)
    with pytest.raises(ValueError, match="service registration incomplete"):
        registrar.freeze()
    registrar.service("store", lambda context, args: object())
    registrar.freeze()
    assert registrar.dispatch("one", None, {}) is None
    for declarations in (["one", "one"], [{"id": "one"}, {"id": "one"}]):
        with pytest.raises(ValueError):
            Registrar(declarations)
    row = {"id": "one", "input_schema": {"type": "integer"}, "result_schema": {"type": "boolean"}}
    registrar = Registrar([row])
    registrar.action("one", lambda context, args: 1)
    registrar.freeze()
    with pytest.raises(ValidationError):
        registrar.dispatch("one", None, True)
    with pytest.raises(ValidationError):
        registrar.dispatch("one", None, 1)


# 分组能力按方法协商，旧宿主上不发送扁平导入。
def test_grouped_import_requires_host_feature():
    service, method = "library.import@1", "import_grouped_batch"
    calls = []

    def call(service, method, arguments, timeout=None):
        calls.append((service, method))
        return {}

    with pytest.raises(ValueError, match="grouped_import_unsupported"):
        PluginContext("id", call, uses=[service]).call(service, method, {})
    host = {"features": ["library.import@1/import_grouped_batch"]}
    PluginContext("id", call, uses=[service], host=host).call(service, method, {})
    assert calls == [(service, method)]
    assert permission_for_call(service, method) == "library.write"


# 上下文取消、授权和回调数据隔离不依赖运行时实现。
def test_context_cancellation_and_callbacks():
    events = []
    cancelled = [False]
    source = {"a": [1]}

    def call(service, method, arguments, timeout=None):
        arguments["a"].append(2)
        return source

    context = PluginContext(
        "id", call, report=lambda value: events.append(value),
        log=lambda level, message: events.append((level, message)),
        cancelled=lambda: cancelled[0], uses=["library.import@1"],
    )
    result = context.call("library.import@1", "import_batch", source, timeout=1)
    result["a"].append(3)
    assert source == {"a": [1]}
    context.report(source)
    source["a"].append(4)
    assert events[0] == {"a": [1]}
    context.log("info", "ok")
    assert events[1] == ("info", "ok")
    with pytest.raises(ValueError):
        context.call("undeclared@1", "method", {})
    for timeout in (True, 0, -1, float("inf")):
        with pytest.raises(ValueError):
            context.call("library.import@1", "import_batch", {}, timeout)
    cancelled[0] = True
    with pytest.raises(TaskCancelled):
        context.check_cancelled()
    with pytest.raises(TaskCancelled):
        context.call("library.import@1", "import_batch", {})
    context.report({"phase": "cleanup"})
    assert events[-1] == {"phase": "cleanup"}


def test_logged_action_reports_safe_lifecycle():
    events = []
    context = PluginContext(
        "id", lambda *args, **kwargs: {}, log=lambda level, message: events.append(
            (level, message)
        )
    )

    def run(ctx, arguments):
        return {"ok": True}

    assert logged_action("测试", run)(context, {}) == {"ok": True}
    assert events == [("info", "测试 开始"), ("info", "测试 完成")]

    def fail(ctx, arguments):
        raise RuntimeError("secret response")

    with pytest.raises(RuntimeError, match="secret response"):
        logged_action("失败测试", fail)(context, {})
    assert events[-1] == ("error", "失败测试 失败")


# 无状态插件获得封闭空配置，但原始声明及各次解析结果不互相污染。
def test_stateless_plugin_settings_default():
    raw = document()
    raw.pop("settings")
    first = normalize_descriptor(raw)
    assert first["settings"] == {
        "version": 1,
        "schema": {
            "type": "object", "properties": {}, "additionalProperties": False,
        },
    }
    assert "settings" not in raw
    assert first["raw_document"] == raw
    with pytest.raises(ValidationError):
        validate_value({"unexpected": 1}, first["settings"]["schema"])
    first["settings"]["schema"]["properties"]["new"] = {"type": "string"}
    assert normalize_descriptor(raw)["settings"]["schema"]["properties"] == {}


# 本地资源与 legacy 映射仅作声明解析，不读取资源或执行迁移。
def test_resources_and_migrations_are_inert_data(tmp_path):
    raw = document()
    raw["resources"] = [
        {"id": "tool", "path": "tools/helper.bin", "sha256": "Ab" * 32},
        {"id": "data", "path": "resources/data.json"},
    ]
    raw["migrations"] = [{
        "id": "first", "from": "legacy-flat-config-v1",
        "rules": [
            {"source": "unknown_previous_field", "target": "folder", "secret": False},
            {"source": "unknown_private_field", "target": "credential", "secret": True},
        ],
    }]
    original = deepcopy(raw)
    result = normalize_descriptor(raw, root=tmp_path)
    assert result["resources"] == raw["resources"]
    assert result["migrations"] == raw["migrations"]
    assert result["raw_document"] == raw == original
    assert list(tmp_path.iterdir()) == []
    assert validate_value(raw, descriptor_schema()) is raw


# 资源不允许网络下载、越界、错误摘要或未知元数据。
@pytest.mark.parametrize("resource", [
    {"id": "r", "path": "../outside"},
    {"id": "r", "path": "https://example.invalid/tool"},
    {"id": "r", "path": "/absolute"},
    {"id": "r", "path": "C:/absolute"},
    {"id": "r", "path": "tools\\helper"},
    {"id": "r", "path": "tools/helper", "sha256": "f" * 63},
    {"id": "r", "path": "tools/helper", "sha256": "z" * 64},
    {"id": "r", "path": "tools/helper", "sha256": "a" * 64 + "\n"},
    {"id": "r", "path": "tools/helper", "sha256": True},
    {"id": "r", "path": "tools/helper", "url": "https://example.invalid"},
    {"id": "r", "path": "tools/helper", "execute": True},
    {"id": "r"},
])
def test_invalid_resources(resource):
    raw = document()
    raw["resources"] = [resource]
    with pytest.raises(ValidationError):
        normalize_descriptor(raw)


# 迁移格式封闭，secret 必须为 bool，字段名称不按来源做分支。
@pytest.mark.parametrize("change", [
    lambda migration: migration.update(**{"from": "future-format"}),
    lambda migration: migration.update(handler="execute"),
    lambda migration: migration.update(rules=[]),
    lambda migration: migration["rules"][0].update(secret=1),
    lambda migration: migration["rules"][0].pop("secret"),
    lambda migration: migration["rules"][0].update(source=""),
    lambda migration: migration["rules"][0].update(target=""),
    lambda migration: migration["rules"][0].update(transform="run"),
])
def test_invalid_migrations(change):
    migration = {
        "id": "first", "from": "legacy-flat-config-v1",
        "rules": [{"source": "previous", "target": "next", "secret": False}],
    }
    change(migration)
    raw = document()
    raw["migrations"] = [migration]
    with pytest.raises(ValidationError):
        normalize_descriptor(raw)


# 资源和迁移 ID 必须唯一，不能以后声明静默覆盖。
@pytest.mark.parametrize("key,item", [
    ("resources", {"id": "same", "path": "tools/data"}),
    ("migrations", {
        "id": "same", "from": "legacy-flat-config-v1",
        "rules": [{"source": "before", "target": "after", "secret": False}],
    }),
])
def test_duplicate_resource_and_migration_ids(key, item):
    raw = document()
    raw[key] = [deepcopy(item), deepcopy(item)]
    with pytest.raises(ValidationError, match="duplicate"):
        normalize_descriptor(raw)


# 图库导入必须通过具有 library.write 准入的任务，request 不能绕过。
@pytest.mark.parametrize("execution,resources", [
    ("request", None), ("task", []), ("task", ["library.read"]),
])
def test_import_requires_write_task_policy(execution, resources):
    raw = document()
    action = raw["actions"][0]
    action["execution"] = execution
    if execution == "request":
        action.pop("task")
    else:
        action["task"]["resources"] = resources
    with pytest.raises(ValidationError, match="library import requires"):
        normalize_descriptor(raw)


# 可选能力字段缺省时补声明默认值，旧清单仍被接受且原文不变。
def test_capability_fields_defaults_keep_old_manifests_valid():
    raw = document()
    normalized = normalize_descriptor(raw)
    assert normalized["actions"][0]["timeout_seconds"] == 0
    assert normalized["actions"][0]["interaction"] == "none"
    assert normalized["services"][0]["mode"] == "on_demand"
    assert normalized["permissions"] == raw["permissions"] and "triggers" not in normalized
    assert "timeout_seconds" not in raw["actions"][0]
    assert "mode" not in raw["services"][0]


# 声明式能力字段只扩展结构，不改变既有字段约束。
def test_capability_fields_accepted():
    raw = document()
    raw["actions"][0].update(timeout_seconds=120, interaction="none")
    raw["services"][0]["mode"] = "serve"
    raw["permissions"] = {
        "library": ["read", "write"],
        "filesystem": {"workspace": True, "paths": ["read:~/Documents/QQ"]},
        "ui": ["dialog", "notify", "clipboard.write"],
        "background": {"tasks": 1, "runtime_seconds": 3600},
        "events": ["library.changed", "import.completed"],
    }
    raw["triggers"] = [
        {"id": "start", "type": "startup", "action": "import"},
        {"id": "interval", "type": "interval", "action": "import", "interval_seconds": 900},
        {"id": "event", "type": "event", "action": "import", "event": "library.changed"},
    ]
    assert validate_value(raw, descriptor_schema()) is raw
    result = normalize_descriptor(raw)
    assert result["actions"][0]["timeout_seconds"] == 120
    assert result["actions"][0]["interaction"] == "none"
    assert result["services"][0]["mode"] == "serve"
    assert result["permissions"] == raw["permissions"]
    assert result["triggers"] == raw["triggers"]
    assert result["raw_document"] == raw


# 能力字段边界、未知枚举与未知键均拒绝。
@pytest.mark.parametrize("change", [
    lambda d: d["actions"][0].update(timeout_seconds=-1),
    lambda d: d["actions"][0].update(timeout_seconds=86401),
    lambda d: d["actions"][0].update(timeout_seconds=1.5),
    lambda d: d["actions"][0].update(interaction="prompt"),
    lambda d: d.update(permissions={"library": ["execute"]}),
    lambda d: d.update(permissions={"network": []}),
    lambda d: d.update(permissions={"ui": ["clipboard.read"]}),
    lambda d: d.update(permissions={"filesystem": {"paths": [1]}}),
    lambda d: d.update(permissions={"background": {"tasks": -1}}),
    lambda d: d.update(triggers=[{"interval_seconds": 60}]),
    lambda d: d.update(triggers=[{"type": "cron"}]),
    lambda d: d.update(triggers=[{"type": "startup", "extra": True}]),
    lambda d: d["services"][0].update(mode="always"),
])
def test_invalid_capability_fields(change):
    raw = document()
    change(raw)
    with pytest.raises(ValidationError):
        normalize_descriptor(raw)


# DTO 与所有生产 import 都不能回指宿主或第三方图像包。
def test_plain_stdlib_contracts():
    assert ImportResult([1, 2], 3).as_dict() == {"imported_ids": [1, 2], "rejected": 3}
    for ids, rejected in (([True], 0), ([0], 0), ([1], True), ([], -1)):
        with pytest.raises(ValueError):
            ImportResult(ids, rejected)
    root = Path(__file__).resolve().parents[1] / "src/ohmymeme_plugin_sdk"
    for path in root.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                assert all(alias.name.split(".")[0] in sys.stdlib_module_names
                           for alias in node.names)
            if isinstance(node, ast.ImportFrom) and node.level == 0:
                assert node.module.split(".")[0] in (
                    sys.stdlib_module_names | {"ohmymeme_plugin_sdk"}
                )
