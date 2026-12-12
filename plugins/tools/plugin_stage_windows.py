import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import venv
import zipfile
from email.parser import BytesParser
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import inventory as plugin_catalog  # noqa: E402
from packaging.markers import default_environment  # noqa: E402
from packaging.requirements import Requirement  # noqa: E402
from packaging.specifiers import SpecifierSet  # noqa: E402
from packaging.utils import (  # noqa: E402
    InvalidWheelFilename,
    canonicalize_name,
    parse_wheel_filename,
)
from payload import package as package_builder  # noqa: E402
from payload import runtime as runtime_builder  # noqa: E402
from payload import wheels as wheels_builder  # noqa: E402
from payload.common import read_build_lock  # noqa: E402
from payload.wheels import (  # noqa: E402
    DependencyError,
    read_dependency_lock,
    validate_wheel_archive,
    wheel_matches_tag,
)

# 开发期本机组装工具：产物只落在 stage，不是发布证据。
REPOSITORY = SCRIPT_DIR.parents[1]
DEFAULT_STAGE = Path(os.environ.get("TEMP", str(Path.home()))) / "opencode" / "w-stage"
DEFAULT_INDEX = "https://pypi.tuna.tsinghua.edu.cn/simple"
WINDOWS_TAG = "cp312-cp312-win_amd64"
PYTHON_VERSION = "3.12"
PYTHON_ABI = "cp312"
WINDOWS_PLATFORM = "win_amd64"
SDK_DISTRIBUTION = "ohmymeme-plugin-sdk"
SDK_ROOT = REPOSITORY / "packages" / "plugin-sdk" / "src" / "ohmymeme_plugin_sdk"
REPOSITORY_URL = "https://github.com/OhMyMeme/OhMyMeme"
DEFAULT_TIMEOUT = 1800
LAUNCHER_NAME = "ohmymeme-runtime-launcher.exe"


# 所有失败的 reason 都是稳定短码，CLI 与测试不依赖底层异常文本。
class StageError(ValueError):
    # 保留短码与可读消息。
    def __init__(self, reason, message=""):
        super().__init__(reason + (": " + message if message else ""))
        self.reason = reason
        self.message = message


# 对实际文件字节计算摘要。
def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# 写入确定性的 UTF-8 JSON 清单。
def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


# 子进程不继承宿主的 Python 搜索路径、venv 与 pip 配置。
def isolated_environment():
    environment = dict(os.environ)
    for name in list(environment):
        if name in (
            "PYTHONPATH",
            "PYTHONHOME",
            "VIRTUAL_ENV",
            "NODE_PATH",
            "NODE_OPTIONS",
            "PYTEST_ADDOPTS",
            "PYTEST_PLUGINS",
        ) or name.startswith("PIP_"):
            environment.pop(name, None)
    environment["PYTHONNOUSERSITE"] = "1"
    environment["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    return environment


# 截取输出尾部，避免错误消息无限增长。
def _tail(stdout, stderr, limit=4000):
    text = ((stdout or "") + (stderr or "")).strip()
    return text[-limit:]


# 统一执行外部命令，超时与非零退出都转成 StageError。
def run(
    command,
    cwd=None,
    timeout=DEFAULT_TIMEOUT,
    reason="download_failed",
    environment=None,
):
    env = isolated_environment()
    if environment:
        env.update(environment)
    try:
        completed = subprocess.run(
            command,
            cwd=None if cwd is None else str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise StageError(reason, str(error)) from error
    if completed.returncode != 0:
        raise StageError(reason, _tail(completed.stdout, completed.stderr))
    return completed.stdout


# stage 必须是仓库之外的独立目录，默认在临时目录下。
def resolve_stage(value):
    stage = Path(value).resolve()
    if stage == REPOSITORY or stage.is_relative_to(REPOSITORY):
        raise StageError("stage_inside_repo", str(stage))
    return stage


# 只允许删除 stage 内的子目录，绝不删除 stage 本体或仓库内容。
def clear_directory(path, stage):
    path = Path(path).resolve()
    stage = Path(stage).resolve()
    if path == stage or not path.is_relative_to(stage):
        raise StageError("stage_conflict", str(path))
    if path.exists():
        shutil.rmtree(path)


# 插件参数可以是仓库内路径，也可以是插件 id。
def plugin_directory(value):
    candidate = Path(value)
    if candidate.is_dir():
        return candidate.resolve()
    candidate = REPOSITORY / "plugins" / str(value)
    if candidate.is_dir():
        return candidate.resolve()
    raise StageError("lock_invalid", "plugin directory missing: " + str(value))


# 读取描述符原始 JSON，不导入插件代码。
def plugin_document(plugin):
    path = Path(plugin) / "plugin.json"
    try:
        document = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError) as error:
        raise StageError("lock_invalid", str(error)) from error
    if not isinstance(document, dict):
        raise StageError("lock_invalid", "invalid plugin.json")
    return document


# 目标标签优先取描述符声明的 Windows 标签，纯 Python 插件保持 py3-none-any。
def plugin_tag(document):
    rows = document.get("runtime", {}).get("payloads", [])
    tags = [row.get("tag") for row in rows if isinstance(row, dict)]
    for tag in tags:
        if isinstance(tag, str) and tag.endswith("-win_amd64"):
            return tag
    if "py3-none-any" in tags:
        return "py3-none-any"
    raise StageError("lock_invalid", "descriptor declares no Windows payload tag")


# 读取插件依赖并去掉由 runtime 提供的 SDK。
def plugin_requirements(plugin):
    try:
        project = tomllib.loads((Path(plugin) / "pyproject.toml").read_text("utf-8"))
    except (OSError, ValueError) as error:
        raise StageError("lock_invalid", str(error)) from error
    dependencies = project.get("project", {}).get("dependencies")
    if not isinstance(dependencies, list):
        raise StageError("lock_invalid", "project.dependencies missing")
    requirements = []
    for value in dependencies:
        try:
            requirement = Requirement(value)
        except (TypeError, ValueError) as error:
            raise StageError("lock_invalid", str(error)) from error
        if canonicalize_name(requirement.name) != SDK_DISTRIBUTION:
            requirements.append(value)
    return requirements


# 只允许下载 wheel 的目标平台参数，避免误取源码或宿主平台产物。
def binary_flags(index):
    return [
        "--only-binary=:all:",
        "--python-version",
        PYTHON_VERSION,
        "--implementation",
        "cp",
        "--abi",
        PYTHON_ABI,
        "--platform",
        WINDOWS_PLATFORM,
        "--no-cache-dir",
        "--disable-pip-version-check",
        "--no-input",
        "-i",
        index,
    ]


# pip 调用一律走当前解释器，便于测试整体替换 run。
def pip_command(*arguments):
    return [sys.executable, "-m", "pip", *arguments]


# 下载依赖闭包到指定 wheelhouse。
def download_command(destination, requirements, index, extra=()):
    return pip_command(
        "download",
        "--dest",
        str(destination),
        *binary_flags(index),
        *extra,
        *requirements,
    )


# 只探测一个顶层依赖是否有匹配 wheel。
def probe_command(destination, requirement, index):
    return pip_command(
        "download",
        "--dest",
        str(destination),
        "--no-deps",
        *binary_flags(index),
        requirement,
    )


# 下载单个顶层依赖的源码包。
def sdist_download_command(destination, requirement, index):
    return pip_command(
        "download",
        "--dest",
        str(destination),
        "--no-deps",
        "--no-binary=:all:",
        "--no-cache-dir",
        "--disable-pip-version-check",
        "--no-input",
        "-i",
        index,
        requirement,
    )


# 从插件源码目录构建插件自身 wheel。
def plugin_wheel_command(plugin, wheelhouse, index):
    return pip_command(
        "wheel",
        "--no-deps",
        "--no-cache-dir",
        "--disable-pip-version-check",
        "--no-input",
        "--wheel-dir",
        str(wheelhouse),
        "-i",
        index,
        str(plugin),
    )


class CmdLine(str):
    pass


# 经 cmd 先加载 MSVC 环境再执行命令；整条命令直传字符串，避免二次转义。
def cmd_call(vcvars, arguments):
    inner = (
        'call "'
        + str(vcvars)
        + '" >nul && '
        + " ".join('"' + part + '"' for part in arguments)
    )
    return CmdLine('cmd /s /c "' + inner + '"')


# 重试下载时附加本地 wheelhouse，让 sdist 构建出的 wheel 参与解析。
def _download_with_links(destination, requirements, index, links):
    return download_command(
        destination, requirements, index, extra=("--find-links", str(links))
    )


# 查找 sdist 回退下载的源码归档，只按顶层依赖名称匹配。
def find_sdist(directory, requirement):
    name = canonicalize_name(Requirement(requirement).name)
    forms = (name, name.replace("-", "_"))
    candidates = []
    for path in Path(directory).iterdir():
        if not path.is_file():
            continue
        if not (path.suffix.lower() == ".zip" or path.name.endswith(".tar.gz")):
            continue
        base = path.name.lower()
        if any(base.startswith(form + "-") for form in forms):
            candidates.append(path)
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_mtime)


# 定位 MSVC 环境脚本，显式路径优先，最后用 vswhere 查询。
def find_vcvars(run=run):
    override = os.environ.get("OHMYMEME_VCVARS64")
    if override:
        path = Path(override)
        if path.is_file():
            return path
    program_files = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    candidates = [
        Path(program_files)
        / "Microsoft Visual Studio/2022/BuildTools/VC/Auxiliary/Build/vcvars64.bat",
        Path(program_files)
        / "Microsoft Visual Studio/2022/Community/VC/Auxiliary/Build/vcvars64.bat",
    ]
    for path in candidates:
        if path.is_file():
            return path
    vswhere = Path(program_files) / "Microsoft Visual Studio/Installer/vswhere.exe"
    if vswhere.is_file():
        output = run(
            [
                str(vswhere),
                "-latest",
                "-products",
                "*",
                "-requires",
                "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                "-property",
                "installationPath",
            ],
            timeout=120,
            reason="toolchain_missing",
        )
        for line in output.splitlines():
            path = Path(line.strip()) / "VC/Auxiliary/Build/vcvars64.bat"
            if path.is_file():
                return path
    raise StageError("toolchain_missing", "vcvars64.bat not found")


# 下载 sdist 后用 MSVC 环境构建 cp312 win_amd64 wheel。
def build_from_sdist(sdists, wheelhouse, requirement, run=run, index=DEFAULT_INDEX):
    run(
        sdist_download_command(sdists, requirement, index),
        timeout=DEFAULT_TIMEOUT,
        reason="download_failed",
    )
    archive = find_sdist(sdists, requirement)
    if archive is None:
        raise StageError("download_failed", "sdist missing: " + requirement)
    compiler = find_vcvars(run)
    command = cmd_call(
        compiler,
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--no-deps",
            "--no-binary=:all:",
            "--wheel-dir",
            str(wheelhouse),
            "--no-cache-dir",
            "--disable-pip-version-check",
            "-i",
            index,
            str(archive),
        ],
    )
    run(command, timeout=DEFAULT_TIMEOUT, reason="build_failed")


# 仅当批量下载出现 No matching distribution 时对失败顶层依赖做 sdist 回退。
def sdist_fallback(stage, plugin_id, wheelhouse, requirements, run, index):
    probe = stage / "probe" / plugin_id
    clear_directory(probe, stage)
    sdists = stage / "sdists" / plugin_id
    clear_directory(sdists, stage)
    sdists.mkdir(parents=True, exist_ok=True)
    for requirement in requirements:
        try:
            run(
                probe_command(probe, requirement, index),
                timeout=DEFAULT_TIMEOUT,
                reason="download_failed",
            )
        except StageError as error:
            if "no matching distribution" not in str(error).lower():
                raise
            build_from_sdist(sdists, wheelhouse, requirement, run, index)


# 把 wheelhouse 内匹配目标标签的 wheel 写成锁条目，SDK 不进入锁。
def dependency_rows(wheelhouse, tag):
    rows = []
    for path in sorted(Path(wheelhouse).glob("*.whl")):
        if not wheel_matches_tag(path.name, tag):
            continue
        try:
            name, version, _build, _tags = parse_wheel_filename(path.name)
        except InvalidWheelFilename as error:
            raise StageError("lock_invalid", str(error)) from error
        if canonicalize_name(name) == SDK_DISTRIBUTION:
            continue
        rows.append(
            {
                "distribution": name,
                "version": str(version),
                "filename": path.name,
                "sha256": digest(path),
                "tag": tag,
            }
        )
    return rows


# 为单插件下载依赖闭包、构建自身 wheel 并写出依赖锁。
def stage_lock(stage, plugin, run=run, index=DEFAULT_INDEX):
    plugin = plugin_directory(plugin)
    document = plugin_document(plugin)
    tag = plugin_tag(document)
    requirements = plugin_requirements(plugin)
    wheelhouse = stage / "wheels" / document["id"]
    clear_directory(wheelhouse, stage)
    wheelhouse.mkdir(parents=True)
    if requirements:
        command = download_command(wheelhouse, requirements, index)
        try:
            run(command, timeout=DEFAULT_TIMEOUT, reason="download_failed")
        except StageError as error:
            if "no matching distribution" not in str(error).lower():
                raise
            sdist_fallback(stage, document["id"], wheelhouse, requirements, run, index)
            run(
                _download_with_links(wheelhouse, requirements, index, wheelhouse),
                timeout=DEFAULT_TIMEOUT,
                reason="download_failed",
            )
    run(
        plugin_wheel_command(plugin, wheelhouse, index),
        timeout=DEFAULT_TIMEOUT,
        reason="build_failed",
    )
    rows = dependency_rows(wheelhouse, tag)
    if not rows:
        raise StageError("lock_invalid", "no wheels match " + tag)
    lock_path = stage / "locks" / (document["id"] + ".lock.json")
    write_json(lock_path, {"schema_version": 1, "wheels": rows})
    try:
        read_dependency_lock(lock_path)
    except DependencyError as error:
        raise StageError(error.reason, error.message) from error
    size = sum((wheelhouse / row["filename"]).stat().st_size for row in rows)
    return {
        "id": document["id"],
        "tag": tag,
        "wheels": len(rows),
        "bytes": size,
        "lock": str(lock_path),
    }


# 在构建阶段展开已锁定的完整 wheel 集合，不把物化工作交给宿主安装器。
def materialize_payload(lock_path, wheelhouse, target, destination, python_version):
    lock, raw = read_dependency_lock(lock_path)
    destination = Path(destination)
    if destination.exists():
        raise StageError("stage_conflict", str(destination))
    paths = []
    metadata = {}
    ownership = {}
    for row in lock["wheels"]:
        path = wheelhouse / row["filename"]
        if not path.is_file():
            raise StageError("wheel_missing", row["filename"])
        if digest(path) != row["sha256"]:
            raise StageError("hash_mismatch", row["filename"])
        if not wheel_matches_tag(path.name, target):
            raise StageError("tag_mismatch", row["filename"])
        validate_wheel_archive(path)
        wheels_builder.claim_wheel_paths(
            ownership,
            wheels_builder.wheel_target_paths(path, row["distribution"]),
            row["distribution"],
        )
        with zipfile.ZipFile(path) as archive:
            names = [
                name
                for name in archive.namelist()
                if name.endswith(".dist-info/METADATA")
            ]
            message = BytesParser().parsebytes(archive.read(names[0]))
        identity = canonicalize_name(message.get("Name", ""))
        if (
            identity != canonicalize_name(row["distribution"])
            or message.get("Version") != row["version"]
            or identity in metadata
        ):
            raise StageError("lock_invalid", "wheel metadata identity")
        metadata[identity] = message
        paths.append(path)
    if not paths:
        raise StageError("lock_invalid", "empty wheel closure")
    environment = default_environment()
    environment.update(
        {
            "os_name": "nt",
            "sys_platform": "win32",
            "platform_system": "Windows",
            "platform_machine": "AMD64",
            "python_version": PYTHON_VERSION,
            "python_full_version": python_version,
        }
    )
    sdk_version = tomllib.loads(
        (SDK_ROOT.parents[1] / "pyproject.toml").read_text("utf-8")
    )["project"]["version"]
    extras = {name: {""} for name in metadata}
    changed = True
    while changed:
        changed = False
        for identity, message in metadata.items():
            if environment["python_full_version"] not in SpecifierSet(
                message.get("Requires-Python", "")
            ):
                raise StageError("tag_mismatch", "Requires-Python " + identity)
            for value in message.get_all("Requires-Dist", []):
                requirement = Requirement(value)
                if requirement.marker and not any(
                    requirement.marker.evaluate({**environment, "extra": extra})
                    for extra in tuple(extras[identity])
                ):
                    continue
                name = canonicalize_name(requirement.name)
                version = (
                    sdk_version
                    if name == SDK_DISTRIBUTION
                    else (metadata[name].get("Version") if name in metadata else None)
                )
                if (
                    requirement.url
                    or version is None
                    or version not in requirement.specifier
                ):
                    raise StageError("lock_invalid", "incomplete wheel closure " + name)
                if name in extras:
                    previous = len(extras[name])
                    extras[name].update(requirement.extras)
                    changed |= len(extras[name]) != previous
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        temporary = Path(temporary)
        verified = temporary / "wheels"
        verified.mkdir()
        inputs = []
        for path, row in zip(paths, lock["wheels"]):
            copied = verified / path.name
            shutil.copyfile(path, copied)
            if digest(copied) != row["sha256"]:
                raise StageError("hash_mismatch", path.name)
            inputs.append(str(copied))
        installer = temporary / "installer"
        venv.EnvBuilder(with_pip=True).create(installer)
        python = installer / (
            "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
        )
        payload = temporary / "payload"
        site = payload / "site-packages"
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
                PYTHON_VERSION,
                "--implementation",
                "cp",
                "--abi",
                PYTHON_ABI,
                "--platform",
                WINDOWS_PLATFORM,
                "--target",
                str(site),
                *inputs,
            ],
            reason="build_failed",
        )
        wheels_builder.strip_build_paths(site, python)
        forbidden = (
            "ohmymeme",
            "ohmymeme.py",
            "ohmymeme_plugin_sdk",
            "ohmymeme_plugin_sdk.py",
        )
        if any((site / name).exists() for name in forbidden):
            raise StageError("lock_invalid", "host/SDK payload forbidden")
        if any(path.suffix in (".pth", ".egg-link") for path in site.rglob("*")):
            raise StageError("lock_invalid", "site injection forbidden")
        (payload / "dependencies.lock").write_bytes(raw)
        write_json(payload / "runtime.env.json", {"schema_version": 1, "dll_dirs": []})
        write_json(
            payload / "inventory.json",
            {
                "schema_version": 1,
                "files": {
                    path.relative_to(payload).as_posix(): digest(path)
                    for path in sorted(payload.rglob("*"))
                    if path.is_file()
                },
                "provenance": {
                    "kind": "locked-offline-wheels",
                    "release_verified": False,
                },
            },
        )
        os.replace(payload, destination)
    return len(paths), sum(path.stat().st_size for path in paths)


# 复制声明资产并附带完整平台 payload，SDK3 安装阶段只校验和换入。
def stage_package(stage, plugin, packer=package_builder):
    plugin = plugin_directory(plugin)
    try:
        document = copy.deepcopy(packer.load_descriptor(plugin)["raw_document"])
    except (OSError, ValueError, KeyError) as error:
        raise StageError("package_failed", str(error)) from error
    plugin_id = document["id"]
    tag = plugin_tag(document)
    lock_path = stage / "locks" / (plugin_id + ".lock.json")
    if not lock_path.is_file():
        raise StageError("lock_invalid", "dependency lock missing: " + str(lock_path))
    try:
        lock, _raw = read_dependency_lock(lock_path)
    except DependencyError as error:
        raise StageError(error.reason, error.message) from error
    wheelhouse = stage / "wheels" / plugin_id
    if not wheelhouse.is_dir():
        raise StageError("lock_invalid", "wheelhouse missing: " + str(wheelhouse))
    try:
        files = packer.declared_files(plugin, document)
    except (OSError, ValueError, KeyError) as error:
        raise StageError("package_failed", str(error)) from error
    root = stage / "pkg" / plugin_id
    clear_directory(root, stage)
    for name, source in files.items():
        target = root.joinpath(*name.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    document["runtime"].pop("dependencies", None)
    selected = next(row for row in document["runtime"]["payloads"] if row["tag"] == tag)
    selected["lock_sha256"] = digest(lock_path)
    write_json(root / "plugin.json", document)
    payload = stage / "payloads" / plugin_id / tag
    clear_directory(payload, stage)
    runtime_lock = stage / "runtime.lock.json"
    if not runtime_lock.is_file():
        raise StageError("lock_invalid", "explicit runtime.lock.json required")
    runtime = json.loads(runtime_lock.read_text("utf-8"))
    python_version = runtime.get("python_version", "")
    if (
        runtime.get("target_tag") != WINDOWS_TAG
        or re.fullmatch(r"3\.12\.\d+", python_version) is None
    ):
        raise StageError("tag_mismatch", "runtime target")
    copied, size = materialize_payload(
        lock_path, wheelhouse, tag, payload, python_version
    )
    try:
        report = packer.pack_extension(root, payload, tag, stage / "zips")
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise StageError("package_failed", str(error)) from error
    return {
        "id": plugin_id,
        "tag": tag,
        "wheels": copied,
        "bytes": size,
        "zip": report["path"],
        "sha256": report["sha256"],
    }


# 从 embeddable zip 中提取 PSF 许可文本，不在本机猜测许可。
def artifact_license(artifact):
    try:
        with zipfile.ZipFile(artifact) as archive:
            names = [n for n in archive.namelist() if n.upper() == "LICENSE.TXT"]
            if not names:
                names = [
                    name
                    for name in archive.namelist()
                    if "/" not in name and name.lower().startswith("license")
                ]
            if not names:
                raise StageError("download_failed", "runtime artifact LICENSE missing")
            return archive.read(sorted(names)[0])
    except (OSError, zipfile.BadZipFile) as error:
        raise StageError("download_failed", str(error)) from error


# 显式 artifact 生成 runtime 锁并调用 runtime 构建器。
def stage_runtime(
    stage, artifact, sdk_root=None, launcher=None, force=False, build=None
):
    try:
        artifact = Path(artifact).resolve(strict=True)
    except OSError as error:
        raise StageError("download_failed", str(error)) from error
    if not artifact.is_file():
        raise StageError("download_failed", "runtime artifact missing")
    match = re.fullmatch(r"python-(\d+\.\d+\.\d+)-embed-amd64\.zip", artifact.name)
    if match is None:
        raise StageError(
            "download_failed",
            "expected python-<patch>-embed-amd64.zip: " + artifact.name,
        )
    version = match.group(1)
    if not version.startswith(PYTHON_VERSION + "."):
        raise StageError(
            "download_failed", "only CPython " + PYTHON_VERSION + " supported"
        )
    sdk = Path(sdk_root) if sdk_root else SDK_ROOT
    try:
        sdk = sdk.resolve(strict=True)
    except OSError as error:
        raise StageError("build_failed", str(error)) from error
    if not (sdk / "bootstrap.py").is_file():
        raise StageError("build_failed", "SDK bootstrap.py missing")
    target = stage / "runtime"
    if target.exists() and not force:
        raise StageError("stage_conflict", "runtime exists; use --force")
    if force:
        clear_directory(target, stage)
    artifact_sha = digest(artifact)
    license_name = artifact.stem + "-LICENSE.txt"
    (stage / license_name).write_bytes(artifact_license(artifact))
    major, minor, _patch = version.split(".")
    lock = {
        "schema_version": 1,
        "python_version": version,
        "target_tag": WINDOWS_TAG,
        "executable": "python.exe",
        "stdlib_paths": ["python" + major + minor + ".zip"],
        "artifact": {
            "filename": artifact.name,
            "sha256": artifact_sha,
            "source": {
                "url": "https://www.python.org/ftp/python/"
                + version
                + "/"
                + artifact.name,
                "sha256": artifact_sha,
            },
            "licenses": [
                {
                    "expression": "PSF-2.0",
                    "path": license_name,
                    "sha256": digest(stage / license_name),
                }
            ],
        },
    }
    launcher_path = None
    if launcher is not None:
        try:
            launcher_path = Path(launcher).resolve(strict=True)
        except OSError as error:
            raise StageError("build_failed", str(error)) from error
        if not launcher_path.is_file():
            raise StageError("build_failed", "launcher executable missing")
        launcher_sha = digest(launcher_path)
        launcher_license = "ohmymeme-runtime-launcher-LICENSE.txt"
        (stage / launcher_license).write_bytes((REPOSITORY / "LICENSE").read_bytes())
        lock["launcher"] = {
            "filename": launcher_path.name,
            "sha256": launcher_sha,
            "source": {"url": REPOSITORY_URL, "sha256": launcher_sha},
            "licenses": [
                {
                    "expression": "GPL-3.0-only",
                    "path": launcher_license,
                    "sha256": digest(stage / launcher_license),
                }
            ],
        }
    lock_path = stage / "runtime.lock.json"
    write_json(lock_path, lock)
    try:
        read_build_lock(lock_path)
    except ValueError as error:
        raise StageError("lock_invalid", str(error)) from error
    builder = build or runtime_builder.build_runtime
    try:
        document = builder(lock_path, artifact, sdk, target, launcher_path)
    except (OSError, ValueError) as error:
        raise StageError("build_failed", str(error)) from error
    return {
        "runtime": str(target),
        "lock": str(lock_path),
        "python_version": version,
        "artifact_sha256": artifact_sha,
        "launcher": launcher_path is not None,
        "launcher_required_for_frozen": launcher_path is None,
        "runtime_json": document,
    }


# 用 vcvars64 + cmake 编译 Release x64 launcher，并输出新摘要。
def stage_launcher(stage, out=None, run=run, vcvars=None):
    build = (Path(out) if out else stage / "launcher").resolve()
    if build == stage or not build.is_relative_to(stage):
        raise StageError("stage_conflict", "launcher output must be inside stage")
    build.mkdir(parents=True, exist_ok=True)
    try:
        run(
            ["mise", "exec", "--", "cmake", "--version"],
            timeout=120,
            reason="toolchain_missing",
        )
        compiler = Path(vcvars) if vcvars else find_vcvars(run)
    except OSError as error:
        raise StageError("toolchain_missing", str(error)) from error
    source = REPOSITORY / "packages" / "plugin-sdk" / "launcher"
    configure = cmd_call(
        compiler,
        [
            "mise",
            "exec",
            "--",
            "cmake",
            "-S",
            str(source),
            "-B",
            str(build),
            "-A",
            "x64",
        ],
    )
    run(configure, timeout=600, reason="toolchain_missing")
    build_command = cmd_call(
        compiler,
        ["mise", "exec", "--", "cmake", "--build", str(build), "--config", "Release"],
    )
    run(build_command, timeout=DEFAULT_TIMEOUT, reason="build_failed")
    executable = build / "Release" / LAUNCHER_NAME
    if not executable.is_file():
        raise StageError(
            "build_failed", "launcher executable missing: " + str(executable)
        )
    target = build / LAUNCHER_NAME
    if executable != target:
        if target.exists():
            target.unlink()
        shutil.copy2(executable, target)
    return {
        "path": str(target),
        "sha256": digest(target),
        "build": str(build),
    }


# 对计划内全部插件依次 lock 与 package，单个失败不阻断其余。
def stage_all(
    stage, only=None, repository=REPOSITORY, plugins=None, run=run, index=DEFAULT_INDEX
):
    rows = plugins
    if rows is None:
        rows = plugin_catalog.inventory(repository)["include"]
    if only:
        wanted = [value.strip() for value in only.split(",") if value.strip()]
        known = {row["id"] for row in rows}
        missing = [value for value in wanted if value not in known]
        if missing:
            raise StageError("plugin_not_found", ",".join(missing))
        rows = [row for row in rows if row["id"] in wanted]
    entries = []
    for row in rows:
        entry = {
            "id": row["id"],
            "status": "ok",
            "wheels": 0,
            "bytes": 0,
            "zip": "",
            "error": "",
        }
        try:
            plugin = Path(row["path"])
            if not plugin.is_absolute():
                plugin = Path(repository) / plugin
            plugin = plugin_directory(plugin)
            locked = stage_lock(stage, plugin, run=run, index=index)
            packaged = stage_package(stage, plugin)
            entry.update(
                wheels=locked["wheels"],
                bytes=locked["bytes"],
                zip=packaged["zip"],
                sha256=packaged["sha256"],
            )
        except StageError as error:
            entry.update(status="error", error=error.reason, message=str(error))
        except (OSError, ValueError, KeyError, TypeError) as error:
            entry.update(status="error", error="package_failed", message=str(error))
        entries.append(entry)
    report = {
        "schema_version": 1,
        "release_verified": False,
        "stage": str(stage),
        "entries": entries,
    }
    write_json(stage / "report.json", report)
    return report
