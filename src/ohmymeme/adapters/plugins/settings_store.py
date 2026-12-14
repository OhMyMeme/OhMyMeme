import copy
import json
import os
import re
import tempfile
from pathlib import Path

from ohmymeme_plugin_sdk import apply_defaults, validate_value

from ohmymeme.adapters.config_store import locked_file
from ohmymeme.adapters.security.secret_box import decrypt_data, encrypt_data

_MISSING = object()


# 草稿只放宽必填检查，其他 schema 约束仍由同一 SDK 校验。
def _draft_schema(schema):
    result = copy.deepcopy(schema)
    result.pop("required", None)
    if "properties" in result:
        result["properties"] = {
            key: _draft_schema(value) for key, value in result["properties"].items()
        }
    if isinstance(result.get("items"), dict):
        result["items"] = _draft_schema(result["items"])
    return result


# 用唯一临时文件原子替换，并仅清理本次写入的临时文件。
def _atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".settings-")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


# 序列化时拒绝非 JSON 数值。
def _json_bytes(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")


# 只对对象递归合并，数组和其他值整体替换。
def _merge(current, patch):
    result = copy.deepcopy(current)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


class PluginSettingsStore:
    # 仅保存数据根和宿主加密服务，不读取真实用户配置。
    def __init__(self, data_dir, encrypt=encrypt_data, decrypt=decrypt_data):
        self._root = Path(data_dir) / "plugin-data"
        self._encrypt = encrypt
        self._decrypt = decrypt
        self._legacy = self._root / "legacy" / "config.v1.json"
        self._legacy_meta = self._legacy.with_name("config.v1.meta.json")
        self._path_grant_validator = None

    # 宿主绑定活动版本校验，未绑定时授权字段一律拒绝非空写入。
    def bind_path_grant_validator(self, validator):
        if validator is not None and not callable(validator):
            raise ValueError("Invalid path grant validator")
        self._path_grant_validator = validator

    # 旧绝对路径仅保留在磁盘归档，不作为授权值交给插件。
    def _path_grant_values(self, value, schema, plugin_id=None, field=""):
        if "x-path-grant" in schema:
            if not isinstance(value, str) or (value and not value.startswith("pg_")):
                return ""
            # 重开插件时隐藏已撤销或属于旧修订的选择，保留原记录供回滚。
            if plugin_id and value and self._path_grant_validator is not None:
                try:
                    self._path_grant_validator(
                        plugin_id, field, schema["x-path-grant"], value
                    )
                except ValueError as error:
                    if str(error) != "path_grant_denied":
                        raise
                    return ""
            return value
        if isinstance(value, dict):
            properties = schema.get("properties", {})
            return {
                key: self._path_grant_values(
                    item,
                    properties.get(key, {}),
                    plugin_id,
                    f"{field}.{key}" if field else key,
                )
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [
                self._path_grant_values(item, schema.get("items", {}), plugin_id, field)
                for item in value
            ]
        return value

    # 提供待重选字段，旧值不返回给插件，也不自动签发授权。
    def path_grant_migration_required(self, plugin_id, schema):
        path = self._path(plugin_id)
        with locked_file(path):
            record = self._load(path)
            values = self._transform(record["values"], schema, "decode")
            fields = set()

            def collect(value, node, field):
                if "x-path-grant" in node:
                    if isinstance(value, str) and value and not value.startswith("pg_"):
                        fields.add(field)
                    return
                if isinstance(value, dict):
                    for key, item in value.items():
                        collect(
                            item,
                            node.get("properties", {}).get(key, {}),
                            f"{field}.{key}" if field else key,
                        )

            collect(values, schema, "")
            for identity, state in record["migrations"].items():
                if state == "reselect":
                    try:
                        target = json.loads(identity).get("target")
                        if isinstance(target, str):
                            found, value = self._lookup(values, target.split("."))
                            if (
                                not found
                                or not value
                                or not str(value).startswith("pg_")
                            ):
                                fields.add(target)
                    except (ValueError, AttributeError):
                        raise ValueError("Invalid migration ledger") from None
            return sorted(fields)

    # 对 patch 中每个授权字段执行独立校验，失败不改变持久值。
    def _validate_path_patch(self, plugin_id, patch, schema, field=""):
        if "x-path-grant" in schema:
            if not isinstance(patch, str):
                raise ValueError("Invalid path grant")
            if patch and self._path_grant_validator is None:
                raise ValueError("Path grant validator unavailable")
            if patch:
                self._path_grant_validator(
                    plugin_id, field, schema["x-path-grant"], patch
                )
            return
        if isinstance(patch, dict):
            for key, item in patch.items():
                self._validate_path_patch(
                    plugin_id,
                    item,
                    schema.get("properties", {}).get(key, {}),
                    f"{field}.{key}" if field else key,
                )
        elif isinstance(patch, list) and "x-path-grant" in schema.get("items", {}):
            raise ValueError("Array path grants are unsupported")

    # legacy 是通用存储保留命名空间，不属于插件 ID 白名单。
    def _path(self, plugin_id):
        if plugin_id == "legacy":
            raise ValueError("Reserved plugin settings namespace")
        if (
            not isinstance(plugin_id, str)
            or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,127}", plugin_id)
            or plugin_id.split(".")[0] in {"con", "prn", "aux", "nul"}
            or re.fullmatch(r"(?:com|lpt)[0-9]", plugin_id.split(".")[0])
            or plugin_id.endswith(".")
        ):
            raise ValueError("Invalid plugin settings namespace")
        return self._root / plugin_id / "settings.json"

    # 损坏或不支持的磁盘格式明确失败，不回退空配置。
    def _load(self, path):
        if not path.exists():
            return {"version": 1, "values": {}, "migrations": {}}
        try:
            record = json.loads(path.read_bytes())
            if (
                not isinstance(record, dict)
                or type(record.get("version")) is not int
                or record["version"] != 1
                or set(record) != {"version", "values", "migrations"}
                or not isinstance(record["values"], dict)
                or not isinstance(record["migrations"], dict)
            ):
                raise ValueError
            return record
        except (ValueError, UnicodeError):
            raise ValueError("Corrupt plugin settings file") from None

    # 校验与默认值完全交由公共 SDK，屏蔽可能携带值的异常文本。
    def _validated(self, schema, values, draft=False):
        try:
            if schema.get("type") != "object":
                raise ValueError
            if draft:
                schema = _draft_schema(schema)
            return validate_value(apply_defaults(schema, copy.deepcopy(values)), schema)
        except Exception:
            raise ValueError("Invalid plugin settings") from None

    # 按 schema 递归加密、解密或投影密钥，包括对象及数组内的密钥。
    def _transform(self, value, schema, mode):
        if schema.get("x-secret") is True:
            if mode == "encode":
                return {"$secret": self._encrypt(_json_bytes(value).decode("utf-8"))}
            if mode == "decode":
                if not isinstance(value, dict) or set(value) != {"$secret"}:
                    raise ValueError("Invalid stored plugin secret")
                try:
                    return json.loads(self._decrypt(value["$secret"]))
                except Exception:
                    raise ValueError("Cannot decrypt plugin secret") from None
            return {"configured": value is not None and value != ""}
        if isinstance(value, dict):
            properties = schema.get("properties", {})
            return {
                key: self._transform(item, properties.get(key, {}), mode)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [
                self._transform(item, schema.get("items", {}), mode) for item in value
            ]
        return copy.deepcopy(value)

    # 读取持久值后应用默认值；草稿不代表任务配置已通过完整校验。
    def _values(self, plugin_id, record, schema, draft=False):
        return self._validated(
            schema,
            self._path_grant_values(
                self._transform(record["values"], schema, "decode"), schema, plugin_id
            ),
            draft=draft,
        )

    # 返回草稿，明文草稿用于任务前仍须按原 schema 完整校验。
    def read(self, plugin_id, schema, include_secrets=False):
        path = self._path(plugin_id)
        with locked_file(path):
            values = self._values(plugin_id, self._load(path), schema, draft=True)
            if include_secrets:
                return values
            return self._transform(values, schema, "mask")

    # 密钥操作必须显式声明，clear 删除持久值以使默认值重新生效。
    def apply_patch(self, current, patch, schema):
        if schema.get("x-secret") is True:
            if not isinstance(patch, dict):
                raise ValueError("Secret patch requires an explicit operation")
            operation = patch.get("operation")
            if operation == "set" and set(patch) == {"operation", "value"}:
                return copy.deepcopy(patch["value"])
            if operation == "keep" and set(patch) == {"operation"}:
                return copy.deepcopy(current) if current is not _MISSING else _MISSING
            if operation == "clear" and set(patch) == {"operation"}:
                return _MISSING
            raise ValueError("Invalid secret patch operation")
        if isinstance(patch, dict):
            result = copy.deepcopy(current) if isinstance(current, dict) else {}
            properties = schema.get("properties", {})
            for key, value in patch.items():
                updated = self.apply_patch(
                    result.get(key, _MISSING), value, properties.get(key, {})
                )
                if updated is _MISSING:
                    result.pop(key, None)
                else:
                    result[key] = updated
            return result
        if isinstance(patch, list):
            previous = current if isinstance(current, list) else []
            result = []
            for index, value in enumerate(patch):
                updated = self.apply_patch(
                    previous[index] if index < len(previous) else _MISSING,
                    value,
                    schema.get("items", {}),
                )
                if updated is not _MISSING:
                    result.append(updated)
            return result
        return copy.deepcopy(patch)

    # 共享文件锁下应用操作并完整校验，失败不落盘也不假成功。
    def write(self, plugin_id, schema, patch):
        if not isinstance(patch, dict):
            raise ValueError("Plugin settings patch must be an object")
        path = self._path(plugin_id)
        with locked_file(path):
            record = self._load(path)
            current = self._transform(record["values"], schema, "decode")
            self._validate_path_patch(plugin_id, patch, schema)
            values = self.apply_patch(current, patch, schema)
            validated = self._validated(schema, self._path_grant_values(values, schema))
            record["values"] = self._transform(values, schema, "encode")
            _atomic_write(path, _json_bytes(record))
            return self._transform(validated, schema, "mask")

    # 原始字节和未知字段均完整保留，重复捕获只能是同一份内容。
    def capture_initial_legacy(self, source_path, base_keys=()):
        # 首次启用迁移时备份原文件，后续基础设置保存不能覆盖旧档。
        with locked_file(self._legacy):
            if self._legacy.exists():
                # 字段归属按当前宿主 schema 更新，归档原始字节始终不变。
                keys = list(base_keys)
                if any(not isinstance(key, str) for key in keys):
                    raise ValueError("Invalid legacy base keys")
                metadata = {"base_keys": sorted(set(keys))}
                previous = (
                    json.loads(self._legacy_meta.read_bytes())
                    if self._legacy_meta.exists()
                    else None
                )
                if previous is not None and (
                    not isinstance(previous, dict)
                    or set(previous) != {"base_keys"}
                    or not isinstance(previous["base_keys"], list)
                ):
                    raise ValueError("Invalid legacy archive metadata")
                if previous != metadata:
                    _atomic_write(self._legacy_meta, _json_bytes(metadata))
                return self._legacy
            if not Path(source_path).is_file():
                return None
            return self._capture_legacy(source_path, base_keys)

    # 查询旧档存在性不读取或执行插件的迁移规则。
    def has_legacy(self):
        return self._legacy.is_file()

    # 宿主只按声明读取单个旧值，不向插件暴露整份旧配置。
    def legacy_value(self, key):
        if not isinstance(key, str) or not key:
            raise ValueError("Invalid legacy key")
        with locked_file(self._legacy):
            if not self._legacy.exists():
                return None
            value = json.loads(self._legacy.read_bytes())
            if not isinstance(value, dict):
                raise ValueError("Invalid legacy archive")
            metadata = json.loads(self._legacy_meta.read_bytes())
            if key in metadata["base_keys"]:
                raise ValueError("Legacy base key is not available to plugins")
            return copy.deepcopy(value.get(key))

    # 通用迁移账本使用户清空新设置后不会再次自动套用旧选择。
    def migration_complete(self, name, mark=False):
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9.-]*", name):
            raise ValueError("Invalid migration identity")
        path = self._legacy.parent / "migrations.json"
        with locked_file(path):
            state = json.loads(path.read_bytes()) if path.exists() else {}
            if not isinstance(state, dict) or any(
                type(value) is not bool for value in state.values()
            ):
                raise ValueError("Invalid migration ledger")
            if mark and not state.get(name):
                state[name] = True
                _atomic_write(path, _json_bytes(state))
            return state.get(name, False)

    # 原始字节和未知字段均完整保留，重复捕获只能是同一份内容。
    def capture_legacy(self, source_path, base_keys):
        with locked_file(self._legacy):
            return self._capture_legacy(source_path, base_keys)

    # 调用方持同一旧档锁，避免重复捕获和首次捕获嵌套加锁。
    def _capture_legacy(self, source_path, base_keys):
        base_keys = list(base_keys)
        if any(not isinstance(key, str) for key in base_keys):
            raise ValueError("Invalid legacy base keys")
        raw = Path(source_path).read_bytes()
        metadata = {"base_keys": sorted(set(base_keys))}
        if self._legacy.exists() and self._legacy.read_bytes() != raw:
            raise ValueError("Legacy archive already contains different bytes")
        if self._legacy_meta.exists():
            if json.loads(self._legacy_meta.read_bytes()) != metadata:
                raise ValueError("Legacy archive base keys conflict")
        else:
            _atomic_write(self._legacy_meta, _json_bytes(metadata))
        if not self._legacy.exists():
            _atomic_write(self._legacy, raw)
        return self._legacy

    # 将插件提供的点分路径解析为 schema 内声明的对象属性。
    def _target(self, schema, target):
        if not isinstance(target, str) or not target:
            raise ValueError("Invalid migration target")
        parts = target.split(".")
        node = schema
        for part in parts:
            if node.get("type") != "object" or part not in node.get("properties", {}):
                raise ValueError("Unknown migration target")
            node = node["properties"][part]
        return parts, node

    # 查找目标时区分未配置和显式 null。
    def _lookup(self, values, parts):
        node = values
        for part in parts:
            if not isinstance(node, dict) or part not in node:
                return False, None
            node = node[part]
        return True, node

    # 仅插件显式规则可消费归档；写入并回读核验后才标记完成。
    def migrate(self, plugin_id, schema, rules):
        path = self._path(plugin_id)
        with locked_file(self._legacy), locked_file(path):
            if not self._legacy.exists():
                raise ValueError("Legacy archive is missing")
            try:
                legacy = json.loads(self._legacy.read_bytes())
                base_keys = json.loads(self._legacy_meta.read_bytes())["base_keys"]
                if not isinstance(legacy, dict):
                    raise ValueError
            except (ValueError, UnicodeError, KeyError):
                raise ValueError("Invalid legacy archive") from None
            record = self._load(path)
            current = self._transform(record["values"], schema, "decode")
            pending = []
            path_rule = False
            ledger_changed = False
            for rule in rules:
                if (
                    not isinstance(rule, dict)
                    or set(rule) != {"source", "target", "secret"}
                    or not isinstance(rule["source"], str)
                    or type(rule["secret"]) is not bool
                    or rule["source"] in base_keys
                ):
                    raise ValueError("Invalid plugin migration rule")
                parts, target_schema = self._target(schema, rule["target"])
                if rule["secret"] != (target_schema.get("x-secret") is True):
                    raise ValueError("Migration secret classification mismatch")
                identity = json.dumps(rule, sort_keys=True)
                if "x-path-grant" in target_schema:
                    path_rule = True
                    previous_path = legacy.get(rule["source"])
                    state = record["migrations"].get(identity)
                    if isinstance(previous_path, str) and previous_path.strip():
                        if state != "reselect":
                            record["migrations"][identity] = "reselect"
                            ledger_changed = True
                    elif state == "reselect":
                        del record["migrations"][identity]
                        ledger_changed = True
                    continue
                state = record["migrations"].get(identity)
                if state == "done" or rule["source"] not in legacy:
                    continue
                value = legacy[rule["source"]]
                if rule["secret"]:
                    if not isinstance(value, str):
                        raise ValueError("Invalid legacy secret")
                    try:
                        value = self._decrypt(value)
                    except Exception:
                        raise ValueError("Cannot decrypt legacy secret") from None
                    if not isinstance(value, str) or (
                        legacy[rule["source"]]
                        and (not value or value == legacy[rule["source"]])
                    ):
                        raise ValueError("Cannot decrypt legacy secret")
                exists, previous = self._lookup(current, parts)
                if exists and (state != "pending" or previous != value):
                    raise ValueError("Plugin migration target conflict")
                patch = value
                for part in reversed(parts):
                    patch = {part: patch}
                current = _merge(current, patch)
                record["migrations"][identity] = "pending"
                pending.append((identity, parts, value))
            # 未选择路径时仍允许读取草稿，只有旧路径实际存在才提示重选。
            draft = path_rule or any(
                value == "reselect" for value in record["migrations"].values()
            )
            self._validated(
                schema, self._path_grant_values(current, schema), draft=draft
            )
            if pending:
                record["values"] = self._transform(current, schema, "encode")
                _atomic_write(path, _json_bytes(record))
                record = self._load(path)
                actual = self._transform(record["values"], schema, "decode")
                self._validated(
                    schema,
                    self._path_grant_values(actual, schema),
                    draft=draft,
                )
                for identity, parts, value in pending:
                    found, stored = self._lookup(actual, parts)
                    if not found or stored != value:
                        raise ValueError("Plugin migration verification failed")
                    record["migrations"][identity] = "done"
                _atomic_write(path, _json_bytes(record))
            elif ledger_changed:
                _atomic_write(path, _json_bytes(record))
            return self._transform(
                self._values(plugin_id, record, schema, draft=draft), schema, "mask"
            )
