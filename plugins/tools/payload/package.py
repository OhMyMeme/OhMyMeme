import copy
import hashlib
import json
import os
import re
import stat
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from ohmymeme_plugin_sdk import load_descriptor
from ohmymeme_plugin_sdk.ui_policy import validate_ui_html

MAX_FILE_BYTES = 128 * 1024 * 1024
MAX_TOTAL_BYTES = 512 * 1024 * 1024
MAX_MEMBERS = 20000
STATIC_SUFFIXES = {
    ".html",
    ".htm",
    ".css",
    ".js",
    ".mjs",
    ".json",
    ".map",
    ".svg",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".avif",
    ".ico",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".wasm",
    ".txt",
    ".mp4",
    ".webm",
}
IGNORED_UI_DIRS = {".venv", "venv", ".git", "node_modules", "__pycache__"}


# 所有缺失或不可信输入均拒绝生成 source-only 可运行包。
class PackagingError(ValueError):
    pass


# 统一稳定错误前缀，CLI 和 unit 不依赖底层异常文本。
def require(condition, reason):
    if not condition:
        raise PackagingError("payload_build_required: " + reason)


# 读取文件摘要，不导入或执行任何包内代码。
def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


# 与 PackageStore 相同的跨平台成员名称限制。
def segment(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 160
        and value not in (".", "..")
        and not value.endswith((".", " "))
        and not any(ord(char) < 32 or char in '/\\:<>"|?*' for char in value)
        and not re.fullmatch(
            r"(?:con|prn|aux|nul|com[0-9]|lpt[0-9])", value.split(".")[0], re.I
        )
    )


# 拒绝越界、链接及 junction，不允许声明引入本机虚拟环境。
def relative(root, name):
    require(
        isinstance(name, str) and all(segment(part) for part in name.split("/")),
        "unsafe package path",
    )
    parts = name.split("/")
    require(
        not any(part in (".venv", "venv", ".git") for part in parts),
        "development input forbidden",
    )
    path = root
    for part in parts:
        path = path / part
        require(not path.is_symlink() and not path.is_junction(), "linked input")
    require(path.resolve().is_relative_to(root.resolve()), "path outside input")
    return path


# 严格 JSON 禁止重复键和非有限数字。
def read_json(path, with_digest=False):
    # 重复声明不能悄悄覆盖被校验的文件或来源。
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "duplicate JSON key")
            result[key] = value
        return result

    # JSON 的 NaN/Infinity 不是合法库存值。
    def invalid(_value):
        raise PackagingError("payload_build_required: invalid JSON number")

    raw = path.read_bytes()
    value = json.loads(
        raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid
    )
    return (value, hashlib.sha256(raw).hexdigest()) if with_digest else value


# 生成稳定 JSON 字节，不把解析器补入的默认字段写回插件声明。
def json_bytes(value):
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        + "\n"
    ).encode("utf-8")


# 只遍历明确的 payload 或 UI 子树，绝不遍历整个插件仓库。
def tree(root, ui=False):
    for current, directories, files in os.walk(root, followlinks=False):
        parent = Path(current)
        if ui:
            directories[:] = [
                name for name in directories if name not in IGNORED_UI_DIRS
            ]
        for name in sorted(directories + files):
            path = parent / name
            relative(root, path.relative_to(root).as_posix())
            require(path.is_dir() or path.is_file(), "nonregular input")
            yield path


# 逐项核对精确库存并验证运行期所需的入口与窄环境声明。
def payload_files(payload, selected, entrypoint):
    require(payload.is_dir(), "payload missing")
    inventory_path = relative(payload, "inventory.json")
    require(inventory_path.is_file(), "payload inventory missing")
    inventory, inventory_sha = read_json(inventory_path, with_digest=True)
    require(
        isinstance(inventory, dict)
        and type(inventory.get("schema_version")) is int
        and inventory["schema_version"] == 1,
        "invalid payload inventory",
    )
    files = inventory.get("files")
    require(isinstance(files, dict) and bool(files), "empty payload inventory")
    require(
        isinstance(inventory.get("provenance", {}), dict), "invalid payload provenance"
    )
    actual = {}
    directories = []
    for path in tree(payload):
        name = path.relative_to(payload).as_posix()
        if path.is_dir():
            directories.append(name)
        elif name != "inventory.json":
            actual[name] = path
    require(set(actual) == set(files), "payload inventory file set mismatch")
    for name, expected in files.items():
        relative(payload, name)
        require(
            isinstance(expected, str) and re.fullmatch(r"[0-9a-f]{64}", expected),
            "invalid payload digest",
        )
        require(digest(actual[name]) == expected, "payload hash mismatch: " + name)
    site = relative(payload, "site-packages")
    require(site.is_dir(), "site-packages missing")
    module = entrypoint.split(":", 1)[0].replace(".", "/")
    candidates = [site / (module + ".py"), site / module / "__init__.py"]
    native_parent = site / str(PurePosixPath(module).parent)
    native_name = PurePosixPath(module).name
    candidates.extend(native_parent.glob(native_name + ".*.so"))
    candidates.extend(native_parent.glob(native_name + ".*.pyd"))
    candidates.extend([site / (module + ".so"), site / (module + ".pyd")])
    require(any(path.is_file() for path in candidates), "plugin entry module missing")
    environment = relative(payload, "runtime.env.json")
    require(environment.is_file(), "runtime.env.json missing")
    values = read_json(environment)
    require(
        isinstance(values, dict)
        and type(values.get("schema_version")) is int
        and values["schema_version"] == 1
        and not set(values) - {"schema_version", "dll_dirs"}
        and isinstance(values.get("dll_dirs", []), list),
        "invalid runtime environment",
    )
    for name in values.get("dll_dirs", []):
        require(relative(payload, name).is_dir(), "DLL directory missing")
    lock = relative(payload, "dependencies.lock")
    lock_sha = digest(lock) if lock.is_file() else None
    require(
        selected.get("lock_sha256") is None or selected["lock_sha256"] == lock_sha,
        "payload lock mismatch",
    )
    if lock_sha is not None:
        lock_document = read_json(lock)
        require(isinstance(lock_document, dict), "invalid payload lock")
        require(
            lock_document.get("target_tag", selected["tag"]) == selected["tag"],
            "payload lock target mismatch",
        )
    actual["inventory.json"] = inventory_path
    pinned = {**files, "inventory.json": inventory_sha}
    return actual, directories, inventory, lock_sha, pinned


# 声明式引用只收集明确文件，SDK 已负责 schema 格式和交叉引用校验。
def declared_files(plugin, document):
    names = set()
    settings = document.get("settings", {})
    if isinstance(settings.get("schema"), str):
        names.add(settings["schema"])
    for action in document["actions"]:
        for key in ("input_schema", "result_schema"):
            if isinstance(action[key], str):
                names.add(action[key])
    for service in document.get("services", []):
        if isinstance(service["open_schema"], str):
            names.add(service["open_schema"])
    for resource in document.get("resources", []):
        path = relative(plugin, resource["path"])
        require(path.is_file(), "declared resource missing")
        if "sha256" in resource:
            require(
                digest(path).lower() == resource["sha256"].lower(),
                "resource hash mismatch",
            )
        names.add(resource["path"])
    for contribution in document.get("contributes", []):
        if "icon" in contribution:
            names.add(contribution["icon"])
        if "view" not in contribution:
            continue
        entry = relative(plugin, contribution["view"]["entry"])
        assets = relative(plugin, contribution["view"]["assets_root"])
        require(entry.is_file(), "UI entry missing")
        require(assets.is_dir() and assets != plugin, "ambiguous UI root")
        require(entry.suffix.lower() in (".html", ".htm"), "unsupported UI entry")
        for path in tree(assets, ui=True):
            if path.is_file() and path.suffix.lower() in STATIC_SUFFIXES:
                if path.suffix.lower() in (".html", ".htm"):
                    validate_ui_html(path.read_bytes())
                names.add(path.relative_to(plugin).as_posix())
    for name in (
        "LICENSE",
        "LICENSE.md",
        "LICENSE.txt",
        "README",
        "README.md",
        "README.txt",
        "README.rst",
    ):
        path = relative(plugin, name)
        if path.exists():
            require(path.is_file(), "root documentation is not a file")
            names.add(name)
    result = {}
    for name in names:
        path = relative(plugin, name)
        require(path.is_file(), "declared file missing: " + name)
        result[name] = path
    return result


# 打包计划拒绝重复、大小超额和文件/目录冲突，配额与 PackageStore 一致。
def plan_members(files, directories, pinned):
    names = {}
    total = 0
    result = {}
    for name, source in files.items():
        require(all(segment(part) for part in name.split("/")), "unsafe ZIP member")
        key = name.casefold()
        require(key not in names, "duplicate ZIP member")
        names[key] = False
        size = len(source) if isinstance(source, bytes) else source.stat().st_size
        require(size <= MAX_FILE_BYTES, "member quota exceeded")
        total += size
        actual = (
            hashlib.sha256(source).hexdigest()
            if isinstance(source, bytes)
            else digest(source)
        )
        require(actual == pinned.get(name, actual), "payload changed after validation")
        result[name] = (source, actual)
    for name in directories:
        require(all(segment(part) for part in name.split("/")), "unsafe ZIP directory")
        require(name.casefold() not in names, "conflicting ZIP directory")
        names[name.casefold()] = True
    for name in names:
        require(
            not any(
                names.get(str(parent)) is False
                for parent in PurePosixPath(name).parents
            ),
            "conflicting ZIP member",
        )
    require(
        total <= MAX_TOTAL_BYTES and len(names) <= MAX_MEMBERS, "package quota exceeded"
    )
    return result


# 流式写 ZIP 并再次核对本次封装字节，源文件变化只留下可清理的临时文件。
def write_archive(path, members, directories):
    total = 0
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(directories):
            info = zipfile.ZipInfo(name + "/", date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFDIR | 0o755) << 16
            archive.writestr(info, b"")
        for name, (source, expected) in sorted(members.items()):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            executable = not isinstance(source, bytes) and source.stat().st_mode & 0o111
            info.external_attr = (stat.S_IFREG | (0o755 if executable else 0o644)) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            actual = hashlib.sha256()
            size = 0
            with archive.open(info, "w") as destination:
                if isinstance(source, bytes):
                    destination.write(source)
                    actual.update(source)
                    size = len(source)
                else:
                    with source.open("rb") as stream:
                        while chunk := stream.read(1024 * 1024):
                            size += len(chunk)
                            require(size <= MAX_FILE_BYTES, "member changed size")
                            destination.write(chunk)
                            actual.update(chunk)
            total += size
            require(
                total <= MAX_TOTAL_BYTES and actual.hexdigest() == expected,
                "input changed during packaging",
            )


# 只封装 SDK3 已物化 payload；不调用旧固定 ID 清单、pip、网络或插件入口。
def pack_extension(plugin_root, payload_root, target_tag, output_dir):
    try:
        for root in (Path(plugin_root), Path(payload_root)):
            require(
                not root.is_symlink() and not root.is_junction(), "linked input root"
            )
        plugin = Path(plugin_root).resolve(strict=True)
        payload = Path(payload_root).resolve(strict=True)
        require(plugin.is_dir(), "plugin root missing")
        relative(plugin, "plugin.json")
        document = copy.deepcopy(load_descriptor(plugin)["raw_document"])
        require(
            document["id"] not in ("installed.json", "installed.json.lock"),
            "reserved package identity",
        )
        rows = [
            row for row in document["runtime"]["payloads"] if row["tag"] == target_tag
        ]
        require(len(rows) == 1, "target not declared")
        selected = copy.deepcopy(rows[0])
        contents, directories, inventory, lock_sha, pinned = payload_files(
            payload, selected, document["runtime"]["entry_point"]["value"]
        )
        if lock_sha is not None:
            selected["lock_sha256"] = lock_sha
        document["runtime"]["payloads"] = [selected]
        files = declared_files(plugin, document)
        pinned_members = {}
        for name, path in contents.items():
            member = selected["root"] + "/" + name
            require(member not in files, "payload overlaps declared resource")
            files[member] = path
            pinned_members[member] = pinned[name]
        for name in ("plugin.json", "package-report.json"):
            require(name not in files, "reserved package metadata overlap")
        report = {
            "id": document["id"],
            "version": document["version"],
            "target": target_tag,
            "source_provenance": inventory.get("provenance", {"kind": "unrecorded"}),
            "release_verified": False,
            "license_approved": False,
            "runtime_execution": "not-performed",
            "lock_sha256": lock_sha,
            "report_tag": (
                "prototype-package"
                if inventory.get("provenance", {}).get("release_verified") is not True
                else "unverified-package"
            ),
        }
        files["plugin.json"] = json_bytes(document)
        files["package-report.json"] = json_bytes(report)
        directories = [
            selected["root"],
            *[selected["root"] + "/" + name for name in directories],
        ]
        members = plan_members(files, directories, pinned_members)
        filename = (
            f"OhMyMeme-extension-{document['id']}-v{document['version']}"
            f"-{target_tag}.zip"
        )
        require(
            len(filename) <= 240
            and all(
                segment(part)
                for part in (document["id"], document["version"], target_tag)
            ),
            "unsafe archive filename",
        )
        output = Path(output_dir).resolve()
        require(
            not output.is_relative_to(plugin) and not output.is_relative_to(payload),
            "output overlaps inputs",
        )
        output.mkdir(parents=True, exist_ok=True)
        target = output / filename
        guard = output / (filename + ".lock")
        handle = os.open(guard, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(handle)
        temporary = None
        try:
            handle, temporary = tempfile.mkstemp(prefix=".extension-", dir=output)
            os.close(handle)
            write_archive(Path(temporary), members, directories)
            archive_sha = digest(temporary)
            require(
                not target.is_symlink() and not target.is_junction(), "linked output"
            )
            if target.exists():
                require(
                    target.is_file() and digest(target) == archive_sha,
                    "different archive already exists",
                )
            else:
                os.replace(temporary, target)
            return {**report, "path": str(target), "sha256": archive_sha}
        finally:
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)
            guard.unlink(missing_ok=True)
    except (OSError, ValueError, TypeError, KeyError) as error:
        if isinstance(error, PackagingError):
            raise
        raise PackagingError("payload_build_required: " + str(error)) from error
