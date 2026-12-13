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
