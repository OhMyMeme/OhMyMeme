import argparse
import importlib
import json
import os
import sys
from pathlib import Path


# 只接受指定根目录内的真实相对路径。
def contained(root, value):
    if not isinstance(value, str) or not value or "\\" in value:
        raise ValueError("invalid relative runtime path")
    relative = Path(value)
    if relative.is_absolute() or ".." in relative.parts or ":" in value:
        raise ValueError("unsafe relative runtime path")
    result = (root / relative).resolve(strict=True)
    if not result.is_relative_to(root.resolve(strict=True)):
        raise ValueError("runtime path escapes root")
    return result


# 由清单的可执行文件推导同目录原生扩展根；embeddable 的 .pyd 位于此处。
def interpreter_root(runtime_root, document):
    return contained(runtime_root, document["executable"]).parent


# 由清单建立封闭搜索路径，不调用 site 或执行 pth。
def configure(runtime_root, payload_root):
    runtime_root = Path(runtime_root).resolve(strict=True)
    payload_root = Path(payload_root).resolve(strict=True)
    document = json.loads((runtime_root / "runtime.json").read_text("utf-8"))
    if document.get("schema_version") != 1:
        raise ValueError("unsupported runtime schema")
    if document.get("python_version") != "%d.%d" % sys.version_info[:2]:
        raise ValueError("runtime Python version mismatch")
    if not sys.flags.isolated or not sys.flags.no_site:
        raise ValueError("worker requires -I -S")
    executable = contained(runtime_root, document["executable"])
    if Path(sys.executable).resolve() != executable:
        raise ValueError("unexpected runtime executable")
    stdlib = document.get("stdlib_paths")
    if not isinstance(stdlib, list) or not stdlib:
        raise ValueError("stdlib paths required")
    paths = [str(contained(runtime_root, value)) for value in stdlib]
    native = str(executable.parent)
    if native not in paths:
        paths.append(native)
    sdk = contained(runtime_root, document["sdk_root"])
    packages = contained(payload_root, "site-packages")
    paths.extend((str(sdk), str(packages)))
    sys.path[:] = paths
    handles = []
    environment = payload_root / "runtime.env.json"
    if environment.exists():
        value = json.loads(environment.read_text("utf-8"))
        if value.get("schema_version") != 1 or set(value) - {
            "schema_version", "dll_dirs"
        }:
            raise ValueError("unsupported payload environment")
        directories = value.get("dll_dirs", [])
        if not isinstance(directories, list):
            raise ValueError("invalid DLL directories")
        for directory in directories:
            path = contained(payload_root, directory)
            if not path.is_dir():
                raise ValueError("DLL directory is not a directory")
            if os.name == "nt":
                handles.append(os.add_dll_directory(str(path)))
    return paths, handles


# 保存协议管道后把 Python 与原生 stdout 输出转到 stderr。
def protocol_streams():
    reader = os.fdopen(os.dup(sys.stdin.fileno()), "rb", buffering=0)
    writer = os.fdopen(os.dup(sys.stdout.fileno()), "wb", buffering=0)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr
    return reader, writer


# 同一绝对入口服务源码宿主与冻结宿主。
def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime-root", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--payload-root")
    mode.add_argument("--environment-root")
    parser.add_argument("--package-root", required=True)
    parser.add_argument("--plugin-id", required=True)
    parser.add_argument("--generation", required=True)
    arguments = parser.parse_args(argv)
    reader, writer = protocol_streams()
    handles = []
    try:
        root = Path(arguments.runtime_root)
        document = json.loads((root / "runtime.json").read_text("utf-8"))
        sdk = contained(root, document["sdk_root"])
        if arguments.environment_root:
            configure_environment(arguments.environment_root, sdk, document)
        else:
            _, handles = configure(root, arguments.payload_root)
        from ohmymeme_plugin_sdk.worker import ImportBoundary, check_module_origins, run

        if not arguments.environment_root:
            check_module_origins(
                arguments.payload_root, sdk,
                [contained(root, value) for value in document["stdlib_paths"]],
                interpreter_root(root, document),
            )
            sys.meta_path.insert(0, ImportBoundary(sys.path))
        return run(arguments, reader, writer)
    finally:
        reader.close()
        writer.close()
        for handle in handles:
            handle.close()


# 先保护协议输出，再初始化 venv 的 site-packages 和 .pth。
def configure_environment(environment_root, sdk, document):
    import site

    root = Path(environment_root).resolve(strict=True)
    executable = Path(sys.executable).absolute()
    if not sys.flags.isolated or not sys.flags.no_site:
        raise ValueError("worker requires -I -S")
    if executable.parent.parent.resolve() != root:
        raise ValueError("unexpected environment executable")
    if document.get("python_version") != "%d.%d" % sys.version_info[:2]:
        raise ValueError("runtime Python version mismatch")
    sdk = str(sdk)
    sys.path.insert(0, sdk)
    importlib.import_module("ohmymeme_plugin_sdk.worker")

    site.main()
    if Path(sys.prefix).resolve() != root:
        raise ValueError("unexpected environment prefix")


if __name__ == "__main__":
    raise SystemExit(main())
