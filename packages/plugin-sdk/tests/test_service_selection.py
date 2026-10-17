import json
from copy import deepcopy
from pathlib import Path

import pytest
from ohmymeme_plugin_sdk import (
    ValidationError,
    descriptor_schema,
    load_descriptor,
    normalize_descriptor,
    validate_value,
)


def selection():
    # 任意字段与大小写敏感的旧值都只是数据，不携带宿主知识。
    return {
        "id": "selection-v1",
        "from": "legacy-service-selection-v1",
        "source": "arbitrary previous choice/用户",
        "aliases": {"Plain": {}, "SECURE": {"enabled": True}},
        "service": "objects",
    }


def document():
    # required 和默认值用于证明别名仅校验 partial patch，不创建完整配置。
    return {
        "schema_version": 2,
        "id": "example.selection",
        "version": "1.0.0",
        "display_name": "Selection fixture",
        "engines": {"host_api": {"min": 2, "max_exclusive": 3}},
        "runtime": {
            "entry_point": {
                "group": "ohmymeme.plugins.v2",
                "name": "example.selection",
                "value": "example_selection:create_plugin",
            },
            "payloads": [{"tag": "py3-none-any", "root": "payload/python"}],
        },
        "settings": {
            "version": 1,
            "schema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["endpoint", "private"],
                "properties": {
                    "endpoint": {"type": "string"},
                    "private": {"type": ["string", "null"], "x-secret": True},
                    "password": {"type": "string"},
                    "enabled": {"type": "boolean", "default": False},
                    "options": {
                        "type": ["object", "null"],
                        "additionalProperties": False,
                        "required": ["label", "token"],
                        "properties": {
                            "limit": {
                                "type": "integer",
                                "minimum": 1,
                                "maximum": 5,
                                "default": 2,
                            },
                            "label": {"type": "string", "default": "untouched"},
                            "token": {"type": "string", "x-secret": True},
                        },
                    },
                    "rows": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["name"],
                            "properties": {
                                "name": {"type": "string"},
                                "secret": {"type": "string", "x-secret": True},
                            },
                        },
                    },
                },
            },
        },
        "actions": [],
        "services": [
            {
                "id": "objects",
                "protocol": "object-store",
                "version": 1,
                "open_schema": {"type": "object"},
                "uses": [],
            }
        ],
        "migrations": [selection()],
    }


def test_selection_is_inert_exact_data_and_raw_document_is_independent(tmp_path):
    raw = document()
    raw["migrations"][0]["aliases"].update({"": {}, "plain": {}, ".*": {}})
    original = deepcopy(raw)
    assert validate_value(raw, descriptor_schema()) is raw
    result = normalize_descriptor(raw, root=tmp_path)
    assert result["migrations"] == raw["migrations"]
    assert result["raw_document"] == raw == original
    assert list(tmp_path.iterdir()) == []
    aliases = result["migrations"][0]["aliases"]
    assert aliases["Plain"] == aliases["plain"] == aliases[""] == aliases[".*"] == {}
    assert "rules" not in result["migrations"][0]
    aliases["SECURE"]["enabled"] = False
    assert raw == original == result["raw_document"]
    empty_source = deepcopy(raw)
    empty_source["migrations"][0]["source"] = ""
    assert normalize_descriptor(empty_source)["migrations"][0]["source"] == ""


def test_partial_settings_patch_does_not_add_defaults_or_require_other_fields():
    raw = document()
    patch = {"options": {"limit": 3}}
    raw["migrations"][0]["aliases"] = {"some-literal-value": patch}
    original = deepcopy(raw)
    normalized = normalize_descriptor(raw)
    assert normalized["migrations"][0]["aliases"] == {"some-literal-value": patch}
    assert normalized["settings"]["schema"] == raw["settings"]["schema"]
    assert normalized["settings"]["schema"]["required"] == ["endpoint", "private"]
    assert raw == original


@pytest.mark.parametrize(
    "change",
    [
        lambda m: m.update(extra=True),
        lambda m: m.update(script="execute"),
        lambda m: m.update(rules=[]),
        lambda m: m.update(**{"from": "future-selection"}),
        lambda m: m.update(source=1),
        lambda m: m.update(source=None),
        lambda m: m.update(source=[]),
        lambda m: m.update(service=False),
        lambda m: m.update(service=None),
        lambda m: m.update(service=""),
        lambda m: m.update(service="undefined"),
        lambda m: m.update(aliases={}),
        lambda m: m.update(aliases=[]),
        lambda m: m.update(aliases={1: {}}),
        lambda m: m.update(aliases={"a": []}),
        lambda m: m.update(aliases={"a": None}),
        lambda m: m.update(aliases={"a": "patch"}),
        lambda m: m.update(aliases={"a": {"enabled": 1}}),
        lambda m: m.update(aliases={"a": {"unknown": True}}),
        lambda m: m.update(aliases={"a": {"options": {"limit": 6}}}),
        lambda m: m.update(aliases={"a": {"enabled": {"op": "set", "value": True}}}),
        lambda m: m.pop("id"),
        lambda m: m.pop("from"),
        lambda m: m.pop("source"),
        lambda m: m.pop("aliases"),
        lambda m: m.pop("service"),
    ],
)
def test_invalid_selection_format_and_patch_are_rejected(change):
    raw = document()
    change(raw["migrations"][0])
    with pytest.raises(ValidationError):
        normalize_descriptor(raw)


@pytest.mark.parametrize(
    "secret",
    [
        "plain",
        "gAAAA-untrusted-ciphertext",
        "",
        None,
        {"$secret": "ciphertext"},
        {"op": "set", "value": "x"},
        {"op": "clear"},
        {"op": "keep"},
    ],
)
def test_aliases_cannot_set_clear_or_supply_ciphertext_for_secret_fields(secret):
    raw = document()
    raw["migrations"][0]["aliases"] = {"value": {"private": secret}}
    with pytest.raises(ValidationError, match="x-secret"):
        normalize_descriptor(raw)


@pytest.mark.parametrize(
    "patch",
    [
        {"options": {"token": "literal"}},
        {"options": None},
        {"rows": [{"name": "x", "secret": "literal"}]},
        {"rows": []},
    ],
)
def test_nested_secrets_and_replacement_bypasses_are_rejected(patch):
    raw = document()
    raw["migrations"][0]["aliases"] = {"value": patch}
    with pytest.raises(ValidationError, match="x-secret"):
        normalize_descriptor(raw)


def test_secret_policy_uses_schema_not_key_names():
    raw = document()
    raw["migrations"][0]["aliases"] = {"value": {"password": "public string"}}
    assert normalize_descriptor(raw)["migrations"][0]["aliases"]["value"] == {
        "password": "public string"
    }
    schema = raw["settings"]["schema"]
    schema["additionalProperties"] = {"type": "string", "x-secret": True}
    raw["migrations"][0]["aliases"] = {"value": {"innocent_name": "hidden"}}
    with pytest.raises(ValidationError, match="x-secret"):
        normalize_descriptor(raw)


def test_array_items_are_complete_values_not_partial_object_patches():
    raw = document()
    raw["settings"]["schema"]["properties"]["rows"]["items"]["properties"].pop("secret")
    raw["migrations"][0]["aliases"] = {"value": {"rows": [{}]}}
    with pytest.raises(ValidationError):
        normalize_descriptor(raw)
    raw["migrations"][0]["aliases"] = {"value": {"rows": [{"name": "x"}]}}
    assert normalize_descriptor(raw)["migrations"][0]["aliases"]["value"]["rows"] == [
        {"name": "x"}
    ]


def test_selection_and_flat_migrations_have_distinct_closed_branches():
    raw = document()
    flat = {
        "id": "fields-v1",
        "from": "legacy-flat-config-v1",
        "rules": [
            {"source": "before", "target": "endpoint", "secret": False},
        ],
    }
    raw["migrations"].insert(0, flat)
    assert normalize_descriptor(raw)["migrations"] == raw["migrations"]
    invalid = deepcopy(raw)
    invalid["migrations"][0]["aliases"] = {"value": {}}
    with pytest.raises(ValidationError, match="branch fields"):
        normalize_descriptor(invalid)
    invalid = deepcopy(raw)
    invalid["migrations"][0].pop("rules")
    with pytest.raises(ValidationError):
        normalize_descriptor(invalid)
    flat["id"] = raw["migrations"][1]["id"]
    with pytest.raises(ValidationError, match="duplicate"):
        normalize_descriptor(raw)


def test_selection_requires_own_declared_object_store_service():
    raw = document()
    raw["services"] = []
    with pytest.raises(ValidationError, match="declared object-store"):
        normalize_descriptor(raw)
    raw = document()
    raw["services"][0]["protocol"] = "arbitrary-protocol"
    with pytest.raises(ValidationError):
        normalize_descriptor(raw)


def test_selection_schema_file_and_duplicate_alias_keys(tmp_path):
    raw = document()
    schema = raw["settings"]["schema"]
    raw["settings"]["schema"] = "settings.json"
    (tmp_path / "settings.json").write_text(json.dumps(schema), "utf-8")
    raw["migrations"][0]["aliases"] = {"same": {}}
    path = tmp_path / "plugin.json"
    path.write_text(json.dumps(raw), "utf-8")
    parsed = load_descriptor(tmp_path)
    assert parsed["raw_document"] == raw
    assert parsed["settings"]["schema"] == schema
    assert parsed["migrations"][0]["aliases"] == {"same": {}}
    text = json.dumps(raw).replace('"same": {}', '"same": {}, "same": {}')
    path.write_text(text, "utf-8")
    with pytest.raises(ValidationError, match="duplicate key"):
        load_descriptor(tmp_path)


@pytest.mark.parametrize(
    "plugin,aliases",
    [
        ("sync.ftp", {"ftp": {}, "ftps": {"tls": True}}),
        ("sync.s3", {"s3": {}}),
        ("sync.r2", {"r2": {}}),
        ("sync.webdav", {"webdav": {}}),
    ],
)
def test_actual_sync_plugin_declarations_keep_legacy_aliases_and_ftps_tls(
    plugin, aliases
):
    root = Path(__file__).resolve().parents[3] / "plugins" / plugin
    parsed = load_descriptor(root)
    migrations = parsed["migrations"]
    assert any(m["from"] == "legacy-flat-config-v1" for m in migrations)
    selection = [m for m in migrations if m["from"] == "legacy-service-selection-v1"]
    assert len(selection) == 1
    assert selection[0]["source"] == "sync_type"
    assert selection[0]["service"] == "store"
    assert selection[0]["aliases"] == aliases
    assert "rules" not in selection[0]
    assert parsed["raw_document"]["migrations"] == migrations
