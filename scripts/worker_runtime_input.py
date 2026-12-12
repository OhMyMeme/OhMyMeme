import hashlib
import json
import os
import platform
import re
import shutil
import stat
import sysconfig
import tempfile
import time
import unicodedata
import zipfile
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

MAX_ARCHIVE = 1024**3
MAX_EXTRACTED = 2 * 1024**3
MAX_MEMBERS = 100_000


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


# CI 变量只传给宿主冻结步骤，清理在校验、冻结或打包失败时同样执行。
@contextmanager
def configured_runtime(local_path):
    url = os.environ.get("OHMYMEME_WORKER_RUNTIME_URL", "")
    digest = os.environ.get("OHMYMEME_WORKER_RUNTIME_SHA256", "")
    if not (url or digest):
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
    return root
