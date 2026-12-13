import hashlib
import json
import re
import shutil
from pathlib import Path, PurePosixPath

from packaging.licenses import canonicalize_license_expression
from packaging.tags import Tag, compatible_tags, cpython_tags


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
    reserved.update(
        f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10)
    )
    require(
        not any(part in ("", ".", "..") for part in parts)
        and not any(char in name for char in '\\:\x00<>"|?*')
        and not any(
            part.endswith((".", " "))
            or any(ord(c) < 32 for c in part)
            or part.split(".")[0].upper() in reserved
            for part in parts
        )
        and not PurePosixPath(name).is_absolute(),
        "unsafe path",
    )
    path = root.joinpath(*parts)
    require(path.resolve().is_relative_to(root.resolve()), "path escaped input")
    require(not any(p.is_symlink() for p in [path, *path.parents]), "symlink input")
    return path


# 显式支持有限的 CPython 目标，不从构建机推断 marker 环境。
def target_environment(lock, *, payload=False):
    version = lock.get("python_version", "")
    require(
        isinstance(version, str) and re.fullmatch(r"3\.(12|13|14)\.\d+", version),
        "explicit supported Python patch version required",
    )
    major, minor, _patch = map(int, version.split("."))
    interpreter = f"cp{major}{minor}"
    tag = lock.get("target_tag", "")
    if payload and tag == "py3-none-any":
        require(
            lock.get("wheel_platforms", ["any"]) == ["any"]
            and not lock.get("dll_dirs"),
            "portable payload cannot select native platforms",
        )
        return {
            "python_version": f"{major}.{minor}",
            "python_full_version": version,
            "extra": "",
        }, {Tag("py3", "none", "any")}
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
    platform = tag[len(prefix) :]
    require(platform in platforms, "unknown target platform")
    os_name, sys_platform, system, machine = platforms[platform]
    env = {
        "implementation_name": "cpython",
        "implementation_version": version,
        "os_name": os_name,
        "sys_platform": sys_platform,
        "platform_system": system,
        "platform_machine": machine,
        "platform_python_implementation": "CPython",
        "python_version": f"{major}.{minor}",
        "python_full_version": version,
        "extra": "",
    }
    wheel_platforms = lock.get("wheel_platforms", [platform])
    require(
        isinstance(wheel_platforms, list) and bool(wheel_platforms),
        "wheel platforms required",
    )
    for value in wheel_platforms:
        require(isinstance(value, str), "invalid wheel platform")
        compatible = value == platform
        if platform.startswith("linux_"):
            arch = platform[len("linux_") :]
            compatible |= bool(
                re.fullmatch(r"(manylinux|musllinux)_\d+_\d+_" + arch, value)
            )
        elif platform.startswith("macosx_"):
            arch = "arm64" if platform.endswith("aarch64") else "x86_64"
            compatible |= bool(
                re.fullmatch(r"macosx_\d+_\d+_(" + arch + r"|universal2)", value)
            )
        require(compatible, "wheel platform contradicts target")
    tags = set(cpython_tags((major, minor), platforms=wheel_platforms))
    tags.update(compatible_tags((major, minor), interpreter, wheel_platforms))
    return env, tags


# 每份输入均需来源和真实的本地许可证材料，URL 只记录而不访问。
def evidence(root, row):
    source = row.get("source")
    require(
        isinstance(source, dict)
        and isinstance(source.get("url"), str)
        and bool(source["url"].strip()),
        "source provenance missing",
    )
    require(
        bool(re.fullmatch(r"[0-9a-f]{64}", str(source.get("sha256", "")))),
        "source digest missing",
    )
    licenses = row.get("licenses")
    require(isinstance(licenses, list) and bool(licenses), "license evidence missing")
    for item in licenses:
        require(isinstance(item, dict), "invalid license evidence")
        expression = item.get("expression", "")
        require(
            isinstance(expression, str)
            and bool(expression.strip())
            and expression not in ("NOASSERTION", "UNKNOWN"),
            "license unresolved",
        )
        canonicalize_license_expression(expression)
        path = inside(root, item.get("path"))
        require(
            path.is_file() and bool(path.read_bytes().strip()), "license file missing"
        )
        require(digest(path) == item.get("sha256"), "license digest mismatch")


# 读取构建锁且保留精确字节用于描述符摘要。
def read_build_lock(path, *, payload=False):
    path = Path(path).resolve(strict=True)
    raw = path.read_bytes()
    lock = json.loads(raw.decode("utf-8"))
    require(
        isinstance(lock, dict) and lock.get("schema_version") == 1,
        "invalid lock schema",
    )
    target_environment(lock, payload=payload)
    return path, lock, raw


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
    rows = (
        [lock["artifact"]] if "artifact" in lock else [lock["plugin"], *lock["wheels"]]
    )
    if "launcher" in lock:
        rows.append(lock["launcher"])
    if "artifact" in lock and "managed_environment" in lock:
        rows.append(lock["managed_environment"]["uv"])
    for row in rows:
        for item in row["licenses"]:
            path = inside(target / "licenses", item["path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(inside(source, item["path"]), path)
            require(digest(path) == item["sha256"], "license changed during build")
