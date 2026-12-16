import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import time
import tomllib
import unicodedata
import zipfile
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

MAX_ARCHIVE = 1024**3
MAX_EXTRACTED = 2 * 1024**3
MAX_MEMBERS = 100_000
ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / "packages/plugin-sdk/src/ohmymeme_plugin_sdk"
UV_LICENSES = {
    "0.12.15": (
        "d35f1f2703b4a9cefbfa7fc21164e3ca4fcab933",
        (
            (
                "MIT",
                "LICENSE-MIT",
                "860e3d7a86b84e6a7012c7a635fc64df475cebc6cce34dfeb73a5982ec58176c",
            ),
            (
                "Apache-2.0",
                "LICENSE-APACHE",
                "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4",
            ),
        ),
    ),
}


# 仅接受由维护者配置并独立锁定摘要的 HTTPS 工件地址。
def _https_url(url):
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.fragment
        or any(char.isspace() or ord(char) < 32 for char in url)
    ):
        raise ValueError(
            "worker runtime URL must be HTTPS without credentials or fragment"
        )
    return url


class _HTTPSRedirect(HTTPRedirectHandler):
    # 在发出下一次请求前拒绝协议降级。
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, _https_url(newurl))


# 下载到本次构建独占的目录，验证整个 ZIP 后才读取其中的成员。
def _download(url, expected, archive):
    digest = hashlib.sha256()
    size = 0
    deadline = time.monotonic() + 300
    opener = build_opener(_HTTPSRedirect())
    with opener.open(url, timeout=30) as response, archive.open("xb") as output:
        while chunk := response.read1(1024**2):
            size += len(chunk)
            if size > MAX_ARCHIVE or time.monotonic() > deadline:
                raise ValueError("worker runtime download exceeded size or time limit")
            digest.update(chunk)
            output.write(chunk)
    if digest.hexdigest() != expected:
        raise ValueError("worker runtime archive SHA-256 mismatch")


# ZIP 只物化普通文件和目录，拒绝跨平台路径别名与特殊文件。
def _extract(archive, destination):
    paths = {}
    explicit = set()
    with zipfile.ZipFile(archive) as package:
        members = package.infolist()
        if (
            len(members) > MAX_MEMBERS
            or sum(info.file_size for info in members) > MAX_EXTRACTED
        ):
            raise ValueError("worker runtime archive exceeds extraction limits")
        for info in members:
            directory = info.is_dir()
            name = (
                info.orig_filename.removesuffix("/")
                if directory
                else info.orig_filename
            )
            parts = name.split("/")
            if any(
                part in ("", ".", "..")
                or part.endswith((".", " "))
                or PureWindowsPath(part).is_reserved()
                or any(char in '\\:<>"|?*' or ord(char) < 32 for char in part)
                for part in parts
            ):
                raise ValueError("unsafe worker runtime archive path")
            mode = info.external_attr >> 16
            if (
                stat.S_IFMT(mode)
                not in (0, stat.S_IFDIR if directory else stat.S_IFREG)
                or info.external_attr & 0x400
            ):
                raise ValueError("special worker runtime archive member")
            key = unicodedata.normalize("NFC", name.casefold())
            if key in explicit:
                raise ValueError("duplicate worker runtime archive member")
            explicit.add(key)
            for depth in range(1, len(parts) + 1):
                prefix = "/".join(parts[:depth])
                entry = prefix, depth < len(parts) or directory
                folded = unicodedata.normalize("NFC", prefix.casefold())
                if paths.setdefault(folded, entry) != entry:
                    raise ValueError("conflicting worker runtime archive paths")
            target = destination.joinpath(*parts)
            if directory:
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with package.open(info) as source, target.open("xb") as output:
                shutil.copyfileobj(source, output)
            if os.name != "nt":
                target.chmod(0o755 if mode & 0o111 else 0o644)


# 使用项目锁中的独立发行包，不复制当前解释器或虚拟环境。
def runtime_input(target, machine):
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(machine.lower(), machine.lower())
    system, prefix = {
        "Windows": ("windows", "win"),
        "Linux": ("linux", "linux"),
        "Darwin": ("macos", "macosx"),
    }[target]
    key = {"x86_64": "x64", "aarch64": "arm64"}.get(arch)
    tools = tomllib.loads((ROOT / "mise.lock").read_text("utf-8"))["tools"]
    python, uv = tools["python"][0], tools["uv"][0]
    platform_key = f"platforms.{system}-{key}"
    row, uv_row = python.get(platform_key), uv.get(platform_key)
    if not row or not uv_row:
        raise ValueError(f"No locked worker runtime for {target} {machine}")
    version = python["version"]
    minor = ".".join(version.split(".")[:2])
    abi = "cp" + minor.replace(".", "")
    windows = target == "Windows"
    suffix = "amd64" if windows else arch
    lib = f"python/lib/python{minor}"
    return {
        "schema_version": 1,
        "omit_terminfo": not windows,
        "python_version": version,
        "target_tag": f"{abi}-{abi}-{prefix}_{suffix}",
        "executable": "python/python.exe" if windows else f"python/bin/python{minor}",
        "stdlib_paths": (
            ["python/Lib", "python/DLLs"] if windows else [lib, lib + "/lib-dynload"]
        ),
        "artifact": {
            "filename": _https_url(row["url"]).split("/")[-1],
            "sha256": row["checksum"].removeprefix("sha256:"),
        },
        "managed_environment": {
            "uv": {
                "version": uv["version"],
                "filename": "uv.exe" if windows else "uv",
                "source": {
                    "url": _https_url(uv_row["url"]),
                    "sha256": uv_row["checksum"].removeprefix("sha256:"),
                },
            }
        },
    }, row["url"]


# 已下载的输入也按锁复核，下载失败时不留下半包。
def cached_archive(url, artifact):
    cache = ROOT / "cache"
    cache.mkdir(exist_ok=True)
    path = cache / artifact["filename"]
    if path.is_file() and _sha(path) == artifact["sha256"]:
        return path
    with tempfile.TemporaryDirectory(dir=cache) as scratch:
        archive = Path(scratch) / path.name
        _download(url, artifact["sha256"], archive)
        archive.replace(path)
    return path


# 用实际输入文件生成构建器所需的摘要及许可证记录。
def _sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


# 只读取唯一的常规 uv 成员，目标文件名由平台锁决定。
def _extract_uv(archive, target):
    if target.name == "uv.exe":
        with zipfile.ZipFile(archive) as package:
            matches = [
                member
                for member in package.infolist()
                if member.orig_filename.rstrip("/").casefold() == "uv.exe"
            ]
            if len(matches) == 1:
                member = matches[0]
                mode = member.external_attr >> 16
                if (
                    member.orig_filename == "uv.exe"
                    and stat.S_IFMT(mode) in (0, stat.S_IFREG)
                    and not member.external_attr & 0x410
                    and 0 < member.file_size <= MAX_ARCHIVE
                ):
                    with package.open(member) as source, target.open("xb") as output:
                        shutil.copyfileobj(source, output)
                    return
    else:
        name = archive.name.removesuffix(".tar.gz") + "/uv"
        with tarfile.open(archive, "r:gz") as package:
            matches = [
                member
                for member in package
                if member.name.casefold() == name.casefold()
            ]
            if len(matches) == 1:
                member = matches[0]
                if (
                    member.name == name
                    and member.isfile()
                    and 0 < member.size <= MAX_ARCHIVE
                ):
                    with (
                        package.extractfile(member) as source,
                        target.open("xb") as output,
                    ):
                        shutil.copyfileobj(source, output)
                    return
    raise ValueError("uv archive must contain one regular uv executable")


# 官方 uv 二进制归档未附带许可证，从对应发行提交获取并核对原文。
def _prepare_uv(work, declaration):
    version = declaration["version"]
    if version not in UV_LICENSES:
        raise ValueError(f"No pinned license evidence for uv {version}")
    source = declaration["source"]
    archive = cached_archive(
        source["url"],
        {
            "filename": urlsplit(source["url"]).path.rsplit("/", 1)[-1],
            "sha256": source["sha256"],
        },
    )
    executable = work / declaration["filename"]
    _extract_uv(archive, executable)
    declaration["sha256"] = _sha(executable)
    commit, licenses = UV_LICENSES[version]
    declaration["licenses"] = []
    for expression, name, digest in licenses:
        url = f"https://raw.githubusercontent.com/astral-sh/uv/{commit}/{name}"
        license_path = cached_archive(
            url, {"filename": f"uv-{version}-{name}", "sha256": digest}
        )
        shutil.copyfile(license_path, work / license_path.name)
        declaration["licenses"].append(
            {
                "expression": expression,
                "path": license_path.name,
                "sha256": digest,
                "url": url,
            }
        )
    return executable


# 只在冻结 Windows 宿主时编译进程监管启动器。
def _launcher(work):
    out = work / "native"
    subprocess.run(
        ["cmake", "-S", ROOT / "packages/plugin-sdk/launcher", "-B", out, "-A", "x64"],
        check=True,
    )
    subprocess.run(["cmake", "--build", out, "--config", "Release"], check=True)
    return out / "Release/ohmymeme-runtime-launcher.exe"


# 复用插件侧唯一离线构建入口，生成完整 SDK、锁和库存。
def assemble_runtime(work, lock, url, frozen):
    artifact = lock["artifact"]
    archive = cached_archive(url, artifact)
    windows = lock["target_tag"].endswith("-win_amd64")
    license_path = work / "python-license.txt"
    member = (
        "python/LICENSE.txt" if windows else lock["stdlib_paths"][0] + "/LICENSE.txt"
    )
    with tarfile.open(archive) as package:
        with package.extractfile(member) as stream:
            license_path.write_bytes(stream.read())
    artifact["source"] = {"url": url, "sha256": artifact["sha256"]}
    artifact["licenses"] = [
        {
            "expression": "PSF-2.0",
            "path": license_path.name,
            "sha256": _sha(license_path),
        }
    ]
    destination = work / "runtime"
    manifest = work / "runtime.lock"
    command = [
        sys.executable,
        ROOT / "plugins/tools/build.py",
        "runtime",
        "--lock",
        manifest,
        "--artifact",
        archive,
        "--sdk-root",
        SDK,
        "--out",
        destination,
    ]
    uv = _prepare_uv(work, lock["managed_environment"]["uv"])
    command.extend(["--uv-input", uv])
    if windows and frozen:
        launcher = _launcher(work)
        license_path = Path(shutil.copy(ROOT / "LICENSE", work))
        digest = _sha(launcher)
        lock["launcher"] = {
            "filename": launcher.name,
            "sha256": digest,
            "source": {"url": "https://github.com/OhMyMeme/OhMyMeme", "sha256": digest},
            "licenses": [
                {
                    "expression": "GPL-3.0-only",
                    "path": license_path.name,
                    "sha256": _sha(license_path),
                }
            ],
        }
        command.extend(["--launcher-input", launcher])
    manifest.write_text(json.dumps(lock, sort_keys=True), encoding="utf-8")
    subprocess.run(command, check=True)
    return destination


# 开发缓存只替换由本任务生成的目录，保留用户手动准备的运行时。
def prepare_source_runtime():
    custom = ROOT / "src/worker-runtime"
    if custom.exists():
        if not (custom / "runtime.json").is_file():
            raise ValueError(f"Incomplete custom runtime in {custom}")
        return custom
    root = ROOT / "cache/worker-runtime"
    previous = None
    if root.exists():
        if root.is_symlink() or root.is_junction():
            raise ValueError(f"Linked development runtime cache {root}")
        try:
            previous = json.loads((root / "runtime.lock").read_text("utf-8"))
        except (FileNotFoundError, ValueError):
            previous = None
    lock, url = runtime_input(platform.system(), platform.machine())
    lock["development_sdk"] = {
        file.relative_to(SDK).as_posix(): _sha(file)
        for file in SDK.rglob("*")
        if file.is_file() and "__pycache__" not in file.parts and file.suffix != ".pyc"
    }
    if (
        isinstance(previous, dict)
        and all(
            previous.get(k) == v
            for k, v in lock.items()
            if k not in {"artifact", "managed_environment"}
        )
        and isinstance(previous.get("artifact"), dict)
        and previous["artifact"].get("sha256") == lock["artifact"]["sha256"]
        and _cached_uv_matches(previous, lock)
        and _cache_matches(root)
    ):
        return root
    (ROOT / "cache").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "cache") as scratch:
        work = Path(scratch)
        result = assemble_runtime(work, lock, url, False)
        if not _cache_matches(result):
            raise ValueError("Incomplete development worker runtime")
        backup = work / "previous"
        if root.exists():
            root.rename(backup)
        try:
            result.rename(root)
        except OSError:
            if backup.exists():
                backup.rename(root)
            raise
    return root


# 已组装的锁附有 uv 二进制和许可证摘要，按原始发行输入比较代次。
def _cached_uv_matches(previous, lock):
    try:
        actual = previous["managed_environment"]["uv"]
        expected = lock["managed_environment"]["uv"]
        return all(actual.get(key) == value for key, value in expected.items())
    except (AttributeError, KeyError, TypeError):
        return False


# 遍历实际目录比对库存，缺文件、额外文件及损坏的缓存均需重建。
def _cache_matches(root):
    try:
        inventory = json.loads((root / "inventory.json").read_text("utf-8"))["files"]
        if (
            not isinstance(inventory, dict)
            or not {"runtime.json", "runtime.lock"} <= inventory.keys()
        ):
            return False
        actual = {}
        for path in root.rglob("*"):
            if path.is_symlink() or path.is_junction():
                return False
            if path.is_file() and path != root / "inventory.json":
                actual[path.relative_to(root).as_posix()] = _sha(path)
        return actual == inventory
    except (OSError, ValueError, TypeError, KeyError):
        return False


# CI 显式输入优先，未配置时在独立临时目录构建当前平台的运行时。
@contextmanager
def configured_runtime(local_path, *, automatic=False):
    url = os.environ.get("OHMYMEME_WORKER_RUNTIME_URL", "")
    digest = os.environ.get("OHMYMEME_WORKER_RUNTIME_SHA256", "")
    if not (url or digest):
        if automatic and local_path is None:
            lock, url = runtime_input(platform.system(), platform.machine())
            with tempfile.TemporaryDirectory(prefix="omm-") as scratch:
                yield assemble_runtime(Path(scratch).resolve(), lock, url, True)
        else:
            yield local_path
        return
    if (
        local_path is not None
        or not url
        or not re.fullmatch(r"[0-9a-fA-F]{64}", digest)
    ):
        raise ValueError(
            "configure both worker runtime URL and SHA-256, or use --worker-runtime"
        )
    url = _https_url(url)
    with tempfile.TemporaryDirectory(prefix="ohmymeme-runtime-") as temp:
        archive = Path(temp).resolve() / "runtime.zip"
        destination = archive.parent / "runtime"
        _download(url, digest.lower(), archive)
        _extract(archive, destination)
        yield destination


# 校验声明与当前冻结解释器的目标一致，避免同 OS 的错误架构混入安装包。
def validate_build_runtime(source, target, arch):
    from ohmymeme_plugin_sdk.runtime_bundle import validate_runtime_bundle

    root = validate_runtime_bundle(source, target)
    aliases = {"amd64": "x86_64", "arm64": "aarch64", "i386": "x86", "i686": "x86"}
    machine = (
        sysconfig.get_platform().removeprefix("win-")
        if target == "Windows"
        else platform.machine().lower()
    )
    machine = "x86" if machine == "win32" else aliases.get(machine, machine)
    expected = {
        "Windows": {"x86_64": "win_amd64", "aarch64": "win_arm64", "x86": "win32"},
        "Linux": {"x86_64": "linux_x86_64", "aarch64": "linux_aarch64"},
        "Darwin": {"x86_64": "macosx_x86_64", "aarch64": "macosx_aarch64"},
    }[target].get(machine)
    document = json.loads((root / "runtime.json").read_text("utf-8"))
    if int(document["python_version"].split(".")[1]) < 12:
        raise ValueError("worker runtime requires CPython 3.12 or newer")
    if (
        target != platform.system()
        or expected != document["target_tag"].split("-", 2)[2]
        or (arch is not None and aliases.get(arch, arch) != machine)
    ):
        raise ValueError("worker runtime target architecture mismatch")
    if (
        target != "Windows"
        and not (root / document["executable"]).stat().st_mode & stat.S_IXUSR
    ):
        raise ValueError("worker runtime interpreter must be executable")
    if target != "Windows" and (managed := document.get("managed_environment")):
        if not (root / managed["uv"]).stat().st_mode & stat.S_IXUSR:
            raise ValueError("worker runtime uv must be executable")
    return root


if __name__ == "__main__":
    prepare_source_runtime()
