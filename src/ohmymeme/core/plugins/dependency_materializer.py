import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import zipfile
from pathlib import Path

MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024
LOCK_SCHEMA_VERSION = 1
REASON_CODES = (
    "lock_invalid",
    "wheel_missing",
    "hash_mismatch",
    "tag_mismatch",
    "wheel_unsafe",
    "network_failed",
    "build_required",
    "cancelled",
    "target_exists",
)
_SHA256 = re.compile(r"[0-9a-f]{64}")
_LOCK_TAG = re.compile(r"[A-Za-z0-9_.]+-[A-Za-z0-9_.]+-[A-Za-z0-9_.]+")
_CPYTHON = re.compile(r"cp3(\d+)")
_PY3_TARGET = re.compile(r"(?:cp3|py3)(\d*)")
_PY3_MINOR = re.compile(r"py3(\d+)")
_RESERVED = re.compile(r"^(?:con|prn|aux|nul|com[0-9]|lpt[0-9])$", re.I)


class DependencyError(ValueError):
    # 保留稳定错误码，供安装任务与前端展示。
    def __init__(self, reason, message=""):
        super().__init__(reason + (": " + message if message else ""))
        self.reason = reason
        self.message = message


# 锁内标识必须是可安全用于目录与日志的单段文本。
def _lock_field(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 160
        and value not in (".", "..")
        and not any(char in value for char in "/\\:\x00")
    )


# wheel 文件名必须是单段 .whl 名称且不含父目录语义。
def _wheel_filename(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 255
        and value.lower().endswith(".whl")
        and ".." not in value
        and not any(char in value for char in "/\\:\x00")
    )


# 校验归档成员是安全的 POSIX 相对路径。
def _member_safe(name):
    if not isinstance(name, str):
        return False
    text = name[:-1] if name.endswith("/") else name
    if not text or len(text) > 1024 or text.startswith("/"):
        return False
    if any(char in text for char in '\\:\x00<>"|?*'):
        return False
    for part in text.split("/"):
        if (
            part in ("", ".", "..")
            or len(part) > 255
            or part.endswith((".", " "))
            or any(ord(char) < 32 for char in part)
            or _RESERVED.fullmatch(part.split(".")[0])
        ):
            return False
    return True


# 分块计算文件摘要，避免整文件读入内存。
def _file_digest(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as reader:
        while chunk := reader.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


# 写入确定性 UTF-8 JSON 清单。
def _write_json(path, value):
    text = (
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        + "\n"
    )
    Path(path).write_text(text, encoding="utf-8", newline="\n")


# 依赖锁读取同一格式，解析失败与字段违规统一报 lock_invalid。
def read_lock(path):
    path = Path(path)
    try:
        raw = path.read_bytes()
        document = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError) as error:
        raise DependencyError("lock_invalid", str(path)) from error
    if (
        not isinstance(document, dict)
        or type(document.get("schema_version")) is not int
        or document["schema_version"] != LOCK_SCHEMA_VERSION
        or not isinstance(document.get("wheels"), list)
    ):
        raise DependencyError("lock_invalid", str(path))
    seen = set()
    for row in document["wheels"]:
        if not isinstance(row, dict):
            raise DependencyError("lock_invalid", "wheel row")
        distribution = row.get("distribution")
        version = row.get("version")
        filename = row.get("filename")
        tag = row.get("tag")
        if (
            not _lock_field(distribution)
            or not _lock_field(version)
            or not isinstance(tag, str)
            or _LOCK_TAG.fullmatch(tag) is None
        ):
            raise DependencyError("lock_invalid", "wheel identity")
        if not _wheel_filename(filename):
            raise DependencyError("lock_invalid", str(filename))
        if not isinstance(row.get("sha256"), str) or not _SHA256.fullmatch(
            row["sha256"]
        ):
            raise DependencyError("lock_invalid", str(filename))
        key = (distribution.casefold(), tag, filename.casefold())
        if key in seen:
            raise DependencyError("lock_invalid", "duplicate " + filename)
        seen.add(key)
    return document, raw


# 拆分 wheel 文件名末尾三段压缩标签。
def _wheel_tags(filename):
    if not isinstance(filename, str) or not filename.lower().endswith(".whl"):
        return None
    parts = filename[: -len(".whl")].split("-")
    if len(parts) < 5:
        return None
    return tuple(part.split(".") for part in parts[-3:])


# abi3 wheel 可用于不低于其编译版本的目标 CPython。
def _abi3_compatible(file_python, file_abi, target_python, target_abi):
    if target_python != target_abi or "abi3" not in file_abi:
        return False
    limit = _CPYTHON.fullmatch(target_python)
    if limit is None:
        return False
    ceiling = int(limit.group(1))
    for value in file_python:
        found = _CPYTHON.fullmatch(value)
        if found is not None and int(found.group(1)) <= ceiling:
            return True
    return False


# 纯 Python wheel 可满足任意 CPython 3 目标标签。
def _pure_python_compatible(file_python, file_abi, file_platform, target_python):
    if "none" not in file_abi or "any" not in file_platform:
        return False
    match = _PY3_TARGET.fullmatch(target_python)
    if match is None:
        return False
    ceiling = int(match.group(1)) if match.group(1) else None
    for value in file_python:
        if value == "py3":
            return True
        found = _PY3_MINOR.fullmatch(value) or _CPYTHON.fullmatch(value)
        if found is None:
            continue
        minor = int(found.group(1))
        if ceiling is None or minor <= ceiling:
            return True
    return False


# 平台标签按 Linux 发行版族、macOS 架构族与 Windows 精确规则匹配。
def _platform_matches(value, target):
    if value == target:
        return True
    if target.startswith("linux_"):
        arch = re.escape(target[len("linux_") :])
        pattern = r"(?:manylinux|musllinux)_\d+_\d+_" + arch
        return re.fullmatch(pattern, value) is not None
    if target.startswith("macosx_"):
        arch = target[len("macosx_") :]
        families = {
            "aarch64": ("arm64", "universal2"),
            "x86_64": ("x86_64", "universal2"),
        }.get(arch)
        if families is None:
            return False
        pattern = r"macosx_\d+_\d+_(?:" + "|".join(families) + r")"
        return re.fullmatch(pattern, value) is not None
    return False


# 判断 wheel 文件名的标签是否满足目标 payload 标签。
def wheel_matches_tag(filename, tag):
    parsed = _wheel_tags(filename)
    if parsed is None or not isinstance(tag, str):
        return False
    target = tag.split("-")
    if len(target) != 3 or not all(target):
        return False
    target_python, target_abi, target_platform = target
    file_python, file_abi, file_platform = parsed
    if _pure_python_compatible(file_python, file_abi, file_platform, target_python):
        return True
    python_ok = target_python in file_python
    abi_ok = target_abi in file_abi
    if not python_ok or not abi_ok:
        if _abi3_compatible(file_python, file_abi, target_python, target_abi):
            python_ok = abi_ok = True
    if not python_ok or not abi_ok:
        return False
    return any(_platform_matches(item, target_platform) for item in file_platform)


# 校验 wheel 归档成员路径、类型与 dist-info 布局，不解压执行。
def validate_wheel_archive(path):
    try:
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
    except (OSError, zipfile.BadZipFile) as error:
        raise DependencyError("wheel_unsafe", str(path)) from error
    seen = set()
    dist_info = {}
    for member in members:
        name = member.filename
        if name != member.orig_filename or not _member_safe(name):
            raise DependencyError("wheel_unsafe", name)
        key = name.casefold()
        if key in seen:
            raise DependencyError("wheel_unsafe", "duplicate " + name)
        seen.add(key)
        mode = member.external_attr >> 16
        if stat.S_ISLNK(mode) or stat.S_IFMT(mode) not in (
            0,
            stat.S_IFREG,
            stat.S_IFDIR,
        ):
            raise DependencyError("wheel_unsafe", "special " + name)
        if member.flag_bits & 1:
            raise DependencyError("wheel_unsafe", "encrypted " + name)
        parts = name.rstrip("/").split("/")
        if parts[0].endswith(".data") and (
            len(parts) < 2
            or parts[1] not in ("purelib", "platlib", "scripts", "headers")
        ):
            raise DependencyError("wheel_unsafe", "data scheme " + name)
        if len(parts) == 2 and parts[0].endswith(".dist-info"):
            if parts[1] in ("METADATA", "WHEEL", "RECORD"):
                dist_info.setdefault(parts[1], set()).add(parts[0])
    for required in ("METADATA", "WHEEL", "RECORD"):
        directories = dist_info.get(required, set())
        if len(directories) != 1:
            raise DependencyError("wheel_unsafe", "dist-info " + required)
    if len({next(iter(values)) for values in dist_info.values()}) != 1:
        raise DependencyError("wheel_unsafe", "dist-info mismatch")
    return None


# 显式取消检查，不把取消当作普通来源失败。
def _check_cancelled(cancelled):
    if cancelled is not None and cancelled():
        raise DependencyError("cancelled")


# 将本地文件或下载回调统一为字节块迭代。
def _chunks(source, filename, cancelled):
    if callable(source):
        stream = source(filename)
        if stream is None:
            raise DependencyError("wheel_missing", filename)
        for chunk in stream:
            _check_cancelled(cancelled)
            if not isinstance(chunk, (bytes, bytearray, memoryview)):
                raise DependencyError("wheel_missing", filename)
            yield bytes(chunk)
        return
    try:
        path = Path(source)
    except TypeError as error:
        raise DependencyError("wheel_missing", filename) from error
    if not path.is_file():
        raise DependencyError("wheel_missing", str(path))
    with path.open("rb") as reader:
        while True:
            _check_cancelled(cancelled)
            chunk = reader.read(1024 * 1024)
            if not chunk:
                break
            yield chunk


# 流式复制或下载 wheel，边算摘要并清理失败产物。
def fetch_verified(
    source, dest_dir, filename, sha256, cancelled=None, max_bytes=MAX_DOWNLOAD_BYTES
):
    if not _wheel_filename(filename):
        raise DependencyError("wheel_unsafe", str(filename))
    if not isinstance(sha256, str) or _SHA256.fullmatch(sha256) is None:
        raise DependencyError("lock_invalid", str(filename))
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    destination = dest_dir / filename
    handle, name = tempfile.mkstemp(prefix=".fetch-", suffix=".whl", dir=dest_dir)
    os.close(handle)
    temporary = Path(name)
    digest = hashlib.sha256()
    size = 0
    try:
        with temporary.open("wb") as writer:
            for chunk in _chunks(source, filename, cancelled):
                size += len(chunk)
                if size > max_bytes:
                    raise DependencyError("hash_mismatch", "size limit " + filename)
                digest.update(chunk)
                writer.write(chunk)
        if digest.hexdigest() != sha256:
            raise DependencyError("hash_mismatch", filename)
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            temporary.unlink()
    return destination


class LocalWheelSource:
    # 只复制本地目录中的 wheel，不联网也不解释内容。
    def __init__(self, directory):
        self.directory = Path(directory)

    # 复制指定 wheel 并按锁摘要校验。
    def fetch(self, filename, sha256, dest_dir, cancelled=None):
        path = self.directory / filename
        if not path.is_file():
            raise DependencyError("wheel_missing", str(path))
        return fetch_verified(path, dest_dir, filename, sha256, cancelled=cancelled)


# 按来源顺序获取一个 wheel，全部失败时报最后错误。
def _fetch_wheel(row, sources, downloads, cancelled):
    filename = row["filename"]
    expected = row["sha256"]
    errors = []
    for source in sources:
        _check_cancelled(cancelled)
        try:
            path = Path(source.fetch(filename, expected, downloads, cancelled))
        except DependencyError as error:
            if error.reason == "cancelled":
                raise
            errors.append(error)
            continue
        if not path.is_file():
            errors.append(DependencyError("wheel_missing", filename))
            continue
        if _file_digest(path) != expected:
            path.unlink(missing_ok=True)
            errors.append(DependencyError("hash_mismatch", filename))
            continue
        return path
    if not errors or all(error.reason == "wheel_missing" for error in errors):
        raise DependencyError("wheel_missing", filename)
    raise errors[-1]


# 将 wheel 的 purelib/platlib 内容解压到 site-packages，拒绝覆盖。
def _extract_wheel(path, site, owned, cancelled):
    try:
        archive = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as error:
        raise DependencyError("wheel_unsafe", str(path)) from error
    with archive:
        for member in archive.infolist():
            _check_cancelled(cancelled)
            mode = member.external_attr >> 16
            if member.is_dir() or stat.S_ISDIR(mode):
                continue
            name = member.filename
            if not _member_safe(name):
                raise DependencyError("wheel_unsafe", name)
            parts = name.split("/")
            if parts[0].endswith(".data"):
                if len(parts) >= 2 and parts[1] in ("scripts", "headers"):
                    continue
                if len(parts) < 3 or parts[1] not in ("purelib", "platlib"):
                    raise DependencyError("wheel_unsafe", name)
                parts = parts[2:]
            relative = "/".join(parts)
            key = relative.casefold()
            if not relative or key in owned:
                raise DependencyError("wheel_unsafe", "conflict " + relative)
            owned[key] = Path(path).name
            target = site.joinpath(*parts)
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as reader, target.open("xb") as writer:
                    shutil.copyfileobj(reader, writer, 1024 * 1024)
            except (OSError, zipfile.BadZipFile) as error:
                raise DependencyError("wheel_unsafe", "conflict " + relative) from error


# 从锁与来源物化目标标签的完整 payload 并原子换入。
def materialize(lock_path, tag, target_dir, sources, cancelled=None):
    lock, raw = read_lock(lock_path)
    if not isinstance(tag, str) or _LOCK_TAG.fullmatch(tag) is None:
        raise DependencyError("tag_mismatch", str(tag))
    rows = [row for row in lock["wheels"] if row["tag"] == tag]
    if not rows:
        raise DependencyError("lock_invalid", "no wheels for " + tag)
    target = Path(target_dir)
    if target.exists() or target.is_symlink():
        raise DependencyError("target_exists", str(target))
    wheel_sources = [source for source in sources if source is not None]
    lock_digest = hashlib.sha256(raw).hexdigest()
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=target.name + ".tmp-", dir=target.parent))
    downloads = Path(
        tempfile.mkdtemp(prefix=target.name + ".wheels-", dir=target.parent)
    )
    committed = False
    try:
        site = staging / "site-packages"
        site.mkdir()
        owned = {}
        for row in rows:
            _check_cancelled(cancelled)
            if not wheel_matches_tag(row["filename"], tag):
                raise DependencyError("tag_mismatch", row["filename"])
            path = _fetch_wheel(row, wheel_sources, downloads, cancelled)
            validate_wheel_archive(path)
            _check_cancelled(cancelled)
            _extract_wheel(path, site, owned, cancelled)
        (staging / "dependencies.lock").write_bytes(raw)
        _write_json(staging / "runtime.env.json", {"schema_version": 1, "dll_dirs": []})
        files = {}
        for path in sorted(staging.rglob("*")):
            _check_cancelled(cancelled)
            if path.is_symlink():
                raise DependencyError("wheel_unsafe", str(path))
            if path.is_file():
                files[path.relative_to(staging).as_posix()] = _file_digest(path)
        _write_json(
            staging / "inventory.json",
            {
                "schema_version": 1,
                "files": files,
                "provenance": {
                    "kind": "installed-wheels",
                    "release_verified": False,
                    "runtime_execution": "untested",
                    "lock_sha256": lock_digest,
                },
            },
        )
        _check_cancelled(cancelled)
        if target.exists() or target.is_symlink():
            raise DependencyError("target_exists", str(target))
        os.replace(staging, target)
        committed = True
    finally:
        shutil.rmtree(downloads, ignore_errors=True)
        if not committed:
            shutil.rmtree(staging, ignore_errors=True)
    return {"tag": tag, "lock_sha256": lock_digest, "root": target}
