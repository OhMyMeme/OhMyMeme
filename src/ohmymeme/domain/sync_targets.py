# 同一插件声明的多个对象存储服务分别参与同步。
def connection_id(reference):
    return reference["plugin_id"], reference["service_id"]


# 旧单选配置按一个已开启目标读取，显式空列表不能从默认连接恢复。
def enabled_connections(config):
    targets = config.get("sync_targets")
    if targets is None:
        selected = config.get("sync_connection")
        targets = [] if selected is None or selected == {} else [selected]
    return validate_targets(targets)


# 开启和暂停的引用都按服务身份去重。
def validate_targets(targets):
    if not isinstance(targets, list):
        raise ValueError("sync_connection_invalid")
    seen = set()
    for target in targets:
        if (
            not isinstance(target, dict)
            or set(target) != {"plugin_id", "service_id", "arguments"}
            or not isinstance(target["arguments"], dict)
            or not all(isinstance(item, str) and item for item in connection_id(target))
            or connection_id(target) in seen
        ):
            raise ValueError("sync_connection_invalid")
        seen.add(connection_id(target))
    return list(targets)
