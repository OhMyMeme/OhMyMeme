import copy

from ohmymeme_plugin_sdk import validate_value

from ohmymeme.domain.sync_targets import (
    connection_id,
    enabled_connections,
    validate_targets,
)


class PluginConnections:
    # 精确服务引用与旧选择迁移均由声明驱动。
    def __init__(self, config, packages, settings, catalog, atomic, disabled, migrate):
        self.config = config
        self.packages = packages
        self.settings = settings
        self.catalog = catalog
        self.atomic = atomic
        self.disabled = disabled
        self.migrate = migrate

    def object_stores(self):
        # 只投影已声明的 object-store v1 服务。
        rows = []
        enabled = dict.fromkeys(map(connection_id, enabled_connections(self.config)))
        for plugin in self.packages.list():
            if plugin.get("schema_version") != 3:
                continue
            status = self.catalog.status(plugin["id"])
            descriptor = status.get("descriptor", {})
            services = [
                service
                for service in descriptor.get("services", [])
                if service["protocol"] == "object-store" and service["version"] == 1
            ]
            for service in services:
                key = plugin["id"], service["id"]
                label = descriptor["display_name"]
                if len(services) > 1:
                    label += " / " + service["id"]
                rows.append(
                    {
                        "plugin_id": plugin["id"],
                        "service_id": service["id"],
                        "label": label,
                        "can_use": status["can_use"],
                        "reason": status["reason"],
                        "enabled": key in enabled,
                    }
                )
                enabled.pop(key, None)
        for plugin_id, service_id in enabled:
            rows.append(
                {
                    "plugin_id": plugin_id,
                    "service_id": service_id,
                    "label": f"{plugin_id} / {service_id}",
                    "enabled": True,
                    "can_use": False,
                    "reason": "服务未安装或已移除",
                }
            )
        return rows

    def reference(self, reference):
        # 校验完整身份与声明的参数 schema。
        if reference == {}:
            return {}
        if (
            not isinstance(reference, dict)
            or set(reference) != {"plugin_id", "service_id", "arguments"}
            or not isinstance(reference["plugin_id"], str)
            or not isinstance(reference["service_id"], str)
        ):
            raise ValueError("sync_connection_invalid")
        _, _, descriptor = self.catalog.descriptor(reference["plugin_id"])
        service = next(
            (
                row
                for row in descriptor["services"]
                if row["id"] == reference["service_id"]
                and row["protocol"] == "object-store"
                and row["version"] == 1
            ),
            None,
        )
        if service is None:
            raise ValueError("service_not_declared")
        validate_value(reference["arguments"], service["open_schema"])
        return copy.deepcopy(reference)

    # 每次变更一起保存默认连接和目标集合，失败不向内存发布候选值。
    def _save(self, selected, targets, paused=None):
        active = set(map(connection_id, targets))
        previous = validate_targets(self.config.get("sync_inactive_targets", []))
        if paused and paused["arguments"]:
            previous.append(paused)
        inactive = {
            connection_id(t): t for t in previous if connection_id(t) not in active
        }
        self.config.save_patch(
            {
                "sync_connection": selected,
                "sync_targets": targets,
                "sync_inactive_targets": list(inactive.values()),
            }
        )
        self.settings.migration_complete("service-selection-v1", mark=True)
        return copy.deepcopy(selected)

    def toggle(self, plugin_id, service_id, enabled):
        # 关闭失效服务无需重新加载已卸载的描述符。
        def commit():
            targets = enabled_connections(self.config)
            selected = self.config.get("sync_connection")
            key = plugin_id, service_id
            existing = next((t for t in targets if connection_id(t) == key), None)
            if enabled == (existing is not None):
                return copy.deepcopy(selected or {})
            if enabled:
                inactive = validate_targets(
                    self.config.get("sync_inactive_targets", [])
                )
                saved = next((t for t in inactive if connection_id(t) == key), None)
                reference = self.reference(
                    saved
                    or {
                        "plugin_id": plugin_id,
                        "service_id": service_id,
                        "arguments": {},
                    }
                )
                if not self.catalog.status(plugin_id)["can_use"]:
                    raise ValueError("service_unavailable")
                if not targets and selected is None:
                    selected = reference
                targets.append(reference)
            else:
                targets.remove(existing)
                if selected and connection_id(selected) == key:
                    selected = {}
            return self._save(selected or {}, targets, paused=existing)

        if type(enabled) is not bool or not plugin_id or not service_id:
            raise ValueError("sync_connection_invalid")
        return self.atomic(commit)

    def select(self, reference, *, enabled_only=False):
        # 与旧值迁移共享宿主原子变更边界。
        def commit():
            targets = enabled_connections(self.config)
            if reference == {}:
                return self._save({}, targets)
            if enabled_only:
                match = next(
                    (
                        t
                        for t in targets
                        if connection_id(t) == connection_id(reference)
                    ),
                    None,
                )
                if not match or not self.catalog.status(match["plugin_id"])["can_use"]:
                    raise ValueError("service_unavailable")
                return self._save(self.reference(match), targets)
            selected = self.reference(reference)
            targets = [
                t for t in targets if connection_id(t) != connection_id(selected)
            ]
            return self._save(selected, [*targets, selected])

        return self.atomic(commit)

    def resolve(self):
        # 不按插件身份猜测旧配置的含义。
        def resolve_locked():
            current = self.config.get("sync_connection")
            if current is not None:
                return self.reference(current)
            if self.settings.migration_complete("service-selection-v1"):
                return {}
            candidates = []
            for plugin in self.packages.list():
                plugin_id = plugin["id"]
                if plugin.get("schema_version") != 3 or self.disabled(plugin_id):
                    continue
                _, _, descriptor = self.catalog.descriptor(plugin_id)
                for migration in descriptor.get("migrations", []):
                    if migration["from"] != "legacy-service-selection-v1":
                        continue
                    previous = self.settings.legacy_value(migration["source"])
                    if isinstance(previous, str) and previous in migration["aliases"]:
                        candidates.append((plugin_id, descriptor, migration, previous))
            if len(candidates) > 1:
                raise ValueError("legacy_selection_ambiguous")
            if not candidates:
                return {}
            plugin_id, descriptor, migration, previous = candidates[0]
            self.migrate(plugin_id)
            patch = migration["aliases"][previous]
            if patch:
                self.settings.write(plugin_id, descriptor["settings"]["schema"], patch)
            return self.select(
                {
                    "plugin_id": plugin_id,
                    "service_id": migration["service"],
                    "arguments": {},
                }
            )

        return self.atomic(resolve_locked)
