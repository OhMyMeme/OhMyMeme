import json
from hashlib import sha256


def permission_digest(permissions):
    # 授权只匹配完整权限声明，不按插件名称推断。
    data = json.dumps(
        permissions, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    return sha256(data.encode("utf-8")).hexdigest()


def capabilities(permissions):
    # 将 SDK 声明转换为握手使用的能力名称。
    result = ["library." + item for item in permissions.get("library", [])]
    result += list(permissions.get("ui", []))
    result += ["events." + item for item in permissions.get("events", [])]
    if permissions.get("filesystem", {}).get("workspace") is True:
        result.append("filesystem.workspace")
    return sorted(set(result))


def required_uses(uses, permissions):
    # 与 SDK 的 uses 声明校验保持一致。
    required = []
    for service, capability in (
        ("library.import@1", "library.write"),
        ("dialog@1", "dialog"),
        ("notify@1", "notify"),
        ("clipboard@1", "clipboard.write"),
    ):
        if service in uses:
            required.append(capability)
    if "library@1" in uses:
        library = permissions.get("library", [])
        if not library:
            raise ValueError("permission_not_declared:library")
        required.extend("library." + item for item in library)
    return required
