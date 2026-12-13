from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.adapters.config_store import Config
from ohmymeme.adapters.plugins.settings_store import PluginSettingsStore
from ohmymeme.application.plugin.transfer import ConfigurationTransfer


@pytest.fixture
def projection(tmp_path):
    # 未知对象存储和导入来源证明投影依据角色与声明，而非固定 provider。
    config = Config(tmp_path / "config.json", tmp_path / "data")
    settings = PluginSettingsStore(config.data_dir)
    schema = {
        "type": "object",
        "properties": {
            "endpoint": {"type": "string", "default": "example.invalid"},
            "credential": {"type": "string", "default": "", "x-secret": True},
            "private_path": {"type": "string", "default": "private-plugin-data"},
        },
        "additionalProperties": False,
    }
    declarations = {}
    for plugin_id, object_store in (
        ("future.objects", True),
        ("future.importer", False),
        ("future.peer", False),
    ):
        declarations[plugin_id] = {
            "settings": {"schema": schema},
            "services": [{"protocol": "object-store"}] if object_store else [],
            "migrations": [
                {
                    "from": "legacy-flat-config-v1",
                    "rules": [
                        {
                            "source": "previous_endpoint",
                            "target": "endpoint",
                            "secret": False,
                        },
                        {
                            "source": "previous_secret",
                            "target": "credential",
                            "secret": True,
                        },
                    ],
                }
            ],
        }
        settings.write(
            plugin_id,
            schema,
            {"credential": {"operation": "set", "value": "test-secret"}},
        )
    host = SimpleNamespace(
        _disabled=set(),
        settings=settings,
        packages=SimpleNamespace(
            list=lambda: [{"id": key, "schema_version": 3} for key in declarations]
        ),
        descriptor=lambda key: ({}, None, declarations[key]),
        migrate_settings=Mock(),
    )
    return ConfigurationTransfer(config, host), config, settings, schema


def test_export_omits_host_paths_and_unrelated_plugin_configuration(projection):
    # 只分享声明的公共字段，不传完整 Config 或其他来源的私有设置。
    transfer, _, _, _ = projection
    result = transfer.export("future.peer")
    assert "cache_dir" not in result["base"] and "backup_dir" not in result["base"]
    assert set(result["plugins"]) == {"future.objects", "future.peer"}
    assert result["plugins"]["future.objects"] == {"endpoint": "example.invalid"}
    assert all("private_path" not in values for values in result["plugins"].values())
    assert any(row["secret"] for row in result["mappings"])
    assert "test-secret" not in str(result)
    assert (
        transfer.export("future.peer", True)["plugins"]["future.objects"]["credential"]
        == "test-secret"
    )


def test_apply_validates_all_fields_before_writing(projection):
    # 不可分享字段、错误类型、未授权密钥都不能使其他合法字段提前写入。
    transfer, config, settings, schema = projection
    for base, plugins in (
        ({"cache_dir": "not-shareable"}, {}),
        ({"hotkey": False}, {}),
        ({"hotkey": "ctrl+shift+9"}, {"future.importer": {"endpoint": "changed"}}),
        ({}, {"future.objects": {"private_path": "changed"}}),
        (
            {},
            {
                "future.objects": {
                    "credential": {"operation": "set", "value": "changed"}
                }
            },
        ),
    ):
        with pytest.raises(ValueError):
            transfer.apply("future.peer", base, plugins)
    assert config.get("hotkey") != "ctrl+shift+9"
    assert settings.read("future.objects", schema, True)["credential"] == "test-secret"


def test_authorized_apply_uses_namespace_secret_operations(projection):
    # 密钥经过通用 store 加密，返回不包含明文或宿主路径。
    transfer, _, settings, schema = projection
    assert transfer.apply(
        "future.peer",
        {},
        {
            "future.objects": {
                "credential": {"operation": "set", "value": "new-secret"}
            },
        },
        True,
    ) == {"ok": True}
    assert settings.read("future.objects", schema, True)["credential"] == "new-secret"
    assert "new-secret" not in settings._path("future.objects").read_text()


def test_service_selection_projection_and_required_patch_are_plugin_data(projection):
    # 旧线协议的选择字段也由插件声明，宿主不猜品牌或安全选项字段名。
    transfer, config, settings, schema = projection
    schema["properties"]["protected"] = {"type": "boolean", "default": False}
    descriptor = transfer.host.descriptor("future.objects")[2]
    descriptor["migrations"][0]["rules"].append(
        {
            "source": "previous_protection",
            "target": "protected",
            "secret": False,
        }
    )
    descriptor["migrations"].append(
        {
            "from": "legacy-service-selection-v1",
            "source": "retired_store",
            "service": "opaque-store",
            "aliases": {"plain-choice": {}, "strong-choice": {"protected": True}},
        }
    )

    def select(reference):
        config.set("sync_connection", reference)
        config.save()
        return reference

    transfer.host.select_connection = Mock(side_effect=select)
    transfer.apply(
        "future.peer",
        {},
        {"future.objects": {"protected": False}},
        selection={"retired_store": "strong-choice"},
    )
    assert settings.read("future.objects", schema)["protected"] is True
    assert config.get("sync_connection") == {
        "plugin_id": "future.objects",
        "service_id": "opaque-store",
        "arguments": {},
    }
    exported = transfer.export("future.peer")
    assert exported["selection"] == {"retired_store": "strong-choice"}
    assert exported["selection_fields"] == ["retired_store"]
    with pytest.raises(ValueError, match="selection_unresolved"):
        transfer.apply(
            "future.peer", {}, {}, selection={"retired_store": "unknown-choice"}
        )


def test_transfer_threads_only_apply_to_explicit_selection(projection):
    # 旧线格式线程数只属于映射服务，不继承其他服务的自动或删除权限。
    transfer, config, _, _ = projection
    descriptor = transfer.host.descriptor("future.objects")[2]
    descriptor["migrations"].append(
        {
            "from": "legacy-service-selection-v1",
            "source": "retired_store",
            "service": "remote",
            "aliases": {"choice": {}},
        }
    )
    old = {"plugin_id": "other.plugin", "service_id": "old", "arguments": {}}
    config.save_patch(
        {
            "sync_connection": old,
            "sync_threads": 3,
            "sync_auto_sync": True,
            "sync_delete_remote": True,
        }
    )
    transfer.host.select_connection = lambda ref: config.save_patch(
        {"sync_connection": ref}
    )
    transfer.apply(
        "future.peer", {"sync_threads": 8}, {}, selection={"retired_store": "choice"}
    )
    from ohmymeme.domain.sync_targets import sync_policy

    old_policy = sync_policy(config, "other.plugin", "old")
    new_policy = sync_policy(config, "future.objects", "remote")
    assert old_policy["sync_threads"] == 3 and old_policy["sync_auto_sync"]
    assert new_policy["sync_threads"] == 8
    assert not new_policy["sync_auto_sync"] and not new_policy["sync_delete_remote"]
    transfer.apply("future.peer", {"sync_threads": 2}, {})
    assert sync_policy(config, "future.objects", "remote") == new_policy
    assert transfer.export("future.peer")["base"]["sync_threads"] == 8
