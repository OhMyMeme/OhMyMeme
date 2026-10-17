import argparse
import configparser
import hashlib
import json
import os
import posixpath
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import zipfile
from email.parser import BytesParser
from pathlib import Path, PurePosixPath

from packaging.licenses import canonicalize_license_expression
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.tags import compatible_tags, cpython_tags
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version


# 所有发布输入缺失或不一致均明确要求重新构建，不回退本机库存。
class BuildRequired(ValueError):
    pass


# 统一失败原因，供 CLI 与离线测试消费。
def require(condition, reason):
    if not condition:
        raise BuildRequired("build_required: " + reason)


# 对实际输入字节计算摘要。
def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# 写入确定性的 UTF-8 清单。
def write_json(path, value):
    path.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n", "utf-8")


# 限制所有声明路径为不含链接、盘符和父目录的 POSIX 路径。
def inside(root, name):
    require(isinstance(name, str) and bool(name), "path missing")
    parts = name.split("/")
    reserved = {"CON", "PRN", "AUX", "NUL"}
    reserved.update(f"{prefix}{number}" for prefix in ("COM", "LPT")
                    for number in range(1, 10))
    require(
        not any(part in ("", ".", "..") for part in parts)
        and not any(char in name for char in '\\:\x00<>"|?*')
        and not any(part.endswith((".", " ")) or any(ord(c) < 32 for c in part)
                    or part.split(".")[0].upper() in reserved for part in parts)
        and not PurePosixPath(name).is_absolute(),
        "unsafe path",
    )
    path = root.joinpath(*parts)
    require(path.resolve().is_relative_to(root.resolve()), "path escaped input")
    require(not any(p.is_symlink() for p in [path, *path.parents]), "symlink input")
    return path


# 显式支持有限的 CPython 目标，不从构建机推断 marker 环境。
def target_environment(lock):
    version = lock.get("python_version", "")
    require(isinstance(version, str) and re.fullmatch(r"3\.(12|13|14)\.\d+", version),
            "explicit supported Python patch version required")
    major, minor, _patch = map(int, version.split("."))
    interpreter = f"cp{major}{minor}"
    tag = lock.get("target_tag", "")
    platforms = {
        "win_amd64": ("nt", "win32", "Windows", "AMD64"),
        "win_arm64": ("nt", "win32", "Windows", "ARM64"),
        "linux_x86_64": ("posix", "linux", "Linux", "x86_64"),
        "linux_aarch64": ("posix", "linux", "Linux", "aarch64"),
        "macosx_x86_64": ("posix", "darwin", "Darwin", "x86_64"),
        "macosx_aarch64": ("posix", "darwin", "Darwin", "arm64"),
    }
    prefix = f"{interpreter}-{interpreter}-"
    require(isinstance(tag, str) and tag.startswith(prefix), "unsupported target tag")
    platform = tag[len(prefix):]
    require(platform in platforms, "unknown target platform")
    os_name, sys_platform, system, machine = platforms[platform]
    env = {
        "implementation_name": "cpython", "implementation_version": version,
        "os_name": os_name, "sys_platform": sys_platform,
        "platform_system": system, "platform_machine": machine,
        "platform_python_implementation": "CPython",
        "python_version": f"{major}.{minor}", "python_full_version": version,
        "extra": "",
    }
    wheel_platforms = lock.get("wheel_platforms", [platform])
    require(isinstance(wheel_platforms, list) and bool(wheel_platforms),
            "wheel platforms required")
    for value in wheel_platforms:
        require(isinstance(value, str), "invalid wheel platform")
        compatible = value == platform
        if platform.startswith("linux_"):
            arch = platform[len("linux_"):]
            compatible |= bool(re.fullmatch(
                r"(manylinux|musllinux)_\d+_\d+_" + arch, value))
        elif platform.startswith("macosx_"):
            arch = "arm64" if platform.endswith("aarch64") else "x86_64"
            compatible |= bool(re.fullmatch(
                r"macosx_\d+_\d+_(" + arch + r"|universal2)", value))
        require(compatible, "wheel platform contradicts target")
    tags = set(cpython_tags((major, minor), platforms=wheel_platforms))
    tags.update(compatible_tags((major, minor), interpreter, wheel_platforms))
    return env, tags


# 每份输入均需来源和真实的本地许可证材料，URL 只记录而不访问。
def evidence(root, row):
    source = row.get("source")
    require(isinstance(source, dict) and isinstance(source.get("url"), str)
            and bool(source["url"].strip()),
            "source provenance missing")
    require(bool(re.fullmatch(r"[0-9a-f]{64}", str(source.get("sha256", "")))),
            "source digest missing")
    licenses = row.get("licenses")
    require(isinstance(licenses, list) and bool(licenses), "license evidence missing")
    for item in licenses:
        require(isinstance(item, dict), "invalid license evidence")
        expression = item.get("expression", "")
        require(isinstance(expression, str) and bool(expression.strip())
                and expression not in ("NOASSERTION", "UNKNOWN"), "license unresolved")
        canonicalize_license_expression(expression)
        path = inside(root, item.get("path"))
        require(path.is_file() and bool(path.read_bytes().strip()),
                "license file missing")
        require(digest(path) == item.get("sha256"), "license digest mismatch")


# 读取构建锁且保留精确字节用于 SDK2 描述符摘要。
def read_lock(path):
    path = Path(path).resolve(strict=True)
    raw = path.read_bytes()
    lock = json.loads(raw.decode("utf-8"))
    require(isinstance(lock, dict) and lock.get("schema_version") == 1,
            "invalid lock schema")
    target_environment(lock)
    return path, lock, raw


# 校验 wheel 身份、目标标签、Requires-Python 与依赖元数据，不解包安装。
def wheel_metadata(path, row, env, tags):
    name, version, _build, wheel_tags = parse_wheel_filename(path.name)
    require(name == canonicalize_name(row.get("distribution", ""))
            and version == Version(row.get("version", "")), "wheel identity mismatch")
    require(bool(wheel_tags & tags), "wheel target tag mismatch")
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        require(len(names) == len(set(names)), "duplicate wheel members")
        for info in archive.infolist():
            inside(Path("wheel-validation-root").resolve(),
                   info.orig_filename.rstrip("/"))
            require(not stat.S_ISLNK(info.external_attr >> 16), "wheel symlink")
            native = (Path(info.filename).suffix.lower() in
                      (".pyd", ".so", ".dll", ".dylib", ".exe")
                      or ".so." in info.filename)
            require(not native or any(tag.platform != "any" for tag in wheel_tags),
                    "native contents in portable wheel")
        metadata = [n for n in names if n.endswith(".dist-info/METADATA")]
        require(len(metadata) == 1, "wheel METADATA missing or ambiguous")
        message = BytesParser().parsebytes(archive.read(metadata[0]))
        require(canonicalize_name(message.get("Name", "")) == name
                and Version(message.get("Version", "0")) == version,
                "METADATA identity mismatch")
        require(Version(env["python_full_version"]) in SpecifierSet(
                    message.get("Requires-Python", "")),
                "Requires-Python mismatch")
        requirements = [Requirement(value) for value in
                        message.get_all("Requires-Dist", [])]
    return name, version, requirements


# 使用当前构建 pip 的实际 home scheme 预测 --target 搬迁位置，不负责安装。
def wheel_target_paths(path, distribution):
    from pip._internal.locations import get_scheme

    base = Path("wheel-layout-validation").resolve()
    scheme = get_scheme(distribution, home=str(base))
    libraries = list(dict.fromkeys([
        Path(scheme.purelib), Path(scheme.platlib)
    ]))
    data = Path(scheme.data)

    # 对齐 pip InstallCommand._handle_target_dir 的 library/data 搬迁规则。
    def relocated(destination):
        for library in libraries:
            if destination.is_relative_to(library):
                return destination.relative_to(library).as_posix()
        require(destination.is_relative_to(data), "unsupported pip target scheme")
        relative = destination.relative_to(data)
        require(bool(relative.parts), "invalid wheel target path")
        top = data / relative.parts[0]
        require(not any(library.is_relative_to(top) for library in libraries),
                "unsupported wheel data overlaps pip library container")
        return relative.as_posix()

    paths = []
    with zipfile.ZipFile(path) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            parts = info.filename.split("/")
            if parts[0].endswith(".data"):
                require(len(parts) >= 3, "invalid wheel data path")
                key = parts[1]
                require(key in ("purelib", "platlib", "scripts", "data", "headers"),
                        "unsupported wheel data scheme")
                candidates = [Path(getattr(scheme, key)).joinpath(*parts[2:])]
            else:
                candidates = [library.joinpath(*parts) for library in libraries]
            # 同一 member 在 purelib==platlib 时不算重复所有权。
            paths.append(set(relocated(candidate) for candidate in candidates))
        entrypoints = [name for name in archive.namelist()
                       if name.endswith(".dist-info/entry_points.txt")]
        for name in entrypoints:
            parser = configparser.ConfigParser(interpolation=None)
            parser.optionxform = str
            parser.read_string(archive.read(name).decode("utf-8"))
            for section in ("console_scripts", "gui_scripts"):
                if not parser.has_section(section):
                    continue
                for command in parser[section]:
                    require("/" not in command, "invalid wheel entrypoint name")
                    inside(base, command)
                    # 保守保留 POSIX/Windows wrapper 名；不会创建或执行脚本。
                    generated = {relocated(Path(scheme.scripts) / variant)
                                 for variant in (command, command + ".exe",
                                                 command + "-script.py")}
                    existing = set().union(*paths) if paths else set()
                    paths.append(generated - existing)
        # pip 自身生成的 dist-info 文件也占用目标所有权；同 wheel 的原文件会替换。
        metadata = [name for name in archive.namelist()
                    if name.endswith(".dist-info/METADATA")]
        for name in metadata:
            parent = PurePosixPath(name).parent
            for filename in ("INSTALLER", "REQUESTED", "direct_url.json", "RECORD"):
                generated = {relocated(library / str(parent) / filename)
                             for library in libraries}
                existing = set().union(*paths) if paths else set()
                paths.append(generated - existing)
    return paths


# 拒绝不同文件或不同 distribution 的潜在覆盖，允许共享 namespace 目录。
def claim_wheel_paths(ownership, groups, distribution):
    for group in groups:
        for name in group:
            key = name.casefold()
            require(key not in ownership, "wheel target ownership overlap: " + name)
            parents = PurePosixPath(key).parents
            require(not any(str(parent) in ownership for parent in parents),
                    "wheel target file/directory overlap: " + name)
            require(not any(existing.startswith(key + "/") for existing in ownership),
                    "wheel target file/directory overlap: " + name)
            ownership[key] = distribution


# 以目标环境和 extras 不动点验证入口插件之外的完整锁定闭包。
def validate_wheels(lock_path, wheelhouse, lock):
    env, tags = target_environment(lock)
    rows = lock.get("wheels")
    require(isinstance(rows, list) and bool(rows), "wheel closure missing")
    wheelhouse = Path(wheelhouse).resolve(strict=True)
    packages = {}
    ownership = {}
    paths = []
    for row in rows:
        require(isinstance(row, dict), "invalid wheel row")
        filename = row.get("filename")
        require(isinstance(filename, str) and "/" not in filename,
                "wheel filename invalid")
        path = inside(wheelhouse, filename)
        require(path.is_file() and digest(path) == row.get("sha256"),
                "wheel digest mismatch")
        evidence(lock_path.parent, row)
        name, version, requirements = wheel_metadata(path, row, env, tags)
        require(name not in packages and name not in
                ("ohmymeme", "ohmymeme-plugin-sdk"),
                "duplicate or host/SDK wheel forbidden")
        packages[name] = (version, requirements)
        claim_wheel_paths(ownership, wheel_target_paths(path, name), name)
        paths.append(path)
    entry = lock.get("plugin")
    require(isinstance(entry, dict), "plugin wheel entry missing")
    evidence(lock_path.parent, entry)
    name = canonicalize_name(entry.get("distribution", ""))
    require(name in packages and packages[name][0] == Version(entry.get("version", "")),
            "plugin wheel missing")
    entry_extras = entry.get("extras", [])
    require(isinstance(entry_extras, list) and all(
        isinstance(extra, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", extra)
        for extra in entry_extras
    ), "invalid plugin extras")
    extras = {name: set(entry_extras)}
    pending = [name]
    while pending:
        parent = pending.pop()
        for requirement in packages[parent][1]:
            contexts = {"", *extras[parent]}
            if requirement.marker:
                marker_text = str(requirement.marker)
                require(not any(field in marker_text for field in
                                ("platform_release", "platform_version")),
                        "target kernel marker unavailable")
                if not any(requirement.marker.evaluate(dict(env, extra=extra))
                           for extra in contexts):
                    continue
            dependency = canonicalize_name(requirement.name)
            require(not requirement.url, "direct URL dependency forbidden")
            if dependency == "ohmymeme-plugin-sdk":
                require(not requirement.extras and bool(lock.get("sdk_version")),
                        "SDK version lock missing")
                require(Version(lock["sdk_version"]) in requirement.specifier,
                        "SDK version mismatch")
                continue
            require(dependency in packages, "dependency closure missing: " + dependency)
            require(packages[dependency][0] in requirement.specifier,
                    "dependency version mismatch")
            new_extras = set(requirement.extras)
            if dependency not in extras or not new_extras.issubset(extras[dependency]):
                extras.setdefault(dependency, set()).update(new_extras)
                pending.append(dependency)
    require(set(extras) == set(packages), "unreachable wheel outside closure")
    return paths


# 库存封存包括锁、许可证、环境声明与每个安装文件，不宣称真实运行验收。
def seal(root, provenance, links=None):
    files = {}
    for path in sorted(root.rglob("*")):
        require(not path.is_symlink(), "materialized symlink forbidden")
        if path.is_file() and path != root / "inventory.json":
            files[path.relative_to(root).as_posix()] = digest(path)
    result = {"schema_version": 1, "files": files, "provenance": provenance}
    if links:
        result["links"] = links
    write_json(root / "inventory.json", result)
    return result


# 复制精确声明的许可证输入，保持锁中的相对路径。
def copy_licenses(lock, source, target):
    rows = ([lock["artifact"]] if "artifact" in lock
             else [lock["plugin"], *lock["wheels"]])
    if "launcher" in lock:
        rows.append(lock["launcher"])
    for row in rows:
        for item in row["licenses"]:
            path = inside(target / "licenses", item["path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(inside(source, item["path"]), path)
            require(digest(path) == item["sha256"], "license changed during build")


# 通过构建机 mise 的 pip 正确 spread wheel；绝不调用目标 runtime。
def build_payload(lock_path, wheelhouse, destination, payload_root="payload", run=None):
    lock_path, lock, raw = read_lock(lock_path)
    lock_digest = hashlib.sha256(raw).hexdigest()
    paths = validate_wheels(lock_path, wheelhouse, lock)
    destination = Path(destination).resolve()
    require(not destination.is_relative_to(Path(wheelhouse).resolve())
            and not lock_path.is_relative_to(destination),
            "destination overlaps inputs")
    inside(Path("descriptor-root").resolve(), payload_root)
    require(not destination.exists(), "destination must be new")
    destination.parent.mkdir(parents=True, exist_ok=True)
    run = subprocess.run if run is None else run
    with tempfile.TemporaryDirectory(
        prefix="payload-build-", dir=destination.parent
    ) as temporary:
        staging = Path(temporary) / "payload"
        site = staging / "site-packages"
        site.mkdir(parents=True)
        verified = Path(temporary) / "wheels"
        verified.mkdir()
        inputs = []
        for path, row in zip(paths, lock["wheels"]):
            copied = verified / path.name
            shutil.copyfile(path, copied)
            require(digest(copied) == row["sha256"], "wheel changed during build")
            inputs.append(str(copied))
        platforms = lock.get("wheel_platforms", [lock["target_tag"].split("-", 2)[2]])
        run(["mise", "exec", "--", "python", "-m", "pip", "--isolated", "install",
             "--no-index", "--no-deps", "--no-compile", "--disable-pip-version-check",
             "--python-version", lock["python_version"], "--implementation", "cp",
             "--abi", lock["target_tag"].split("-")[1],
             *[arg for platform in platforms
               for arg in ("--platform", platform)],
             "--target", str(site), *inputs], check=True)
        require(any(site.iterdir()), "pip produced no payload")
        forbidden = ("ohmymeme", "ohmymeme.py", "ohmymeme_plugin_sdk",
                     "ohmymeme_plugin_sdk.py")
        require(not any((site / name).exists() for name in forbidden),
                "host/SDK payload forbidden")
        require(not any(path.suffix in (".pth", ".egg-link")
                        for path in site.rglob("*")),
                "editable/site injection forbidden")
        (staging / "dependencies.lock").write_bytes(raw)
        copy_licenses(lock, lock_path.parent, staging)
        dll_dirs = lock.get("dll_dirs", [])
        require(isinstance(dll_dirs, list), "invalid dll_dirs")
        for directory in dll_dirs:
            require(inside(staging, directory).is_dir(), "DLL directory missing")
        write_json(staging / "runtime.env.json",
                   {"schema_version": 1, "dll_dirs": dll_dirs})
        seal(staging, {"kind": "locked-offline-wheels", "release_verified": False,
                       "runtime_execution": "untested", "lock_sha256": lock_digest})
        os.replace(staging, destination)
    return {"tag": lock["target_tag"], "root": payload_root, "lock_sha256": lock_digest}


# 链接按 POSIX 规则在归档内部寻址，不允许主机绝对路径或越界。
def archive_link_target(destination, name, value, kind):
    require(isinstance(value, str) and bool(value)
            and not any(char in value for char in "\\:\x00")
            and not PurePosixPath(value).is_absolute(), "unsafe runtime link path")
    anchor = posixpath.dirname(name) if kind == "symlink" else ""
    normalized = posixpath.normpath(posixpath.join(anchor, value))
    require(normalized not in (".", "..") and not normalized.startswith("../"),
            "unsafe runtime link path")
    inside(destination, normalized)
    return normalized


# 全部普通成员落盘后解析文件链接；永不在磁盘创建链接。
def materialize_archive_links(destination, entries, links, total):
    result = {}
    for name, declaration in links.items():
        visited = {name}
        target_name = declaration["target"]
        while target_name in links:
            require(target_name not in visited, "runtime link cycle")
            visited.add(target_name)
            target_name = links[target_name]["target"]
        target = inside(destination, target_name)
        require(entries.get(target_name) != "directory" and not target.is_dir(),
                "runtime directory link unsupported")
        require(entries.get(target_name) == "file" and target.is_file(),
                "runtime link target missing")
        total += target.stat().st_size
        require(total <= 2 * 1024**3, "runtime materialized size limit")
        alias = inside(destination, name)
        alias.parent.mkdir(parents=True, exist_ok=True)
        require(not alias.exists(), "runtime link destination exists")
        shutil.copy2(target, alias)
        result["python/" + name] = {
            **declaration, "resolved_target": target_name, "materialized_as": "copy",
        }
    return result


# 两阶段解包：只写普通文件，再把合法内部文件链接物化为副本。
def extract_runtime(archive_path, destination):
    seen = set()
    entries = {}
    links = {}
    total = 0
    if zipfile.is_zipfile(archive_path):
        archive = zipfile.ZipFile(archive_path)
        members = [(info.orig_filename, info.is_dir(), info.file_size, info)
                   for info in archive.infolist()]
        opener = archive.open
    else:
        archive = tarfile.open(archive_path, "r:*")
        members = [(info.name, info.isdir(), info.size, info)
                   for info in archive.getmembers()]
        opener = archive.extractfile
    with archive:
        require(len(members) <= 100000, "runtime archive member limit")
        for name, directory, size, info in members:
            target = inside(destination, name.rstrip("/"))
            key = name.rstrip("/").casefold()
            require(key not in seen, "duplicate runtime archive path")
            seen.add(key)
            if isinstance(info, zipfile.ZipInfo):
                mode = info.external_attr >> 16
                require(stat.S_IFMT(mode) in
                        (0, stat.S_IFREG, stat.S_IFDIR, stat.S_IFLNK),
                        "runtime archive special file")
                link_kind = "symlink" if stat.S_ISLNK(mode) else None
            else:
                require(info.isfile() or info.isdir() or info.issym() or info.islnk(),
                        "runtime archive special file")
                link_kind = ("symlink" if info.issym() else
                             "hardlink" if info.islnk() else None)
            total += size
            require(size <= 512 * 1024**2 and total <= 2 * 1024**3,
                    "runtime archive size limit")
            name = name.rstrip("/")
            if link_kind:
                require(not directory, "runtime directory link unsupported")
                if isinstance(info, zipfile.ZipInfo):
                    require(size <= 4096, "runtime link path too long")
                    value = archive.read(info).decode("utf-8")
                else:
                    value = info.linkname
                links[name] = {
                    "kind": link_kind, "original_target": value,
                    "target": archive_link_target(destination, name, value, link_kind),
                }
                entries[name] = "link"
            elif directory:
                entries[name] = "directory"
                target.mkdir(parents=True, exist_ok=True)
            else:
                entries[name] = "file"
                target.parent.mkdir(parents=True, exist_ok=True)
                with opener(info) as reader, target.open("xb") as writer:
                    shutil.copyfileobj(reader, writer)
                if not isinstance(info, zipfile.ZipInfo):
                    target.chmod(info.mode & 0o777)
                elif (info.external_attr >> 16) & 0o777:
                    target.chmod((info.external_attr >> 16) & 0o777)
    # 任一链接被当作其他成员父目录时也明确拒绝目录链接语义。
    for name in links:
        require(not any(member.startswith(name + "/") for member in entries),
                "runtime directory link unsupported")
    return materialize_archive_links(destination, entries, links, total)


# 校验用户显式提供的已编译 Windows PE，不启动编译器或 launcher。
def launcher_artifact(lock, lock_path, launcher_input):
    declaration = lock.get("launcher")
    require((declaration is None) == (launcher_input is None),
            "launcher lock and explicit input must be provided together")
    if declaration is None:
        return None
    require(isinstance(declaration, dict), "invalid launcher lock")
    require(lock["target_tag"].endswith(("-win_amd64", "-win_arm64")),
            "native Windows launcher target mismatch")
    evidence(lock_path.parent, declaration)
    path = Path(launcher_input)
    require(path.is_file() and not any(item.is_symlink() for item in
                                    [path, *path.parents]), "launcher file missing")
    path = path.resolve(strict=True)
    require(path.name == declaration.get("filename") and path.suffix.lower() == ".exe",
            "compiled launcher filename mismatch")
    require(digest(path) == declaration.get("sha256"), "launcher digest mismatch")
    image = path.read_bytes()
    require(len(image) >= 64 and image[:2] == b"MZ", "compiled PE launcher required")
    offset = int.from_bytes(image[60:64], "little")
    machine = 0xAA64 if lock["target_tag"].endswith("win_arm64") else 0x8664
    require(offset >= 64 and len(image) >= offset + 24
            and image[offset:offset + 4] == b"PE\0\0"
            and int.from_bytes(image[offset + 4:offset + 6], "little") == machine,
            "launcher PE target mismatch")
    return path


# 物化明确的 runtime artifact 与 SDK，不执行解释器且保持归档标准布局。
def build_runtime(lock_path, artifact_path, sdk_root, destination, launcher_input=None):
    lock_path, lock, raw = read_lock(lock_path)
    lock_digest = hashlib.sha256(raw).hexdigest()
    artifact = lock.get("artifact")
    require(isinstance(artifact, dict), "runtime artifact lock missing")
    evidence(lock_path.parent, artifact)
    launcher = launcher_artifact(lock, lock_path, launcher_input)
    artifact_path = Path(artifact_path).resolve(strict=True)
    require(artifact_path.name == artifact.get("filename")
            and digest(artifact_path) == artifact.get("sha256"),
            "runtime artifact digest mismatch")
    sdk = Path(sdk_root).resolve(strict=True)
    require((sdk / "bootstrap.py").is_file(), "SDK executor missing")
    destination = Path(destination).resolve()
    require(not destination.is_relative_to(sdk) and not sdk.is_relative_to(destination)
            and not artifact_path.is_relative_to(destination)
            and (launcher is None or not launcher.is_relative_to(destination))
            and not lock_path.is_relative_to(destination),
            "destination overlaps inputs")
    require(not destination.exists(), "destination must be new")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="runtime-build-", dir=destination.parent
    ) as temporary:
        staging = Path(temporary) / "runtime"
        staging.mkdir()
        verified = Path(temporary) / artifact_path.name
        shutil.copyfile(artifact_path, verified)
        require(digest(verified) == artifact["sha256"], "runtime artifact changed")
        links = extract_runtime(verified, staging / "python")
        require(inside(staging / "python", lock.get("executable")).is_file(),
                "runtime executable missing")
        stdlib = lock.get("stdlib_paths")
        require(isinstance(stdlib, list) and bool(stdlib), "stdlib paths required")
        for name in stdlib:
            require(inside(staging / "python", name).exists(), "stdlib missing")
        for path in sdk.rglob("*"):
            require(not path.is_symlink(), "SDK symlink forbidden")
        shutil.copytree(sdk, staging / "executor" / "ohmymeme_plugin_sdk",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        (staging / "runtime.lock").write_bytes(raw)
        copy_licenses(lock, lock_path.parent, staging)
        document = {
            "schema_version": 1,
            "python_version": ".".join(lock["python_version"].split(".")[:2]),
            "executable": "python/" + lock["executable"], "sdk_root": "executor",
            "stdlib_paths": ["python/" + name for name in stdlib],
            "revision": lock_digest, "target_tag": lock["target_tag"],
            "provenance": {"kind": "locked-runtime-artifact", "release_verified": False,
                           "runtime_execution": "untested",
                           "source": artifact["source"]},
        }
        if launcher is not None:
            relative = "launcher/worker-launcher.exe"
            target = inside(staging, relative)
            target.parent.mkdir()
            shutil.copyfile(launcher, target)
            require(digest(target) == lock["launcher"]["sha256"],
                    "launcher changed during build")
            document["launcher"] = relative
            document["launcher_sha256"] = digest(target)
        write_json(staging / "runtime.json", document)
        seal(staging, document["provenance"], links)
        os.replace(staging, destination)
    return document


# CLI 仅消费已备好的离线输入；校验错误统一报告 build_required。
def main(argv=None):
    parser = argparse.ArgumentParser(description="Locked offline SDK2 build (no fetch)")
    commands = parser.add_subparsers(dest="command", required=True)
    payload = commands.add_parser("payload")
    payload.add_argument("--lock", required=True)
    payload.add_argument("--wheelhouse", required=True)
    payload.add_argument("--out", required=True)
    payload.add_argument("--payload-root", default="payload")
    runtime = commands.add_parser("runtime")
    runtime.add_argument("--lock", required=True)
    runtime.add_argument("--artifact", required=True)
    runtime.add_argument("--sdk-root", required=True)
    runtime.add_argument("--launcher-input")
    runtime.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "payload":
            result = build_payload(
                args.lock, args.wheelhouse, args.out, args.payload_root)
        else:
            result = build_runtime(args.lock, args.artifact, args.sdk_root, args.out,
                                   launcher_input=args.launcher_input)
    except (ValueError, OSError, KeyError, TypeError,
            zipfile.BadZipFile, tarfile.TarError,
            subprocess.CalledProcessError) as error:
        parser.exit(2, f"build_required: {error}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
