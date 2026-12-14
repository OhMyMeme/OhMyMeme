import copy
import json
import os
import tempfile
from pathlib import Path

from ohmymeme.adapters.config_store import locked_file
from ohmymeme.domain.plugin_permissions import (
    capabilities,
    permission_digest,
    required_uses,
)


class PermissionStore:
    # 文件损坏或授权记录不匹配时默认拒绝。
    def __init__(self, data_dir):
        self.path = Path(data_dir) / "plugin-permissions.json"
        self.confirm = None

    def bind_confirm(self, confirm):
        if confirm is not None and not callable(confirm):
            raise ValueError("invalid_permission_confirmer")
        self.confirm = confirm

    def _read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if type(data) is dict else {}
        except (OSError, ValueError):
            return {}

    def grants(self, plugin_id, revision, descriptor):
        permissions = descriptor.get("permissions", {})
        digest = permission_digest(permissions)
        with locked_file(self.path):
            records = self._read().get(plugin_id, {})
            if not isinstance(records, dict) or records.get(revision) != digest:
                return []
        return capabilities(permissions)

    def approved(self, plugin_id, revision, descriptor):
        digest = permission_digest(descriptor.get("permissions", {}))
        with locked_file(self.path):
            records = self._read().get(plugin_id, {})
            return isinstance(records, dict) and records.get(revision) == digest

    def authorize(self, plugin_id, revision, descriptor):
        permissions = copy.deepcopy(descriptor.get("permissions", {}))
        digest = permission_digest(permissions)
        with locked_file(self.path):
            records = self._read().get(plugin_id, {})
        # 等待用户时不阻塞运行中插件读取授权，写回前复核撤销和并发变更。
        if not isinstance(records, dict) or digest not in records.values():
            confirm = self.confirm
            if (
                confirm is None
                or confirm(
                    plugin_id,
                    permissions,
                    descriptor.get("display_name", plugin_id),
                    descriptor.get("version", ""),
                )
                is not True
            ):
                raise ValueError("permission_required")
        with locked_file(self.path):
            data = self._read()
            if data.get(plugin_id, {}) != records:
                raise ValueError("permission_required")
            if not isinstance(data.get(plugin_id), dict):
                data[plugin_id] = {}
            data[plugin_id][revision] = digest
            self._write(data)

    def revoke(self, plugin_id):
        # 撤销所有历史版本，避免自动复用撤销前的授权。
        with locked_file(self.path):
            data = self._read()
            data.pop(plugin_id, None)
            self._write(data)

    def _write(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".permissions-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def require(self, plugin_id, revision, descriptor, uses):
        if not self.approved(plugin_id, revision, descriptor):
            raise ValueError("permission_denied:grant")
        permissions = descriptor.get("permissions", {})
        declared = set(capabilities(permissions))
        for capability in required_uses(uses, permissions):
            if capability not in declared:
                raise ValueError("permission_not_declared:" + capability)
