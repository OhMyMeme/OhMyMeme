import json

from ohmymeme_plugin_sdk.validation import validate_json

from ohmymeme.adapters.config_store import locked_file
from ohmymeme.adapters.plugins.settings_store import _atomic_write, _json_bytes

MAX_STORAGE_BYTES = 10 * 1024 * 1024
MAX_STORAGE_KEYS = 1000


class StorageService:
    # 每个插件的 KV 文件独立持久化，操作仍服从当前任务租约。
    def __init__(
        self, settings, arguments, scope_value, require_active, config_resource
    ):
        self.settings = settings
        self.arguments = arguments
        self.scope_value = scope_value
        self.require_active = require_active
        self.config_resource = config_resource

    # 在同一配置锁内读取和原子更新，保持原有 SDK2 协议。
    def call(self, plugin_id, scope, method, arguments):
        required = (
            ()
            if method == "usage"
            else (("key", "value") if method == "put" else ("key",))
        )
        self.arguments(arguments, required=required)
        key = arguments.get("key")
        if method != "usage" and (not isinstance(key, str) or not key):
            raise ValueError("invalid_storage_key")
        path = self.settings._path(plugin_id).with_name("kv.json")
        if not path.resolve().is_relative_to(self.settings._root.resolve()):
            raise ValueError("unsafe_storage_path")
        operation = self.scope_value(scope, "operation")
        with operation.lease(self.config_resource), locked_file(path):
            self.require_active(scope)
            values = json.loads(path.read_bytes()) if path.exists() else {}
            if type(values) is not dict:
                raise ValueError("corrupt_plugin_storage")
            validate_json(values)
            if method == "usage":
                return {
                    "bytes": len(_json_bytes(values)),
                    "keys": len(values),
                    "max_bytes": MAX_STORAGE_BYTES,
                    "max_keys": MAX_STORAGE_KEYS,
                }
            if method == "get":
                return {"found": key in values, "value": values.get(key)}
            if method == "put":
                values[key] = arguments["value"]
                encoded = _json_bytes(values)
                if len(values) > MAX_STORAGE_KEYS or len(encoded) > MAX_STORAGE_BYTES:
                    raise ValueError("storage_quota_exceeded")
                _atomic_write(path, encoded)
                return {"ok": True}
            existed = key in values
            if existed:
                del values[key]
                _atomic_write(path, _json_bytes(values))
            return {"deleted": existed}
