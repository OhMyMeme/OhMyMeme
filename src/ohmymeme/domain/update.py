import re


def parse_version(value):
    # 保持既有数字段比较规则。
    numbers = []
    for part in value.strip("vV").split("-")[0].split("."):
        if not part.isdigit():
            break
        numbers.append(int(part))
    return tuple(numbers) if numbers else (0, 0, 0)


def normalize_sha256(value):
    # 只接受完整的小写 SHA-256。
    if not isinstance(value, str):
        return ""
    value = value.removeprefix("sha256:")
    return (
        value
        if len(value) == 64 and all(c in "0123456789abcdef" for c in value)
        else ""
    )


def parse_release(release, system, architecture):
    # 稳定版及平台资产选择不读取系统状态。
    tag = (release.get("tag_name") or "").lstrip("v")
    if tag.startswith("prerelease-"):
        return None
    if tag.startswith("release-"):
        tag = tag.removeprefix("release-")
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", tag):
            return None
    if not tag or release.get("prerelease") or "nightly" in tag.lower():
        return None
    fallback = None
    linux_arch = "aarch64" if architecture in ("arm64", "aarch64") else "x86_64"
    for asset in release.get("assets", []):
        name = asset.get("name", "")
        windows_executable = system == "Windows" and name.lower().endswith(".exe")
        supported = (
            windows_executable
            or (system == "Linux" and name.endswith(f"-{linux_arch}.AppImage"))
            or (system == "Darwin" and name.endswith("-" + architecture + ".dmg"))
        )
        url = asset.get("browser_download_url", "")
        if supported and isinstance(url, str) and url:
            digest = normalize_sha256(asset.get("digest") or asset.get("sha256") or "")
            candidate = (
                tag,
                parse_version(tag),
                url,
                (release.get("body") or "").strip(),
                digest,
            )
            if not windows_executable or name.lower().endswith("-setup.exe"):
                return candidate
            if fallback is None:
                fallback = candidate
    return fallback
