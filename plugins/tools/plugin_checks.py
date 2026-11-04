import argparse
import hashlib
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from plugin_inventory import REPOSITORY, InventoryError, inventory  # noqa: E402


# 子进程不继承宿主 Python 搜索路径、venv 或 Node 预加载配置。
def isolated_environment():
    environment = dict(os.environ)
    for name in (
        "PYTHONPATH",
        "PYTHONHOME",
        "VIRTUAL_ENV",
        "NODE_PATH",
        "NODE_OPTIONS",
        "PYTEST_ADDOPTS",
        "PYTEST_PLUGINS",
        "PIP_TARGET",
        "PIP_PREFIX",
        "PIP_USER",
    ):
        environment.pop(name, None)
    environment["PYTHONNOUSERSITE"] = "1"
    environment["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    return environment


# 每次只处理用户选定的一包；QA 依赖必须由该包的 qa extra 声明。
def qa_plan(repository, plugin_id, windows=None):
    repository = Path(repository).resolve()
    matches = [
        row for row in inventory(repository)["include"] if row["id"] == plugin_id
    ]
    if len(matches) != 1:
        raise InventoryError("plugin_not_found: " + plugin_id)
    row = matches[0]
    plugin = repository / row["path"]
    project = tomllib.loads((plugin / "pyproject.toml").read_text("utf-8"))
    extras = project["project"].get("optional-dependencies", {})
    if (
        not isinstance(extras, dict)
        or "qa" not in extras
        or not isinstance(extras["qa"], list)
    ):
        raise InventoryError(
            "plugin_qa_metadata_required: "
            + row["path"]
            + " must declare project.optional-dependencies.qa"
        )
    if not row["tests"]["python"] and not row["tests"]["node"]:
        raise InventoryError("plugin_qa_tests_missing: " + row["path"])
    key = hashlib.sha256(row["path"].encode("utf-8")).hexdigest()[:16]
    environment = repository / ".plugin-qa" / key
    windows = os.name == "nt" if windows is None else windows
    python = environment / ("Scripts/python.exe" if windows else "bin/python")
    base = getattr(sys, "_base_executable", sys.executable)
    commands = [
        [base, "-I", "-m", "venv", str(environment)],
        [
            str(python),
            "-I",
            "-m",
            "pip",
            "--isolated",
            "install",
            str(repository / "packages/plugin-sdk"),
            str(plugin) + "[qa]",
        ],
    ]
    if row["tests"]["python"]:
        commands.append(
            [
                str(python),
                "-I",
                "-m",
                "pytest",
                "-c",
                str(plugin / "pyproject.toml"),
                "--rootdir",
                str(plugin),
                "--confcutdir",
                str(plugin),
                str(repository / row["tests"]["python"]),
                "-q",
            ]
        )
    if row["tests"]["node"]:
        commands.append(
            [
                "node",
                "--test",
                *[str(repository / name) for name in row["tests"]["node"]],
            ]
        )
    return {
        "id": plugin_id,
        "environment": str(environment),
        "cwd": str(plugin),
        "commands": commands,
    }


# 明确执行才创建派生环境；拒绝复用可能已经混入邻包的旧 venv。
def run_qa(plan):
    if Path(plan["environment"]).exists():
        raise InventoryError("plugin_qa_environment_exists: " + plan["environment"])
    for command in plan["commands"]:
        subprocess.run(command, cwd=plan["cwd"], env=isolated_environment(), check=True)


# 所有声明的 payload 都必须由外部离线构建先物化，缺失时零封装。
def package_plan(repository, staging_root, target=None):
    if not staging_root or not Path(staging_root).is_dir():
        raise InventoryError("payload_build_required: explicit staging root missing")
    repository = Path(repository).resolve()
    staging = Path(staging_root).resolve()
    from ohmymeme_plugin_sdk import load_descriptor

    result = []
    for row in inventory(repository)["include"]:
        plugin = repository / row["path"]
        for payload in load_descriptor(plugin)["runtime"]["payloads"]:
            if target is not None and payload["tag"] != target:
                continue
            root = staging / row["id"] / payload["tag"]
            if not (root / "inventory.json").is_file():
                raise InventoryError("payload_build_required: " + str(root))
            result.append(
                {
                    "plugin_root": str(plugin),
                    "payload_root": str(root),
                    "target_tag": payload["tag"],
                }
            )
    if not result:
        raise InventoryError("payload_build_required: no declared target payloads")
    return result


# 只调用现有 SDK2 完整 payload 打包器，不回退源码 ZIP 或修改批准标记。
def pack(plan, output):
    from plugin_extension_package import pack_extension

    return [pack_extension(**row, output_dir=output) for row in plan]


# 本地默认仅打印单包 QA 计划，CI 必须显式指定 execute 或离线 staging。
def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Isolated plugin QA and offline packaging"
    )
    parser.add_argument("--repository", default=str(REPOSITORY))
    actions = parser.add_subparsers(dest="action", required=True)
    qa = actions.add_parser("qa")
    qa.add_argument("--plugin", required=True)
    qa.add_argument("--execute", action="store_true")
    package = actions.add_parser("pack")
    package.add_argument("--staging-root", required=True)
    package.add_argument("--target")
    package.add_argument("--out", default="dist/plugins")
    args = parser.parse_args(argv)
    try:
        if args.action == "qa":
            result = qa_plan(args.repository, args.plugin)
            if args.execute:
                run_qa(result)
        else:
            plan = package_plan(args.repository, args.staging_root, args.target)
            result = pack(plan, args.out)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(2, str(error) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
