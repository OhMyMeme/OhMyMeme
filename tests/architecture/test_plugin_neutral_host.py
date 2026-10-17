import ast
import json
import sys
from pathlib import Path

from ohmymeme.core.config import Config

ROOT = Path(__file__).resolve().parents[2]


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
