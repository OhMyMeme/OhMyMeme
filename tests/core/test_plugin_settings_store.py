import copy
import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from ohmymeme.adapters.plugins import settings_store
from ohmymeme.adapters.plugins.settings_store import PluginSettingsStore


# 使用纯内存加密替身，测试不访问机器身份或真实配置。
@pytest.fixture
def store(tmp_path):
    encrypt = Mock(side_effect=lambda value: "encrypted:" + value)
    decrypt = Mock(side_effect=lambda value: value.removeprefix("encrypted:"))
    return PluginSettingsStore(tmp_path, encrypt=encrypt, decrypt=decrypt)


# 所有名称均为虚构字段，不绑定任何真实 provider。
@pytest.fixture
def schema():
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "label": {"type": "string", "default": "untitled", "minLength": 1},
            "count": {"type": "integer", "minimum": 0, "maximum": 100},
            "credential": {"type": "string", "x-secret": True, "default": ""},
            "nested": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "enabled": {"type": "boolean", "default": True},
                    "credential": {"type": "string", "x-secret": True},
                },
            },
        },
    }


# 提供用户显式指定的临时旧配置文件。
def capture(store, tmp_path, value):
    source = tmp_path / "input.json"
    source.write_text(json.dumps(value), encoding="utf-8")
    return store.capture_legacy(source, {"base"})


# 默认值来自同一 schema，UI 投影与任务明文严格分离。
def test_defaults_secrets_and_namespaces(store, schema, tmp_path):
    assert store.read("example.alpha", schema) == {
        "label": "untitled",
        "credential": {"configured": False},
    }
    patch = {
        "credential": {"operation": "set", "value": "private"},
        "nested": {"credential": {"operation": "set", "value": "inner"}},
    }
    original = copy.deepcopy(patch)
    result = store.write("example.alpha", schema, patch)
    assert patch == original
    assert result["credential"] == {"configured": True}
    assert result["nested"]["credential"] == {"configured": True}
    plain = store.read("example.alpha", schema, include_secrets=True)
    assert plain["credential"] == "private"
    assert plain["nested"]["enabled"] is True
    assert store.read("example.beta", schema)["credential"] == {"configured": False}
    disk = json.loads(
        (tmp_path / "plugin-data/example.alpha/settings.json").read_text("utf-8")
    )
    assert disk["values"]["credential"] == {"$secret": 'encrypted:"private"'}
    assert "label" not in disk["values"]
    store.write("example.alpha", schema, {"credential": {"operation": "clear"}})
    assert not store.read("example.alpha", schema)["credential"]["configured"]


# schema 校验拒绝未知字段、类型混淆和超限值，错误不泄漏输入。
@pytest.mark.parametrize(
    "patch",
    [
        {"unknown": "sensitive"},
        {"nested": {"unknown": "sensitive"}},
        {"count": True},
        {"count": 101},
        {"label": ""},
        {"credential": {"configured": True}},
    ],
)
def test_invalid_patch_is_not_written(store, schema, patch, tmp_path):
    with pytest.raises(ValueError) as error:
        store.write("example.alpha", schema, patch)
    assert "sensitive" not in str(error.value)
    assert not (tmp_path / "plugin-data/example.alpha/settings.json").exists()


# SDK 子集规则由 SDK 校验，而非 store 复制实现。
@pytest.mark.parametrize(
    ("field_schema", "value", "valid"),
    [
        ({"type": "number", "minimum": 0}, 1.5, True),
        ({"type": "number"}, False, False),
        ({"type": "boolean"}, 1, False),
        ({"type": "null"}, None, True),
        ({"type": "string", "enum": ["a", "b"]}, "c", False),
        ({"type": "array", "items": {"type": "integer"}}, [1, 2], True),
        ({"type": "array", "items": {"type": "integer"}}, [True], False),
    ],
)
def test_sdk_schema_types(store, field_schema, value, valid):
    schema = {
        "type": "object",
        "properties": {"value": field_schema},
        "required": ["value"],
        "additionalProperties": False,
    }
    if valid:
        assert store.write("example.alpha", schema, {"value": value}) == {
            "value": value
        }
    else:
        with pytest.raises(ValueError):
            store.write("example.alpha", schema, {"value": value})


# 多实例同时修改不同属性不会相互丢失更新。
def test_cross_instance_concurrent_patch(store, tmp_path):
    properties = {f"field_{index}": {"type": "integer"} for index in range(24)}
    schema = {"type": "object", "properties": properties, "additionalProperties": False}

    # 每个任务创建独立实例，仍必须共享路径锁。
    def update(index):
        instance = PluginSettingsStore(tmp_path)
        instance.write("example.alpha", schema, {f"field_{index}": index})

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(update, range(24)))
    assert store.read("example.alpha", schema) == {
        f"field_{index}": index for index in range(24)
    }


# 坏 JSON 和 schema 不识别的持久字段都不得重置或忽略。
@pytest.mark.parametrize("raw", [b"{bad", b'{"version":true}', b"[]"])
def test_corrupt_file_fails_closed(store, schema, tmp_path, raw):
    path = tmp_path / "plugin-data/example.alpha/settings.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    with pytest.raises(ValueError):
        store.read("example.alpha", schema)
    with pytest.raises(ValueError):
        store.write("example.alpha", schema, {"label": "new"})
    assert path.read_bytes() == raw


# 密钥子树和数组成员同样使用加密边界。
def test_secret_objects_and_array_items(store):
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "items": {
                "type": "array",
                "items": {"type": "string", "x-secret": True},
            },
            "bundle": {
                "type": "object",
                "x-secret": True,
                "additionalProperties": False,
                "properties": {"enabled": {"type": "boolean"}},
            },
        },
    }
    values = {"items": ["a", ""], "bundle": {"enabled": False}}
    patch = {
        "items": [
            {"operation": "set", "value": "a"},
            {"operation": "set", "value": ""},
        ],
        "bundle": {"operation": "set", "value": {"enabled": False}},
    }
    assert store.write("example.alpha", schema, patch) == {
        "items": [{"configured": True}, {"configured": False}],
        "bundle": {"configured": True},
    }
    assert store.read("example.alpha", schema, True) == values


# 归档逐字节保持 BOM、空白、未知结构和不透明密文，不调用解密。
def test_legacy_capture_preserves_raw_opaque_bytes(store, tmp_path):
    raw = b'\xef\xbb\xbf{\r\n "unknown": [null, {"opaque": "cipher"}], "base": 1}\r\n'
    source = tmp_path / "old.json"
    source.write_bytes(raw)
    archived = store.capture_legacy(source, {"base"})
    assert archived.read_bytes() == source.read_bytes() == raw
    assert store.capture_legacy(source, {"base"}) == archived
    store._decrypt.assert_not_called()
    source.write_bytes(b"different")
    with pytest.raises(ValueError):
        store.capture_legacy(source, {"base"})
    assert archived.read_bytes() == raw


# 迁移同时满足多个必需字段，并对密钥使用宿主解密服务。
def test_migration_required_fields_secrets_and_idempotency(store, schema, tmp_path):
    archive = capture(
        store, tmp_path, {"old_label": "migrated", "old_secret": "encrypted:private"}
    )
    raw = archive.read_bytes()
    schema["required"] = ["label", "credential"]
    schema["properties"]["label"].pop("default")
    schema["properties"]["credential"].pop("default")
    rules = [
        {"source": "old_label", "target": "label", "secret": False},
        {"source": "old_secret", "target": "credential", "secret": True},
    ]
    store.migrate("example.alpha", schema, rules)
    assert store.read("example.alpha", schema, True) == {
        "label": "migrated",
        "credential": "private",
    }
    store.write("example.alpha", schema, {"label": "edited"})
    store.migrate("example.alpha", schema, rules)
    assert store.read("example.alpha", schema)["label"] == "edited"
    assert archive.read_bytes() == raw


# 已存在的新值即使与旧值相同也不静默覆盖。
@pytest.mark.parametrize("value", ["existing", "old"])
def test_migration_conflict_preserves_both_stores(store, schema, tmp_path, value):
    archive = capture(store, tmp_path, {"old_label": "old", "unmapped": [1, 2]})
    store.write("example.alpha", schema, {"label": value})
    before = archive.read_bytes()
    with pytest.raises(ValueError, match="conflict"):
        store.migrate(
            "example.alpha",
            schema,
            [{"source": "old_label", "target": "label", "secret": False}],
        )
    assert store.read("example.alpha", schema)["label"] == value
    assert archive.read_bytes() == before


# 标记写入中断后 pending 可回读核验恢复，旧档始终不删除。
def test_migration_interrupted_before_completion(store, schema, tmp_path, monkeypatch):
    archive = capture(store, tmp_path, {"old_label": "old"})
    rule = {"source": "old_label", "target": "label", "secret": False}
    atomic = settings_store._atomic_write
    writes = []

    # 仅模拟完成标记落盘失败。
    def interrupt(path, content):
        writes.append(content)
        if len(writes) == 2:
            raise OSError("interrupted")
        atomic(path, content)

    monkeypatch.setattr(settings_store, "_atomic_write", interrupt)
    with pytest.raises(OSError):
        store.migrate("example.alpha", schema, [rule])
    path = tmp_path / "plugin-data/example.alpha/settings.json"
    assert list(json.loads(path.read_bytes())["migrations"].values()) == ["pending"]
    assert archive.exists()
    monkeypatch.setattr(settings_store, "_atomic_write", atomic)
    store.migrate("example.alpha", schema, [rule])
    assert list(json.loads(path.read_bytes())["migrations"].values()) == ["done"]


# pending 目标被用户更改后也不能由重试覆盖。
def test_pending_migration_conflict(store, schema, tmp_path, monkeypatch):
    capture(store, tmp_path, {"old_label": "old"})
    rule = {"source": "old_label", "target": "label", "secret": False}
    original = store._load
    calls = []

    # 第二次加载代表已写入后的核验阶段。
    def interrupted_load(path):
        calls.append(path)
        if len(calls) == 2:
            raise OSError("read interrupted")
        return original(path)

    monkeypatch.setattr(store, "_load", interrupted_load)
    with pytest.raises(OSError):
        store.migrate("example.alpha", schema, [rule])
    monkeypatch.setattr(store, "_load", original)
    store.write("example.alpha", schema, {"label": "edited"})
    with pytest.raises(ValueError, match="conflict"):
        store.migrate("example.alpha", schema, [rule])


# 基础配置不属于插件迁移，路径和密钥分类也必须符合声明。
@pytest.mark.parametrize(
    "rule",
    [
        {"source": "base", "target": "label", "secret": False},
        {"source": "old", "target": "unknown", "secret": False},
        {"source": "old", "target": "credential", "secret": False},
        {"source": "old", "target": "label", "secret": True},
    ],
)
def test_migration_invalid_rule(store, schema, tmp_path, rule):
    capture(store, tmp_path, {"base": "base", "old": "old"})
    with pytest.raises(ValueError):
        store.migrate("example.alpha", schema, [rule])


# 原子替换失败时旧值不变，唯一临时文件被清理。
def test_atomic_failure_preserves_previous(store, schema, tmp_path, monkeypatch):
    store.write("example.alpha", schema, {"label": "before"})
    path = tmp_path / "plugin-data/example.alpha/settings.json"
    before = path.read_bytes()
    monkeypatch.setattr(
        settings_store.os, "replace", Mock(side_effect=OSError("failed"))
    )
    with pytest.raises(OSError):
        store.write("example.alpha", schema, {"label": "after"})
    assert path.read_bytes() == before
    assert list(path.parent.glob(".settings-*")) == []


# 不允许命名空间逃逸或碰撞旧配置归档。
@pytest.mark.parametrize(
    "plugin_id", ["../x", "a/b", "legacy", "CON", "com1", "con.example", "x."]
)
def test_invalid_namespace(store, schema, plugin_id):
    with pytest.raises(ValueError):
        store.read(plugin_id, schema)


# SDK 允许的标识也可能与通用存储的保留命名空间冲突，必须明确报错。
def test_legacy_namespace_is_explicitly_reserved(store, schema):
    with pytest.raises(ValueError, match="Reserved plugin settings namespace"):
        store.read("legacy", schema)


# 存储层必须直接调用 SDK 校验，不引入自己的宽松替代实现。
def test_validation_uses_public_sdk(store, schema, monkeypatch):
    defaults = Mock(return_value={"label": "from-sdk"})
    validate = Mock(return_value={"label": "from-sdk"})
    monkeypatch.setattr(settings_store, "apply_defaults", defaults)
    monkeypatch.setattr(settings_store, "validate_value", validate)
    assert store.read("example.alpha", schema) == {"label": "from-sdk"}
    defaults.assert_called_once_with(schema, {})
    validate.assert_called_once_with({"label": "from-sdk"}, schema)


# schema 收窄后磁盘中的未知字段不能被忽略。
def test_unknown_persisted_field_is_rejected(store, schema):
    store.write("example.alpha", schema, {"count": 1})
    schema["properties"].pop("count")
    with pytest.raises(ValueError):
        store.read("example.alpha", schema)


# 嵌套目标迁移保留未映射旧数据且不影响其他新配置。
def test_nested_migration_preserves_unmapped_data(store, schema, tmp_path):
    archive = capture(
        store, tmp_path, {"old": "encrypted:private", "opaque": {"x": [1]}}
    )
    before = archive.read_bytes()
    store.write("example.alpha", schema, {"label": "new"})
    rule = {"source": "old", "target": "nested.credential", "secret": True}
    store.migrate("example.alpha", schema, [rule])
    plain = store.read("example.alpha", schema, True)
    assert plain["label"] == "new"
    assert plain["nested"]["credential"] == "private"
    assert archive.read_bytes() == before


# 即使旧文件不是 JSON，捕获仍保存原始 bytes，迁移再明确报错。
def test_opaque_non_json_archive(store, schema, tmp_path):
    source = tmp_path / "opaque.bin"
    source.write_bytes(b"\x00\xffopaque")
    archive = store.capture_legacy(source, [])
    assert archive.read_bytes() == b"\x00\xffopaque"
    with pytest.raises(ValueError, match="legacy archive"):
        store.migrate("example.alpha", schema, [])


# keep 不修改密钥，clear 删除值，set 才写入明确指定的新值。
def test_secret_operations_and_omission(store, schema, tmp_path):
    store.write(
        "example.alpha",
        schema,
        {"credential": {"operation": "set", "value": "private"}},
    )
    store.write("example.alpha", schema, {"label": "edited"})
    store.write("example.alpha", schema, {"credential": {"operation": "keep"}})
    assert store.read("example.alpha", schema, True)["credential"] == "private"
    result = store.write(
        "example.alpha", schema, {"credential": {"operation": "clear"}}
    )
    assert result["credential"] == {"configured": False}
    path = tmp_path / "plugin-data/example.alpha/settings.json"
    assert "credential" not in json.loads(path.read_bytes())["values"]
    assert store.read("example.alpha", schema, True)["credential"] == ""


# 未配置密钥的 keep 不凭空创建值，optional clear 也不留下占位对象。
def test_optional_secret_keep_and_clear(store, schema, tmp_path):
    schema["properties"]["credential"].pop("default")
    result = store.write("example.alpha", schema, {"credential": {"operation": "keep"}})
    assert "credential" not in result
    store.write(
        "example.alpha",
        schema,
        {"credential": {"operation": "set", "value": "private"}},
    )
    result = store.write(
        "example.alpha", schema, {"credential": {"operation": "clear"}}
    )
    assert "credential" not in result


# required 无默认值不能清除，失败时原始文件和原密钥保持不变。
def test_required_secret_clear_fails_atomically(store, schema, tmp_path):
    schema["required"] = ["credential"]
    schema["properties"]["credential"].pop("default")
    store.write(
        "example.alpha",
        schema,
        {"credential": {"operation": "set", "value": "private"}},
    )
    path = tmp_path / "plugin-data/example.alpha/settings.json"
    before = path.read_bytes()
    with pytest.raises(ValueError, match="Invalid plugin settings"):
        store.write(
            "example.alpha",
            schema,
            {"credential": {"operation": "clear"}, "label": "discarded"},
        )
    assert path.read_bytes() == before
    assert store.read("example.alpha", schema, True)["credential"] == "private"


# 明确 set 空串不被猜成 clear，仍须满足字段的实际 schema。
def test_explicit_set_empty_is_not_clear(store, schema, tmp_path):
    store.write(
        "example.alpha",
        schema,
        {"credential": {"operation": "set", "value": ""}},
    )
    path = tmp_path / "plugin-data/example.alpha/settings.json"
    assert "credential" in json.loads(path.read_bytes())["values"]
    schema["properties"]["credential"]["minLength"] = 1
    schema["properties"]["credential"].pop("default")
    with pytest.raises(ValueError):
        store.write(
            "example.alpha",
            schema,
            {"credential": {"operation": "set", "value": ""}},
        )


# 密钥控制对象严格限制形状，原始明文和 UI 脱敏结果不能作为 patch。
@pytest.mark.parametrize(
    "operation",
    [
        "private",
        "",
        None,
        {"configured": True},
        {"operation": "set"},
        {"operation": "clear", "value": "private"},
        {"operation": "keep", "value": "private"},
        {"operation": "set", "value": "private", "extra": True},
        {"operation": "unknown"},
    ],
)
def test_invalid_secret_operation(store, schema, operation, tmp_path):
    with pytest.raises(ValueError):
        store.write("example.alpha", schema, {"credential": operation})
    assert not (tmp_path / "plugin-data/example.alpha/settings.json").exists()


# 嵌套字段及数组项也使用相同显式操作，不会把 keep 当成数据加密。
def test_nested_and_array_keep(store):
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "credential": {"type": "string", "x-secret": True},
                    },
                },
            },
        },
    }
    store.write(
        "example.alpha",
        schema,
        {"items": [{"credential": {"operation": "set", "value": "private"}}]},
    )
    store.write(
        "example.alpha",
        schema,
        {"items": [{"credential": {"operation": "keep"}}]},
    )
    assert store.read("example.alpha", schema, True) == {
        "items": [{"credential": "private"}]
    }
    store.write(
        "example.alpha",
        schema,
        {"items": [{"credential": {"operation": "clear"}}]},
    )
    assert store.read("example.alpha", schema, True) == {"items": [{}]}


# 首次读取缺必填项时返回草稿，不制造缺失密钥和未配置字段。
def test_initial_required_draft_but_strict_write(store, schema):
    schema["required"] = ["label", "credential", "nested"]
    schema["properties"]["credential"].pop("default")
    schema["properties"]["nested"]["required"] = ["credential"]
    original = copy.deepcopy(schema)
    assert store.read("example.alpha", schema) == {"label": "untitled"}
    assert store.read("example.alpha", schema, True) == {"label": "untitled"}
    assert schema == original
    with pytest.raises(ValueError):
        store.write("example.alpha", schema, {})
    with pytest.raises(ValueError):
        store.write(
            "example.alpha",
            schema,
            {"credential": {"operation": "keep"}, "nested": {}},
        )


# 已出现的对象可缺少自己的必填字段，类型及未知字段依然拒绝。
@pytest.mark.parametrize(
    ("values", "valid"),
    [
        ({"nested": {}}, True),
        ({"nested": {"enabled": 1}}, False),
        ({"nested": {"unknown": "private"}}, False),
        ({"unknown": True}, False),
    ],
)
def test_draft_still_validates_present_fields(store, schema, tmp_path, values, valid):
    schema["required"] = ["count"]
    schema["properties"]["nested"]["required"] = ["credential"]
    path = tmp_path / "plugin-data/example.alpha/settings.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({"version": 1, "values": values, "migrations": {}}),
        encoding="utf-8",
    )
    if valid:
        assert store.read("example.alpha", schema)["nested"] == {"enabled": True}
    else:
        with pytest.raises(ValueError):
            store.read("example.alpha", schema)


# 解密失败、空结果、透传密文均不得被迁移为新密钥或完成标记。
@pytest.mark.parametrize("failure", ["exception", "empty", "identity", "nonstring"])
def test_legacy_secret_decryption_failure(store, schema, tmp_path, failure):
    archive = capture(store, tmp_path, {"old": "opaque-ciphertext"})
    before = archive.read_bytes()
    if failure == "exception":
        store._decrypt.side_effect = ValueError("opaque-ciphertext")
    else:
        store._decrypt.side_effect = None
        store._decrypt.return_value = {
            "empty": "",
            "identity": "opaque-ciphertext",
            "nonstring": None,
        }[failure]
    with pytest.raises(ValueError, match="Cannot decrypt legacy secret") as error:
        store.migrate(
            "example.alpha",
            schema,
            [{"source": "old", "target": "credential", "secret": True}],
        )
    assert "opaque-ciphertext" not in str(error.value)
    assert archive.read_bytes() == before
    assert not (tmp_path / "plugin-data/example.alpha/settings.json").exists()


def test_initial_archive_preserves_bytes_and_protects_current_host_fields(tmp_path):
    # 原始旧档不可被后续配置保存覆盖，宿主字段也不可由插件迁移提取。
    source = tmp_path / "config.json"
    raw = b'{"private_root":"not-for-plugins", "old_backend":"value"}\n'
    source.write_bytes(raw)
    store = PluginSettingsStore(tmp_path / "data")
    archived = store.capture_initial_legacy(source, ["private_root"])
    source.write_text("{}", encoding="utf-8")
    store.capture_initial_legacy(source, ["private_root"])
    assert archived.read_bytes() == raw
    assert store.legacy_value("old_backend") == "value"
    with pytest.raises(ValueError, match="not available"):
        store.legacy_value("private_root")
    schema = {
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "additionalProperties": False,
    }
    with pytest.raises(ValueError, match="migration rule"):
        store.migrate(
            "future.extension",
            schema,
            [{"source": "private_root", "target": "path", "secret": False}],
        )
