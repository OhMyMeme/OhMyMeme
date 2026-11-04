import ast
import json
import re
import sys
import tomllib
from pathlib import Path

from ohmymeme.core.config import Config

ROOT = Path(__file__).resolve().parents[2]

_ALLOWED_PLUGIN_IDENTITY = {
    (
        "src/ohmymeme/presentation/frontend/main/app/style.css",
        "s3",
    ): "S3 拖拽是内部阶段命名，不识别 S3 后端。",
    (
        "src/ohmymeme/integrations/platform/clipboard.py",
        "qqnt",
    ): "公共兼容说明，不是 QQNT 插件分支。",
    (
        "src/ohmymeme/integrations/platform/clipboard.py",
        "wechat",
    ): "公共兼容说明，不是微信插件身份。",
    (
        "src/ohmymeme/integrations/platform/native_drag.py",
        "qqnt",
    ): "公共兼容说明，不是 QQNT 插件分支。",
    (
        "src/ohmymeme/integrations/platform/native_drag.py",
        "wechat",
    ): "公共兼容说明，不是微信插件身份。",
    (
        "src/ohmymeme/presentation/desktop/media.py",
        "lan",
    ): "LANCZOS 仅以 LAN 开头，单词边界不会命中。",
    (
        "src/ohmymeme/core/plugins/dependency_build.py",
        "lan",
    ): "LANG 仅以 LAN 开头，单词边界不会命中。",
    (
        "src/ohmymeme/core/plugins/isolated_runtime.py",
        "lan",
    ): "LANG 仅以 LAN 开头，单词边界不会命中。",
    ("config/plugin-manifest.json", "source.qqnt"): "发行索引，非宿主白名单。",
    ("config/plugin-manifest.json", "source.qq-mobile"): "发行索引，非宿主白名单。",
    ("config/plugin-manifest.json", "source.telegram"): "发行索引，非宿主白名单。",
    ("config/plugin-manifest.json", "source.douyin"): "发行索引，非宿主白名单。",
    ("config/plugin-manifest.json", "source.wechat"): "发行索引，非宿主白名单。",
    ("config/plugin-manifest.json", "sync.ftp"): "发行索引，非宿主白名单。",
    ("config/plugin-manifest.json", "sync.s3"): "发行索引，非宿主白名单。",
    ("config/plugin-manifest.json", "sync.r2"): "发行索引，非宿主白名单。",
    ("config/plugin-manifest.json", "sync.webdav"): "发行索引，非宿主白名单。",
    ("config/plugin-manifest.json", "transport.lan"): "发行索引，非宿主白名单。",
    ("config/plugin-manifest.json", "qqnt"): "发行索引，非宿主白名单。",
    ("config/plugin-manifest.json", "qq-mobile"): "发行索引，非宿主白名单。",
    ("config/plugin-manifest.json", "telegram"): "发行索引，非宿主白名单。",
    ("config/plugin-manifest.json", "douyin"): "发行索引，非宿主白名单。",
    ("config/plugin-manifest.json", "wechat"): "发行索引，非宿主白名单。",
    ("config/plugin-manifest.json", "ftp"): "发行索引，非宿主白名单。",
    ("config/plugin-manifest.json", "s3"): "发行索引，非宿主白名单。",
    ("config/plugin-manifest.json", "r2"): "发行索引，非宿主白名单。",
    ("config/plugin-manifest.json", "webdav"): "发行索引，非宿主白名单。",
    ("config/plugin-manifest.json", "lan"): "发行索引，非宿主白名单。",
}


def plugin_tokens():
    # 从真实插件声明派生边界，不在测试维护另一份官方品牌/字段表。
    tokens = set()
    for path in (ROOT / "plugins").glob("*/plugin.json"):
        descriptor = json.loads(path.read_text(encoding="utf-8"))
        tokens.add(descriptor["id"])
        tokens.add(descriptor["runtime"]["entry_point"]["value"].split(":")[0])
        for migration in descriptor.get("migrations", []):
            if migration["from"] == "legacy-flat-config-v1":
                tokens.update(rule["source"] for rule in migration["rules"])
            elif migration["from"] == "legacy-service-selection-v1":
                tokens.add(migration["source"])
    return tokens - set(Config.DEFAULTS)


def _requirement_name(requirement):
    # 从依赖串取出规范包名，去掉 extras、版本约束、标记和本地路径。
    requirement = requirement.split(";", 1)[0].strip()
    if requirement.startswith("-e "):
        requirement = requirement[3:].strip()
    if not requirement or requirement[0] in ".-/\\":
        return ""
    match = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", requirement)
    return match.group(0).lower().replace("_", "-") if match else ""


def _host_requirement_names():
    # 读取宿主安装清单，作为插件依赖是否泄漏进宿主的对照集合。
    names = set()
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        name = _requirement_name(line.strip())
        if name:
            names.add(name)
    return names


def _declared_dependency_names(path):
    # 读取单个插件声明的依赖，并同时展开连字符与下划线两种写法。
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    names = set()
    for requirement in data.get("project", {}).get("dependencies", []):
        name = _requirement_name(requirement)
        if name:
            names.add(name)
            names.add(name.replace("-", "_"))
    return names


def plugin_dependency_tokens():
    # 从插件声明推导不应出现在宿主清单中的专属第三方依赖。
    tokens = set()
    for path in (ROOT / "plugins").glob("*/pyproject.toml"):
        tokens.update(_declared_dependency_names(path))
    host = _host_requirement_names()
    host.update(name.replace("-", "_") for name in host)
    tokens -= host
    tokens -= {"ohmymeme-plugin-sdk", "ohmymeme_plugin_sdk"}
    return tokens


def plugin_short_tokens():
    # 从插件 id 末段派生短名，qq-mobile 同时覆盖下划线写法。
    tokens = set()
    for path in (ROOT / "plugins").glob("*/plugin.json"):
        descriptor = json.loads(path.read_text(encoding="utf-8"))
        short = descriptor["id"].split(".")[-1]
        tokens.add(short.lower())
        tokens.add(short.lower().replace("-", "_"))
    return tokens


def _host_dependency_manifest_paths():
    # 枚举宿主安装、构建和 CI 清单，插件专属依赖不得出现在这些地方。
    paths = [
        ROOT / name
        for name in (
            "requirements.txt",
            "requirements-dev.txt",
            "environment.yml",
            "pyproject.toml",
            "mise.toml",
            "Makefile",
        )
    ]
    for base, suffixes in (
        (ROOT / "scripts", {".py", ".toml", ".yml"}),
        (ROOT / ".github", {".yml", ".yaml", ".md"}),
    ):
        paths.extend(
            path
            for path in base.rglob("*")
            if path.is_file() and path.suffix in suffixes
        )
    return [path for path in paths if path.is_file()]


def _wider_scan_paths():
    # 汇总插件 SDK、脚本、CI 和宿主其余文本，排除生成产物与依赖目录。
    paths = []
    for base, suffixes in (
        (ROOT / "packages/plugin-sdk/src", {".py", ".json"}),
        (
            ROOT / "scripts",
            {
                ".py",
                ".toml",
                ".yml",
                ".yaml",
                ".md",
                ".txt",
                ".sh",
                ".bat",
                ".iss",
                ".plist",
            },
        ),
        (ROOT / ".github", {".yml", ".yaml", ".md"}),
        (
            ROOT / "src",
            {".css", ".cjs", ".mjs", ".yml", ".yaml", ".toml", ".txt", ".md", ".ini"},
        ),
    ):
        for path in base.rglob("*"):
            if not path.is_file() or path.suffix not in suffixes:
                continue
            relative = path.relative_to(ROOT).as_posix()
            if relative.startswith("src/webui/dist/") or "node_modules" in path.parts:
                continue
            paths.append(path)
    manifest = ROOT / "config/plugin-manifest.json"
    if manifest.is_file():
        paths.append(manifest)
    return paths


def test_running_host_has_no_concrete_plugin_identity_or_legacy_fields():
    # 只检查运行宿主和受控 DTO；历史许可/计划不是运行白名单，也不被删改。
    paths = list((ROOT / "src/ohmymeme").rglob("*"))
    paths.extend((ROOT / "schemas/bridge").rglob("*.json"))
    paths.extend(path for path in (ROOT / "src/webui").glob("*") if path.is_file())
    forbidden = plugin_tokens()
    failures = []
    for path in paths:
        if path.suffix not in {".py", ".ts", ".vue", ".js", ".json", ".html"}:
            continue
        text = path.read_text(encoding="utf-8")
        found = sorted(token for token in forbidden if token in text)
        if found:
            failures.append((path.relative_to(ROOT).as_posix(), found))
    assert failures == []


def test_host_manifests_and_scripts_have_no_plugin_specific_dependencies():
    # 宿主安装、构建和 CI 清单不得声明或安装插件专属第三方依赖。
    forbidden = plugin_dependency_tokens()
    assert {"curl-cffi", "gmssl", "tgcrypto", "boto3", "botocore"} <= forbidden
    pattern = re.compile(
        r"\b("
        + "|".join(
            re.escape(token) for token in sorted(forbidden, key=len, reverse=True)
        )
        + r")\b",
        re.IGNORECASE,
    )
    failures = []
    for path in _host_dependency_manifest_paths():
        text = path.read_text(encoding="utf-8")
        for number, line in enumerate(text.splitlines(), 1):
            match = pattern.search(line)
            if match:
                failures.append(
                    (
                        path.relative_to(ROOT).as_posix(),
                        number,
                        match.group(1),
                        line.strip(),
                    )
                )
    assert failures == []


def test_host_has_no_plugin_identity_in_wider_paths():
    # 更宽的宿主静态路径不得出现具体插件身份，显式允许项除外。
    full_tokens = plugin_tokens()
    short_tokens = plugin_short_tokens()
    short_pattern = re.compile(
        r"\b("
        + "|".join(
            re.escape(token) for token in sorted(short_tokens, key=len, reverse=True)
        )
        + r")\b",
        re.IGNORECASE,
    )
    failures = []
    for path in _wider_scan_paths():
        # URL 里的路径段（如 python.org/ftp/）不是插件身份，扫描前剔除
        text = re.sub(r"https?://\S+", "", path.read_text(encoding="utf-8"))
        relative = path.relative_to(ROOT).as_posix()
        for token in sorted(full_tokens):
            if token in text and (relative, token) not in _ALLOWED_PLUGIN_IDENTITY:
                failures.append((relative, token))
        for match in short_pattern.finditer(text):
            token = match.group(1).lower()
            if (relative, token) not in _ALLOWED_PLUGIN_IDENTITY:
                failures.append((relative, token))
    assert failures == []


def test_sdk_imports_only_stdlib_or_itself():
    # SDK 执行器不借宿主、图库或任何插件专属第三方依赖。
    failures = []
    for path in (ROOT / "packages/plugin-sdk/src").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module.split(".")[0]]
            for name in names:
                if (
                    name != "ohmymeme_plugin_sdk"
                    and name not in sys.stdlib_module_names
                ):
                    failures.append((path.name, node.lineno, name))
    assert failures == []
