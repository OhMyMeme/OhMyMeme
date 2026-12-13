import hashlib
import os
import posixpath
import shutil
import stat
import tarfile
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from payload.common import (
    copy_licenses,
    digest,
    evidence,
    inside,
    read_build_lock,
    require,
    seal,
    write_json,
)


# 链接按 POSIX 规则在归档内部寻址，不允许主机绝对路径或越界。
def archive_link_target(destination, name, value, kind):
    require(
        isinstance(value, str)
        and bool(value)
        and not any(char in value for char in "\\:\x00")
        and not PurePosixPath(value).is_absolute(),
        "unsafe runtime link path",
    )
    anchor = posixpath.dirname(name) if kind == "symlink" else ""
    normalized = posixpath.normpath(posixpath.join(anchor, value))
    require(
        normalized not in (".", "..") and not normalized.startswith("../"),
        "unsafe runtime link path",
    )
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
        require(
            entries.get(target_name) != "directory" and not target.is_dir(),
            "runtime directory link unsupported",
        )
        require(
            entries.get(target_name) == "file" and target.is_file(),
            "runtime link target missing",
        )
        total += target.stat().st_size
        require(total <= 2 * 1024**3, "runtime materialized size limit")
        alias = inside(destination, name)
        alias.parent.mkdir(parents=True, exist_ok=True)
        require(not alias.exists(), "runtime link destination exists")
        shutil.copy2(target, alias)
        result["python/" + name] = {
            **declaration,
            "resolved_target": target_name,
            "materialized_as": "copy",
        }
    return result


# 两阶段解包：只写普通文件，再把合法内部文件链接物化为副本。
def extract_runtime(archive_path, destination, *, omit_terminfo=False):
    seen = set()
    entries = {}
    links = {}
    total = 0
    if zipfile.is_zipfile(archive_path):
        archive = zipfile.ZipFile(archive_path)
        members = [
            (info.orig_filename, info.is_dir(), info.file_size, info)
            for info in archive.infolist()
        ]
        opener = archive.open
    else:
        archive = tarfile.open(archive_path, "r:*")
        members = [
            (info.name, info.isdir(), info.size, info) for info in archive.getmembers()
        ]
        opener = archive.extractfile
    with archive:
        require(len(members) <= 100000, "runtime archive member limit")
        for name, directory, size, info in members:
            # 独立 CPython 的终端数据库含仅大小写不同的别名，桌面 worker 不使用它。
            if omit_terminfo and name.startswith("python/share/terminfo/"):
                continue
            target = inside(destination, name.rstrip("/"))
            key = name.rstrip("/").casefold()
            require(key not in seen, "duplicate runtime archive path")
            seen.add(key)
            if isinstance(info, zipfile.ZipInfo):
                mode = info.external_attr >> 16
                require(
                    stat.S_IFMT(mode) in (0, stat.S_IFREG, stat.S_IFDIR, stat.S_IFLNK),
                    "runtime archive special file",
                )
                link_kind = "symlink" if stat.S_ISLNK(mode) else None
            else:
                require(
                    info.isfile() or info.isdir() or info.issym() or info.islnk(),
                    "runtime archive special file",
                )
                link_kind = (
                    "symlink" if info.issym() else "hardlink" if info.islnk() else None
                )
            total += size
            require(
                size <= 512 * 1024**2 and total <= 2 * 1024**3,
                "runtime archive size limit",
            )
            name = name.rstrip("/")
            if link_kind:
                require(not directory, "runtime directory link unsupported")
                if isinstance(info, zipfile.ZipInfo):
                    require(size <= 4096, "runtime link path too long")
                    value = archive.read(info).decode("utf-8")
                else:
                    value = info.linkname
                links[name] = {
                    "kind": link_kind,
                    "original_target": value,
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
        require(
            not any(member.startswith(name + "/") for member in entries),
            "runtime directory link unsupported",
        )
    return materialize_archive_links(destination, entries, links, total)


# 校验用户显式提供的已编译 Windows PE，不启动编译器或 launcher。
def launcher_artifact(lock, lock_path, launcher_input):
    declaration = lock.get("launcher")
    require(
        (declaration is None) == (launcher_input is None),
        "launcher lock and explicit input must be provided together",
    )
    if declaration is None:
        return None
    require(isinstance(declaration, dict), "invalid launcher lock")
    require(
        lock["target_tag"].endswith(("-win_amd64", "-win_arm64")),
        "native Windows launcher target mismatch",
    )
    evidence(lock_path.parent, declaration)
    path = Path(launcher_input)
    require(
        path.is_file() and not any(item.is_symlink() for item in [path, *path.parents]),
        "launcher file missing",
    )
    path = path.resolve(strict=True)
    require(
        path.name == declaration.get("filename") and path.suffix.lower() == ".exe",
        "compiled launcher filename mismatch",
    )
    require(digest(path) == declaration.get("sha256"), "launcher digest mismatch")
    image = path.read_bytes()
    require(len(image) >= 64 and image[:2] == b"MZ", "compiled PE launcher required")
    offset = int.from_bytes(image[60:64], "little")
    machine = 0xAA64 if lock["target_tag"].endswith("win_arm64") else 0x8664
    require(
        offset >= 64
        and len(image) >= offset + 24
        and image[offset : offset + 4] == b"PE\0\0"
        and int.from_bytes(image[offset + 4 : offset + 6], "little") == machine,
        "launcher PE target mismatch",
    )
    return path


# 物化明确的 runtime artifact 与 SDK，不执行解释器且保持归档标准布局。
def build_runtime(
    lock_path, artifact_path, sdk_root, destination, launcher_input=None, uv_input=None
):
    lock_path, lock, raw = read_build_lock(lock_path)
    lock_digest = hashlib.sha256(raw).hexdigest()
    artifact = lock.get("artifact")
    require(isinstance(artifact, dict), "runtime artifact lock missing")
    evidence(lock_path.parent, artifact)
    launcher = launcher_artifact(lock, lock_path, launcher_input)
    managed = lock.get("managed_environment")
    require(
        (managed is None) == (uv_input is None), "uv lock and input required together"
    )
    uv = None
    if managed is not None:
        require(
            isinstance(managed, dict)
            and set(managed) <= {"uv", "indexes", "offline"}
            and isinstance(managed.get("uv"), dict),
            "invalid managed environment lock",
        )
        indexes = managed.get("indexes", [])
        require(
            isinstance(indexes, list)
            and all(
                isinstance(url, str) and url.startswith(("https://", "http://"))
                for url in indexes
            )
            and type(managed.get("offline", False)) is bool,
            "invalid managed environment indexes",
        )
        uv_row = managed["uv"]
        evidence(lock_path.parent, uv_row)
        uv = Path(uv_input).resolve(strict=True)
        require(
            uv.is_file() and uv.name == uv_row.get("filename")
            and digest(uv) == uv_row.get("sha256"),
            "uv artifact digest or filename mismatch",
        )
    artifact_path = Path(artifact_path).resolve(strict=True)
    require(
        artifact_path.name == artifact.get("filename")
        and digest(artifact_path) == artifact.get("sha256"),
        "runtime artifact digest mismatch",
    )
    sdk = Path(sdk_root).resolve(strict=True)
    require((sdk / "bootstrap.py").is_file(), "SDK executor missing")
    destination = Path(destination).resolve()
    require(
        not destination.is_relative_to(sdk)
        and not sdk.is_relative_to(destination)
        and not artifact_path.is_relative_to(destination)
        and (launcher is None or not launcher.is_relative_to(destination))
        and (uv is None or not uv.is_relative_to(destination))
        and not lock_path.is_relative_to(destination),
        "destination overlaps inputs",
    )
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
        links = extract_runtime(
            verified,
            staging / "python",
            omit_terminfo=lock.get("omit_terminfo") is True,
        )
        require(
            inside(staging / "python", lock.get("executable")).is_file(),
            "runtime executable missing",
        )
        stdlib = lock.get("stdlib_paths")
        require(isinstance(stdlib, list) and bool(stdlib), "stdlib paths required")
        for name in stdlib:
            require(inside(staging / "python", name).exists(), "stdlib missing")
        for path in sdk.rglob("*"):
            require(not path.is_symlink(), "SDK symlink forbidden")
        shutil.copytree(
            sdk,
            staging / "executor" / "ohmymeme_plugin_sdk",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        (staging / "runtime.lock").write_bytes(raw)
        copy_licenses(lock, lock_path.parent, staging)
        document = {
            "schema_version": 1,
            "python_version": ".".join(lock["python_version"].split(".")[:2]),
            "executable": "python/" + lock["executable"],
            "sdk_root": "executor",
            "stdlib_paths": ["python/" + name for name in stdlib],
            "revision": lock_digest,
            "target_tag": lock["target_tag"],
            "provenance": {
                "kind": "locked-runtime-artifact",
                "release_verified": False,
                "runtime_execution": "untested",
                "source": artifact["source"],
            },
        }
        if launcher is not None:
            relative = "launcher/worker-launcher.exe"
            target = inside(staging, relative)
            target.parent.mkdir()
            shutil.copyfile(launcher, target)
            require(
                digest(target) == lock["launcher"]["sha256"],
                "launcher changed during build",
            )
            document["launcher"] = relative
            document["launcher_sha256"] = digest(target)
        if uv is not None:
            require(
                any((inside(staging / "python", name) / "venv/__init__.py").is_file()
                    for name in stdlib),
                "managed environment requires full CPython with venv",
            )
            uv_name = "uv.exe" if "-win" in lock["target_tag"] else "uv"
            relative = "tools/" + uv_name
            target = inside(staging, relative)
            target.parent.mkdir()
            shutil.copyfile(uv, target)
            target.chmod(0o755)
            require(
                digest(target) == managed["uv"]["sha256"], "uv changed during build"
            )
            document["managed_environment"] = {
                "python": document["executable"],
                "uv": relative,
                "indexes": indexes,
                "offline": managed.get("offline", False),
            }
        write_json(staging / "runtime.json", document)
        seal(staging, document["provenance"], links)
        os.replace(staging, destination)
    return document
