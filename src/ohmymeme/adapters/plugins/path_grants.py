import json
import os
import secrets
import tempfile
from pathlib import Path

from ohmymeme.adapters.config_store import locked_file


class PathGrantStore:
    # 持久授权和操作期授权分别保存，后者不跨进程恢复。
    def __init__(self, data_dir):
        self.path = Path(data_dir) / "plugin-path-grants.json"
        self._operations = {}

    # 配置字段必须明确声明与选择请求完全一致的授权用途。
    def setting_declaration(self, schema, setting, kind, mode):
        node = schema
        if not isinstance(setting, str) or not setting:
            raise ValueError("path_grant_setting_invalid")
        for part in setting.split("."):
            node = node.get("properties", {}).get(part, {})
        if node.get("type") != "string" or node.get("x-path-grant") != {
            "kind": kind,
            "mode": mode,
        }:
            raise ValueError("path_grant_setting_invalid")

    # 损坏记录不得静默恢复为空授权。
    def _read(self):
        if not self.path.exists():
            return {}
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                raise ValueError
            return value
        except (OSError, ValueError):
            raise ValueError("path_grant_store_invalid") from None

    # 用同目录临时文件原子更新授权账本。
    def _write(self, records):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".path-grants-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(records, stream, ensure_ascii=False, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    # 只接受可信原生选择器返回的绝对路径，不接受插件提供的路径。
    def issue(
        self,
        plugin_id,
        revision,
        scope_id,
        generation,
        kind,
        mode,
        selected_paths,
        *,
        setting=None,
        lifetime=None,
        schema=None,
    ):
        if not plugin_id or not revision or not scope_id or generation is None:
            raise ValueError("path_grant_scope_invalid")
        if kind not in {"file", "directory", "save"} or mode not in {
            "read",
            "write",
            "execute",
        }:
            raise ValueError("path_grant_request_invalid")
        if kind == "save" and mode != "write":
            raise ValueError("path_grant_request_invalid")
        if setting is not None:
            if lifetime is not None or not isinstance(schema, dict):
                raise ValueError("path_grant_request_invalid")
            self.setting_declaration(schema, setting, kind, mode)
        elif lifetime != "operation":
            raise ValueError("path_grant_request_invalid")
        if not isinstance(selected_paths, (list, tuple)):
            raise ValueError("path_grant_selection_invalid")
        result = []
        records_to_add = {}
        for selected in selected_paths:
            if (
                not isinstance(selected, str)
                or not selected
                or not os.path.isabs(selected)
            ):
                raise ValueError("path_grant_selection_invalid")
            path = Path(selected)
            if (
                (kind == "directory" and not path.is_dir())
                or (kind == "file" and not path.is_file())
                or (
                    kind == "save"
                    and (
                        not path.parent.is_dir()
                        or (path.exists() and not path.is_file())
                    )
                )
            ):
                raise ValueError("path_grant_selection_invalid")
            grant_id = "pg_" + secrets.token_urlsafe(32)
            record = {
                "grant_id": grant_id,
                "plugin_id": plugin_id,
                "revision": revision,
                "path": str(path),
                "kind": kind,
                "mode": mode,
                "revoked": False,
            }
            if setting is not None:
                record["setting"] = setting
            else:
                record.update(scope_id=scope_id, generation=generation)
            records_to_add[grant_id] = record
            result.append({"grant_id": grant_id, "display_path": str(path)})
        with locked_file(self.path):
            if setting is not None and records_to_add:
                records = self._read()
                records.update(records_to_add)
                self._write(records)
            elif records_to_add:
                self._operations.update(records_to_add)
        return {"grants": result}

    # 校验版本、字段及用途，供设置写入回调使用。
    def validate_setting(self, plugin_id, revision, setting, declaration, grant_id):
        if grant_id == "":
            return
        with locked_file(self.path):
            record = self._read().get(grant_id)
            if (
                not isinstance(record, dict)
                or record.get("revoked") is not False
                or record.get("plugin_id") != plugin_id
                or record.get("revision") != revision
                or record.get("setting") != setting
                or record.get("kind") != declaration.get("kind")
                or record.get("mode") != declaration.get("mode")
            ):
                raise ValueError("path_grant_denied")

    # 每次解析都由宿主确认当前 scope 有效且权限仍被授予。
    def resolve(
        self,
        plugin_id,
        revision,
        scope_id,
        generation,
        grant_id,
        mode,
        *,
        active,
        authorized,
    ):
        if (
            active is not True
            or authorized is not True
            or not scope_id
            or generation is None
        ):
            raise ValueError("path_grant_denied")
        with locked_file(self.path):
            record = self._operations.get(grant_id) or self._read().get(grant_id)
            if (
                not isinstance(record, dict)
                or record.get("revoked") is not False
                or record.get("plugin_id") != plugin_id
                or record.get("revision") != revision
                or record.get("mode") != mode
                or (
                    "scope_id" in record
                    and (
                        record["scope_id"] != scope_id
                        or record.get("generation") != generation
                    )
                )
            ):
                raise ValueError("path_grant_denied")
            path = record.get("path")
            if not isinstance(path, str) or not os.path.isabs(path):
                raise ValueError("path_grant_denied")
            return {"path": path}

    # 撤销只阻断后续解析，不声称收回已经返回的操作系统路径。
    def revoke(self, plugin_id, grant_id):
        with locked_file(self.path):
            record = self._operations.get(grant_id)
            if record is not None and record.get("plugin_id") == plugin_id:
                record["revoked"] = True
                return
            records = self._read()
            record = records.get(grant_id)
            if not isinstance(record, dict) or record.get("plugin_id") != plugin_id:
                raise ValueError("path_grant_denied")
            record["revoked"] = True
            self._write(records)

    # 操作结束时移除对应的临时授权。
    def close_scope(self, scope_id, generation):
        with locked_file(self.path):
            self._operations = {
                key: value
                for key, value in self._operations.items()
                if (value.get("scope_id"), value.get("generation"))
                != (scope_id, generation)
            }
