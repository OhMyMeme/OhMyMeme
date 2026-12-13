import copy

from ohmymeme_plugin_sdk import apply_defaults, validate_value

from ohmymeme.domain.sync_targets import policy_snapshot, sync_policy

SHAREABLE_BASE_SETTINGS = frozenset(
    {
        "hotkey",
        "hotkey_show_at_mouse",
        "theme",
        "copy_resize_mode",
        "copy_resize_max",
        "copy_resize_quality",
        "show_uncategorized",
        "show_startup_animation",
        "auto_sync",
        "sync_threads",
        "push_delete_remote",
        "pull_remove_local",
        "show_sync_progress",
        "show_sync_complete",
        "show_sync_push_progress",
        "show_sync_pull_progress",
        "show_sync_push_complete",
        "show_sync_pull_complete",
    }
)


# 点分路径只遍历 schema 声明的对象属性，不解释来源字段含义。
def _field(schema, target):
    node = schema
    for part in target.split("."):
        node = node.get("properties", {}).get(part)
        if not isinstance(node, dict):
            raise ValueError("invalid_transfer_mapping")
    return node


# 返回存在性，不能将显式空字符串或 null 当成缺失。
def _lookup(values, target):
    node = values
    for part in target.split("."):
        if not isinstance(node, dict) or part not in node:
            return False, None
        node = node[part]
    return True, copy.deepcopy(node)


# 只构造指定属性路径，导出不包含命名空间中的其他配置。
def _assign(values, target, value):
    parts = target.split(".")
    for part in parts[:-1]:
        values = values.setdefault(part, {})
    values[parts[-1]] = copy.deepcopy(value)


# 别名补丁只做数据比较，不执行表达式，也不推导后端类型。
def _matches(values, patch):
    for key, expected in patch.items():
        if key not in values:
            return False
        if isinstance(expected, dict):
            if not isinstance(values[key], dict) or not _matches(values[key], expected):
                return False
        elif type(values[key]) is not type(expected) or values[key] != expected:
            return False
    return True


class ConfigurationTransfer:
    # 可分享投影与普通插件自身配置分开，永不传递完整 Config。
    def __init__(self, config, host):
        self.config = config
        self.host = host

    # 只允许公开对象存储能力以及请求者自身声明的旧字段映射。
    def _projections(self, requester):
        projections = {}
        for installed in self.host.packages.list():
            plugin_id = installed["id"]
            if installed.get("schema_version") != 3 or plugin_id in self.host._disabled:
                continue
            _, _, descriptor = self.host.descriptor(plugin_id)
            if plugin_id != requester and not any(
                service["protocol"] == "object-store"
                for service in descriptor["services"]
            ):
                continue
            rules = [
                rule
                for migration in descriptor.get("migrations", [])
                if migration["from"] == "legacy-flat-config-v1"
                for rule in migration["rules"]
            ]
            if rules:
                projections[plugin_id] = (descriptor["settings"]["schema"], rules)
        return projections

    # 当前可分享服务的旧选择规则来自各自描述符，未知插件同样适用。
    def _selections(self, projections):
        result = []
        for plugin_id in projections:
            _, _, descriptor = self.host.descriptor(plugin_id)
            for migration in descriptor.get("migrations", []):
                if migration["from"] == "legacy-service-selection-v1":
                    result.append((plugin_id, descriptor, migration))
        return result

    # 映射由插件声明，宿主不持任何后端或传输协议的字段名单。
    def export(self, requester, include_secrets=False):
        base = {
            key: self.config.get(key)
            for key in SHAREABLE_BASE_SETTINGS
            if key in self.config.DEFAULTS
        }
        plugins, mappings = {}, []
        projections = self._projections(requester)
        for plugin_id, (schema, rules) in projections.items():
            self.host.migrate_settings(plugin_id)
            values = self.host.settings.read(plugin_id, schema, include_secrets=True)
            projected = {}
            for rule in rules:
                secret = _field(schema, rule["target"]).get("x-secret") is True
                mappings.append(
                    {
                        "plugin_id": plugin_id,
                        "source": rule["source"],
                        "target": rule["target"],
                        "secret": secret,
                    }
                )
                exists, value = _lookup(values, rule["target"])
                if exists and (include_secrets or not secret):
                    _assign(projected, rule["target"], value)
            plugins[plugin_id] = projected
        selection = {}
        selections = self._selections(projections)
        current = self.config.get("sync_connection") or {}
        if current.get("plugin_id") and current.get("service_id"):
            base["sync_threads"] = sync_policy(
                self.config, current["plugin_id"], current["service_id"]
            )["sync_threads"]
        for plugin_id, descriptor, migration in selections:
            if (
                current.get("plugin_id") != plugin_id
                or current.get("service_id") != migration["service"]
            ):
                continue
            values = self.host.settings.read(
                plugin_id, descriptor["settings"]["schema"], include_secrets=True
            )
            matches = [
                (len(patch), alias)
                for alias, patch in migration["aliases"].items()
                if _matches(values, patch)
            ]
            if matches:
                rank = max(score for score, _alias in matches)
                aliases = [alias for score, alias in matches if score == rank]
                if len(aliases) != 1:
                    raise ValueError("selection_projection_ambiguous")
                selection[migration["source"]] = aliases[0]
        return {
            "base": base,
            "plugins": plugins,
            "mappings": mappings,
            "selection": selection,
            "selection_fields": sorted({item[2]["source"] for item in selections}),
        }

    # 所有输入先校验；写入按各配置文件的既有原子事务执行。
    def apply(self, requester, base, plugins, include_secrets=False, selection=None):
        if not isinstance(base, dict) or not isinstance(plugins, dict):
            raise ValueError("invalid_transfer_arguments")
        if (
            set(base) - SHAREABLE_BASE_SETTINGS
            or set(base) - self.config.DEFAULTS.keys()
        ):
            raise ValueError("base_setting_not_shareable")
        for key, value in base.items():
            if type(value) is not type(self.config.DEFAULTS[key]):
                raise ValueError("base_setting_type_mismatch")
        if "sync_threads" in base and not 1 <= base["sync_threads"] <= 8:
            raise ValueError("sync_policy_invalid")
        projections = self._projections(requester)
        if set(plugins) - projections.keys():
            raise ValueError("plugin_settings_not_shareable")
        selected = None
        aliases_patch = {}
        if selection:
            if not isinstance(selection, dict) or len(selection) != 1:
                raise ValueError("invalid_service_selection")
            matches = []
            for plugin_id, descriptor, migration in self._selections(projections):
                value = selection.get(migration["source"])
                if isinstance(value, str) and value in migration["aliases"]:
                    matches.append((plugin_id, migration, value))
            if len(matches) != 1:
                raise ValueError("service_selection_unresolved")
            plugin_id, migration, alias = matches[0]
            selected = {
                "plugin_id": plugin_id,
                "service_id": migration["service"],
                "arguments": {},
            }
            aliases_patch[plugin_id] = migration["aliases"][alias]
        elif selection is not None and not isinstance(selection, dict):
            raise ValueError("invalid_service_selection")
        plugins = copy.deepcopy(plugins)
        for plugin_id in aliases_patch:
            plugins.setdefault(plugin_id, {})
        patches = []
        for plugin_id, patch in plugins.items():
            schema, rules = projections[plugin_id]
            allowed = {rule["target"] for rule in rules}
            if not isinstance(patch, dict):
                raise ValueError("invalid_transfer_arguments")
            transformed = {}
            for target in allowed:
                exists, value = _lookup(patch, target)
                if not exists:
                    continue
                field = _field(schema, target)
                if field.get("x-secret") is True:
                    if not include_secrets:
                        raise ValueError("secret_transfer_denied")
                    if (
                        not isinstance(value, dict)
                        or set(value) != {"operation", "value"}
                        or value["operation"] != "set"
                    ):
                        raise ValueError("secret_transfer_operation_invalid")
                    validate_value(value["value"], field)
                    _assign(transformed, target, value)
                else:
                    validate_value(value, field)
                    _assign(transformed, target, value)
            if transformed != patch:
                raise ValueError("plugin_field_not_shareable")
            if plugin_id in aliases_patch:
                patch = self.host.settings.apply_patch(
                    patch, aliases_patch[plugin_id], schema
                )
            current = self.host.settings.read(plugin_id, schema, include_secrets=True)
            merged = self.host.settings.apply_patch(current, patch, schema)
            validate_value(apply_defaults(schema, merged), schema)
            patches.append((plugin_id, schema, patch))
        applied = []
        try:
            for plugin_id, schema, patch in patches:
                self.host.settings.write(plugin_id, schema, patch)
                applied.append(plugin_id)
            for key, value in base.items():
                if key == "sync_threads":
                    continue
                self.config.set(key, value)
            if selected is not None:
                if "sync_threads" in base:
                    plugin_id, service_id = (
                        selected["plugin_id"],
                        selected["service_id"],
                    )
                    policies = policy_snapshot(self.config)
                    services = policies.get(plugin_id, {})
                    if not isinstance(services, dict):
                        raise ValueError("sync_policy_invalid")
                    policy = sync_policy(self.config, plugin_id, service_id)
                    policy["sync_threads"] = base["sync_threads"]
                    policies[plugin_id] = {**services, service_id: policy}
                    self.config.save_patch({"sync_policies": policies})
                self.host.select_connection(selected)
            elif base:
                self.config.save()
        except (OSError, ValueError):
            # 不伪装跨多个配置文件具有单文件事务；错误明确指出可能部分应用。
            raise RuntimeError(
                "settings_transfer_partial" if applied else "settings_transfer_failed"
            ) from None
        return {"ok": True}
