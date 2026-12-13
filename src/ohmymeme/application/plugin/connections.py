import copy

from ohmymeme_plugin_sdk import validate_value

from ohmymeme.domain.sync_targets import (
    connection_id,
    default_patch,
    legacy_policy,
    policy_snapshot,
    service_reference,
    sync_policy,
    valid_policy,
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
                        "generation": status.get("generation", 0),
                        "policy": sync_policy(self.config, plugin["id"], service["id"]),
                    }
                )
        return rows

    # 仅当前可用的对象存储服务能保存自身策略，不接收连接参数或凭据。
    def save_policy(self, plugin_id, service_id, generation, policy):
        def commit():
            status = self.catalog.status(plugin_id)
            if status.get("generation", 0) != generation:
                raise ValueError("stale_generation")
            if not status["can_use"]:
                raise ValueError("service_unavailable")
            self.reference(service_reference(self.config, plugin_id, service_id))
            if not valid_policy(policy):
                raise ValueError("sync_policy_invalid")
            policies = policy_snapshot(self.config)
            services = policies.get(plugin_id, {})
            if not isinstance(services, dict):
                raise ValueError("sync_policy_invalid")
            policies[plugin_id] = {**services, service_id: dict(policy)}
            self.config.save_patch({"sync_policies": policies})
            return sync_policy(self.config, plugin_id, service_id)

        return self.atomic(commit)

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

    def select(self, reference, *, enabled_only=False, migrate_policy=False):
        # 与旧值迁移共享宿主原子变更边界。
        def commit():
            if enabled_only and reference:
                if not self.catalog.status(reference["plugin_id"])["can_use"]:
                    raise ValueError("service_unavailable")
                match = service_reference(self.config, *connection_id(reference))
                selected = self.reference(match)
            else:
                selected = self.reference(reference)
            patch = default_patch(self.config, selected)
            if self.config.get("sync_connection") is not None:
                patch["sync_policies"] = policy_snapshot(self.config)
            elif migrate_policy and selected:
                policies = policy_snapshot(self.config)
                plugin, service = connection_id(selected)
                services = policies.get(plugin, {})
                if not isinstance(services, dict):
                    raise ValueError("sync_policy_invalid")
                policies[plugin] = {
                    **services,
                    service: services.get(service, legacy_policy(self.config)),
                }
                patch["sync_policies"] = policies
            self.config.save_patch(patch)
            self.settings.migration_complete("service-selection-v1", mark=True)
            return copy.deepcopy(selected)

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
                try:
                    _, _, descriptor = self.catalog.descriptor(plugin_id)
                except (ValueError, RuntimeError, OSError, KeyError):
                    continue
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
                },
                migrate_policy=True,
            )

        return self.atomic(resolve_locked)
