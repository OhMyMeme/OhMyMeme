import argparse
import json
import sys
import tomllib
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[2]
TOOLING_ROOT = Path(__file__).resolve().parent
SDK_SOURCE = REPOSITORY / "packages/plugin-sdk/src"
if str(SDK_SOURCE) not in sys.path:
    sys.path.insert(0, str(SDK_SOURCE))

from ohmymeme_plugin_sdk import load_descriptor  # noqa: E402


# 元数据不完整时明确失败，不能把未发现与可执行混为一谈。
class InventoryError(ValueError):
    pass


# 路径必须属于当前检出的插件目录，不跟随外部链接。
def local_path(root, path):
    path = Path(path)
    if path.is_symlink() or path.is_junction():
        raise InventoryError("linked_plugin_metadata: " + str(path))
    if not path.resolve().is_relative_to(Path(root).resolve()):
        raise InventoryError("plugin_path_outside_checkout: " + str(path))
    return path


# 只识别本包 tests 下的 pytest 和 Node 内存测试入口，不执行或导入测试。
def test_inventory(repository, plugin):
    tests = plugin / "tests"
    python = None
    node = []
    if tests.is_dir():
        local_path(plugin, tests)
        for path in sorted(tests.rglob("*")):
            local_path(plugin, path)
            if not path.is_file():
                continue
            if path.match("test_*.py") or path.match("*_test.py"):
                python = tests.relative_to(repository).as_posix()
            if path.suffix in (".cjs", ".mjs", ".js") and (
                path.name.startswith("test_")
                or ".test." in path.name
                or "_test." in path.name
            ):
                node.append(path.relative_to(repository).as_posix())
    return {"python": python, "node": node}


# 只解析描述符和 pyproject，永不导入插件 factory/native 模块或发行索引。
def inventory(repository=REPOSITORY):
    repository = Path(repository).resolve()
    plugins = repository / "plugins"
    if not plugins.is_dir():
        raise InventoryError("plugin_metadata_missing: plugins directory")
    rows = []
    identities = set()
    for plugin in sorted(plugins.iterdir()):
        if plugin.name.startswith(".") or not plugin.is_dir():
            continue
        # 工具目录与插件包同为 plugins 子目录，但不是插件声明。
        if plugin.resolve() == TOOLING_ROOT:
            continue
        local_path(plugins, plugin)
        for name in ("plugin.json", "pyproject.toml"):
            path = local_path(plugin, plugin / name)
            if not path.is_file():
                raise InventoryError("plugin_metadata_missing: " + str(path))
        try:
            descriptor = load_descriptor(plugin)
            project = tomllib.loads((plugin / "pyproject.toml").read_text("utf-8"))
        except (OSError, ValueError) as error:
            raise InventoryError("plugin_metadata_invalid: " + str(error)) from error
        identity = descriptor["id"]
        if identity in identities:
            raise InventoryError("duplicate_plugin_id: " + identity)
        identities.add(identity)
        metadata = project.get("project")
        if not isinstance(metadata, dict):
            raise InventoryError("plugin_project_metadata_missing: " + identity)
        name = metadata.get("name")
        entry = descriptor["runtime"]["entry_point"]
        groups = metadata.get("entry-points", {})
        declared = groups.get(entry["group"], {}) if isinstance(groups, dict) else {}
        if (
            not isinstance(name, str)
            or not name.strip()
            or metadata.get("version") != descriptor["version"]
            or not isinstance(declared, dict)
            or declared.get(identity) != entry["value"]
        ):
            raise InventoryError("plugin_project_metadata_mismatch: " + identity)
        rows.append(
            {
                "id": identity,
                "path": plugin.relative_to(repository).as_posix(),
                "project": name,
                "tests": test_inventory(repository, plugin),
                "api_version": descriptor["schema_version"],
            }
        )
    return {"include": rows}


# stdout 只输出矩阵 JSON，适用于 GitHub output 和本地只读检查。
def main(argv=None):
    parser = argparse.ArgumentParser(description="Read plugin metadata without imports")
    parser.add_argument("--repository", default=str(REPOSITORY))
    args = parser.parse_args(argv)
    try:
        result = inventory(args.repository)
    except (InventoryError, OSError, TypeError, KeyError) as error:
        parser.exit(2, str(error) + "\n")
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
