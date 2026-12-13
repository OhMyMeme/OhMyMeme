from .config_defaults import DEFAULTS

POLICY_KEYS = (
    "sync_threads",
    "sync_auto_fetch_index",
    "sync_auto_sync",
    "sync_auto_remove_local",
    "sync_delete_remote",
    "sync_remove_local",
)


# 存储中的异常值不能开启自动下载或删除。
def valid_policy(policy):
    return (
        isinstance(policy, dict)
        and policy.keys() == set(POLICY_KEYS)
        and type(policy["sync_threads"]) is int
        and 1 <= policy["sync_threads"] <= 8
        and all(type(policy[key]) is bool for key in POLICY_KEYS[1:])
    )


# 旧的全局策略仅归原来明确选择的服务，其他服务从保守默认值开始。
def sync_policy(config, plugin_id, service_id):
    defaults = {key: DEFAULTS[key] for key in POLICY_KEYS}
    policies = config.get("sync_policies")
    if policies is None:
        if matches(config.get("sync_connection"), (plugin_id, service_id)):
            legacy = {key: config.get(key, value) for key, value in defaults.items()}
            if valid_policy(legacy):
                return legacy
        return defaults
    services = policies.get(plugin_id) if isinstance(policies, dict) else None
    policy = services.get(service_id) if isinstance(services, dict) else None
    return dict(policy) if valid_policy(policy) else defaults


# 旧全局策略只在明确识别原服务时使用。
def legacy_policy(config):
    policy = {key: config.get(key, DEFAULTS[key]) for key in POLICY_KEYS}
    return (
        policy if valid_policy(policy) else {key: DEFAULTS[key] for key in POLICY_KEYS}
    )


# 在首次按服务保存前保留旧连接的策略，后续旧别名变化不能迁移删除权限。
def policy_snapshot(config):
    policies = config.get("sync_policies")
    if policies is not None:
        if not isinstance(policies, dict):
            raise ValueError("sync_policy_invalid")
        return dict(policies)
    previous = config.get("sync_connection")
    if isinstance(previous, dict) and all(
        isinstance(previous.get(key), str) and previous[key]
        for key in ("plugin_id", "service_id")
    ):
        plugin, service = connection_id(previous)
        return {plugin: {service: sync_policy(config, plugin, service)}}
    return {}


# 同一插件声明的多个对象存储服务分别参与同步。
def connection_id(reference):
    return reference["plugin_id"], reference["service_id"]


# 仅处理本次服务的旧参数，其他插件的损坏记录保持原样。
def matches(item, key):
    return (
        isinstance(item, dict)
        and (item.get("plugin_id"), item.get("service_id")) == key
    )


# 未指定过参数的服务使用空参数，执行前按插件声明验证。
def service_reference(config, plugin_id, service_id):
    key = plugin_id, service_id
    for entries in (
        [config.get("sync_connection")],
        config.get("sync_targets"),
        config.get("sync_inactive_targets"),
    ):
        if entries is None:
            continue
        if not isinstance(entries, list):
            raise ValueError("sync_connection_invalid")
        found = [item for item in entries if matches(item, key)]
        if found:
            if len(found) != 1 or not isinstance(found[0].get("arguments"), dict):
                raise ValueError("sync_connection_invalid")
            return {
                "plugin_id": plugin_id,
                "service_id": service_id,
                "arguments": found[0]["arguments"],
            }
    return {"plugin_id": plugin_id, "service_id": service_id, "arguments": {}}


# 更换默认连接时保留上一个服务的非空参数。
def default_patch(config, selected):
    patch = {"sync_connection": selected}
    previous = config.get("sync_connection")
    if isinstance(previous, dict) and previous.get("arguments"):
        key = connection_id(previous)
        targets = config.get("sync_targets") or []
        patch["sync_targets"] = [item for item in targets if not matches(item, key)] + [
            previous
        ]
    return patch
