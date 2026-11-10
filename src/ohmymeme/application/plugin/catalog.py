from pathlib import Path

from ohmymeme_plugin_sdk import load_descriptor, localize_descriptor
from ohmymeme_plugin_sdk.descriptor import host_api_matches

from .points import project_points


class PluginCatalog:
    # 目录查询只消费安装状态与生命周期快照，不启动 worker。
    def __init__(self, config, packages, runtime, executor, state, runtime_tags):
        self.config = config
        self.packages = packages
        self.runtime = runtime
        self.executor = executor
        self.state = state
        self.runtime_tags = runtime_tags

    def descriptor(self, plugin_id):
        # 加载当前活动版本的唯一声明。
        spec = self.packages.resolve(plugin_id)
        root = Path(spec["package_dir"])
        return spec, root, load_descriptor(root)

    def status(self, plugin_id):
        # 独立查询拥有独立缓存，不复用过期资格。
        return self._status(plugin_id, {}, set())

    def _status(self, plugin_id, memo, visiting):
        # 遍历期间只读取安装与运行环境，不启动 worker。
        if plugin_id in memo:
            return memo[plugin_id]
        if plugin_id in visiting:
            return {"id": plugin_id, "can_use": False, "reason": "dependency_cycle"}
        visiting.add(plugin_id)
        state = self.state(plugin_id)
        configured = plugin_id not in (self.config.get("disabled_plugins", []) or [])
        effective = state["effective"]
        row = {
            "id": plugin_id,
            "schema_version": 3,
            "available": False,
            "configured_enabled": configured,
            "effective_enabled": effective,
            "enabled": configured,
            "pending_restart": configured != effective,
            "can_use": False,
            "environment_compatible": False,
            "runtime_health": "untested",
            "reason": "plugin_missing",
            "generation": state["generation"],
            "extension_dependencies": [],
        }
        try:
            spec, root, descriptor = self.descriptor(plugin_id)
            projected = localize_descriptor(
                descriptor, self.config.get("language", "zh-CN")
            )
            row.update(
                available=True,
                version=spec["version"],
                label=projected["display_name"],
                descriptor=projected,
            )
            runtime = self.runtime()
            if runtime is None or self.executor() is None:
                row["reason"] = "runtime_missing"
                return row
            runtime.resolve_descriptor(descriptor, root)
            row["environment_compatible"] = True
            if spec["active"] in state["healthy"]:
                row["runtime_health"] = "ready"
            if spec["active"] in state["failures"]:
                row.update(reason="activation_failed", runtime_health="failed")
            elif not effective:
                row["reason"] = "provider_disabled"
            elif state["changing"]:
                row["reason"] = "plugin_changing"
            else:
                row.update(can_use=True, reason="")
            for dependency in descriptor.get("extension_dependencies", []):
                target = self._status(dependency["id"], memo, visiting)
                actual = target.get("version")
                reason = target.get("reason", "")
                if target.get("can_use") is True and not host_api_matches(
                    dependency["version"], actual
                ):
                    reason = "version_mismatch"
                row["extension_dependencies"].append(
                    {
                        "id": dependency["id"],
                        "version": dependency["version"],
                        "actual_version": actual,
                        "reason": reason,
                    }
                )
                if reason:
                    if row["can_use"]:
                        row.update(can_use=False, reason="dependency_unavailable")
        except (ValueError, RuntimeError, OSError, KeyError) as error:
            row["can_use"] = False
            row["reason"] = getattr(error, "reason", "descriptor_invalid")
        finally:
            visiting.remove(plugin_id)
            row["point_projection"] = project_points(
                row.get("descriptor", {}), row["can_use"]
            )
            memo[plugin_id] = row
        return row

    def list_plugins(self):
        # 未升级的声明只显示管理状态。
        rows = []
        memo = {}
        for entry in self.packages.list():
            if entry.get("schema_version") != 3:
                rows.append(
                    dict(
                        entry,
                        schema_version=entry.get("schema_version", 1),
                        can_use=False,
                        reason="upgrade_required",
                    )
                )
            else:
                rows.append(dict(entry, **self._status(entry["id"], memo, set())))
        return rows
