import argparse
import hashlib
import json
import shutil
from pathlib import Path

# 本文件仅保留本机库存原型；锁定 wheel/artifact 构建入口见 plugin_payload_build.py。
# 原型不会变为发布来源，release_verified 始终为 false。

# 写入本次原型的结构化清单，不修改任何源码输入。
def _write(path, value):
    path.write_text(
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )


# 仅在新目录物化，绝不覆盖已有产物或输入目录。
def _destination(source, destination):
    source = Path(source).resolve(strict=True)
    destination = Path(destination).resolve()
    if (
        destination.exists() or destination.is_relative_to(source)
        or source.is_relative_to(destination)
    ):
        raise ValueError("destination must be new and separate from inputs")
    return source, destination


# 拷贝局部库存，拒绝越界链接并排除 site/editable 与生成物。
def _copy(source, destination, exclude=()):
    source = Path(source).resolve(strict=True)
    for path in source.rglob("*"):
        if path.is_symlink() and not path.resolve().is_relative_to(source):
            raise ValueError("input contains external symlink")
    ignored = {"__pycache__", "site-packages", "dist-packages", *exclude}
    shutil.copytree(source, destination, ignore=shutil.ignore_patterns(
        *ignored, "*.pyc", "*.pyo", "*.pth", "*.egg-link", "__editable__*"))


# 校验相对库存路径，不允许选择整个 site-packages 或虚拟环境。
def _relative(root, value):
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise ValueError("inventory paths must be relative POSIX paths")
    relative = Path(value)
    forbidden = {".", "..", "site-packages", "dist-packages", ".venv"}
    if (
        relative.is_absolute() or any(part in forbidden for part in relative.parts)
        or value == "."
    ):
        raise ValueError("unsafe inventory path")
    result = (root / relative).resolve(strict=True)
    if not result.is_relative_to(root) or result == root:
        raise ValueError("inventory path outside source")
    return result


# 根据明确本地 CPython 输入物化无第三方 site 的通用原型执行器。
def materialize_runtime(python_root, sdk_root, destination, python_version,
                        executable, stdlib_paths, revision="local-prototype"):
    source, destination = _destination(python_root, destination)
    sdk = Path(sdk_root).resolve(strict=True)
    if sdk.is_relative_to(destination) or destination.is_relative_to(sdk):
        raise ValueError("destination overlaps SDK input")
    if (source / "pyvenv.cfg").exists() or (source.parent / "pyvenv.cfg").exists():
        raise ValueError("runtime input must be base CPython, not a venv")
    _relative(source, executable)
    if not stdlib_paths:
        raise ValueError("explicit stdlib paths required")
    for value in stdlib_paths:
        _relative(source, value)
    _copy(source, destination / "python", exclude=("Scripts",))
    _copy(sdk, destination / "executor" / "ohmymeme_plugin_sdk")
    document = {
        "schema_version": 1,
        "executable": "python/" + executable,
        "sdk_root": "executor",
        "python_version": python_version,
        "revision": revision,
        "stdlib_paths": ["python/" + path for path in stdlib_paths],
        "provenance": {"kind": "local-prototype", "input": str(source),
                       "release_verified": False},
    }
    _write(destination / "runtime.json", document)
    return document


# 按显式模块、metadata 和资源库存拷贝单插件原型，不自动解析依赖。
def materialize_payload(source_root, inventory_path, destination, module_roots=()):
    source, destination = _destination(source_root, destination)
    declaration = json.loads(Path(inventory_path).read_text("utf-8"))
    if (
        not isinstance(declaration, dict)
        or set(declaration) - {"schema_version", "entries", "dll_dirs"}
        or declaration.get("schema_version") != 1
    ):
        raise ValueError("invalid local inventory schema")
    entries = declaration.get("entries")
    if (
        not isinstance(entries, list)
        or any(not isinstance(value, str) for value in entries)
        or (not entries and not module_roots)
        or len(entries) != len(set(entries))
    ):
        raise ValueError("explicit unique inventory entries required")
    paths = [(value, _relative(source, value)) for value in entries]
    modules = [Path(value).resolve(strict=True) for value in module_roots]
    names = set(entries)
    for module in modules:
        if (
            not module.is_dir() or not module.name.isidentifier()
            or module.name in ("ohmymeme", "ohmymeme_plugin_sdk")
            or module.name in names
        ):
            raise ValueError("module roots must be distinct explicit Python packages")
        if destination.is_relative_to(module) or module.is_relative_to(destination):
            raise ValueError("destination overlaps module input")
        names.add(module.name)
    for value, path in paths:
        if (
            value.endswith((".pth", ".egg-link")) or "__editable__" in value
            or Path(value).parts[0] in ("ohmymeme", "ohmymeme_plugin_sdk")
        ):
            raise ValueError("host, SDK and editable inputs forbidden")
        target = destination / "site-packages" / value
        target.parent.mkdir(parents=True, exist_ok=True)
        if path.is_dir():
            _copy(path, target)
        else:
            shutil.copy2(path, target)
    for module in modules:
        _copy(module, destination / "site-packages" / module.name)
    directories = declaration.get("dll_dirs", [])
    if not isinstance(directories, list):
        raise ValueError("invalid DLL inventory")
    for value in directories:
        if not _relative(destination, value).is_dir():
            raise ValueError("DLL inventory is not a directory")
    _write(destination / "runtime.env.json", {
        "schema_version": 1, "dll_dirs": directories,
    })
    files = {}
    for path in sorted(destination.rglob("*")):
        if path.is_file():
            files[path.relative_to(destination).as_posix()] = hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
    result = {"schema_version": 1, "files": files,
              "provenance": {"kind": "local-installed-inventory", "input": str(source),
                             "release_verified": False,
                             "note": "Not wheel provenance, dependency closure "
                             "or native execution evidence"}}
    _write(destination / "inventory.json", result)
    return result


# 命令只物化明确的本地输入，不联网、不 pip、不启动 runtime。
def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Local prototype only (release_verified=false)",
        epilog=("Locked offline builds: mise exec -- python "
                "scripts/plugin_payload_build.py --help"),
    )
    commands = parser.add_subparsers(dest="command", required=True)
    runtime = commands.add_parser("runtime")
    runtime.add_argument("--python-root", required=True)
    runtime.add_argument("--sdk-root", required=True)
    runtime.add_argument("--out", required=True)
    runtime.add_argument("--python-version", required=True)
    runtime.add_argument("--executable", required=True)
    runtime.add_argument("--stdlib-path", action="append", required=True)
    runtime.add_argument("--revision", default="local-prototype")
    payload = commands.add_parser("payload")
    payload.add_argument("--source-root", required=True)
    payload.add_argument("--inventory", required=True)
    payload.add_argument("--out", required=True)
    payload.add_argument("--module-root", action="append", default=[])
    arguments = parser.parse_args(argv)
    if arguments.command == "runtime":
        result = materialize_runtime(
            arguments.python_root, arguments.sdk_root, arguments.out,
            arguments.python_version, arguments.executable,
            arguments.stdlib_path, arguments.revision,
        )
    else:
        result = materialize_payload(
            arguments.source_root, arguments.inventory, arguments.out,
            arguments.module_root,
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
