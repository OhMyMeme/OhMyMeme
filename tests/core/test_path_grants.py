import copy
import json

import pytest

from ohmymeme.adapters.plugins.path_grants import PathGrantStore
from ohmymeme.adapters.plugins.settings_store import PluginSettingsStore

SCHEMA = {
    "type": "object",
    "properties": {
        "source": {
            "type": "string",
            "default": "",
            "x-path-grant": {"kind": "file", "mode": "read"},
        }
    },
    "additionalProperties": False,
}


def test_persistent_grant_settings_and_revocation(tmp_path):
    # 假选择器结果只由宿主传入，设置校验绑定活动版本。
    selected = tmp_path / "input.txt"
    selected.write_text("data", encoding="utf-8")
    grants = PathGrantStore(tmp_path)
    settings = PluginSettingsStore(tmp_path)
    settings.bind_path_grant_validator(
        lambda plugin, field, declaration, grant: grants.validate_setting(
            plugin, "r1", field, declaration, grant
        )
    )
    result = grants.issue(
        "sample",
        "r1",
        "scope",
        1,
        "file",
        "read",
        [str(selected)],
        setting="source",
        schema=SCHEMA,
    )
    grant = result["grants"][0]["grant_id"]
    settings.write("sample", SCHEMA, {"source": grant})
    assert settings.read("sample", SCHEMA)["source"] == grant
    for plugin, revision, field, declaration in [
        ("other", "r1", "source", {"kind": "file", "mode": "read"}),
        ("sample", "r2", "source", {"kind": "file", "mode": "read"}),
        ("sample", "r1", "other", {"kind": "file", "mode": "read"}),
        ("sample", "r1", "source", {"kind": "file", "mode": "write"}),
    ]:
        with pytest.raises(ValueError):
            grants.validate_setting(plugin, revision, field, declaration, grant)
    before = (tmp_path / "plugin-data/sample/settings.json").read_bytes()
    with pytest.raises(ValueError):
        settings.write("sample", SCHEMA, {"source": str(selected)})
    assert (tmp_path / "plugin-data/sample/settings.json").read_bytes() == before

    def resolve(**kw):
        return grants.resolve("sample", "r1", "scope", 1, grant, "read", **kw)

    assert resolve(active=True, authorized=True) == {"path": str(selected)}
    with pytest.raises(ValueError):
        resolve(active=True, authorized=False)
    grants.revoke("sample", grant)
    assert settings.read("sample", SCHEMA)["source"] == ""
    assert settings.read("sample", SCHEMA, include_secrets=True)["source"] == ""
    assert (tmp_path / "plugin-data/sample/settings.json").read_bytes() == before
    with pytest.raises(ValueError):
        resolve(active=True, authorized=True)


def test_operation_scope_and_save_path(tmp_path):
    # 尚不存在的保存文件允许签发，操作结束后不可再解析。
    store = PathGrantStore(tmp_path)
    selected = tmp_path / "export.zip"
    grant = store.issue(
        "sample",
        "r1",
        "scope",
        2,
        "save",
        "write",
        [str(selected)],
        lifetime="operation",
    )["grants"][0]["grant_id"]
    with pytest.raises(ValueError):
        store.resolve(
            "sample", "r1", "other", 2, grant, "write", active=True, authorized=True
        )
    assert store.resolve(
        "sample", "r1", "scope", 2, grant, "write", active=True, authorized=True
    )["path"] == str(selected)
    store.close_scope("scope", 2)
    with pytest.raises(ValueError):
        store.resolve(
            "sample", "r1", "scope", 2, grant, "write", active=True, authorized=True
        )
    assert not store.path.exists()


@pytest.mark.parametrize("legacy", [{}, {"old": ""}, {"old": None}, {"old": "  "}])
def test_empty_legacy_path_clears_spurious_reselection(tmp_path, legacy):
    # 空归档不产生授权提示，再次迁移时也修复旧版误记的待重选状态。
    source = tmp_path / "legacy.json"
    source.write_text(json.dumps(legacy), encoding="utf-8")
    store = PluginSettingsStore(tmp_path)
    store.capture_legacy(source, [])
    rule = {"source": "old", "target": "source", "secret": False}
    schema = copy.deepcopy(SCHEMA)
    schema["required"] = ["account"]
    schema["properties"]["account"] = {"type": "string"}
    assert store.migrate("sample", schema, [rule]) == {"source": ""}
    assert store.path_grant_migration_required("sample", schema) == []
    path = tmp_path / "plugin-data/sample/settings.json"
    record = {
        "version": 1,
        "values": {},
        "migrations": {json.dumps(rule, sort_keys=True): "reselect"},
    }
    path.write_text(json.dumps(record), encoding="utf-8")
    assert store.path_grant_migration_required("sample", schema) == ["source"]
    assert store.migrate("sample", schema, [rule]) == {"source": ""}
    assert store.path_grant_migration_required("sample", schema) == []


def test_old_path_migration_is_not_a_grant(tmp_path):
    # 原始旧档保留且仅记录重新选择，不将旧路径写成新授权。
    source = tmp_path / "legacy.json"
    source.write_text(json.dumps({"old": str(tmp_path)}), encoding="utf-8")
    store = PluginSettingsStore(tmp_path)
    archive = store.capture_legacy(source, [])
    store.migrate(
        "sample", SCHEMA, [{"source": "old", "target": "source", "secret": False}]
    )
    assert store.read("sample", SCHEMA)["source"] == ""
    assert store.path_grant_migration_required("sample", SCHEMA) == ["source"]
    assert json.loads(archive.read_text(encoding="utf-8"))["old"] == str(tmp_path)
    record = json.loads(
        (tmp_path / "plugin-data/sample/settings.json").read_text(encoding="utf-8")
    )
    assert "reselect" in record["migrations"].values()
