# pyright: basic

import json
import threading
from importlib.metadata import entry_points
from importlib.util import find_spec
from pathlib import Path

from .manifest import CANONICAL_BY_ID, canonical_descriptor


class PluginCatalog:
    # 统一安装、启用意图和当前运行资格，查询不执行插件。
    def __init__(self, config, runtime=None):
        self._config = config
        self._runtime = runtime
        self._disabled = frozenset(config.get("disabled_plugins", []) or [])
        self._lock = threading.RLock()
        self._generation = 0

    # 安装或版本变化后让消费者可以识别旧目录快照。
    def invalidate(self):
        with self._lock:
            self._generation += 1

    # 返回单个插件的有效状态，保持旧字段供管理页兼容读取。
    def status(self, plugin_id):
        from .manifest import PLUGIN_API_VERSION
        from .runtime import seeding

        configured = plugin_id not in (self._config.get("disabled_plugins", []) or [])
        effective = plugin_id not in self._disabled
        row = {
            "id": plugin_id,
            "available": False,
            "enabled": configured,
            "configured_enabled": configured,
            "effective_enabled": effective,
            "pending_restart": configured != effective,
            "compatible": False,
            "can_use": False,
            "reason": "plugin_missing",
            "version": "",
            "running": False,
            "generation": self._generation,
        }
        try:
            spec = seeding.resolve_plugin(self._config.data_dir, plugin_id)
            row["available"] = True
            meta_path = Path(spec["package_dir"]) / seeding.PLUGIN_META_FILENAME
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if not isinstance(meta, dict):
                row["reason"] = "plugin_metadata_invalid"
                return row
            if meta.get("schema_version") == 2:
                row["reason"] = "managed_by_sdk2"
                return row
            row["version"] = spec["version"]
            api = meta.get("api_version", PLUGIN_API_VERSION)
            if type(api) is not int or api != PLUGIN_API_VERSION:
                row["reason"] = "provider_incompatible"
                return row
            modules = meta.get("runtime_modules", _RUNTIME_MODULES.get(plugin_id, []))
            if not isinstance(modules, list) or any(
                not isinstance(name, str) or not name.isidentifier() for name in modules
            ):
                row["reason"] = "invalid_runtime_modules"
                return row
            if plugin_id == "transport.lan":
                modules = list(dict.fromkeys([*modules, "cryptography"]))
            missing = [name for name in modules if find_spec(name) is None]
            if missing:
                row["reason"] = "dependency_missing"
                row["missing_modules"] = missing
                return row
            if self._runtime is not None and self._runtime.load_failed(
                plugin_id, spec.get("active", spec.get("version"))
            ):
                row["reason"] = "plugin_load_failed"
                return row
            row["compatible"] = True
            row["can_use"] = effective
            row["reason"] = "" if effective else "provider_disabled"
            if self._runtime is not None:
                row["running"] = self._runtime.is_running(plugin_id)
            return row
        except seeding.PluginSeedError as error:
            row["reason"] = error.reason
            return row
        except (OSError, ValueError, TypeError, ImportError):
            row["reason"] = "plugin_metadata_invalid"
            return row

    # 业务调用与目录呈现使用同一资格判断。
    def require(self, plugin_id):
        row = self.status(plugin_id)
        if not row["can_use"]:
            raise ValueError("%s: %s" % (plugin_id, row["reason"]))
        return row


_RUNTIME_MODULES = {
    "source.telegram": ["cryptography"],
    "source.douyin": ["curl_cffi", "gmssl"],
    "source.wechat": ["cryptography"],
    "sync.s3": ["boto3", "botocore"],
    "sync.r2": ["boto3", "botocore"],
}


class PluginRegistry:
    def __init__(self, descriptors, builtins=None, discovered_entry_points=None):
        self._descriptors = tuple(descriptors)
        self._builtins = dict(builtins or {})
        self._records = {}
        candidates = (
            tuple(discovered_entry_points)
            if discovered_entry_points is not None
            else self._discover_entry_points()
        )
        for descriptor in self._descriptors:
            self._records[descriptor.id] = self._discover(descriptor, candidates)

    def _discover_entry_points(self):
        discovered = entry_points()
        if hasattr(discovered, "select"):
            return tuple(discovered.select(group="ohmymeme.plugins.v1"))
        return tuple(
            candidate
            for candidate in discovered
            if candidate.group == "ohmymeme.plugins.v1"
        )

    def _discover(self, descriptor, candidates):
        if descriptor.id in self._builtins:
            return {
                "descriptor": descriptor,
                "factory": self._builtins[descriptor.id],
                "instance": None,
                "quarantine": None,
                "source": "builtin",
                "started": False,
            }
        matches = tuple(
            candidate
            for candidate in candidates
            if candidate.group == descriptor.group and candidate.name == descriptor.name
        )
        if len(matches) != 1:
            reason = "missing_entry_point" if not matches else "duplicate_entry_point"
            return self._quarantined(descriptor, reason)
        candidate = matches[0]
        if candidate.value != descriptor.value:
            return self._quarantined(descriptor, "entry_point_mismatch")
        return {
            "descriptor": descriptor,
            "entry_point": candidate,
            "factory": None,
            "instance": None,
            "quarantine": None,
            "source": "entry_point",
            "started": False,
        }

    def _quarantined(self, descriptor, reason):
        return {
            "descriptor": descriptor,
            "factory": None,
            "instance": None,
            "quarantine": reason,
            "source": "quarantined",
            "started": False,
        }

    def descriptors(self):
        return tuple(record["descriptor"] for record in self._records.values())

    def require(self, provider_id, enabled=None):
        # Runtime adapters reject stale identity before loading the selected factory.
        if enabled is not None and provider_id not in enabled:
            raise ValueError(f"{provider_id}: provider_disabled")
        record = self._records.get(provider_id)
        if record is None:
            raise ValueError(f"{provider_id}: provider_unavailable")
        descriptor = record["descriptor"]
        if (
            provider_id not in CANONICAL_BY_ID
            or type(descriptor.api_version) is not int
            or descriptor != canonical_descriptor(provider_id)
        ):
            raise ValueError(f"{provider_id}: provider_incompatible")
        instance = self.get(provider_id)
        if instance is None:
            raise ValueError(f"{provider_id}: provider_unavailable")
        if (
            getattr(instance, "provider_id", None) != provider_id
            or type(getattr(instance, "api_version", None)) is not int
            or instance.api_version != descriptor.api_version
        ):
            raise ValueError(f"{provider_id}: provider_incompatible")
        return instance

    def status(self):
        return tuple(
            {
                "id": descriptor.id,
                "quarantine": record["quarantine"],
                "source": record["source"],
                "started": record["started"],
            }
            for descriptor, record in (
                (descriptor, self._records[descriptor.id])
                for descriptor in self._descriptors
            )
        )

    def get(self, provider_id):
        record = self._records.get(provider_id)
        if record is None or record["quarantine"] is not None:
            return None
        instance = record["instance"]
        if instance is not None:
            return instance
        factory = record["factory"]
        if factory is None:
            try:
                factory = record["entry_point"].load()
            except Exception as error:
                self._quarantine_record(record, f"load_failed:{type(error).__name__}")
                return None
            record["factory"] = factory
        if not callable(factory):
            self._quarantine_record(record, "factory_not_callable")
            return None
        try:
            record["instance"] = factory()
        except Exception as error:
            self._quarantine_record(record, f"factory_failed:{type(error).__name__}")
            return None
        return record["instance"]

    def start(self, provider_id, context):
        record = self._records.get(provider_id)
        if record is None or record["started"]:
            return False
        instance = self.get(provider_id)
        if instance is None or not callable(getattr(instance, "start", None)):
            if instance is not None:
                self._quarantine_record(record, "invalid_lifecycle")
            return False
        try:
            instance.start(context)
        except Exception as error:
            self._quarantine_record(record, f"start_failed:{type(error).__name__}")
            return False
        record["started"] = True
        return True

    def stop(self, provider_id):
        record = self._records.get(provider_id)
        if record is None or not record["started"]:
            return False
        record["started"] = False
        instance = record["instance"]
        if instance is None or not callable(getattr(instance, "stop", None)):
            self._quarantine_record(record, "invalid_lifecycle")
            return False
        try:
            instance.stop()
        except Exception as error:
            self._quarantine_record(record, f"stop_failed:{type(error).__name__}")
            return False
        return True

    def close(self):
        for descriptor in self._descriptors:
            self.stop(descriptor.id)

    def _quarantine_record(self, record, reason):
        record["factory"] = None
        record["instance"] = None
        record["quarantine"] = reason
        record["source"] = "quarantined"
        record["started"] = False
