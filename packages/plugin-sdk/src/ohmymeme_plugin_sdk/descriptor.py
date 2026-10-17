import json
import re
from copy import deepcopy
from importlib.resources import files
from pathlib import Path, PurePosixPath

from .validation import ValidationError, validate_schema, validate_value

SDK_API_VERSION = 2
ENTRY_POINT_GROUP = "ohmymeme.plugins.v2"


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


# 解析描述符并展开字段 schema；raw_document 永远保留传入的原始数据。
def normalize_descriptor(document, root=None):
    structure = descriptor_schema()
    validate_value(document, structure)
    root = None if root is None else Path(root).resolve()
    result = deepcopy(document)
    api = result["engines"]["host_api"]
    if api["min"] >= api["max_exclusive"]:
        raise ValidationError("descriptor: empty host API interval")
    if not api["min"] <= SDK_API_VERSION < api["max_exclusive"]:
        raise ValidationError("descriptor: SDK2 outside host API interval")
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
    result.setdefault(
        "settings", deepcopy(structure["properties"]["settings"]["default"])
    )
    payloads = result["runtime"]["payloads"]
    _unique([item["tag"] for item in payloads], "payload tag")
    for item in payloads:
        _relative(item["root"], root)
    if "settings" in result:
        result["settings"]["schema"] = _resolve_schema(
            result["settings"]["schema"], root
        )
        if result["settings"]["schema"].get("type") != "object":
            raise ValidationError("descriptor: settings schema must be object")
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
        if action["execution"] == "task":
            if "task" not in action:
                raise ValidationError("descriptor: task action requires task policy")
            _unique(action["task"]["resources"], "task resource")
        elif "task" in action:
            raise ValidationError("descriptor: request action cannot declare task")
        if "library.import@1" in action["uses"] and (
            action["execution"] != "task"
            or "library.write" not in action["task"]["resources"]
        ):
            raise ValidationError("descriptor: library import requires library.write task")
    for service in result["services"]:
        service["open_schema"] = _resolve_schema(service["open_schema"], root)
        _uses(service["uses"])
    action_ids = {item["id"] for item in result["actions"]}
    for contribution in result["contributes"]:
        _relative(contribution["view"]["entry"], root)
        if "icon" in contribution:
            _relative(contribution["icon"], root)
        _unique(contribution["actions"], "contribution action")
        if not set(contribution["actions"]) <= action_ids:
            raise ValidationError("descriptor: contribution references unknown action")
    result["raw_document"] = deepcopy(document)
    return result


# 从插件根目录读取唯一 plugin.json 并解析所有字段 schema。
def load_descriptor(root):
    root = Path(root).resolve()
    _relative("plugin.json", root)
    return normalize_descriptor(_read_json(root / "plugin.json"), root=root)
