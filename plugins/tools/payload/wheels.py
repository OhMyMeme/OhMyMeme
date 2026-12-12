import base64
import configparser
import csv
import hashlib
import html.parser
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import sysconfig
import tempfile
import urllib.parse
import urllib.request
import venv
import zipfile
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.tags import Tag, compatible_tags, cpython_tags
from packaging.utils import (
    InvalidWheelFilename,
    canonicalize_name,
    parse_wheel_filename,
)
from packaging.version import Version

from payload.common import (
    copy_licenses,
    digest,
    evidence,
    inside,
    read_build_lock,
    require,
    seal,
    target_environment,
    write_json,
)


class DependencyError(ValueError):
    # 保留稳定错误码，供离线打包报告消费。
    def __init__(self, reason, message=""):
        super().__init__(reason + (": " + message if message else ""))
        self.reason = reason
        self.message = message


# 校验依赖锁及 wheel 单段文件名，保留原始字节作为摘要输入。
def read_dependency_lock(path):
    try:
        raw = Path(path).read_bytes()
        document = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError) as error:
        raise DependencyError("lock_invalid", str(path)) from error
    if (
        not isinstance(document, dict)
        or type(document.get("schema_version")) is not int
        or document["schema_version"] != 1
        or not isinstance(document.get("wheels"), list)
    ):
        raise DependencyError("lock_invalid", str(path))
    seen = set()
    for row in document["wheels"]:
        if not isinstance(row, dict):
            raise DependencyError("lock_invalid", "wheel row")
        name, version, filename, tag = (
            row.get(key) for key in ("distribution", "version", "filename", "tag")
        )
        if not all(
            isinstance(value, str)
            and value
            and len(value) <= 160
            and value not in (".", "..")
            and not any(char in value for char in "/\\:\x00")
            for value in (name, version)
        ):
            raise DependencyError("lock_invalid", "wheel identity")
        if (
            not isinstance(filename, str)
            or len(filename) > 255
            or not filename.lower().endswith(".whl")
            or ".." in filename
            or any(char in filename for char in "/\\:\x00")
        ):
            raise DependencyError("lock_invalid", str(filename))
        if (
            not isinstance(tag, str)
            or re.fullmatch(r"[A-Za-z0-9_.]+-[A-Za-z0-9_.]+-[A-Za-z0-9_.]+", tag)
            is None
            or not isinstance(row.get("sha256"), str)
            or re.fullmatch(r"[0-9a-f]{64}", row["sha256"]) is None
        ):
            raise DependencyError("lock_invalid", filename)
        key = (name.casefold(), tag, filename.casefold())
        if key in seen:
            raise DependencyError("lock_invalid", "duplicate " + filename)
        seen.add(key)
    return document, raw


# 按显式目标标签检查 wheel，支持纯 Python 和 abi3。
def wheel_matches_tag(filename, tag):
    try:
        _, _, _, tags = parse_wheel_filename(filename)
        python, abi, platform = tag.split("-")
        match = re.fullmatch(r"cp3(\d+)", python)
        if not match or abi != python:
            return any(str(item) == tag for item in tags)
        version = (3, int(match.group(1)))
        platforms = {platform}
        for item in tags:
            candidate = item.platform
            if platform.startswith("linux_") and re.fullmatch(
                r"(?:manylinux|musllinux)_\d+_\d+_" + re.escape(platform[6:]), candidate
            ):
                platforms.add(candidate)
            if platform.startswith("macosx_"):
                arch = "arm64" if platform.endswith("aarch64") else "x86_64"
                if re.fullmatch(
                    r"macosx_\d+_\d+_(?:" + arch + r"|universal2)", candidate
                ):
                    platforms.add(candidate)
        supported = set(cpython_tags(version, platforms=platforms))
        supported.update(compatible_tags(version, python, platforms))
        return bool(tags & supported)
    except (ValueError, TypeError, InvalidWheelFilename):
        return False


# 只接受常规、安全的 wheel 成员和完整的 dist-info 三件套。
def validate_wheel_archive(path):
    try:
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
    except (OSError, zipfile.BadZipFile) as error:
        raise DependencyError("wheel_unsafe", str(path)) from error
    seen, info = set(), {}
    for member in members:
        name = member.filename
        parts = name.rstrip("/").split("/")
        mode = member.external_attr >> 16
        if (
            name != member.orig_filename
            or not name
            or len(name) > 1024
            or name.startswith("/")
            or any(char in name for char in '\\:\x00<>"|?*')
            or any(
                not part
                or part in (".", "..")
                or len(part) > 255
                or part.endswith((".", " "))
                or any(ord(c) < 32 for c in part)
                or re.fullmatch(
                    r"(?:con|prn|aux|nul|com[0-9]|lpt[0-9])", part.split(".")[0], re.I
                )
                for part in parts
            )
            or name.casefold() in seen
            or stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR)
            or member.flag_bits & 1
        ):
            raise DependencyError("wheel_unsafe", name)
        seen.add(name.casefold())
        if parts[0].endswith(".data") and (
            len(parts) < 2
            or parts[1] not in ("purelib", "platlib", "scripts", "headers")
        ):
            raise DependencyError("wheel_unsafe", "data scheme " + name)
        if (
            len(parts) == 2
            and parts[0].endswith(".dist-info")
            and parts[1] in ("METADATA", "WHEEL", "RECORD")
        ):
            info.setdefault(parts[1], set()).add(parts[0])
    if (
        any(len(info.get(name, ())) != 1 for name in ("METADATA", "WHEEL", "RECORD"))
        or len({next(iter(value)) for value in info.values()}) != 1
    ):
        raise DependencyError("wheel_unsafe", "dist-info mismatch")


class _Links(html.parser.HTMLParser):
    # 只收集索引中的链接，不执行页面内容。
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.extend(value for key, value in attrs if key == "href" and value)


# 只接受 HTTPS 索引与重定向，拒绝凭据。
def _https_url(value):
    try:
        parsed = urllib.parse.urlsplit(value)
        return (
            parsed.scheme == "https"
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
            and (parsed.port is None or parsed.port > 0)
        )
    except (ValueError, TypeError):
        return False


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    # 重定向也必须遵守 HTTPS 边界。
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _https_url(newurl):
            raise DependencyError("network_failed", "unsafe redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# 仅按显式镜像获取缺失 wheel，所有字节必须匹配锁摘要。
def fetch_wheelhouse(rows, local, indexes, output, opener=None):
    local, output = Path(local), Path(output)
    if output.exists():
        raise DependencyError("target_exists", str(output))
    if (
        not isinstance(indexes, (list, tuple))
        or not indexes
        or any(
            not _https_url(index)
            or urllib.parse.urlsplit(index).query
            or urllib.parse.urlsplit(index).fragment
            for index in indexes
        )
    ):
        raise DependencyError("lock_invalid", "indexes")
    open_url = opener or urllib.request.build_opener(_SafeRedirect()).open
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="wheelhouse-", dir=output.parent) as temp:
        staging = Path(temp) / "wheels"
        staging.mkdir()
        for row in rows:
            filename, expected = row["filename"], row["sha256"]
            if (
                not isinstance(filename, str)
                or "/" in filename
                or "\\" in filename
                or ".." in filename
                or not filename.endswith(".whl")
                or not isinstance(expected, str)
                or re.fullmatch(r"[0-9a-f]{64}", expected) is None
            ):
                raise DependencyError("lock_invalid", str(filename))
            target = staging / filename
            source = local / filename
            if source.is_file() and not source.is_symlink():
                shutil.copyfile(source, target)
                if hashlib.sha256(target.read_bytes()).hexdigest() != expected:
                    raise DependencyError("hash_mismatch", filename)
                continue
            distribution = re.sub(r"[-_.]+", "-", filename.split("-", 1)[0]).lower()
            matched = False
            for base in indexes:
                page = base.rstrip("/") + "/" + distribution + "/"
                try:
                    with open_url(page, timeout=30) as response:
                        html = response.read(8 * 1024 * 1024 + 1)
                    if len(html) > 8 * 1024 * 1024:
                        continue
                    links = _Links()
                    links.feed(html.decode("utf-8", "replace"))
                    for link in links.links:
                        url = urllib.parse.urljoin(page, link)
                        parsed = urllib.parse.urlsplit(url)
                        if (
                            not _https_url(url)
                            or urllib.parse.unquote(parsed.path.rsplit("/", 1)[-1])
                            != filename
                        ):
                            continue
                        digest = hashlib.sha256()
                        size = 0
                        with (
                            open_url(url, timeout=30) as response,
                            target.open("wb") as writer,
                        ):
                            while chunk := response.read(1024 * 1024):
                                size += len(chunk)
                                if size > 512 * 1024 * 1024:
                                    raise DependencyError(
                                        "network_failed", "wheel too large"
                                    )
                                digest.update(chunk)
                                writer.write(chunk)
                        if digest.hexdigest() != expected:
                            target.unlink(missing_ok=True)
                            continue
                        matched = True
                        break
                except (OSError, ValueError, DependencyError):
                    target.unlink(missing_ok=True)
                if matched:
                    break
            if not matched:
                raise DependencyError("wheel_missing", filename)
        os.replace(staging, output)
    return output


# 与 worker 的通用包准入保持一致，包括 pip 安装时生成的启动器。
def native_file(name):
    return (
        Path(name).suffix.lower()
        in (
            ".pyd",
            ".so",
            ".dll",
            ".dylib",
            ".exe",
        )
        or ".so." in name
    )


# 校验 wheel 身份、目标标签、Requires-Python 与依赖元数据，不解包安装。
def wheel_metadata(path, row, env, tags):
    name, version, _build, wheel_tags = parse_wheel_filename(path.name)
    require(
        name == canonicalize_name(row.get("distribution", ""))
        and version == Version(row.get("version", "")),
        "wheel identity mismatch",
    )
    require(bool(wheel_tags & tags), "wheel target tag mismatch")
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        require(len(names) == len(set(names)), "duplicate wheel members")
        for info in archive.infolist():
            inside(
                Path("wheel-validation-root").resolve(), info.orig_filename.rstrip("/")
            )
            require(not stat.S_ISLNK(info.external_attr >> 16), "wheel symlink")
            require(
                not native_file(info.filename)
                or any(tag.platform != "any" for tag in wheel_tags),
                "native contents in portable wheel",
            )
        metadata = [n for n in names if n.endswith(".dist-info/METADATA")]
        require(len(metadata) == 1, "wheel METADATA missing or ambiguous")
        message = BytesParser().parsebytes(archive.read(metadata[0]))
        require(
            canonicalize_name(message.get("Name", "")) == name
            and Version(message.get("Version", "0")) == version,
            "METADATA identity mismatch",
        )
        python_spec = SpecifierSet(message.get("Requires-Python", ""))
        require(
            Version(env["python_full_version"]) in python_spec,
            "Requires-Python mismatch",
        )
        if tags == {Tag("py3", "none", "any")}:
            require(
                all(
                    spec.operator in (">=", ">") and "3.12.0" in spec
                    for spec in python_spec
                ),
                "portable Requires-Python must cover all supported runtimes",
            )
        requirements = [
            Requirement(value) for value in message.get_all("Requires-Dist", [])
        ]
    return name, version, requirements


# 根据标准 home 安装布局预测目标路径，不导入 pip 的私有实现。
def wheel_target_paths(path, distribution):
    base = Path("wheel-layout-validation").resolve()
    paths = sysconfig.get_paths(
        scheme="posix_home", vars={"base": str(base), "installed_base": str(base)}
    )
    paths["headers"] = str(base / "include" / "python" / distribution)
    scheme = SimpleNamespace(**paths)
    libraries = list(dict.fromkeys([Path(scheme.purelib), Path(scheme.platlib)]))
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
        require(
            not any(library.is_relative_to(top) for library in libraries),
            "unsupported wheel data overlaps pip library container",
        )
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
                require(
                    key in ("purelib", "platlib", "scripts", "data", "headers"),
                    "unsupported wheel data scheme",
                )
                candidates = [Path(getattr(scheme, key)).joinpath(*parts[2:])]
            else:
                candidates = [library.joinpath(*parts) for library in libraries]
            # 同一 member 在 purelib==platlib 时不算重复所有权。
            paths.append(set(relocated(candidate) for candidate in candidates))
        entrypoints = [
            name
            for name in archive.namelist()
            if name.endswith(".dist-info/entry_points.txt")
        ]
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
                    generated = {
                        relocated(Path(scheme.scripts) / variant)
                        for variant in (
                            command,
                            command + ".exe",
                            command + "-script.py",
                        )
                    }
                    existing = set().union(*paths) if paths else set()
                    paths.append(generated - existing)
        # pip 自身生成的 dist-info 文件也占用目标所有权；同 wheel 的原文件会替换。
        metadata = [
            name for name in archive.namelist() if name.endswith(".dist-info/METADATA")
        ]
        for name in metadata:
            parent = PurePosixPath(name).parent
            for filename in ("INSTALLER", "REQUESTED", "direct_url.json", "RECORD"):
                generated = {
                    relocated(library / str(parent) / filename) for library in libraries
                }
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
            require(
                not any(str(parent) in ownership for parent in parents),
                "wheel target file/directory overlap: " + name,
            )
            require(
                not any(existing.startswith(key + "/") for existing in ownership),
                "wheel target file/directory overlap: " + name,
            )
            ownership[key] = distribution


# 以目标环境和 extras 不动点验证入口插件之外的完整锁定闭包。
def validate_wheels(lock_path, wheelhouse, lock):
    env, tags = target_environment(lock, payload=True)
    rows = lock.get("wheels")
    require(isinstance(rows, list) and bool(rows), "wheel closure missing")
    wheelhouse = Path(wheelhouse).resolve(strict=True)
    packages = {}
    ownership = {}
    paths = []
    for row in rows:
        require(isinstance(row, dict), "invalid wheel row")
        filename = row.get("filename")
        require(
            isinstance(filename, str) and "/" not in filename, "wheel filename invalid"
        )
        path = inside(wheelhouse, filename)
        require(
            path.is_file() and digest(path) == row.get("sha256"),
            "wheel digest mismatch",
        )
        evidence(lock_path.parent, row)
        name, version, requirements = wheel_metadata(path, row, env, tags)
        if lock["target_tag"] == "py3-none-any":
            require(
                parse_wheel_filename(path.name)[3] == tags,
                "portable wheel tag required",
            )
        require(
            name not in packages and name not in ("ohmymeme", "ohmymeme-plugin-sdk"),
            "duplicate or host/SDK wheel forbidden",
        )
        packages[name] = (version, requirements)
        claim_wheel_paths(ownership, wheel_target_paths(path, name), name)
        paths.append(path)
    entry = lock.get("plugin")
    require(isinstance(entry, dict), "plugin wheel entry missing")
    evidence(lock_path.parent, entry)
    name = canonicalize_name(entry.get("distribution", ""))
    require(
        name in packages and packages[name][0] == Version(entry.get("version", "")),
        "plugin wheel missing",
    )
    entry_extras = entry.get("extras", [])
    require(
        isinstance(entry_extras, list)
        and all(
            isinstance(extra, str)
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", extra)
            for extra in entry_extras
        ),
        "invalid plugin extras",
    )
    extras = {name: set(entry_extras)}
    pending = [name]
    while pending:
        parent = pending.pop()
        for requirement in packages[parent][1]:
            contexts = {"", *extras[parent]}
            if requirement.marker:
                marker_text = str(requirement.marker)
                if lock["target_tag"] == "py3-none-any":
                    # 只跳过整个表达式明确受未启用 extra 约束的依赖。
                    guard = re.search(
                        r'(?:^| and )extra == "([^"]+)"(?: and |$)', marker_text
                    )
                    if guard and " or " not in marker_text and guard[1] not in contexts:
                        continue
                    require(
                        not re.search(
                            r"\b(os_name|sys_platform|platform_\w+|implementation_\w+|python_\w+)\b",
                            marker_text,
                        ),
                        "portable payload has platform-dependent requirement",
                    )
                require(
                    not any(
                        field in marker_text
                        for field in ("platform_release", "platform_version")
                    ),
                    "target kernel marker unavailable",
                )
                if not any(
                    requirement.marker.evaluate(dict(env, extra=extra))
                    for extra in contexts
                ):
                    continue
            dependency = canonicalize_name(requirement.name)
            require(not requirement.url, "direct URL dependency forbidden")
            if dependency == "ohmymeme-plugin-sdk":
                require(
                    not requirement.extras and bool(lock.get("sdk_version")),
                    "SDK version lock missing",
                )
                require(
                    Version(lock["sdk_version"]) in requirement.specifier,
                    "SDK version mismatch",
                )
                continue
            require(dependency in packages, "dependency closure missing: " + dependency)
            require(
                packages[dependency][0] in requirement.specifier,
                "dependency version mismatch",
            )
            new_extras = set(requirement.extras)
            if dependency not in extras or not new_extras.issubset(extras[dependency]):
                extras.setdefault(dependency, set()).update(new_extras)
                pending.append(dependency)
    require(set(extras) == set(packages), "unreachable wheel outside closure")
    return paths


# 去掉 pip 写入的本机 wheel 地址和绑定临时解释器的命令包装器。
def strip_build_paths(site, python):
    removed = set()
    for path in site.glob("*.dist-info/direct_url.json"):
        path.unlink()
        removed.add(path.relative_to(site).as_posix())
    scripts = {}
    python = Path(python)
    interpreters = [python]
    if python.name.lower() == "python.exe":
        interpreters.append(python.with_name("pythonw.exe"))
    for directory in ("bin", "Scripts"):
        for path in (site / directory).rglob("*"):
            if not path.is_file():
                continue
            name = path.relative_to(site).as_posix()
            data = path.read_bytes()
            if any(os.fsencode(exe) in data for exe in interpreters):
                if data.startswith(b"#!"):
                    data = b"#!python\n" + data.partition(b"\n")[2]
                    path.write_bytes(data)
                elif (
                    data.startswith(b"MZ")
                    and path.suffix.lower() == ".exe"
                    and zipfile.is_zipfile(path)
                ):
                    with zipfile.ZipFile(path) as wrapper:
                        require(
                            wrapper.namelist() == ["__main__.py"],
                            "unexpected executable with build interpreter",
                        )
                    path.unlink()
                    removed.add(name)
                    continue
                require(
                    all(os.fsencode(exe) not in data for exe in interpreters),
                    "embedded build interpreter",
                )
            sha = base64.urlsafe_b64encode(hashlib.sha256(data).digest())
            scripts[name] = [name, "sha256=" + sha.decode().rstrip("="), str(len(data))]
    for record in site.glob("*.dist-info/RECORD"):
        with record.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.reader(stream))
        kept = []
        for row in rows:
            name = re.sub(r"^(?:\.\./)+", "", row[0]) if row else ""
            if name not in removed:
                kept.append(scripts.get(name, row))
        if kept != rows:
            with record.open("w", encoding="utf-8", newline="") as stream:
                csv.writer(stream).writerows(kept)


# 使用构建解释器自带的 ensurepip 创建临时离线安装器，绝不调用目标 runtime。
def build_payload(lock_path, wheelhouse, destination, payload_root="payload", run=None):
    lock_path, lock, raw = read_build_lock(lock_path, payload=True)
    lock_digest = hashlib.sha256(raw).hexdigest()
    paths = validate_wheels(lock_path, wheelhouse, lock)
    destination = Path(destination).resolve()
    require(
        not destination.is_relative_to(Path(wheelhouse).resolve())
        and not lock_path.is_relative_to(destination),
        "destination overlaps inputs",
    )
    inside(Path("descriptor-root").resolve(), payload_root)
    require(not destination.exists(), "destination must be new")
    destination.parent.mkdir(parents=True, exist_ok=True)
    real_install = run is None
    run = subprocess.run if real_install else run
    with tempfile.TemporaryDirectory(
        prefix="payload-build-", dir=destination.parent
    ) as temporary:
        staging = Path(temporary) / "payload"
        site = staging / "site-packages"
        site.mkdir(parents=True)
        verified = Path(temporary) / "wheels"
        verified.mkdir()
        installer = Path(temporary) / "installer"
        if real_install:
            venv.EnvBuilder(with_pip=True).create(installer)
        python = installer / (
            "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
        )
        inputs = []
        for path, row in zip(paths, lock["wheels"]):
            copied = verified / path.name
            shutil.copyfile(path, copied)
            require(digest(copied) == row["sha256"], "wheel changed during build")
            inputs.append(str(copied))
        platforms = lock.get("wheel_platforms", [lock["target_tag"].split("-", 2)[2]])
        run(
            [
                str(python),
                "-m",
                "pip",
                "--isolated",
                "install",
                "--no-index",
                "--no-deps",
                "--no-compile",
                "--disable-pip-version-check",
                "--python-version",
                lock["python_version"],
                "--implementation",
                "cp",
                "--abi",
                lock["target_tag"].split("-")[1],
                *[arg for platform in platforms for arg in ("--platform", platform)],
                "--target",
                str(site),
                *inputs,
            ],
            check=True,
        )
        strip_build_paths(site, python)
        require(any(site.iterdir()), "pip produced no payload")
        if lock["target_tag"] == "py3-none-any":
            require(
                not any(native_file(p.name) for p in site.rglob("*") if p.is_file()),
                "native output in portable payload",
            )
        forbidden = (
            "ohmymeme",
            "ohmymeme.py",
            "ohmymeme_plugin_sdk",
            "ohmymeme_plugin_sdk.py",
        )
        require(
            not any((site / name).exists() for name in forbidden),
            "host/SDK payload forbidden",
        )
        require(
            not any(path.suffix in (".pth", ".egg-link") for path in site.rglob("*")),
            "editable/site injection forbidden",
        )
        (staging / "dependencies.lock").write_bytes(raw)
        copy_licenses(lock, lock_path.parent, staging)
        dll_dirs = lock.get("dll_dirs", [])
        require(isinstance(dll_dirs, list), "invalid dll_dirs")
        for directory in dll_dirs:
            require(inside(staging, directory).is_dir(), "DLL directory missing")
        write_json(
            staging / "runtime.env.json", {"schema_version": 1, "dll_dirs": dll_dirs}
        )
        seal(
            staging,
            {
                "kind": "locked-offline-wheels",
                "release_verified": False,
                "runtime_execution": "untested",
                "lock_sha256": lock_digest,
            },
        )
        os.replace(staging, destination)
    return {"tag": lock["target_tag"], "root": payload_root, "lock_sha256": lock_digest}
