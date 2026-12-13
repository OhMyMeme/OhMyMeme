"""Generate deterministic JSON Schema and shared TypeScript bridge DTOs."""

import ast
import inspect
import json
import re
import shutil
import subprocess
import tempfile
from argparse import ArgumentParser
from pathlib import Path
from typing import Literal, TypedDict, cast

from pydantic import BaseModel

from ohmymeme.presentation.contracts.bridge import (
    BRIDGE_SCHEMA_MODELS,
    MAIN_BRIDGE_CONTRACT,
    PLUGIN_BRIDGE_SPECS,
    SETTINGS_BRIDGE_CONTRACT,
    BridgeContract,
    JsonValue,
)
from ohmymeme.presentation.contracts.http import HTTP_CONTRACTS, BinaryBody
from ohmymeme.presentation.desktop.api.facade_base import FacadeBase
from ohmymeme.presentation.desktop.api.main_facade import MainBridgeFacade
from ohmymeme.presentation.desktop.api.settings_facade import SettingsBridgeFacade

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "schemas" / "bridge" / "bridge.schema.json"
DTO_PATHS = (
    ROOT / "src/ohmymeme/presentation/frontend/main/shared/generated/bridge.ts",
)


class ArgumentProjection(TypedDict):
    name: str
    optional: bool
    schema: dict[str, JsonValue]


class MethodProjection(TypedDict):
    arguments: list[ArgumentProjection]
    result: dict[str, JsonValue]


class PluginArgument(TypedDict):
    name: str
    schema: dict[str, JsonValue]


class PluginMethod(TypedDict):
    arguments: list[PluginArgument]
    result: str


class HttpRoute(TypedDict):
    operation: str
    path_parameters: list[str]
    request_body: Literal["binary", "json"] | None
    request: str | None
    response: str


# 通过公开成员发现方法，继承层级不影响根通用 Bridge surface。
def _plugin_surface() -> dict[str, PluginMethod]:
    methods = dict(inspect.getmembers(FacadeBase, predicate=inspect.isfunction))
    surface: dict[str, PluginMethod] = {}
    for name, spec in sorted(PLUGIN_BRIDGE_SPECS.items()):
        parameters = [
            parameter
            for parameter in inspect.signature(methods[name]).parameters
            if parameter != "self"
        ]
        if len(parameters) != len(spec.arguments):
            raise ValueError("Plugin bridge signature and contract differ")
        surface[name] = {
            "arguments": [
                {"name": parameter, "schema": adapter.json_schema()}
                for parameter, adapter in zip(parameters, spec.arguments, strict=True)
            ],
            "result": cast(str, spec.result.json_schema()["title"]),
        }
    return surface


def _window_surface(
    facade: type[FacadeBase], contract: BridgeContract
) -> dict[str, MethodProjection]:
    surface: dict[str, MethodProjection] = {}
    for name in contract.methods:
        method = getattr(facade, name, None)
        if not callable(method):
            continue
        spec = contract.method_spec(name)
        parameters = list(inspect.signature(method).parameters.values())[1:]
        if len(parameters) != len(spec.arguments):
            raise ValueError(f"bridge signature and contract differ: {name}")
        surface[name] = {
            "arguments": [
                {
                    "name": parameter.name,
                    "optional": cast(object, parameter.default)
                    is not inspect.Parameter.empty,
                    "schema": adapter.json_schema(),
                }
                for parameter, adapter in zip(parameters, spec.arguments, strict=True)
            ],
            "result": spec.result.json_schema(),
        }
    return surface


def _ts_type(schema: dict[str, JsonValue]) -> str:
    title = schema.get("title")
    if isinstance(title, str) and title in {
        model.__name__ for model in BRIDGE_SCHEMA_MODELS
    }:
        return title
    if "$ref" in schema:
        return cast(str, schema["$ref"]).split("/")[-1]
    if "anyOf" in schema:
        return " | ".join(
            _ts_type(cast(dict[str, JsonValue], value))
            for value in cast(list[JsonValue], schema["anyOf"])
        )
    kind = schema.get("type")
    if kind == "array":
        return f"Array<{_ts_type(cast(dict[str, JsonValue], schema.get('items', {})))}>"
    return {
        "string": "string",
        "integer": "number",
        "number": "number",
        "boolean": "boolean",
        "null": "null",
        "object": "JsonObjectModel",
    }.get(cast(str, kind), cast(str, schema.get("title", "JsonValue")))


def _http_surface() -> dict[str, HttpRoute]:
    # 从实际路由和返回对象提取元数据，防止独立手写路由表漂移。
    path = ROOT / "src/ohmymeme/presentation/desktop/routes/extensions.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    surface: dict[str, HttpRoute] = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if not (
                isinstance(decorator, ast.Call)
                and isinstance(decorator.func, ast.Attribute)
                and decorator.func.attr == "route"
                and decorator.args
            ):
                continue
            route = cast(str, ast.literal_eval(decorator.args[0]))
            method = next(
                (
                    cast(str, ast.literal_eval(item.value))
                    for item in decorator.keywords
                    if item.arg == "method"
                ),
                "GET",
            )
            if f"{method} {route}" in surface or any(
                row["operation"] == node.name for row in surface.values()
            ):
                raise ValueError(f"duplicate HTTP route or contract: {node.name}")
            if node.name not in HTTP_CONTRACTS:
                raise ValueError(f"route has no HTTP contract: {node.name}")
            if not any(
                isinstance(item, ast.Name) and item.id in {"reply", "repository_reply"}
                for item in node.decorator_list
            ):
                raise ValueError(f"route bypasses HTTP validation: {node.name}")
            path_parameters = re.findall(r"<([^:>]+)(?::[^>]+)?>", route)
            if path_parameters != [item.arg for item in node.args.args]:
                raise ValueError(f"route parameters differ: {node.name}")
            request_model, result_model = HTTP_CONTRACTS[node.name]
            body = (
                "binary"
                if request_model is BinaryBody
                else "json" if request_model else None
            )
            surface[f"{method} {route}"] = {
                "operation": node.name,
                "path_parameters": [item.arg for item in node.args.args],
                "request_body": body,
                "request": (
                    request_model.__name__
                    if request_model and request_model is not BinaryBody
                    else None
                ),
                "response": result_model.__name__ if result_model else "asset",
            }
    if {row["operation"] for row in surface.values()} != set(HTTP_CONTRACTS):
        raise ValueError("HTTP contract and registered routes differ")
    return dict(sorted(surface.items()))


def _schema() -> dict[str, object]:
    definitions: dict[str, object] = {}
    models: set[type[BaseModel]] = set(BRIDGE_SCHEMA_MODELS)
    models.update(
        model
        for pair in HTTP_CONTRACTS.values()
        for model in pair
        if model and issubclass(model, BaseModel)
    )
    for model in sorted(models, key=lambda item: item.__name__):
        payload = cast(
            dict[str, JsonValue],
            model.model_json_schema(ref_template="#/$defs/{model}"),
        )
        definitions[model.__name__] = {
            key: value for key, value in payload.items() if key != "$defs"
        }
        definitions.update(cast(dict[str, JsonValue], payload.get("$defs", {})))
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://ohmymeme.local/schemas/bridge.schema.json",
        "title": "OhMyMemeBridgePayload",
        "type": "object",
        "additionalProperties": {"$ref": "#/$defs/JsonValue"},
        "$defs": definitions,
        "x-bridge-methods": _plugin_surface(),
        "x-bridge-windows": {
            "main": _window_surface(MainBridgeFacade, MAIN_BRIDGE_CONTRACT),
            "settings": _window_surface(SettingsBridgeFacade, SETTINGS_BRIDGE_CONTRACT),
        },
        "x-http-routes": _http_surface(),
    }


def _schema_bytes() -> bytes:
    return json.dumps(
        _schema(), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _render_dto(schema_path: Path, main_path: Path) -> bytes:
    # Windows 的 npm 是 .cmd 启动器，需要先按 PATHEXT 解析完整路径。
    npm = shutil.which("npm")
    if not npm:
        raise FileNotFoundError("npm not found; install the locked mise toolchain")
    _ = subprocess.run(
        [
            npm,
            "exec",
            "json2ts",
            "--",
            "-i",
            str(schema_path),
            "-o",
            str(main_path),
            "--unknownAny",
            "--unreachableDefinitions",
        ],
        cwd=ROOT,
        check=True,
    )
    lines = [
        "",
        "export type BridgeResult<T> = "
        + "{ ok: true; status: 'success'; data: T; failures: [] } | "
        + "{ ok: true; status: 'partial'; data: T; "
        + "failures: [JsonValue, ...JsonValue[]] } | "
        + "{ ok: false; status: 'error'; error: BridgeError };",
        "export interface PluginBridgeApi {",
    ]
    for name, method in _plugin_surface().items():
        arguments = ", ".join(
            ("arguments_" if argument["name"] == "arguments" else argument["name"])
            + ": "
            + (
                "string"
                if argument["schema"].get("type") == "string"
                else "JsonObjectModel"
            )
            for argument in method["arguments"]
        )
        lines.append(
            f"  {name}({arguments}): Promise<BridgeResult<{method['result']}>>;"
        )
    lines.append("}")
    for label, facade, contract in (
        ("Main", MainBridgeFacade, MAIN_BRIDGE_CONTRACT),
        ("Settings", SettingsBridgeFacade, SETTINGS_BRIDGE_CONTRACT),
    ):
        lines.append(f"export interface {label}BridgeApi {{")
        for name, method in _window_surface(facade, contract).items():
            arguments = ", ".join(
                (
                    arg["name"] + "_"
                    if arg["name"] in {"arguments", "delete"}
                    else arg["name"]
                )
                + ("?" if arg["optional"] else "")
                + ": "
                + _ts_type(arg["schema"])
                for arg in method["arguments"]
            )
            result_type = _ts_type(method["result"])
            lines.append(
                f"  {name}({arguments}): Promise<BridgeResult<{result_type}>>;"
            )
        lines.append("}")
    lines.append("export interface ExtensionHttpRoutes {")
    for route, spec in _http_surface().items():
        if spec["response"] == "asset":
            lines.append(f"  {json.dumps(route)}: Blob;")
        else:
            lines.append(f"  {json.dumps(route)}: BridgeResult<{spec['response']}>;")
    lines.append("}")
    lines.append("export interface ExtensionHttpRequests {")
    for route, spec in _http_surface().items():
        fields = [f"{json.dumps(name)}: string;" for name in spec["path_parameters"]]
        if spec["request_body"] == "binary":
            fields.append("body: ArrayBuffer;")
        elif spec["request_body"] == "json":
            fields.append(f"body: {spec['request']};")
        lines.append(f"  {json.dumps(route)}: {{ {' '.join(fields)} }};")
    lines.append("}")
    dto_bytes = main_path.read_bytes().replace(b"\r\n", b"\n") + (
        "\n".join(lines) + "\n"
    ).encode("utf-8")
    _ = main_path.write_bytes(dto_bytes)
    return dto_bytes


def _write_outputs() -> None:
    schema_bytes = _schema_bytes()
    SCHEMA_PATH.parent.mkdir(parents=True, exist_ok=True)
    _ = SCHEMA_PATH.write_bytes(schema_bytes)
    main_path = DTO_PATHS[0]
    main_path.parent.mkdir(parents=True, exist_ok=True)
    dto_bytes = _render_dto(SCHEMA_PATH, main_path)
    for destination in DTO_PATHS[1:]:
        destination.parent.mkdir(parents=True, exist_ok=True)
        _ = destination.write_bytes(dto_bytes)


def _check_outputs() -> bool:
    expected_schema = _schema_bytes()
    with tempfile.TemporaryDirectory(prefix="ohmymeme-bridge-schema-") as directory:
        root = Path(directory)
        schema_path = root / "bridge.schema.json"
        dto_path = root / "bridge.ts"
        _ = schema_path.write_bytes(expected_schema)
        dto_bytes = _render_dto(schema_path, dto_path)
    return SCHEMA_PATH.read_bytes() == expected_schema and all(
        path.read_bytes() == dto_bytes for path in DTO_PATHS
    )


def main() -> None:
    """Write all bridge schema and DTO outputs."""
    parser = ArgumentParser()
    _ = parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if cast(bool, args.check):
        if not _check_outputs():
            raise SystemExit("generated bridge schema or DTO drift")
        return
    _write_outputs()


if __name__ == "__main__":
    main()
