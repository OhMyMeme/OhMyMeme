import json
import re
from hashlib import sha256

from ohmymeme.domain.errors import GitHubSourceError

OFFICIAL_URL = "https://github.com/OhMyMeme/OhMyMeme-Plugins.git"
PLUGIN_ID = r"[a-z][a-z0-9_-]*(?:\.[a-z0-9][a-z0-9_-]*)*"
VERSION = r"[A-Za-z0-9][A-Za-z0-9._+\-]{0,63}"
TARGET_TAG = r"[A-Za-z0-9_.]+-[A-Za-z0-9_.]+-[A-Za-z0-9_.]+"
RELEASE_REF = r"[A-Za-z0-9][A-Za-z0-9._/+\-]{0,199}"
SHA256 = r"[a-f0-9]{64}"
ASSET_PREFIX = "OhMyMeme-extension-"


def distribution_platform(system, machine):
    # 平台名称只依赖操作系统和架构，不包含解释器 ABI。
    machine = machine.lower()
    architecture = {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
    if system == "Windows":
        return {
            "x86_64": "win_amd64",
            "aarch64": "win_arm64",
            "x86": "win32",
            "i386": "win32",
            "i686": "win32",
        }.get(architecture)
    if system == "Darwin":
        return "macosx_" + architecture
    if system == "Linux":
        return "linux_" + architecture
    return None


def repository_url(value):
    # 仅接受公开 GitHub HTTPS 仓库，统一地址表示进行去重。
    match = re.fullmatch(
        r"https://github\.com/([a-z0-9_-]{1,100})/([a-z0-9_.-]{1,100})/?",
        value.strip() if isinstance(value, str) else "",
        re.IGNORECASE | re.ASCII,
    )
    if match is None:
        raise GitHubSourceError("invalid_repo")
    owner, name = match.groups()
    if name.lower().endswith(".git"):
        name = name[:-4]
    if name in ("", ".", ".."):
        raise GitHubSourceError("invalid_repo")
    return f"https://github.com/{owner}/{name}.git"


def repository_slug(url):
    # 调用方只使用归一化地址。
    return url[len("https://github.com/") : -4]


def fingerprint(*values):
    # 对 JSON 展示和来源复核使用稳定的内容指纹。
    return sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def validate_repository_index(index, url):
    # 格式、身份、版本和每个平台的附件由同一份索引声明。
    def require(condition):
        if not condition:
            raise GitHubSourceError("invalid_repository_index")

    def record(value, *keys):
        require(isinstance(value, dict) and set(value) == set(keys))

    def text(value, limit):
        require(isinstance(value, str) and 0 < len(value.strip()) <= limit)
        require(len(value) <= limit and not any(ord(char) < 32 for char in value))

    def pattern(value, expression):
        require(isinstance(value, str) and re.fullmatch(expression, value))

    record(index, "schema_version", "repository", "plugins")
    require(type(index["schema_version"]) is int and index["schema_version"] == 1)
    repository = index["repository"]
    record(repository, "name", "url")
    text(repository["name"], 120)
    if repository_url(repository["url"]).casefold() != url.casefold():
        raise GitHubSourceError("repository_identity_mismatch")
    plugins = index["plugins"]
    require(isinstance(plugins, list) and len(plugins) <= 500)
    identities = set()
    for plugin in plugins:
        record(plugin, "id", "name", "description", "version", "engine", "assets")
        identity = plugin["id"]
        pattern(identity, PLUGIN_ID)
        require(len(identity) <= 128 and identity not in identities)
        identities.add(identity)
        text(plugin["name"], 120)
        text(plugin["description"], 2000)
        version = plugin["version"]
        pattern(version, VERSION)
        require(".." not in version)
        text(plugin["engine"], 200)
        assets = plugin["assets"]
        require(isinstance(assets, list) and len(assets) <= 64)
        tags = set()
        for asset in assets:
            record(asset, "tag", "ref", "name", "sha256")
            tag, ref = asset["tag"], asset["ref"]
            pattern(tag, TARGET_TAG)
            pattern(ref, RELEASE_REF)
            require(len(tag) <= 80 and tag not in tags)
            tags.add(tag)
            require(ref.upper() != "HEAD" and not ref.startswith("refs/tags/"))
            require(all(part not in ("", ".", "..") for part in ref.split("/")))
            require(asset["name"] == f"{ASSET_PREFIX}{identity}-v{version}-{tag}.zip")
            pattern(asset["sha256"], SHA256)
    return index
