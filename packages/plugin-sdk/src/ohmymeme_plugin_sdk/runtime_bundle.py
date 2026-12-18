import ast
import hashlib
import json
import re
import shutil
import stat
from pathlib import Path

from .descriptor import HOST_API_VERSION


# 所有验证只检查显式输入字节，不启动解释器或授予发布批准。
def _require(condition, reason):
    if not condition:
        raise ValueError("worker_runtime_invalid: " + reason)


# 拒绝重复 JSON 键，避免库存或身份字段被后一个值静默替换。
def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        _require(key not in value, "duplicate JSON key")
        value[key] = item
    return value


# 读取结构化对象而不导入任何工件中的代码。
def _document(path):
    value = json.loads(path.read_text("utf-8"), object_pairs_hook=_unique_object)
    _require(isinstance(value, dict), "JSON object required")
    return value


# 相对路径必须保持原布局且不能经过链接或 Windows junction。
def _inside(root, name):
    _require(isinstance(name, str) and bool(name), "relative path required")
    parts = name.split("/")
    _require(
        not any(part in ("", ".", "..") for part in parts)
        and not any(char in name for char in '\\:\x00<>"|?*')
        and not any(part.endswith((".", " ")) for part in parts),
        "unsafe relative path",
    )
    path = root.joinpath(*parts)
    _require(path.resolve().is_relative_to(root), "path escaped runtime")
    _require(
        not any(
            item.is_symlink() or item.is_junction() for item in (path, *path.parents)
        ),
        "linked runtime path",
    )
    return path


# 文件摘要逐块计算，原生库与 Python/SDK 资源使用同一库存边界。
def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


# 读取唯一的顶层字面量声明，不执行 SDK 代码。
def _literal_assignment(tree, name):
    values = [
        node.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == name
            for target in node.targets
        )
    ]
    _require(len(values) <= 1, "duplicate SDK version declaration: " + name)
    if not values:
        return None
    _require(isinstance(values[0], ast.Constant), "nonliteral SDK version: " + name)
    return values[0].value


# 以实际 SDK 版本文件为准；有库存时同时核对这些文件的字节摘要。
def runtime_sdk_version(root, sdk_root, *, inventory=None, require_inventory=False):
    root = Path(root).resolve(strict=True)
    if inventory is None:
        path = _inside(root, "inventory.json")
        if path.exists() or require_inventory:
            document = _document(path)
            inventory = document.get("files")
            _require(
                document.get("schema_version") == 1 and isinstance(inventory, dict),
                "invalid inventory schema",
            )
    sdk = _inside(root, sdk_root) / "ohmymeme_plugin_sdk"
    trees = {}
    for name in ("__init__.py", "descriptor.py"):
        path = _inside(root, (sdk / name).relative_to(root).as_posix())
        _require(path.is_file(), "SDK version file missing: " + name)
        raw = path.read_bytes()
        if inventory is not None:
            expected = inventory.get(path.relative_to(root).as_posix())
            _require(
                hashlib.sha256(raw).hexdigest() == expected,
                "SDK version inventory mismatch: " + name,
            )
        try:
            trees[name] = ast.parse(raw, filename=name)
        except (SyntaxError, ValueError) as error:
            raise ValueError(
                "worker_runtime_invalid: invalid SDK version source"
            ) from error
    version = _literal_assignment(trees["__init__.py"], "__version__")
    protocol = _literal_assignment(trees["descriptor.py"], "SDK_API_VERSION")
    host_api = _literal_assignment(trees["descriptor.py"], "HOST_API_VERSION")
    _require(
        type(protocol) is int
        and protocol == 3
        and isinstance(version, str)
        and bool(re.fullmatch(r"3\.(0|[1-9]\d*)\.(0|[1-9]\d*)", version)),
        "invalid SDK version declaration",
    )
    # SDK 3.0.0 通过 host_api_matches 的默认参数公布版本。
    if host_api is None and version == "3.0.0":
        definitions = [
            node
            for node in trees["descriptor.py"].body
            if isinstance(node, ast.FunctionDef) and node.name == "host_api_matches"
        ]
        if len(definitions) == 1 and definitions[0].args.defaults:
            default = definitions[0].args.defaults[-1]
            if isinstance(default, ast.Constant):
                host_api = default.value
    _require(host_api == version, "SDK and host API version mismatch")
    return version


# 对完整离线工件逐文件验证，仅匹配显式目标 OS，不声称 ABI 或真实执行通过。
def validate_runtime_bundle(source, target):
    """Validate a locked runtime artifact without executing it; return its root."""
    original = Path(source).absolute()
    _require(
        not any(
            item.is_symlink() or item.is_junction()
            for item in (original, *original.parents)
        ),
        "linked runtime root",
    )
    root = original.resolve(strict=True)
    _require(root.is_dir(), "runtime directory required")
    inventory = _document(_inside(root, "inventory.json"))
    files = inventory.get("files")
    _require(
        inventory.get("schema_version") == 1 and isinstance(files, dict),
        "invalid inventory schema",
    )
    actual = set()
    for path in root.rglob("*"):
        _require(
            not path.is_symlink() and not path.is_junction(), "linked runtime member"
        )
        mode = path.stat().st_mode
        _require(stat.S_ISDIR(mode) or stat.S_ISREG(mode), "special runtime member")
        if stat.S_ISREG(mode) and path != root / "inventory.json":
            actual.add(path.relative_to(root).as_posix())
    _require(actual == set(files), "inventory file set mismatch")
    folded = set()
    for name, expected in files.items():
        path = _inside(root, name)
        _require(name.casefold() not in folded, "case-colliding runtime member")
        folded.add(name.casefold())
        _require(
            isinstance(expected, str) and bool(re.fullmatch("[0-9a-f]{64}", expected)),
            "invalid inventory SHA-256",
        )
        _require(_digest(path) == expected, "inventory hash mismatch: " + name)
    document = _document(root / "runtime.json")
    lock_path = root / "runtime.lock"
    lock = _document(lock_path)
    _require(
        document.get("schema_version") == 1 and lock.get("schema_version") == 1,
        "invalid runtime/lock schema",
    )
    provenance = document.get("provenance")
    _require(
        isinstance(provenance, dict)
        and provenance.get("kind") == "locked-runtime-artifact"
        and provenance.get("release_verified") is False
        and inventory.get("provenance") == provenance,
        "locked artifact provenance required; not a release approval",
    )
    version = document.get("python_version")
    _require(
        isinstance(version, str) and bool(re.fullmatch(r"3\.\d+", version)),
        "explicit Python version required",
    )
    locked_version = lock.get("python_version")
    _require(
        isinstance(locked_version, str)
        and bool(re.fullmatch(re.escape(version) + r"\.\d+", locked_version)),
        "runtime/lock Python version mismatch",
    )
    tag = document.get("target_tag")
    prefix = "cp" + version.replace(".", "")
    platforms = {
        "Windows": ("win_amd64", "win_arm64", "win32"),
        "Linux": ("linux_x86_64", "linux_aarch64"),
        "Darwin": ("macosx_x86_64", "macosx_aarch64"),
    }
    expected_tags = {
        f"{prefix}-{prefix}-{platform}" for platform in platforms.get(target, ())
    }
    _require(
        target in platforms and isinstance(tag, str) and tag in expected_tags,
        "runtime target OS mismatch",
    )
    _require(
        lock.get("target_tag") == tag
        and document.get("revision") == _digest(lock_path),
        "runtime lock identity mismatch",
    )
    artifact = lock.get("artifact")
    _require(
        isinstance(artifact, dict)
        and isinstance(artifact.get("source"), dict)
        and provenance.get("source") == artifact["source"],
        "artifact source mismatch",
    )
    executable = _inside(root, document.get("executable"))
    _require(
        executable.is_file() and executable.stat().st_size > 0, "executable missing"
    )
    _require(
        document["executable"] == "python/" + str(lock.get("executable", "")),
        "locked executable mismatch",
    )
    stdlib = document.get("stdlib_paths")
    locked_stdlib = lock.get("stdlib_paths")
    _require(
        isinstance(stdlib, list)
        and bool(stdlib)
        and isinstance(locked_stdlib, list)
        and all(isinstance(name, str) for name in locked_stdlib)
        and stdlib == ["python/" + name for name in locked_stdlib],
        "locked stdlib paths required",
    )
    for name in stdlib:
        path = _inside(root, name)
        _require(
            (path.is_file() and path.stat().st_size > 0)
            or (path.is_dir() and any(item.is_file() for item in path.rglob("*"))),
            "stdlib missing",
        )
    sdk = _inside(root, document.get("sdk_root")) / "ohmymeme_plugin_sdk"
    for name in (
        "__init__.py",
        "bootstrap.py",
        "context.py",
        "contracts.py",
        "descriptor.py",
        "registry.py",
        "rpc.py",
        "validation.py",
        "worker.py",
        "plugin.schema.json",
    ):
        path = sdk / name
        _require(
            path.is_file() and path.stat().st_size > 0, "SDK member missing: " + name
        )
    sdk_version = runtime_sdk_version(root, document["sdk_root"], inventory=files)
    _require(sdk_version == HOST_API_VERSION, "SDK version must match build host API")
    if target == "Windows":
        launcher = _inside(root, document.get("launcher"))
        expected = document.get("launcher_sha256")
        declaration = lock.get("launcher")
        _require(
            isinstance(expected, str)
            and bool(re.fullmatch("[0-9a-f]{64}", expected))
            and isinstance(declaration, dict)
            and declaration.get("sha256") == expected,
            "locked launcher digest required",
        )
        _require(
            launcher.suffix.lower() == ".exe"
            and launcher.is_file()
            and _digest(launcher) == expected,
            "launcher digest mismatch",
        )
    managed = document.get("managed_environment")
    managed_lock = lock.get("managed_environment")
    _require((managed is None) == (managed_lock is None), "managed runtime lock mismatch")
    if managed is not None:
        _require(
            isinstance(managed, dict) and isinstance(managed_lock, dict)
            and isinstance(managed_lock.get("uv"), dict)
            and managed.get("python") == document["executable"]
            and managed.get("offline") == managed_lock.get("offline", False)
            and managed.get("indexes") == managed_lock.get("indexes", [])
            and any((_inside(root, name) / "venv/__init__.py").is_file() for name in stdlib),
            "managed runtime requires locked full CPython and uv",
        )
        uv_name = "uv.exe" if target == "Windows" else "uv"
        _require(managed.get("uv") == "tools/" + uv_name, "managed uv path mismatch")
        uv = _inside(root, managed["uv"])
        _require(
            uv.is_file() and _digest(uv) == managed_lock["uv"].get("sha256"),
            "managed uv digest mismatch",
        )
    return root


# standalone 构建后原样复制全部文件，并复核副本，不把 .py/.dll 当 Nuitka data。
def copy_runtime_bundle(source, destination, target):
    """Copy a validated runtime tree to a new destination without changing bytes."""
    root = validate_runtime_bundle(source, target)
    destination = Path(destination).absolute()
    _require(
        not destination.exists() and not destination.is_symlink(),
        "runtime destination must be new",
    )
    _require(
        not any(
            item.is_symlink() or item.is_junction() for item in destination.parents
        ),
        "linked runtime destination",
    )
    _require(
        not destination.resolve().is_relative_to(root),
        "runtime destination overlaps input",
    )
    shutil.copytree(root, destination)
    validate_runtime_bundle(destination, target)
    _require(
        (root / "inventory.json").read_bytes()
        == (destination / "inventory.json").read_bytes(),
        "inventory changed during copy",
    )
    return destination
