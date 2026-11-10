import ast
import json
import socket
from pathlib import Path

import ohmymeme_plugin_lan as lan
import pytest
from lan_fixtures import Context
from ohmymeme_plugin_sdk import (
    Registrar,
    ValidationError,
    apply_defaults,
    load_descriptor,
)

ROOT = Path(__file__).resolve().parents[1]


def test_sdk2_descriptor_and_exact_registration():
    descriptor = load_descriptor(ROOT)
    assert descriptor["schema_version"] == 3
    assert descriptor["runtime"]["entry_point"]["group"] == "ohmymeme.plugins.v3"
    registrar = Registrar(descriptor["actions"], descriptor["services"])
    lan.create_plugin().register(registrar)
    registrar.freeze()
    assert {item["id"] for item in descriptor["actions"]} == {
        "inspect", "save-settings", "serve"
    }
    serve = next(item for item in descriptor["actions"] if item["id"] == "serve")
    assert serve["execution"] == "task" and serve["task"]["cancellable"] is True
    assert serve["task"]["resources"] == ["library.transaction", "config.write"]
    assert set(serve["uses"]) == {
        "library@1", "library.import@1", "settings.transfer@1", "dialog@1"
    }
    defaults = apply_defaults(descriptor["settings"]["schema"], {})
    assert defaults == {"port": 17852, "secret": "", "hostname": ""}
    assert descriptor["settings"]["schema"]["properties"]["secret"]["x-secret"]
    assert descriptor["migrations"][0]["rules"] == [
        {"source": "lan_port", "target": "port", "secret": False},
        {"source": "lan_secret", "target": "secret", "secret": True},
    ]
    assert all(
        not (ROOT / payload["root"]).exists()
        for payload in descriptor["runtime"]["payloads"]
    )
    for contribution in descriptor["contributes"]:
        assert (ROOT / contribution["view"]["entry"]).is_file()


def test_inspection_and_factory_never_allocate_native_resources(tmp_path):
    first, second = lan.create_plugin(), lan.create_plugin()
    assert first is not second and first._lock is not second._lock
    context = Context(tmp_path)
    result = first.inspect(context, {})
    assert result["protocol"] == 1 and result["version"] == "0.1.0"
    assert type(result["available"]) is bool
    assert context.calls == [] and first._server is None
    socket.socket.assert_not_called()


@pytest.mark.parametrize("operation,value,expected", [
    ("keep", None, "initial-secret"), ("set", "replacement", "replacement"),
    ("clear", None, ""),
])
def test_secret_patch_set_keep_clear_without_echo(tmp_path, operation, value, expected):
    context = Context(tmp_path, settings={"secret": "initial-secret"})
    descriptor = load_descriptor(ROOT)
    registrar = Registrar(descriptor["actions"], descriptor["services"])
    lan.create_plugin().register(registrar)
    registrar.freeze()
    patch = {"port": 12345, "secret": {"operation": operation}}
    if operation == "set":
        patch["secret"]["value"] = value
    result = registrar.dispatch("save-settings", context, patch)
    assert result == {"ok": True}
    assert context.settings["secret"] == expected
    assert context.settings["port"] == 12345
    assert expected == "" or expected not in json.dumps(result)


@pytest.mark.parametrize("secret", [
    {"operation": "unknown"}, {"operation": "set"},
    {"operation": "keep", "value": "hidden"}, {"operation": "clear", "value": "x"},
])
def test_invalid_secret_operations_rejected_before_host(tmp_path, secret):
    context = Context(tmp_path)
    descriptor = load_descriptor(ROOT)
    registrar = Registrar(descriptor["actions"], descriptor["services"])
    lan.create_plugin().register(registrar)
    registrar.freeze()
    with pytest.raises((ValueError, ValidationError)):
        registrar.dispatch("save-settings", context, {"secret": secret})
    assert not context.calls


def test_production_imports_are_package_or_sdk_only():
    for file in (ROOT / "src").rglob("*.py"):
        tree = ast.parse(file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not any(
                    alias.name == "ohmymeme" or alias.name.startswith("ohmymeme.")
                    for alias in node.names
                )
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                assert node.module != "ohmymeme"
                assert not (node.module or "").startswith("ohmymeme.")
                if (node.module or "").startswith("ohmymeme_plugin_"):
                    assert node.module == "ohmymeme_plugin_sdk" or node.module.startswith("ohmymeme_plugin_sdk.")
