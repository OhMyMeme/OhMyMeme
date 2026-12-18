import hashlib
import importlib.util
import io
import json
import shutil
import stat
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from xml.etree import ElementTree

import pytest
from ohmymeme_plugin_sdk.descriptor import HOST_API_VERSION
from ohmymeme_plugin_sdk.runtime_bundle import (
    copy_runtime_bundle,
    validate_runtime_bundle,
)
from scripts import worker_runtime_input

_DEFAULT_WINDOWS_MANIFEST = """\
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">
    <security><requestedPrivileges>
      <requestedExecutionLevel level="asInvoker" uiAccess="false"/>
    </requestedPrivileges></security>
  </trustInfo>
  <compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1">
    <application>
      <supportedOS Id="{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}"/>
    </application>
  </compatibility>
  <application xmlns="urn:schemas-microsoft-com:asm.v3">
    <windowsSettings>
      <longPathAware xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">true</longPathAware>
    </windowsSettings>
  </application>
  <dependency><dependentAssembly>
    <assemblyIdentity type="win32" name="Microsoft.Windows.Common-Controls"
                      version="6.0.0.0"/>
  </dependentAssembly></dependency>
</assembly>
"""


# 使用精确 UTF-8 字节，供原样复制断言。
def write_json(path, document):
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


# 假工件只有占位字节，绝不是已编译或可执行的 runtime。
def runtime_fixture(tmp_path, target="Windows"):
    root = tmp_path / "runtime input"
    files = {
        "python/python.exe": b"mock CPython",
        "python/python312.dll": b"native DLL must survive",
        "python/python312.zip": b"mock stdlib archive",
        "python/DLLs/_ssl.pyd": b"native extension must survive",
        "python/Lib/encodings/__init__.py": b"# mock stdlib\n",
        "executor/ohmymeme_plugin_sdk/plugin.schema.json": b'{"type":"object"}\n',
        "executor/ohmymeme_plugin_sdk/resources/nested.json": b'{"untouched":true}\n',
        "launcher/worker-launcher.exe": b"mock launcher, not compiled",
    }
    for name in (
        "__init__",
        "bootstrap",
        "context",
        "contracts",
        "descriptor",
        "registry",
        "rpc",
        "validation",
        "worker",
    ):
        files[f"executor/ohmymeme_plugin_sdk/{name}.py"] = b"# mock SDK source\n"
    files["executor/ohmymeme_plugin_sdk/__init__.py"] = (
        f'__version__ = "{HOST_API_VERSION}"\n'.encode("utf-8")
    )
    files["executor/ohmymeme_plugin_sdk/descriptor.py"] = (
        f'SDK_API_VERSION = 3\nHOST_API_VERSION = "{HOST_API_VERSION}"\n'.encode(
            "utf-8"
        )
    )
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    platform = {
        "Windows": "win_amd64",
        "Linux": "linux_x86_64",
        "Darwin": "macosx_x86_64",
    }[target]
    tag = "cp312-cp312-" + platform
    source = {"url": "https://example.invalid/locked-runtime", "sha256": "a" * 64}
    lock = {
        "schema_version": 1,
        "python_version": "3.12.14",
        "target_tag": tag,
        "executable": "python.exe",
        "stdlib_paths": ["python312.zip", "DLLs", "Lib"],
        "artifact": {"source": source},
        "launcher": {
            "sha256": hashlib.sha256(files["launcher/worker-launcher.exe"]).hexdigest()
        },
    }
    write_json(root / "runtime.lock", lock)
    document = {
        "schema_version": 1,
        "python_version": "3.12",
        "target_tag": tag,
        "executable": "python/python.exe",
        "sdk_root": "executor",
        "stdlib_paths": ["python/python312.zip", "python/DLLs", "python/Lib"],
        "revision": hashlib.sha256((root / "runtime.lock").read_bytes()).hexdigest(),
        "launcher": "launcher/worker-launcher.exe",
        "launcher_sha256": lock["launcher"]["sha256"],
        "provenance": {
            "kind": "locked-runtime-artifact",
            "release_verified": False,
            "runtime_execution": "untested",
            "source": source,
        },
    }
    write_json(root / "runtime.json", document)
    seal(root)
    return root


# 封存 fixture 的实际库存，不使用生产 builder 以免引入 packaging 依赖。
def seal(root):
    provenance = json.loads((root / "runtime.json").read_text("utf-8"))["provenance"]
    files = {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file() and path.name != "inventory.json"
    }
    write_json(
        root / "inventory.json",
        {"schema_version": 1, "provenance": provenance, "files": files},
    )


# 比较全部文件，包括原生库、SDK 源码、schema 和嵌套资源。
def tree_bytes(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


@pytest.mark.parametrize("target", ["Windows", "Linux", "Darwin"])
# 仅验证声明的 OS 标签，不执行跨平台 CPython 或解析平台 ABI。
def test_copy_preserves_complete_inventory_and_sdk(tmp_path, target):
    root = runtime_fixture(tmp_path, target)
    before = tree_bytes(root)
    destination = tmp_path / "bundle" / "ohmymeme" / "worker-runtime"
    assert validate_runtime_bundle(root, target) == root.resolve()
    copy_runtime_bundle(root, destination, target)
    assert tree_bytes(destination) == before
    document = json.loads((destination / "runtime.json").read_text("utf-8"))
    assert document["provenance"]["release_verified"] is False


@pytest.mark.parametrize("version", ["3.0.0", "3.1.0"])
def test_build_inventory_rejects_sealed_old_sdk(tmp_path, version):
    root = runtime_fixture(tmp_path)
    sdk = root / "executor/ohmymeme_plugin_sdk"
    (sdk / "__init__.py").write_text(f'__version__ = "{version}"\n', "utf-8")
    declaration = "SDK_API_VERSION = 3\n"
    if version == "3.0.0":
        declaration += 'def host_api_matches(expression, version="3.0.0"):\n    pass\n'
    else:
        declaration += f'HOST_API_VERSION = "{version}"\n'
    (sdk / "descriptor.py").write_text(declaration, "utf-8")
    seal(root)
    with pytest.raises(ValueError, match="SDK version must match build host API"):
        validate_runtime_bundle(root, "Windows")


@pytest.mark.parametrize(
    "failure", ["extra", "missing", "hash", "bad-hash", "lock", "duplicate"]
)
# 库存不多不少、逐文件 SHA-256、runtime.lock 与重复键都不得跳过。
def test_inventory_rejects_changed_inputs(tmp_path, failure):
    root = runtime_fixture(tmp_path)
    if failure == "extra":
        (root / "unlisted.dll").write_bytes(b"extra")
    elif failure == "missing":
        (root / "python/python312.dll").unlink()
    elif failure == "hash":
        (root / "python/python312.dll").write_bytes(b"changed")
    elif failure == "lock":
        (root / "runtime.lock").unlink()
        seal(root)
    else:
        path = root / "inventory.json"
        if failure == "duplicate":
            path.write_text('{"schema_version":1,"schema_version":1}', encoding="utf-8")
        else:
            value = json.loads(path.read_text("utf-8"))
            value["files"]["python/python312.dll"] = "bad hash"
            write_json(path, value)
    with pytest.raises((ValueError, OSError)):
        validate_runtime_bundle(root, "Windows")


@pytest.mark.parametrize(
    "failure",
    [
        "provenance",
        "release",
        "target",
        "revision",
        "python",
        "executable",
        "stdlib",
        "sdk",
        "launcher",
        "launcher-hash",
        "launcher-object",
        "escape",
    ],
)
# 即使攻击者重新封存库存，关键结构与锁的身份仍须一致。
def test_descriptor_rejections(tmp_path, failure):
    root = runtime_fixture(tmp_path)
    document = json.loads((root / "runtime.json").read_text("utf-8"))
    if failure == "provenance":
        document["provenance"]["kind"] = "development-venv"
    elif failure == "release":
        document["provenance"]["release_verified"] = True
    elif failure == "target":
        document["target_tag"] = "cp312-cp312-linux_x86_64"
    elif failure == "revision":
        document["revision"] = "0" * 64
    elif failure == "python":
        document["python_version"] = "3.13"
    elif failure == "executable":
        (root / "python/python.exe").unlink()
    elif failure == "stdlib":
        shutil.rmtree(root / "python/Lib")
    elif failure == "sdk":
        (root / "executor/ohmymeme_plugin_sdk/worker.py").unlink()
    elif failure == "launcher":
        (root / "launcher/worker-launcher.exe").unlink()
    elif failure == "launcher-hash":
        document["launcher_sha256"] = "0" * 64
    elif failure == "launcher-object":
        document["launcher"] = {
            "path": document["launcher"],
            "sha256": document["launcher_sha256"],
        }
    else:
        document["sdk_root"] = "../host"
    write_json(root / "runtime.json", document)
    seal(root)
    with pytest.raises((ValueError, OSError)):
        validate_runtime_bundle(root, "Windows")


# 副本目的地必须是新目录，绝不覆盖现存目录或修改来源。
def test_copy_refuses_existing_destination(tmp_path):
    root = runtime_fixture(tmp_path)
    before = tree_bytes(root)
    with pytest.raises(ValueError, match="destination must be new"):
        copy_runtime_bundle(root, root, "Windows")
    assert tree_bytes(root) == before


@pytest.fixture(params=["pyinstaller", "nuitka"])
# 导入构建脚本但替换所有外部工具、清理及版本读写。
def build_script(request, tmp_path, monkeypatch):
    project = Path(__file__).resolve().parents[2]
    path = project / (
        "scripts/build.py"
        if request.param == "pyinstaller"
        else "scripts/nuitka/build.py"
    )
    spec = importlib.util.spec_from_file_location(
        "mock_bundle_build_" + request.param, path
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "BUILD_DIR", tmp_path / "dist")
    monkeypatch.setattr(module, "get_version", Mock(return_value="0.0.0"))
    monkeypatch.setattr(module, "clean", Mock())
    if request.param == "pyinstaller":
        monkeypatch.setattr(module, "check_pyinstaller", Mock())
        monkeypatch.setitem(
            sys.modules,
            "PyInstaller.utils.win32.winmanifest",
            SimpleNamespace(
                create_application_manifest=lambda: _DEFAULT_WINDOWS_MANIFEST
            ),
        )
        monkeypatch.setattr(module, "ensure_vue_frontend", Mock())
        monkeypatch.setattr(module.platform, "system", lambda: "Windows")
        monkeypatch.setattr(
            worker_runtime_input.sysconfig, "get_platform", lambda: "win-amd64"
        )
    else:
        monkeypatch.setattr(module, "check_nuitka", Mock())

    # 假编译器只创建输出目录，不执行构建、launcher 或网络。
    def run(_command, **_kwargs):
        if request.param == "nuitka":
            (module.BUILD_DIR / "__main__.dist").mkdir(parents=True, exist_ok=True)
        else:
            (module.BUILD_DIR / "OhMyMeme/_internal").mkdir(parents=True, exist_ok=True)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(module, "_run_bounded", Mock(side_effect=run))
    return request.param, module


# 统一调用两种构建入口，保留既有默认参数行为。
def call_build(kind, module, **kwargs):
    function = (
        module.build_pyinstaller if kind == "pyinstaller" else module.build_nuitka
    )
    return function(target="Windows", **kwargs)


# 底层冻结函数在基础版模式下仍可省略运行时。
def test_existing_build_without_runtime(build_script):
    kind, module = build_script
    assert call_build(kind, module) == "0.0.0"
    command = module._run_bounded.call_args.args[0]
    assert not any("worker-runtime" in arg for arg in command)
    assert not (module.BUILD_DIR / "__main__.dist/ohmymeme/worker-runtime").exists()


# Windows 显式和默认构建均保留默认清单，并递交两项 DPI 声明供冻结器嵌入。
@pytest.mark.parametrize("build_script", ["pyinstaller"], indirect=True)
@pytest.mark.parametrize("target", ["Windows", None])
def test_windows_pyinstaller_manifest_preserves_defaults(
    build_script, monkeypatch, target
):
    _, module = build_script
    monkeypatch.setattr(module, "IS_WINDOWS", True)
    assert module.build_pyinstaller(target=target) == "0.0.0"
    command = module._run_bounded.call_args.args[0]
    assert command.count("--manifest") == 1
    manifest = ElementTree.fromstring(command[command.index("--manifest") + 1])
    asm_v3 = "{urn:schemas-microsoft-com:asm.v3}"
    settings = manifest.find(f"{asm_v3}application/{asm_v3}windowsSettings")
    assert settings is not None
    for year, name, value in (
        (2016, "dpiAwareness", "PerMonitorV2, PerMonitor"),
        (2005, "dpiAware", "true/pm"),
    ):
        namespace = f"http://schemas.microsoft.com/SMI/{year}/WindowsSettings"
        (setting,) = settings.findall(f"{{{namespace}}}{name}")
        assert setting.text == value
        settings.remove(setting)
    default = ElementTree.fromstring(_DEFAULT_WINDOWS_MANIFEST)
    assert ElementTree.tostring(manifest) == ElementTree.tostring(default)


# 两种冻结工具运行结束后才按原布局复制并复核库存。
def test_build_includes_native_files_without_collect(build_script, tmp_path):
    kind, module = build_script
    root = runtime_fixture(tmp_path)
    before = tree_bytes(root)
    if kind == "pyinstaller":
        # 标签构建必须支持托管环境，普通离线构建仍可使用旧库存。
        with pytest.raises(ValueError, match="runtime with uv"):
            module.build_pyinstaller(
                target="Windows", worker_runtime=root, require_managed=True
            )
        module.clean.assert_not_called()
    assert call_build(kind, module, worker_runtime=root) == "0.0.0"
    command = module._run_bounded.call_args.args[0]
    host_root = "OhMyMeme/_internal" if kind == "pyinstaller" else "__main__.dist"
    destination = module.BUILD_DIR / host_root / "ohmymeme/worker-runtime"
    assert not any(str(root) in argument for argument in command)
    assert tree_bytes(destination) == before
    validate_runtime_bundle(destination, "Windows")
    for package in ("boto3", "botocore", "curl_cffi"):
        assert package not in command
        assert not any(argument.endswith("=" + package) for argument in command)
    assert tree_bytes(root) == before


# 错输入必须先于工具探测、前端编译、清理和冻结命令被拒绝。
def test_bad_runtime_rejected_before_build(build_script, tmp_path):
    kind, module = build_script
    root = runtime_fixture(tmp_path)
    (root / "python/python312.dll").write_bytes(b"changed")
    with pytest.raises(ValueError, match="inventory hash mismatch"):
        call_build(kind, module, worker_runtime=root)
    module._run_bounded.assert_not_called()
    module.clean.assert_not_called()
    if kind == "pyinstaller":
        module.check_pyinstaller.assert_not_called()
        module.ensure_vue_frontend.assert_not_called()
    else:
        module.check_nuitka.assert_not_called()


# clean 将删除的目录不能成为显式 runtime 的来源。
def test_runtime_cannot_be_inside_cleaned_output(build_script, tmp_path):
    kind, module = build_script
    root = runtime_fixture(module.BUILD_DIR)
    with pytest.raises(ValueError, match="overlaps build cleanup"):
        call_build(kind, module, worker_runtime=root)
    module.clean.assert_not_called()
    module._run_bounded.assert_not_called()


@pytest.mark.parametrize("onefile,target", [(True, "Windows"), (False, "Darwin")])
@pytest.mark.parametrize("build_script", ["nuitka"], indirect=True)
# 没有可靠嵌入路径的模式明确不支持；无输入默认行为不受影响。
def test_nuitka_runtime_unsupported_modes(build_script, tmp_path, onefile, target):
    kind, module = build_script
    root = runtime_fixture(tmp_path)
    with pytest.raises(ValueError, match="unsupported"):
        module.build_nuitka(onefile=onefile, target=target, worker_runtime=root)
    module.clean.assert_not_called()
    module._run_bounded.assert_not_called()


@pytest.mark.parametrize("build_script", ["pyinstaller"], indirect=True)
def test_pyinstaller_refuses_other_architecture_before_tool_use(
    build_script, tmp_path, monkeypatch
):
    _, module = build_script
    root = runtime_fixture(tmp_path)
    with pytest.raises(ValueError, match="target architecture mismatch"):
        module.build_pyinstaller(target="Windows", worker_runtime=root, arch="arm64")
    monkeypatch.setattr(
        worker_runtime_input.sysconfig, "get_platform", lambda: "win-arm64"
    )
    with pytest.raises(ValueError, match="target architecture mismatch"):
        module.build_pyinstaller(target="Windows", worker_runtime=root, arch="arm64")
    module.check_pyinstaller.assert_not_called()
    module.clean.assert_not_called()


@pytest.mark.parametrize("build_script", ["pyinstaller"], indirect=True)
def test_pyinstaller_macos_uses_resources_and_signs_only_outer_app(
    build_script, tmp_path
):
    _, module = build_script
    root = runtime_fixture(tmp_path, "Darwin")
    app = module.BUILD_DIR / "OhMyMeme.app"
    resources = app / "Contents/Resources"
    resources.mkdir(parents=True)
    (module.BUILD_DIR / "OhMyMeme/_internal").mkdir(parents=True)

    module._embed_worker_runtime(root, "Darwin")

    assert tree_bytes(resources / "worker-runtime") == tree_bytes(root)
    module._run_bounded.assert_called_once_with(
        ["codesign", "--force", "--sign", "-", str(app)]
    )


@pytest.mark.parametrize("build_script", ["pyinstaller"], indirect=True)
def test_linux_packages_skip_second_freeze(build_script):
    _, module = build_script
    module.build_linux_packages("0.0.0", arch="aarch64")
    args, kwargs = module._run_bounded.call_args
    assert args[0][0] == "bash"
    assert args[0][-1] == "all"
    assert kwargs["env"]["SKIP_PYINSTALLER"] == "1"
    assert kwargs["env"]["OHMYMEME_ARCH"] == "aarch64"


# 模拟 HTTPS 响应，覆盖下载、摘要、解包和临时目录生命周期。
@pytest.mark.parametrize("matches", [True, False])
def test_configured_runtime_extracts_only_verified_zip(tmp_path, monkeypatch, matches):
    root = runtime_fixture(tmp_path)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in tree_bytes(root).items():
            archive.writestr(name, data)
    data = buffer.getvalue()
    digest = hashlib.sha256(data if matches else b"other archive").hexdigest()
    url = "https://example.invalid/runtime.zip"
    opener = Mock()
    opener.open.return_value = io.BytesIO(data)
    monkeypatch.setattr(worker_runtime_input, "build_opener", lambda *_: opener)
    monkeypatch.setenv("OHMYMEME_WORKER_RUNTIME_URL", url)
    monkeypatch.setenv("OHMYMEME_WORKER_RUNTIME_SHA256", digest)
    if matches:
        with worker_runtime_input.configured_runtime(None) as directory:
            assert validate_runtime_bundle(directory, "Windows") == directory
            assert tree_bytes(directory) == tree_bytes(root)
        assert not directory.exists()
    else:
        extract = Mock()
        monkeypatch.setattr(worker_runtime_input, "_extract", extract)
        with pytest.raises(ValueError, match="archive SHA-256 mismatch"):
            with worker_runtime_input.configured_runtime(None):
                pytest.fail("unverified archive was accepted")
        extract.assert_not_called()
    opener.open.assert_called_once_with(url, timeout=30)


@pytest.mark.parametrize(
    "url,digest",
    [
        ("https://example.invalid/runtime.zip", ""),
        ("", "a" * 64),
        ("http://example.invalid/runtime.zip", "a" * 64),
    ],
)
def test_configured_runtime_rejects_incomplete_or_insecure_input(
    monkeypatch, url, digest
):
    opener = Mock()
    monkeypatch.setattr(worker_runtime_input, "build_opener", opener)
    monkeypatch.setenv("OHMYMEME_WORKER_RUNTIME_URL", url)
    monkeypatch.setenv("OHMYMEME_WORKER_RUNTIME_SHA256", digest)
    with pytest.raises(ValueError):
        with worker_runtime_input.configured_runtime(None):
            pytest.fail("incomplete or insecure configuration was accepted")
    opener.assert_not_called()


def test_configured_runtime_without_archive_keeps_existing_build_input(
    monkeypatch, tmp_path
):
    monkeypatch.delenv("OHMYMEME_WORKER_RUNTIME_URL", raising=False)
    monkeypatch.delenv("OHMYMEME_WORKER_RUNTIME_SHA256", raising=False)
    opener = Mock()
    monkeypatch.setattr(worker_runtime_input, "build_opener", opener)
    with worker_runtime_input.configured_runtime(None) as directory:
        assert directory is None
    with worker_runtime_input.configured_runtime(tmp_path) as directory:
        assert directory == tmp_path
    opener.assert_not_called()


@pytest.mark.parametrize(
    "system, machine, suffix, platform_key",
    [
        ("Windows", "AMD64", "win_amd64", "windows-x64"),
        ("Linux", "x86_64", "linux_x86_64", "linux-x64"),
        ("Linux", "aarch64", "linux_aarch64", "linux-arm64"),
        ("Darwin", "arm64", "macosx_aarch64", "macos-arm64"),
        ("Darwin", "x86_64", "macosx_x86_64", "macos-x64"),
    ],
)
def test_locked_runtime_matches_distribution(system, machine, suffix, platform_key):
    # 直接核对仓库工具锁能覆盖每个发行架构。
    lock, url = worker_runtime_input.runtime_input(system, machine)
    tools = tomllib.loads((worker_runtime_input.ROOT / "mise.lock").read_text("utf-8"))[
        "tools"
    ]
    uv = lock["managed_environment"]["uv"]
    uv_platform = tools["uv"][0]["platforms." + platform_key]
    assert lock["target_tag"] == "cp312-cp312-" + suffix
    assert url.endswith("/" + lock["artifact"]["filename"])
    assert len(bytes.fromhex(lock["artifact"]["sha256"])) == 32
    assert ("aarch64" if suffix.endswith("aarch64") else "x86_64") in url
    assert uv["version"] == tools["uv"][0]["version"]
    assert uv["filename"] == ("uv.exe" if system == "Windows" else "uv")
    assert uv["source"] == {
        "url": uv_platform["url"],
        "sha256": uv_platform["checksum"].removeprefix("sha256:"),
    }


def write_tar(archive_path, files):
    with tarfile.open(archive_path, "w:gz") as archive:
        for name, data in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            member.mode = 0o755
            archive.addfile(member, io.BytesIO(data))


@pytest.mark.parametrize(
    "system,machine",
    [
        ("Windows", "AMD64"),
        ("Linux", "x86_64"),
        ("Linux", "aarch64"),
        ("Darwin", "x86_64"),
        ("Darwin", "arm64"),
    ],
)
def test_automatic_runtime_materializes_locked_uv(
    tmp_path, monkeypatch, system, machine
):
    lock, url = worker_runtime_input.runtime_input(system, machine)
    work = tmp_path / "work"
    work.mkdir()
    stdlib, native = lock["stdlib_paths"]
    license_name = (
        "python/LICENSE.txt" if system == "Windows" else stdlib + "/LICENSE.txt"
    )
    cpython = tmp_path / lock["artifact"]["filename"]
    write_tar(
        cpython,
        {
            lock["executable"]: b"synthetic interpreter",
            stdlib + "/venv/__init__.py": b"synthetic venv",
            native + "/extension": b"synthetic native extension",
            license_name: b"synthetic Python license evidence",
        },
    )
    lock["artifact"]["sha256"] = worker_runtime_input._sha(cpython)
    declaration = lock["managed_environment"]["uv"]
    source = declaration["source"]
    uv_archive = tmp_path / source["url"].rsplit("/", 1)[-1]
    if system == "Windows":
        with zipfile.ZipFile(uv_archive, "w") as archive:
            archive.writestr("uv.exe", b"synthetic uv")
            archive.writestr("uvx.exe", b"unneeded")
    else:
        base = uv_archive.name.removesuffix(".tar.gz")
        write_tar(
            uv_archive, {base + "/uv": b"synthetic uv", base + "/uvx": b"unneeded"}
        )
    source["sha256"] = worker_runtime_input._sha(uv_archive)
    commit = "c" * 40
    license_content = b"synthetic uv license evidence\n"
    license_digest = hashlib.sha256(license_content).hexdigest()
    license_files = [("MIT", "LICENSE-MIT"), ("Apache-2.0", "LICENSE-APACHE")]
    monkeypatch.setattr(
        worker_runtime_input,
        "UV_LICENSES",
        {
            declaration["version"]: (
                commit,
                tuple((*item, license_digest) for item in license_files),
            ),
        },
    )
    downloads = {url: cpython.read_bytes(), source["url"]: uv_archive.read_bytes()}
    for _, name in license_files:
        downloads[f"https://raw.githubusercontent.com/astral-sh/uv/{commit}/{name}"] = (
            license_content
        )
    opener = Mock()
    opener.open.side_effect = lambda url, timeout: io.BytesIO(downloads[url])
    monkeypatch.setattr(worker_runtime_input, "build_opener", lambda *_: opener)
    monkeypatch.setattr(worker_runtime_input, "ROOT", tmp_path)
    project = Path(__file__).resolve().parents[2]
    shutil.copytree(project / "plugins/tools", tmp_path / "plugins/tools")
    shutil.copy(project / "LICENSE", tmp_path)
    launcher = tmp_path / "synthetic-launcher.exe"
    image = bytearray(88)
    image[:2] = b"MZ"
    image[60:64] = (64).to_bytes(4, "little")
    image[64:68] = b"PE\0\0"
    image[68:70] = (0x8664).to_bytes(2, "little")
    launcher.write_bytes(image)
    build_launcher = Mock(return_value=launcher)
    monkeypatch.setattr(worker_runtime_input, "_launcher", build_launcher)

    root = worker_runtime_input.assemble_runtime(work, lock, url, True)
    assert validate_runtime_bundle(root, system) == root
    document = json.loads((root / "runtime.json").read_text("utf-8"))
    assert document["managed_environment"]["python"] == document["executable"]
    relative = document["managed_environment"]["uv"]
    assert relative == "tools/" + declaration["filename"]
    assert (root / relative).read_bytes() == b"synthetic uv"
    assert list((root / "tools").iterdir()) == [root / relative]
    for entry in declaration["licenses"]:
        assert (root / "licenses" / entry["path"]).read_bytes() == license_content
    assert build_launcher.call_count == (system == "Windows")
    assert ("launcher" in document) == (system == "Windows")


def test_uv_rejects_bad_archive_digest_before_extraction(tmp_path, monkeypatch):
    lock, _ = worker_runtime_input.runtime_input("Windows", "AMD64")
    opener = Mock()
    opener.open.return_value = io.BytesIO(b"unexpected archive")
    monkeypatch.setattr(worker_runtime_input, "ROOT", tmp_path)
    monkeypatch.setattr(worker_runtime_input, "build_opener", lambda *_: opener)
    extract = Mock()
    monkeypatch.setattr(worker_runtime_input, "_extract_uv", extract)
    with pytest.raises(ValueError, match="archive SHA-256 mismatch"):
        worker_runtime_input._prepare_uv(tmp_path, lock["managed_environment"]["uv"])
    extract.assert_not_called()


@pytest.mark.parametrize("windows", [True, False])
@pytest.mark.parametrize("failure", ["link", "duplicate", "wrong_path"])
def test_uv_archive_requires_one_regular_member(tmp_path, windows, failure):
    name = "uv.exe" if windows else "release/uv"
    if windows:
        path = tmp_path / "release.zip"
        with zipfile.ZipFile(path, "w") as archive:
            member = zipfile.ZipInfo("../uv.exe" if failure == "wrong_path" else name)
            if failure == "link":
                member.create_system = 3
                member.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(member, b"uv member")
            if failure == "duplicate":
                archive.writestr(name.upper(), b"duplicate")
    else:
        path = tmp_path / "release.tar.gz"
        with tarfile.open(path, "w:gz") as archive:
            member = tarfile.TarInfo("../uv" if failure == "wrong_path" else name)
            member.size = 2
            if failure == "link":
                member.type = tarfile.SYMTYPE
                member.linkname = "../outside"
                member.size = 0
            archive.addfile(member, io.BytesIO(b"uv"))
            if failure == "duplicate":
                archive.addfile(member, io.BytesIO(b"uv"))
    target = tmp_path / ("uv.exe" if windows else "uv")
    with pytest.raises(ValueError, match="one regular uv executable"):
        worker_runtime_input._extract_uv(path, target)
    assert not target.exists()


def test_auto_runtime_is_temporary_and_explicit_path_wins(monkeypatch, tmp_path):
    # 预制目录优先，自动运行时只在冻结期间存在。
    for key in ("URL", "SHA256"):
        monkeypatch.delenv("OHMYMEME_WORKER_RUNTIME_" + key, raising=False)
    builder = Mock(side_effect=lambda work, *_: work)
    monkeypatch.setattr(worker_runtime_input, "assemble_runtime", builder)
    with worker_runtime_input.configured_runtime(tmp_path, automatic=True) as root:
        assert root == tmp_path
    builder.assert_not_called()
    with worker_runtime_input.configured_runtime(None, automatic=True) as root:
        assert root.is_dir() and builder.call_args.args[-1] is True
    assert not root.exists()


def test_source_runtime_reuses_only_complete_current_cache(monkeypatch, tmp_path):
    # 模拟首次启动、断网复用、库存损坏、SDK 更新和构建异常。
    def assemble(work, lock, url, frozen):
        root = work / "runtime"
        root.mkdir()
        write_json(root / "runtime.lock", lock)
        write_json(root / "runtime.json", {"target_tag": lock["target_tag"]})
        write_json(
            root / "inventory.json",
            {"files": {p.name: worker_runtime_input._sha(p) for p in root.iterdir()}},
        )
        return root

    (tmp_path / "src").mkdir()
    sdk = tmp_path / "sdk"
    sdk.mkdir()
    shutil.copy(worker_runtime_input.ROOT / "mise.lock", tmp_path)
    monkeypatch.setattr(worker_runtime_input, "ROOT", tmp_path)
    monkeypatch.setattr(worker_runtime_input, "SDK", sdk)
    builder = Mock(side_effect=assemble)
    monkeypatch.setattr(worker_runtime_input, "assemble_runtime", builder)
    prepare = worker_runtime_input.prepare_source_runtime
    root = prepare()
    assert prepare() == root and builder.call_count == 1
    old_lock = json.loads((root / "runtime.lock").read_text("utf-8"))
    del old_lock["managed_environment"]
    write_json(root / "runtime.lock", old_lock)
    inventory = json.loads((root / "inventory.json").read_text("utf-8"))
    inventory["files"]["runtime.lock"] = worker_runtime_input._sha(
        root / "runtime.lock"
    )
    write_json(root / "inventory.json", inventory)
    assert worker_runtime_input._cache_matches(root)
    assert prepare() == root and builder.call_count == 2
    (root / "inventory.json").write_bytes(b"{")
    prepare()
    assert builder.call_count == 3
    (sdk / "bootstrap.py").write_bytes(b"updated")
    builder.side_effect = OSError("offline")
    with pytest.raises(OSError, match="offline"):
        prepare()
    assert worker_runtime_input._cache_matches(root)
    builder.side_effect = assemble
    prepare()
    assert builder.call_count == 5
    (root / "runtime.lock").unlink()
    prepare()
    assert builder.call_count == 6
    custom = tmp_path / "src/worker-runtime"
    custom.mkdir()
    write_json(custom / "runtime.json", {"revision": "manual"})
    assert prepare() == custom and builder.call_count == 6


def test_runtime_https_redirect_rejects_downgrade():
    handler = worker_runtime_input._HTTPSRedirect()
    with pytest.raises(ValueError, match="must be HTTPS"):
        handler.redirect_request(
            None, None, 302, "", {}, "http://example.invalid/runtime.zip"
        )


@pytest.mark.parametrize(
    "name", ["../outside", "a/../outside", "C:/absolute", "a\\nested", "aux.txt"]
)
def test_worker_runtime_zip_rejects_unsafe_paths(tmp_path, name):
    archive_path = tmp_path / "runtime.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr(name.replace("\\", "/"), b"unsafe")
    if "\\" in name:
        archive_path.write_bytes(
            archive_path.read_bytes().replace(b"a/nested", b"a\\nested")
        )
    with pytest.raises(ValueError, match="unsafe worker runtime archive path"):
        worker_runtime_input._extract(archive_path, tmp_path / "destination")


def test_worker_runtime_zip_rejects_links_and_case_collisions(tmp_path):
    archive_path = tmp_path / "runtime.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        link = zipfile.ZipInfo("alias")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(link, "outside")
    with pytest.raises(ValueError, match="special worker runtime archive member"):
        worker_runtime_input._extract(archive_path, tmp_path / "links")

    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("Python/one", b"first")
        archive.writestr("python/two", b"second")
    with pytest.raises(ValueError, match="conflicting worker runtime archive paths"):
        worker_runtime_input._extract(archive_path, tmp_path / "case")
