import hashlib
import importlib.util
import json
import sys
import zipfile
from pathlib import Path

import pytest

from ohmymeme.adapters.plugins.isolated_runtime import payload_digest
from ohmymeme.adapters.plugins.package_store import PackageStore


# 加载本机组装脚本，不执行 CLI、pip 或编译器。
@pytest.fixture
def stager():
    path = Path(__file__).resolve().parents[2] / "plugins/tools/plugin_stage_windows.py"
    spec = importlib.util.spec_from_file_location("plugin_stage_windows_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# 计算测试文件摘要。
def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# 生成可被 pip/锁/物化同时识别的最小 wheel。
def write_wheel(directory, distribution, version, tag="py3-none-any"):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    module = distribution.replace("-", "_").replace(".", "_")
    dist_info = f"{module}-{version}.dist-info"
    filename = f"{module}-{version}-{tag}.whl"
    members = {
        f"{module}/__init__.py": "VALUE = 1\n",
        f"{dist_info}/METADATA": (
            "Metadata-Version: 2.1\n" f"Name: {distribution}\n" f"Version: {version}\n"
        ),
        f"{dist_info}/WHEEL": (
            "Wheel-Version: 1.0\nGenerator: test\n"
            f"Root-Is-Purelib: true\nTag: {tag}\n"
        ),
        f"{dist_info}/RECORD": "",
    }
    path = directory / filename
    with zipfile.ZipFile(path, "w") as archive:
        for name, value in members.items():
            archive.writestr(name, value)
    return path


# 写出合成插件的描述符、pyproject 与声明文件。
def write_plugin(
    path,
    plugin_id="acme.plugins",
    version="0.1.0",
    dependencies=None,
    tag="cp312-cp312-win_amd64",
):
    path.mkdir(parents=True, exist_ok=True)
    document = {
        "schema_version": 3,
        "id": plugin_id,
        "version": version,
        "display_name": "合成插件",
        "engines": {"host_api": ">=3,<4"},
        "runtime": {
            "entry_point": {
                "group": "ohmymeme.plugins.v3",
                "name": plugin_id,
                "value": "acme_plugin:create_plugin",
            },
            "payloads": [{"tag": tag, "root": "payloads/" + tag}],
        },
        "settings": {"version": 1, "schema": "schemas/settings.json"},
        "actions": [],
        "contributes": [
            {
                "id": "settings",
                "point": "settings.section",
                "label": "设置",
                "view": {
                    "kind": "iframe",
                    "entry": "ui/index.html",
                    "assets_root": "ui",
                },
                "actions": [],
            }
        ],
    }
    (path / "plugin.json").write_text(
        json.dumps(document, ensure_ascii=False, indent=2), "utf-8"
    )
    (path / "schemas").mkdir(exist_ok=True)
    (path / "schemas/settings.json").write_text(
        '{"type":"object","properties":{}}', "utf-8"
    )
    (path / "ui").mkdir(exist_ok=True)
    (path / "ui/index.html").write_text("<p>settings</p>", "utf-8")
    declared = (
        dependencies if dependencies is not None else ["ohmymeme-plugin-sdk>=3,<4"]
    )
    (path / "pyproject.toml").write_text(
        "[project]\n"
        'name = "acme-plugin"\n'
        f'version = "{version}"\n'
        "dependencies = " + json.dumps(declared) + "\n",
        "utf-8",
    )
    return path


# 生成一条指向真实 wheel 的锁条目。
def lock_row(path, tag="cp312-cp312-win_amd64"):
    parts = path.name[: -len(".whl")].split("-")
    return {
        "distribution": parts[0].replace("_", "-"),
        "version": parts[1],
        "filename": path.name,
        "sha256": digest(path),
        "tag": tag,
    }


# stage 落在仓库内时必须在创建任何产物前拒绝。
def test_stage_inside_repository_rejected(stager):
    with pytest.raises(stager.StageError) as error:
        stager.resolve_stage(stager.REPOSITORY / "w-stage")
    assert error.value.reason == "stage_inside_repo"


# 依赖锁使用描述符的 Windows 标签、排除 SDK 并过滤不匹配标签。
def test_lock_writes_dependency_lock(stager, tmp_path):
    plugin = write_plugin(
        tmp_path / "plugin", dependencies=["demo-dep>=1", "ohmymeme-plugin-sdk>=2"]
    )
    stage = tmp_path / "stage"
    stage.mkdir()
    calls = []

    def fake_run(command, **_kwargs):
        calls.append(command)
        if command[0] != sys.executable:
            raise AssertionError("unexpected command " + repr(command))
        if command[3] == "download":
            destination = Path(command[command.index("--dest") + 1])
            write_wheel(destination, "demo-dep", "1.0")
            write_wheel(destination, "native-bad", "1.0", "cp311-cp311-win_amd64")
            write_wheel(destination, "ohmymeme-plugin-sdk", "2.0.0")
        elif command[3] == "wheel":
            write_wheel(
                Path(command[command.index("--wheel-dir") + 1]),
                "acme-plugin",
                "0.1.0",
            )
        return ""

    result = stager.stage_lock(stage, plugin, run=fake_run)
    lock = json.loads(Path(result["lock"]).read_text("utf-8"))
    assert lock["schema_version"] == 1
    assert {row["filename"] for row in lock["wheels"]} == {
        "demo_dep-1.0-py3-none-any.whl",
        "acme_plugin-0.1.0-py3-none-any.whl",
    }
    assert {row["tag"] for row in lock["wheels"]} == {stager.WINDOWS_TAG}
    for row in lock["wheels"]:
        wheel = stage / "wheels" / "acme.plugins" / row["filename"]
        assert row["sha256"] == digest(wheel)
    download = calls[0]
    assert "--only-binary=:all:" in download
    assert download[download.index("--platform") + 1] == "win_amd64"
    assert "--no-deps" not in download
    assert not any("ohmymeme-plugin-sdk" in value for value in download)
    assert result["wheels"] == 2


# 只有 No matching distribution 的顶层依赖走 sdist 构建，其余仍用 wheel。
def test_lock_sdist_fallback_only_for_failed_package(stager, tmp_path, monkeypatch):
    compiler = tmp_path / "Mock Build Tools" / "vcvars64.bat"
    compiler.parent.mkdir()
    compiler.touch()
    monkeypatch.setenv("OHMYMEME_VCVARS64", str(compiler))
    plugin = write_plugin(
        tmp_path / "plugin", dependencies=["demo-dep>=1", "native-dep==1.0"]
    )
    stage = tmp_path / "stage"
    stage.mkdir()
    wheelhouse = stage / "wheels" / "acme.plugins"
    state = {"bulk": 0}
    calls = []

    def fake_run(command, **_kwargs):
        calls.append(command)
        if isinstance(command, stager.CmdLine):
            write_wheel(wheelhouse, "native-dep", "1.0", stager.WINDOWS_TAG)
            return ""
        if command[0] != sys.executable:
            raise AssertionError("unexpected command " + repr(command))
        subcommand = command[3]
        if subcommand == "wheel":
            write_wheel(
                Path(command[command.index("--wheel-dir") + 1]),
                "acme-plugin",
                "0.1.0",
            )
            return ""
        if "--no-binary=:all:" in command:
            destination = Path(command[command.index("--dest") + 1])
            destination.mkdir(parents=True, exist_ok=True)
            (destination / "native_dep-1.0.tar.gz").write_bytes(b"sdist")
            return ""
        if "--no-deps" in command:
            requirement = command[-1]
            if requirement.startswith("native-dep"):
                raise stager.StageError(
                    "download_failed",
                    "ERROR: No matching distribution found for native-dep==1.0",
                )
            write_wheel(Path(command[command.index("--dest") + 1]), "demo-dep", "1.0")
            return ""
        state["bulk"] += 1
        if state["bulk"] == 1:
            raise stager.StageError(
                "download_failed",
                "ERROR: No matching distribution found for native-dep==1.0",
            )
        destination = Path(command[command.index("--dest") + 1])
        write_wheel(destination, "demo-dep", "1.0")
        write_wheel(destination, "native-dep", "1.0", stager.WINDOWS_TAG)
        return ""

    result = stager.stage_lock(stage, plugin, run=fake_run)
    lock = json.loads(Path(result["lock"]).read_text("utf-8"))
    assert {row["filename"] for row in lock["wheels"]} == {
        "demo_dep-1.0-py3-none-any.whl",
        "native_dep-1.0-cp312-cp312-win_amd64.whl",
        "acme_plugin-0.1.0-py3-none-any.whl",
    }
    sdist_builds = [command for command in calls if isinstance(command, stager.CmdLine)]
    assert len(sdist_builds) == 1
    assert str(compiler) in sdist_builds[0]
    assert "native_dep-1.0.tar.gz" in sdist_builds[0]
    assert "--no-binary=:all:" in sdist_builds[0]
    bulk = [
        command
        for command in calls
        if not isinstance(command, stager.CmdLine) and "--find-links" in command
    ]
    assert len(bulk) == 1


# package 在构建期物化完整 payload，安装不再下载或执行安装器。
def test_package_produces_materializable_zip(stager, tmp_path):
    plugin_id = "acme.plugins"
    plugin = write_plugin(tmp_path / "plugin", plugin_id=plugin_id)
    stage = tmp_path / "stage"
    wheelhouse = stage / "wheels" / plugin_id
    lock_path = stage / "locks" / (plugin_id + ".lock.json")
    wheels = [
        write_wheel(wheelhouse, "demo-dep", "1.0"),
        write_wheel(wheelhouse, "acme-plugin", "0.1.0"),
    ]
    lock_path.parent.mkdir(parents=True)
    lock_path.write_text(
        json.dumps(
            {"schema_version": 1, "wheels": [lock_row(row) for row in wheels]},
            indent=2,
        ),
        "utf-8",
    )
    before = (plugin / "plugin.json").read_bytes()
    (stage / "runtime.lock.json").write_text(
        json.dumps({"python_version": "3.12.10", "target_tag": stager.WINDOWS_TAG}),
        "utf-8",
    )
    result = stager.stage_package(stage, plugin)
    assert (plugin / "plugin.json").read_bytes() == before
    archive = Path(result["zip"])
    assert archive.is_file()
    assert result["sha256"] == digest(archive)
    with zipfile.ZipFile(archive) as handle:
        names = set(handle.namelist())
        assert "payloads/" + stager.WINDOWS_TAG + "/dependencies.lock" in names
        assert not any(name.startswith("wheels/") for name in names)
        assert (
            "payloads/" + stager.WINDOWS_TAG + "/site-packages/demo_dep/__init__.py"
            in names
        )
        descriptor = json.loads(handle.read("plugin.json"))
    assert "dependencies" not in descriptor["runtime"]

    store = PackageStore(tmp_path / "data")
    with store.prepare_zip(archive) as prepared:
        spec = store.commit(prepared)
    payload = Path(spec["package_dir"]) / "payloads" / stager.WINDOWS_TAG
    assert payload_digest(payload) == digest(payload / "inventory.json")
    assert (payload / "site-packages/demo_dep/__init__.py").is_file()

    lock_path.write_text(lock_path.read_text("utf-8") + "\n", "utf-8")
    with pytest.raises(stager.StageError, match="different archive already exists"):
        stager.stage_package(stage, plugin)
    assert digest(archive) == result["sha256"]


@pytest.mark.parametrize("fault", ["digest", "dependency", "overlap"])
def test_payload_rejects_invalid_inputs_before_installer(
    stager, tmp_path, monkeypatch, fault
):
    # 摘要、依赖闭包或目标所有权异常必须在安装器运行前失败。
    wheelhouse = tmp_path / "wheels"
    first = write_wheel(wheelhouse, "demo", "1.0")
    paths = [first]
    if fault == "dependency":
        replacement = tmp_path / "replacement.whl"
        with (
            zipfile.ZipFile(first) as source,
            zipfile.ZipFile(replacement, "w") as output,
        ):
            for member in source.infolist():
                value = source.read(member.filename)
                if member.filename.endswith(".dist-info/METADATA"):
                    value += b"Requires-Dist: missing-package>=1\n"
                output.writestr(member, value)
        replacement.replace(first)
    elif fault == "overlap":
        second = write_wheel(wheelhouse, "other", "1.0")
        with zipfile.ZipFile(second, "a") as output:
            output.writestr("demo/__init__.py", "VALUE = 2\n")
        paths.append(second)
    rows = [lock_row(path) for path in paths]
    if fault == "digest":
        rows[0]["sha256"] = "0" * 64
    lock = tmp_path / "lock.json"
    lock.write_text(json.dumps({"schema_version": 1, "wheels": rows}), "utf-8")

    def forbidden_installer(*_args, **_kwargs):
        pytest.fail("invalid inputs reached installer")

    monkeypatch.setattr(stager.venv.EnvBuilder, "create", forbidden_installer)
    with pytest.raises((stager.StageError, ValueError)):
        stager.materialize_payload(
            lock, wheelhouse, stager.WINDOWS_TAG, tmp_path / "payload", "3.12.10"
        )
    assert not (tmp_path / "payload").exists()


# 单插件失败只记录错误，其余插件继续并写出汇总报告。
def test_all_keeps_going_after_failure(stager, tmp_path, monkeypatch):
    stage = tmp_path / "stage"
    stage.mkdir()
    good = tmp_path / "good"
    good.mkdir()
    bad = tmp_path / "bad"
    bad.mkdir()

    def fake_lock(_stage, plugin, **_kwargs):
        if Path(plugin).name == "bad":
            raise stager.StageError("download_failed", "no matching wheel")
        return {"wheels": 2, "bytes": 100}

    def fake_package(_stage, _plugin):
        return {"zip": str(tmp_path / "good.zip"), "sha256": "a" * 64}

    monkeypatch.setattr(stager, "stage_lock", fake_lock)
    monkeypatch.setattr(stager, "stage_package", fake_package)
    report = stager.stage_all(
        stage,
        plugins=[
            {"id": "good", "path": str(good)},
            {"id": "bad", "path": str(bad)},
        ],
    )
    assert [entry["status"] for entry in report["entries"]] == ["ok", "error"]
    assert report["entries"][0]["wheels"] == 2
    assert report["entries"][1]["error"] == "download_failed"
    saved = json.loads((stage / "report.json").read_text("utf-8"))
    assert saved["release_verified"] is False
    assert [entry["id"] for entry in saved["entries"]] == ["good", "bad"]


# runtime 锁记录版本、官方来源、stdlib 与 PSF 许可摘要。
def test_runtime_lock_fields(stager, tmp_path, monkeypatch):
    artifact = tmp_path / "python-3.12.10-embed-amd64.zip"
    with zipfile.ZipFile(artifact, "w") as archive:
        archive.writestr("LICENSE.txt", "PSF license")
        archive.writestr("python.exe", "MZ")
        archive.writestr("python312.zip", "")
    sdk = tmp_path / "ohmymeme_plugin_sdk"
    sdk.mkdir()
    (sdk / "bootstrap.py").write_text("", "utf-8")
    stage = tmp_path / "stage"
    stage.mkdir()
    recorded = {}

    def fake_build_runtime(
        lock_path, artifact_path, sdk_root, destination, launcher_input=None
    ):
        recorded.update(
            {
                "lock": json.loads(Path(lock_path).read_text("utf-8")),
                "artifact": str(artifact_path),
                "sdk": str(sdk_root),
                "destination": str(destination),
                "launcher": launcher_input,
            }
        )
        return {"schema_version": 1}

    monkeypatch.setattr(stager.runtime_builder, "build_runtime", fake_build_runtime)
    result = stager.stage_runtime(stage, artifact, sdk)
    lock = recorded["lock"]
    assert lock["schema_version"] == 1
    assert lock["python_version"] == "3.12.10"
    assert lock["target_tag"] == stager.WINDOWS_TAG
    assert lock["executable"] == "python.exe"
    assert lock["stdlib_paths"] == ["python312.zip"]
    assert lock["artifact"]["filename"] == artifact.name
    assert lock["artifact"]["sha256"] == digest(artifact)
    assert lock["artifact"]["source"]["url"] == (
        "https://www.python.org/ftp/python/3.12.10/" "python-3.12.10-embed-amd64.zip"
    )
    assert lock["artifact"]["source"]["sha256"] == digest(artifact)
    license_row = lock["artifact"]["licenses"][0]
    assert license_row["expression"] == "PSF-2.0"
    license_path = stage / license_row["path"]
    assert license_path.is_file()
    assert license_row["sha256"] == digest(license_path)
    assert "launcher" not in lock
    assert recorded["destination"] == str(stage / "runtime")
    assert recorded["launcher"] is None
    assert result["launcher"] is False


# 缺少 cmake 时 launcher 编译明确报 toolchain_missing。
def test_launcher_requires_toolchain(stager, tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()

    def missing(command, **_kwargs):
        raise FileNotFoundError(command[0])

    with pytest.raises(stager.StageError) as error:
        stager.stage_launcher(stage, stage / "launcher", run=missing)
    assert error.value.reason == "toolchain_missing"
