import math
import re
from copy import deepcopy

_TYPES = {"null", "boolean", "integer", "number", "string", "array", "object"}
_KEYWORDS = {
    "$schema", "type", "title", "description", "default", "enum", "properties",
    "required", "additionalProperties", "items", "minLength", "maxLength",
    "pattern", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
    "minItems", "maxItems", "minProperties", "maxProperties", "x-secret",
    "x-path-grant",
}
_COUNTS = {
    "minLength", "maxLength", "minItems", "maxItems", "minProperties",
    "maxProperties",
}
_NUMBERS = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"}


class ValidationError(ValueError):
    pass


# 限制边界数据为有限的 JSON 值，并拒绝 Python 对象和循环引用。
def validate_json(value, path="$", _active=None):
    active = set() if _active is None else _active
    if value is None or type(value) in (bool, int, str):
        return value
    if type(value) is float and math.isfinite(value):
        return value
    if type(value) not in (dict, list) or id(value) in active:
        raise ValidationError(f"{path}: expected finite JSON value")
    active.add(id(value))
    try:
        children = value.items() if type(value) is dict else enumerate(value)
        for key, item in children:
            if type(value) is dict and type(key) is not str:
                raise ValidationError(f"{path}: expected string object key")
            validate_json(item, f"{path}.{key}", active)
    finally:
        active.remove(id(value))
    return value


# enum 比较保留 JSON 值的具体类型，避免 True、1、1.0 混同。
def _equal(left, right):
    if type(left) is not type(right):
        return False
    if type(left) is dict:
        return left.keys() == right.keys() and all(
            _equal(left[key], right[key]) for key in left
        )
    if type(left) is list:
        return len(left) == len(right) and all(
            _equal(a, b) for a, b in zip(left, right)
        )
    return left == right


# 校验受支持的 schema 子集，未知关键词及所有引用均明确拒绝。
def validate_schema(schema):
    validate_json(schema, "$schema")
    _check_schema(schema, "$schema")
    return schema


# 递归校验 schema 结构及默认值，不执行网络读取。
def _check_schema(schema, path):
    if type(schema) is not dict:
        raise ValidationError(f"{path}: expected schema object")
    unknown = set(schema) - _KEYWORDS
    if unknown:
        raise ValidationError(f"{path}: unsupported keywords {sorted(unknown)}")
    kinds = schema.get("type", list(_TYPES))
    kinds = [kinds] if type(kinds) is str else kinds
    if (
        type(kinds) is not list or not kinds
        or any(type(kind) is not str or kind not in _TYPES for kind in kinds)
        or len(set(kinds)) != len(kinds)
    ):
        raise ValidationError(f"{path}.type: invalid type")
    for name in ("title", "description", "pattern"):
        if name in schema and type(schema[name]) is not str:
            raise ValidationError(f"{path}.{name}: expected string")
    if "$schema" in schema and schema["$schema"] != (
        "https://json-schema.org/draft/2020-12/schema"
    ):
        raise ValidationError(f"{path}.$schema: unsupported dialect")
    if "x-secret" in schema and type(schema["x-secret"]) is not bool:
        raise ValidationError(f"{path}.x-secret: expected boolean")
    if "x-path-grant" in schema:
        grant = schema["x-path-grant"]
        if (schema.get("type") != "string" or schema.get("default") != ""
                or type(grant) is not dict or set(grant) != {"kind", "mode"}
                or grant["kind"] not in ("file", "directory", "save")
                or grant["mode"] not in ("read", "write", "execute")):
            raise ValidationError(f"{path}.x-path-grant: invalid declaration")
    for name in _COUNTS:
        if name in schema and (type(schema[name]) is not int or schema[name] < 0):
            raise ValidationError(f"{path}.{name}: expected non-negative integer")
    for name in _NUMBERS:
        if name in schema and type(schema[name]) not in (int, float):
            raise ValidationError(f"{path}.{name}: expected number")
    for low, high in (
        ("minLength", "maxLength"), ("minItems", "maxItems"),
        ("minProperties", "maxProperties"), ("minimum", "maximum"),
    ):
        if low in schema and high in schema and schema[low] > schema[high]:
            raise ValidationError(f"{path}: inconsistent {low}/{high}")
    if "pattern" in schema:
        try:
            re.compile(schema["pattern"])
        except re.error as error:
            raise ValidationError(f"{path}.pattern: invalid expression") from error
    properties = schema.get("properties", {})
    if type(properties) is not dict:
        raise ValidationError(f"{path}.properties: expected object")
    for name, child in properties.items():
        _check_schema(child, f"{path}.properties.{name}")
    required = schema.get("required", [])
    if (
        type(required) is not list
        or any(type(name) is not str for name in required)
        or len(set(required)) != len(required)
    ):
        raise ValidationError(f"{path}.required: expected unique string array")
    additional = schema.get("additionalProperties", True)
    if type(additional) is not bool:
        _check_schema(additional, f"{path}.additionalProperties")
    if "items" in schema:
        _check_schema(schema["items"], f"{path}.items")
    if "enum" in schema:
        values = schema["enum"]
        if type(values) is not list or not values:
            raise ValidationError(f"{path}.enum: expected non-empty array")
        if any(any(_equal(item, old) for old in values[:i])
               for i, item in enumerate(values)):
            raise ValidationError(f"{path}.enum: duplicate values")
    if "default" in schema:
        _validate(schema["default"], schema, f"{path}.default")


# JSON number 接受整数，但 integer 不接受布尔值或浮点值。
def _matches(value, kind):
    if kind == "number":
        return type(value) in (int, float)
    return type(value) is {
        "null": type(None), "boolean": bool, "integer": int, "string": str,
        "array": list, "object": dict,
    }[kind]


# 校验值并原样返回，不补默认值，不修改输入。
def validate_value(value, schema):
    validate_schema(schema)
    validate_json(value)
    _validate(value, schema, "$")
    return value


# 按值类型执行 schema 约束，不把无关类型的关键词当作转换器。
def _validate(value, schema, path):
    kinds = schema.get("type", list(_TYPES))
    kinds = [kinds] if type(kinds) is str else kinds
    if not any(_matches(value, kind) for kind in kinds):
        raise ValidationError(f"{path}: unexpected type")
    if "enum" in schema and not any(_equal(value, item) for item in schema["enum"]):
        raise ValidationError(f"{path}: not an enum value")
    if type(value) is dict:
        properties = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                raise ValidationError(f"{path}.{key}: required")
        for key, item in value.items():
            if key in properties:
                _validate(item, properties[key], f"{path}.{key}")
            else:
                additional = schema.get("additionalProperties", True)
                if additional is False:
                    raise ValidationError(f"{path}.{key}: additional property")
                if type(additional) is dict:
                    _validate(item, additional, f"{path}.{key}")
        _length(len(value), schema, "Properties", path)
    elif type(value) is list:
        _length(len(value), schema, "Items", path)
        if "items" in schema:
            for index, item in enumerate(value):
                _validate(item, schema["items"], f"{path}[{index}]")
    elif type(value) is str:
        _length(len(value), schema, "Length", path)
        if "pattern" in schema and not re.search(schema["pattern"], value):
            raise ValidationError(f"{path}: pattern mismatch")
    elif type(value) in (int, float):
        for name, accepts in (
            ("minimum", lambda bound: value >= bound),
            ("maximum", lambda bound: value <= bound),
            ("exclusiveMinimum", lambda bound: value > bound),
            ("exclusiveMaximum", lambda bound: value < bound),
        ):
            if name in schema and not accepts(schema[name]):
                raise ValidationError(f"{path}: outside {name}")


# 检查字符串、数组和对象的长度界限。
def _length(size, schema, suffix, path):
    if size < schema.get(f"min{suffix}", 0):
        raise ValidationError(f"{path}: below min{suffix}")
    if f"max{suffix}" in schema and size > schema[f"max{suffix}"]:
        raise ValidationError(f"{path}: above max{suffix}")


# 在副本上显式补默认值，然后完整校验结果。
def apply_defaults(schema, values):
    validate_schema(schema)
    validate_json(values)
    if type(values) is not dict:
        raise ValidationError("$: defaults require an object")
    result = _defaults(schema, deepcopy(values))
    validate_value(result, schema)
    return result


# 仅补已存在对象或显式默认对象的字段，不凭空创建可选父对象。
def _defaults(schema, value):
    if type(value) is dict:
        for key, child in schema.get("properties", {}).items():
            if key not in value and "default" in child:
                value[key] = deepcopy(child["default"])
            if key in value:
                value[key] = _defaults(child, value[key])
        additional = schema.get("additionalProperties")
        if type(additional) is dict:
            for key in value.keys() - schema.get("properties", {}).keys():
                value[key] = _defaults(additional, value[key])
    elif type(value) is list and "items" in schema:
        value = [_defaults(schema["items"], item) for item in value]
    return value
