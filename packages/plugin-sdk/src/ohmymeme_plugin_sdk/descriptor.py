import json
import math
import re
from copy import deepcopy
from importlib.resources import files
from pathlib import Path, PurePosixPath

from .validation import ValidationError, validate_schema, validate_value

SDK_API_VERSION = 3
HOST_API_VERSION = "3.2.0"
LIBRARY_QUERY = "library@1/query"
LIBRARY_EXPORT_PREVIEW = "library@1/export_preview"
LIBRARY_PATCH_METADATA = "library@1/patch_metadata"
PYTHON_ENVIRONMENT = "python.environment@1"
GROUPED_IMPORT = "library.import@1/import_grouped_batch"
ENTRY_POINT_GROUP = "ohmymeme.plugins.v3"
SEARCH_PROVIDER_POINT = "main.search_provider"
POINT_KINDS = {
    "import.dialog": frozenset({"view"}),
    "settings.section": frozenset({"view"}),
    "menu.item": frozenset({"view", "action"}),
    "main.toolbar": frozenset({"action"}),
    "main.panel": frozenset({"view"}),
    "main.context_menu": frozenset({"action"}),
    SEARCH_PROVIDER_POINT: frozenset({"action"}),
    "status.item": frozenset({"action"}),
}

_SEARCH_INPUT = {
    "type": "object",
    "required": ["version", "query", "image_id", "limit"],
    "additionalProperties": False,
    "properties": {
        "version": {"type": "integer", "enum": [1]},
        "query": {"type": "string", "maxLength": 500},
        "image_id": {"type": "integer", "minimum": 0, "maximum": 2**53 - 1},
        "limit": {"type": "integer", "minimum": 1, "maximum": 100},
    },
}
_SEARCH_RESULT = {
    "type": "object",
    "required": ["version", "hits", "error_code"],
    "additionalProperties": False,
    "properties": {
        "version": {"type": "integer", "enum": [1]},
        "hits": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id", "score"],
                "additionalProperties": False,
                "properties": {
                    "id": {"type": "integer", "minimum": 1, "maximum": 2**53 - 1},
                    "score": {"type": "number"},
                },
            },
        },
        "error_code": {"type": "string"},
    },
}


# 固定扩展点必须声明完整的封闭对象结构，运行时统一执行值域校验。
def _search_schema_shape(schema, expected):
    if schema.get("type") != expected["type"]:
        return False
    if expected["type"] == "object":
        properties = schema.get("properties", {})
        return (
            schema.get("additionalProperties") is False
            and set(schema.get("required", [])) == set(expected["required"])
            and properties.keys() == expected["properties"].keys()
            and all(
                _search_schema_shape(properties[key], value)
                for key, value in expected["properties"].items()
            )
        )
    if expected["type"] == "array":
        return _search_schema_shape(schema.get("items", {}), expected["items"])
    return True


# 按声明识别搜索动作，不依赖插件自选的动作名。
def _search_provider_action(descriptor, action_id):
    return any(
        row.get("point") == SEARCH_PROVIDER_POINT and row.get("action") == action_id
        for row in descriptor.get("contributes", [])
    )


# 宿主和 worker 共用固定搜索协议，插件 schema 不能放宽接口值域。
def validate_action_arguments(descriptor, action, arguments):
    validate_value(arguments, action["input_schema"])
    if _search_provider_action(descriptor, action["id"]):
        validate_value(arguments, _SEARCH_INPUT)
        query = arguments["query"]
        if (query and not query.strip()) or bool(query) == bool(arguments["image_id"]):
            raise ValidationError("search_provider: exactly one search target required")
    return arguments


# 同时约束返回条数和可跨 JSON 传递的分数。
def validate_action_result(descriptor, action, result, arguments):
    validate_value(result, action["result_schema"])
    if _search_provider_action(descriptor, action["id"]):
        validate_value(result, _SEARCH_RESULT)
        if len(result["hits"]) > arguments["limit"]:
            raise ValidationError("search_provider: too many hits")
        for hit in result["hits"]:
            try:
                finite = math.isfinite(hit["score"])
            except OverflowError:
                finite = False
            if not finite:
                raise ValidationError("search_provider: score must be finite")
    return result


# None 表示作用域由宿主按服务规则复核，不等于 OS 沙箱或自动授权。
SERVICE_PERMISSIONS = {
    "library.import@1": ("library", "write"),
    "library@1": ("library", None),
    "dialog@1": ("ui", "dialog"),
    "notify@1": ("ui", "notify"),
    "clipboard@1": ("ui", "clipboard.write"),
    "config@1": None,
    "storage@1": None,
    "resource@1": None,
    PYTHON_ENVIRONMENT: None,
    "settings.transfer@1": None,
}
LIBRARY_METHOD_PERMISSIONS = {
    "query": "library.read",
    "export_preview": "library.read",
    "patch_metadata": "library.write",
    "snapshot": "library.read", "snapshot_file": "library.read",
    "export_file": "library.read", "describe": "library.read",
    "apply_metadata": "library.write", "apply_metadata_file": "library.write",
}


# 供宿主与 worker 复用同一公共服务方法权限映射。
def permission_for_call(service, method):
    if service == "library@1":
        return LIBRARY_METHOD_PERMISSIONS.get(method)
    if service == "library.import@1":
        return "library.write"
    rule = SERVICE_PERMISSIONS.get(service)
    if rule is None:
        return None
    group, value = rule
    return value if group == "ui" else f"{group}.{value}"


# 需求作为独立 uv 参数，拒绝选项及 CLI 无法表示的值。
def python_requirements(values):
    if not isinstance(values, list) or len(values) > 128:
        raise ValidationError("environment: invalid requirements")
    if any(
        not isinstance(value, str)
        or not value
        or len(value) > 4096
        or value != value.strip()
        or value.startswith("-")
        or any(ord(character) < 32 for character in value)
        for value in values
    ):
        raise ValidationError("environment: invalid requirement")
    return list(dict.fromkeys(values))


# 版本约束仅接受明确比较项；版本的缺省分量按零补齐。
def host_api_matches(expression, version=HOST_API_VERSION):
    def parse(value):
        match = re.fullmatch(
            r"(0|[1-9][0-9]*)(?:\.(0|[1-9][0-9]*))?(?:\.(0|[1-9][0-9]*))?"
            r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
            r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?", value,
        )
        if match is None:
            raise ValidationError("descriptor: invalid host API version")
        major, minor, patch, prerelease, _build = match.groups()
        identifiers = []
        for part in (prerelease or "").split(".") if prerelease else ():
            if part.isdigit():
                if len(part) > 1 and part.startswith("0"):
                    raise ValidationError("descriptor: invalid prerelease")
                identifiers.append((0, int(part)))
            else:
                identifiers.append((1, part))
        return (int(major), int(minor or 0), int(patch or 0),
                0 if prerelease else 1, tuple(identifiers))

    current = parse(version)
    terms = expression.split(",")
    if not terms:
        raise ValidationError("descriptor: invalid host API range")
    matches = True
    for term in terms:
        match = re.fullmatch(r"\s*(>=|<=|>|<|==)\s*([^\s,]+)\s*", term)
        if match is None:
            raise ValidationError("descriptor: invalid host API range")
        op, raw = match.groups()
        other = parse(raw)
        matches &= {">=": current >= other, "<=": current <= other,
                    ">": current > other, "<": current < other,
                    "==": current == other}[op]
    return bool(matches)


# 拒绝重复 JSON 键，避免原始声明与解析后的执行含义不同。
def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValidationError(f"JSON: duplicate key {key}")
        result[key] = value
    return result


# 严格读取 JSON；后续值校验统一拒绝 NaN 等非 JSON 数值。
def _read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_object)
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValidationError("descriptor: cannot read JSON file") from error


# 返回包内权威结构 schema 的独立副本，不展开任何引用。
def descriptor_schema():
    resource = files(__package__).joinpath("plugin.schema.json")
    return json.loads(resource.read_text(encoding="utf-8"))


# 本地化仅投影显示名与已声明的设置标题，不修改权威描述符。
def localize_descriptor(descriptor, locale):
    if type(locale) is not str or not locale:
        raise ValidationError("descriptor: invalid locale")
    result = deepcopy(descriptor)
    locales = descriptor.get("locales", {})
    translation = locales.get(locale, locales.get(locale.split("-", 1)[0], {}))
    if "display_name" in translation:
        result["display_name"] = translation["display_name"]
    properties = result.get("settings", {}).get("schema", {}).get("properties", {})
    for name, title in translation.get("settings", {}).items():
        if name in properties:
            properties[name]["title"] = title
    return result


# 所有声明路径采用包内 POSIX 相对路径，拒绝绝对路径与越界符号链接。
def _relative(value, root):
    parts = value.split("/")
    if (
        not value or "\\" in value or ":" in value
        or any(part in ("", ".", "..") for part in parts)
        or PurePosixPath(value).is_absolute()
        or any(ord(char) < 32 for char in value)
    ):
        raise ValidationError("descriptor: expected package-relative POSIX path")
    if root is not None:
        candidate = (root / value).resolve()
        if not candidate.is_relative_to(root):
            raise ValidationError("descriptor: path escapes plugin root")
    return value


# 将内联或相对文件 schema 展开为独立对象，文件读取必须显式提供根。
def _resolve_schema(value, root):
    if type(value) is str:
        _relative(value, root)
        if root is None:
            raise ValidationError("descriptor: schema file requires root")
        value = _read_json(root / value)
    validate_schema(value)
    return deepcopy(value)


# 校验数组内 ID 的唯一性，不让后声明覆盖前声明。
def _unique(values, label):
    if len(set(values)) != len(values):
        raise ValidationError(f"descriptor: duplicate {label}")


# 校验公共服务名称；宿主最终负责识别实际提供的服务及方法。
def _uses(values):
    _unique(values, "uses")
    if any(re.fullmatch(r"[a-z][a-z0-9_.-]*@[1-9][0-9]*", item) is None
           for item in values):
        raise ValidationError("descriptor: invalid versioned service name")


# 公共回调的可审计能力必须由插件显式声明，授权由宿主单独复核。
def _uses_permissions(uses, permissions):
    for service in uses:
        rule = SERVICE_PERMISSIONS.get(service)
        if rule is None:
            continue
        group, capability = rule
        values = permissions.get(group, [])
        missing = not values if capability is None else capability not in values
        if missing:
            raise ValidationError("permission_not_declared: " + (capability or group))


# 交互声明、对话框使用及授权必须一致。
def _interaction(spec):
    dialog = "dialog@1" in spec["uses"]
    interactive = spec.get("interaction", "none") in ("dialog", "native_confirm")
    if dialog != interactive:
        raise ValidationError("descriptor: dialog interaction and uses mismatch")


def _partial_settings_schema(schema):
    # 对象补丁不要求未提供的字段；数组项仍按完整值校验。
    result = deepcopy(schema)
    result.pop("required", None)
    for key, child in result.get("properties", {}).items():
        result["properties"][key] = _partial_settings_schema(child)
    if type(result.get("additionalProperties")) is dict:
        result["additionalProperties"] = _partial_settings_schema(
            result["additionalProperties"]
        )
    return result


def _contains_secret(schema):
    # 整体替换对象或数组也不能绕过嵌套密钥的显式操作边界。
    children = list(schema.get("properties", {}).values())
    children.extend(
        schema[key] for key in ("items", "additionalProperties")
        if type(schema.get(key)) is dict
    )
    return schema.get("x-secret") is True or any(
        _contains_secret(child) for child in children
    )


def _reject_selection_secrets(value, schema):
    # 只消费 schema 的 x-secret 标记，不根据字段名或密文字样猜测。
    if schema.get("x-secret") is True or (
        type(value) is not dict and _contains_secret(schema)
    ):
        raise ValidationError("descriptor: selection patch cannot contain x-secret")
    if type(value) is dict:
        properties = schema.get("properties", {})
        additional = schema.get("additionalProperties", {})
        additional = additional if type(additional) is dict else {}
        for key, child in value.items():
            _reject_selection_secrets(child, properties.get(key, additional))
    elif type(value) is list:
        for child in value:
            _reject_selection_secrets(child, schema.get("items", {}))


def _migrations(result):
    # 分支字段封闭，不执行匹配、配置写入或服务选择。
    services = {item["id"]: item for item in result["services"]}
    settings = result["settings"]["schema"]
    partial = _partial_settings_schema(settings)
    for migration in result["migrations"]:
        if migration["from"] == "legacy-flat-config-v1":
            expected = {"id", "from", "rules"}
        else:
            expected = {"id", "from", "source", "aliases", "service"}
        if set(migration) != expected:
            raise ValidationError("descriptor: invalid migration branch fields")
        if migration["from"] == "legacy-service-selection-v1":
            service = services.get(migration["service"])
            if (
                not service
                or service["protocol"] != "object-store"
                or service["version"] != 1
            ):
                raise ValidationError(
                    "descriptor: selection requires declared object-store service"
                )
            for patch in migration["aliases"].values():
                _reject_selection_secrets(patch, settings)
                validate_value(patch, partial)


# 解析描述符并展开字段 schema；raw_document 永远保留传入的原始数据。
def normalize_descriptor(document, root=None):
    structure = descriptor_schema()
    validate_value(document, structure)
    root = None if root is None else Path(root).resolve()
    result = deepcopy(document)
    result.setdefault("activation", "on_first_use")
    result.setdefault("extension_dependencies", [])
    dependencies = result["extension_dependencies"]
    _unique([item["id"] for item in dependencies], "extension dependency")
    if any(
        re.fullmatch(structure["properties"]["id"]["pattern"], item["id"]) is None
        for item in dependencies
    ):
        raise ValidationError("descriptor: invalid extension dependency")
    if any(item["id"] == result["id"] for item in dependencies):
        raise ValidationError("descriptor: self dependency")
    for item in dependencies:
        host_api_matches(item["version"], "0.0.0")
    for key in ("library", "ui", "events", "declared_endpoints"):
        _unique(result.get("permissions", {}).get(key, []), "permission " + key)
    api = result["engines"]["host_api"]
    if not host_api_matches(api):
        raise ValidationError("descriptor: SDK3 outside host API interval")
    if result["runtime"]["entry_point"]["name"] != result["id"]:
        raise ValidationError("descriptor: entry point name must equal plugin ID")
    identifiers = [
        (result["id"], structure["properties"]["id"]["pattern"]),
        (result["version"], structure["properties"]["version"]["pattern"]),
        (
            result["runtime"]["entry_point"]["value"],
            structure["properties"]["runtime"]["properties"]["entry_point"]
            ["properties"]["value"]["pattern"],
        ),
    ]
    if any(re.fullmatch(pattern, value) is None for value, pattern in identifiers):
        raise ValidationError("descriptor: invalid identifier")
    if ".." in result["version"]:
        raise ValidationError("descriptor: unsafe version")
    for key in ("services", "contributes", "resources", "migrations"):
        result.setdefault(key, [])
    # 可选能力字段在解析结果中补齐声明默认值；raw_document 仍保留原样。
    for action in result["actions"]:
        action.setdefault("timeout_seconds", 0 if action["execution"] == "task" else 30)
        action.setdefault("deadline_seconds", 0)
        action.setdefault("interaction", "none")
    for service in result["services"]:
        service.setdefault("mode", "on_demand")
    result.setdefault(
        "settings", deepcopy(structure["properties"]["settings"]["default"])
    )
    runtime = result["runtime"]
    if ("payloads" in runtime) == ("environment" in runtime):
        raise ValidationError("descriptor: exactly one Python runtime mode required")
    environment = runtime.get("environment")
    if environment is not None:
        _relative(environment["code_root"], root)
        environment["requirements"] = python_requirements(environment.get("requirements", []))
    payloads = runtime.get("payloads", [])
    _unique([item["tag"] for item in payloads], "payload tag")
    for item in payloads:
        _relative(item["root"], root)
    if "settings" in result:
        result["settings"]["schema"] = _resolve_schema(
            result["settings"]["schema"], root
        )
        if result["settings"]["schema"].get("type") != "object":
            raise ValidationError("descriptor: settings schema must be object")
    settings_names = set(result["settings"]["schema"].get("properties", {}))
    for locale, translations in result.get("locales", {}).items():
        if re.fullmatch(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*", locale) is None:
            raise ValidationError("descriptor: invalid locale")
        if not set(translations.get("settings", {})) <= settings_names:
            raise ValidationError("descriptor: locale references unknown setting")
    for key in ("actions", "services", "contributes", "resources", "migrations"):
        _unique([item["id"] for item in result[key]], f"{key} ID")
    for resource in result["resources"]:
        _relative(resource["path"], root)
        if "sha256" in resource and re.fullmatch(
            r"[a-fA-F0-9]{64}", resource["sha256"]
        ) is None:
            raise ValidationError("descriptor: invalid resource sha256")
    for action in result["actions"]:
        for key in ("input_schema", "result_schema"):
            action[key] = _resolve_schema(action[key], root)
        _uses(action["uses"])
        _interaction(action)
        permissions = result.get("permissions", {})
        _uses_permissions(action["uses"], permissions)
        if "background" in action and action["execution"] != "task":
            raise ValidationError("descriptor: background requires task execution")
        if action["execution"] == "task":
            if permissions.get("background", {}).get("tasks", 0) < 1:
                raise ValidationError("permission_not_declared: background")
            if "task" not in action:
                raise ValidationError("descriptor: task action requires task policy")
            if action.get("background") and not action["task"]["cancellable"]:
                raise ValidationError("descriptor: background task must be cancellable")
            _unique(action["task"]["resources"], "task resource")
        elif "task" in action:
            raise ValidationError("descriptor: request action cannot declare task")
        elif action["timeout_seconds"] == 0 or action["deadline_seconds"] != 0:
            raise ValidationError(
                "descriptor: request requires timeout and no task deadline"
            )
        if "library.import@1" in action["uses"] and (
            action["execution"] != "task"
            or not {"library.write", "library.transaction"}.intersection(
                action["task"]["resources"]
            )
        ):
            raise ValidationError(
                "descriptor: library import requires library.write task or "
                "library.transaction task"
            )
    for service in result["services"]:
        service["open_schema"] = _resolve_schema(service["open_schema"], root)
        _uses(service["uses"])
        _interaction(service)
        _uses_permissions(service["uses"], result.get("permissions", {}))
    _migrations(result)
    actions = {item["id"]: item for item in result["actions"]}
    action_ids = set(actions)
    task_actions = {
        item["id"] for item in result["actions"]
        if item["execution"] == "task" and item["interaction"] == "none"
    }
    _unique([item["id"] for item in result.get("triggers", [])], "trigger ID")
    event_topics = []
    for trigger in result.get("triggers", []):
        kind = trigger["type"]
        if trigger["action"] not in task_actions:
            raise ValidationError("descriptor: trigger requires task action")
        if kind == "event":
            if set(trigger) != {"id", "type", "action", "event"}:
                raise ValidationError("descriptor: invalid event trigger")
            if trigger["event"] not in result.get("permissions", {}).get("events", []):
                raise ValidationError("descriptor: event permission not declared")
            event_topics.append(trigger["event"])
        elif kind == "interval":
            if set(trigger) != {"id", "type", "action", "interval_seconds"}:
                raise ValidationError("descriptor: invalid interval trigger")
        elif set(trigger) != {"id", "type", "action"}:
            raise ValidationError("descriptor: invalid startup trigger")
    _unique(event_topics, "event trigger")
    all_commands = []
    for contribution in result["contributes"]:
        point = contribution["point"]
        if re.fullmatch(r"[a-z][a-z0-9_-]*(?:\.[a-z][a-z0-9_-]*)+", point) is None:
            raise ValidationError("descriptor: invalid point")
        kind = "view" if "view" in contribution else "action"
        if "view" in contribution and "action" in contribution:
            raise ValidationError("descriptor: contribution must select view or action")
        if kind not in POINT_KINDS.get(point, {"view", "action"}):
            raise ValidationError("descriptor: contribution kind unsupported by point")
        commands = contribution.get("commands", [])
        all_commands.extend(command["id"] for command in commands)
        if any(
            re.fullmatch(r"[a-z][a-z0-9_.-]*", command["id"]) is None
            for command in commands
        ):
            raise ValidationError("descriptor: invalid command")
        if any(command["action"] not in action_ids for command in commands):
            raise ValidationError("descriptor: command references unknown action")
        if "icon" in contribution:
            _relative(contribution["icon"], root)
        if "view" not in contribution:
            if (contribution.get("action") not in action_ids
                    or "actions" in contribution):
                raise ValidationError(
                    "descriptor: contribution requires view or declared action"
                )
            if point == SEARCH_PROVIDER_POINT:
                action = actions[contribution["action"]]
                if (
                    action["execution"] != "task"
                    or not action["task"]["cancellable"]
                    or action["interaction"] != "none"
                    or action.get("background", False)
                ):
                    raise ValidationError(
                        "descriptor: search_provider requires cancellable task "
                        "without interaction or background confirmation"
                    )
                if (
                    not _search_schema_shape(action["input_schema"], _SEARCH_INPUT)
                    or not _search_schema_shape(action["result_schema"], _SEARCH_RESULT)
                ):
                    raise ValidationError("descriptor: invalid search_provider schema")
            continue
        if "actions" not in contribution:
            raise ValidationError("descriptor: view requires actions")
        _relative(contribution["view"]["entry"], root)
        _relative(contribution["view"]["assets_root"], root)
        if not PurePosixPath(contribution["view"]["entry"]).is_relative_to(
            PurePosixPath(contribution["view"]["assets_root"])
        ):
            raise ValidationError("descriptor: view entry outside assets root")
        _unique(contribution["actions"], "contribution action")
        if not set(contribution["actions"]) <= action_ids:
            raise ValidationError("descriptor: contribution references unknown action")
    _unique(all_commands, "command")
    result["raw_document"] = deepcopy(document)
    return result


# 从插件根目录读取唯一 plugin.json 并解析所有字段 schema。
def load_descriptor(root):
    root = Path(root).resolve()
    _relative("plugin.json", root)
    return normalize_descriptor(_read_json(root / "plugin.json"), root=root)
