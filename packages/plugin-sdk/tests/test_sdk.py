import ast
import json
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from ohmymeme_plugin_sdk import (
    ImportResult,
    PluginContext,
    Registrar,
    TaskCancelled,
    ValidationError,
    apply_defaults,
    descriptor_schema,
    load_descriptor,
    normalize_descriptor,
    validate_schema,
    validate_value,
)


# 构造没有任何宿主已知品牌或实现包的声明。
def document():
    return {
        "schema_version": 2,
        "id": "example.unknown",
        "version": "1.0.0",
        "display_name": "未知本地来源",
        "engines": {"host_api": {"min": 2, "max_exclusive": 3}},
        "runtime": {
            "entry_point": {
                "group": "ohmymeme.plugins.v2",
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
            "id": "entry", "slot": "imports", "label": "导入",
            "icon": "ui/icon.png",
            "view": {"kind": "iframe", "entry": "ui/index.html"},
            "actions": ["import"],
        }],
        "resources": [], "migrations": [],
    }


def test_transactional_library_access_is_an_explicit_task_resource():
    # 长驻任务只在回调期间写图库，不能被迫全程持有图库互斥。
    value = document()
    value["actions"][0]["task"]["resources"] = ["library.transaction"]
    assert normalize_descriptor(value)["actions"][0]["task"]["resources"] == ["library.transaction"]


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
    lambda d: d.update(api_version=1),
    lambda d: d.update(schema_version=True),
    lambda d: d.update(resources=[{"id": "helper"}]),
    lambda d: d.update(migrations=[{"from": "old"}]),
    lambda d: d["runtime"].update(command="run"),
    lambda d: d["runtime"]["entry_point"].update(name="other"),
    lambda d: d["runtime"]["entry_point"].update(value="pkg:other"),
    lambda d: d["engines"]["host_api"].update(min=3),
    lambda d: d["engines"]["host_api"].update(min=3, max_exclusive=4),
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
    assert normalized["actions"][0]["timeout_seconds"] == 30
    assert normalized["actions"][0]["interaction"] == "none"
    assert normalized["services"][0]["mode"] == "on_demand"
    assert "permissions" not in normalized and "triggers" not in normalized
    assert "timeout_seconds" not in raw["actions"][0]
    assert "mode" not in raw["services"][0]


# 声明式能力字段只扩展结构，不改变既有字段约束。
def test_capability_fields_accepted():
    raw = document()
    raw["actions"][0].update(timeout_seconds=120, interaction="dialog")
    raw["services"][0]["mode"] = "serve"
    raw["permissions"] = {
        "library": ["read", "write"],
        "filesystem": {"workspace": True, "paths": ["read:~/Documents/QQ"]},
        "ui": ["dialog", "notify", "clipboard.write"],
        "background": {"tasks": 1, "runtime_seconds": 3600},
        "events": ["library.changed", "import.completed"],
    }
    raw["triggers"] = [
        {"type": "startup"},
        {"type": "interval", "interval_seconds": 900},
        {"type": "event", "event": "library.changed"},
    ]
    assert validate_value(raw, descriptor_schema()) is raw
    result = normalize_descriptor(raw)
    assert result["actions"][0]["timeout_seconds"] == 120
    assert result["actions"][0]["interaction"] == "dialog"
    assert result["services"][0]["mode"] == "serve"
    assert result["permissions"] == raw["permissions"]
    assert result["triggers"] == raw["triggers"]
    assert result["raw_document"] == raw


# 能力字段边界、未知枚举与未知键均拒绝。
@pytest.mark.parametrize("change", [
    lambda d: d["actions"][0].update(timeout_seconds=0),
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
