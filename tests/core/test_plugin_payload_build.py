import hashlib
import importlib.util
import io
import json
import subprocess
import tarfile
import zipfile
from pathlib import Path
from unittest.mock import Mock

import pytest


# 加载独立构建工具，不启动命令或导入插件。
@pytest.fixture
def builder():
    path = Path(__file__).resolve().parents[2] / "plugins/tools/plugin_payload_build.py"
    spec = importlib.util.spec_from_file_location("payload_builder_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# 写入真实字节锁，测试描述符必须使用原字节摘要。
def save(path, value):
    path.write_text(json.dumps(value), "utf-8")


# 构造带摘要的本地许可材料和仅记录的来源信息。
def provenance(tmp_path):
    license_file = tmp_path / "COPYING"
    license_file.write_bytes(b"fixture license material")
    return {
        "source": {"url": "https://example.invalid/source", "sha256": "a" * 64},
        "licenses": [{"path": "COPYING",
                      "sha256": hashlib.sha256(license_file.read_bytes()).hexdigest(),
                      "expression": "MIT"}],
    }


# 最小 wheel 仅用于元数据校验，绝不交给真实 pip。
def wheel(house, name, version="1.0", requirements=(), tag="py3-none-any"):
    path = house / f"{name}-{version}-{tag}.whl"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{name}-{version}.dist-info/METADATA",
                         f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
                         "Requires-Python: >=3.12\n"
                         + "".join(f"Requires-Dist: {value}\n"
                                   for value in requirements))
        archive.writestr(f"{name}/__init__.py", "")
    return {"filename": path.name, "distribution": name, "version": version,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


# 标准入口 wheel 依赖目标限定 dep 和由 runtime 供应的 SDK。
@pytest.fixture
def inputs(tmp_path):
    house = tmp_path / "wheelhouse"
    house.mkdir()
    evidence = provenance(tmp_path)
    plugin = wheel(house, "demo_plugin", requirements=[
        'dep[feature]>=1; sys_platform == "win32"',
        'other; sys_platform == "linux"',
        "ohmymeme-plugin-sdk>=2,<3",
    ])
    dependency = wheel(house, "dep", requirements=['leaf==1.0; extra == "feature"'])
    leaf = wheel(house, "leaf")
    lock = {
        "schema_version": 1, "target_tag": "cp312-cp312-win_amd64",
        "python_version": "3.12.14", "sdk_version": "2.0.0",
        "plugin": {"distribution": "demo-plugin", "version": "1.0", **evidence},
        "wheels": [dict(row, **evidence) for row in (plugin, dependency, leaf)],
    }
    path = tmp_path / "payload.lock.json"
    save(path, lock)
    return path, house, lock


# mock 只模拟 pip 已安装后的 spread 布局，不能充当真实 wheel 安装验收。
def fake_install(argv, check):
    assert check is True
    site = Path(argv[argv.index("--target") + 1])
    (site / "demo_plugin").mkdir()
    (site / "demo_plugin" / "__init__.py").write_text("", "utf-8")
    (site / "dep.pyd").write_bytes(b"mock native spread")
    (site / "demo_plugin-1.0.dist-info").mkdir()
    (site / "demo_plugin-1.0.dist-info" / "RECORD").write_text("fixture", "utf-8")


# 完整 closure 验证后才调用 mise pip，产物锁和所有文件可被运行期摘要校验消费。
def test_payload_locked_offline_build(builder, inputs, tmp_path):
    lock_path, house, _lock = inputs
    run = Mock(side_effect=fake_install)
    out = tmp_path / "output"
    row = builder.build_payload(lock_path, house, out, "payload/win", run=run)
    argv = run.call_args.args[0]
    assert argv[:8] == ["mise", "exec", "--", "python", "-m", "pip",
                       "--isolated", "install"]
    assert {"--no-index", "--no-deps", "--no-compile"}.issubset(argv)
    assert argv[argv.index("--platform") + 1] == "win_amd64"
    assert argv[argv.index("--python-version") + 1] == "3.12.14"
    assert len([arg for arg in argv if arg.endswith(".whl")]) == 3
    assert row == {"tag": "cp312-cp312-win_amd64", "root": "payload/win",
                   "lock_sha256": builder.digest(lock_path)}
    assert (out / "dependencies.lock").read_bytes() == lock_path.read_bytes()
    inventory = json.loads((out / "inventory.json").read_text("utf-8"))
    assert inventory["provenance"]["release_verified"] is False
    for name, digest in inventory["files"].items():
        assert builder.digest(out / name) == digest
    assert "site-packages/dep.pyd" in inventory["files"]
    assert "licenses/COPYING" in inventory["files"]
    assert json.loads((out / "runtime.env.json").read_text()) == {
        "schema_version": 1, "dll_dirs": []}


@pytest.mark.parametrize("failure", [
    "closure", "version", "wheel_hash", "plugin_missing", "tag", "unknown_target",
    "license", "license_hash", "source", "sdk", "extra_wheel", "portable_target",
    "python_version", "wheel_platform", "wheel_path", "dll_path", "host_wheel",
])
# 错误锁必须在 pip 前 fail-closed，DLL 输出错误则在 staging 中拒绝发布。
def test_invalid_payload_lock(builder, inputs, tmp_path, failure):
    path, house, lock = inputs
    if failure == "closure":
        lock["wheels"].pop()
    elif failure == "version":
        lock["wheels"][1]["version"] = "9.0"
    elif failure == "wheel_hash":
        lock["wheels"][0]["sha256"] = "0" * 64
    elif failure == "plugin_missing":
        lock["plugin"]["distribution"] = "absent"
    elif failure == "tag":
        lock["wheels"][0].update(wheel(
            house, "demo_plugin", tag="cp312-cp312-linux_x86_64"))
    elif failure == "unknown_target":
        lock["target_tag"] = "cp312-cp312-mystery"
    elif failure == "license":
        lock["wheels"][0]["licenses"] = []
    elif failure == "license_hash":
        lock["wheels"][0]["licenses"][0]["sha256"] = "0" * 64
    elif failure == "source":
        lock["plugin"]["source"] = {}
    elif failure == "sdk":
        lock["sdk_version"] = "1.0"
    elif failure == "extra_wheel":
        lock["wheels"].append(dict(wheel(house, "unused"), **provenance(tmp_path)))
    elif failure == "portable_target":
        lock["target_tag"] = "py3-none-any"
    elif failure == "python_version":
        lock["python_version"] = "3.12"
    elif failure == "wheel_platform":
        lock["wheel_platforms"] = ["linux_x86_64"]
    elif failure == "wheel_path":
        lock["wheels"][0]["filename"] = "../wheel.whl"
    elif failure == "dll_path":
        lock["dll_dirs"] = ["../host"]
    else:
        lock["wheels"].append(dict(wheel(house, "ohmymeme"), **provenance(tmp_path)))
    save(path, lock)
    run = Mock(side_effect=fake_install)
    out = tmp_path / "rejected"
    with pytest.raises((builder.BuildRequired, ValueError)):
        builder.build_payload(path, house, out, run=run)
    assert not out.exists()
    assert not list(tmp_path.glob("payload-build-*"))
    if failure != "dll_path":
        run.assert_not_called()


# 闭包中的 extras 继续传播到传递依赖，版本冲突不能因名称存在而放行。
def test_transitive_version_conflict(builder, inputs, tmp_path):
    path, house, lock = inputs
    row = wheel(house, "leaf", version="2.0")
    lock["wheels"][2].update(row)
    save(path, lock)
    run = Mock()
    with pytest.raises(builder.BuildRequired, match="version mismatch"):
        builder.build_payload(path, house, tmp_path / "out", run=run)
    run.assert_not_called()


# 可移植 wheel 中偷带原生二进制即使摘要已锁定仍必须拒绝。
def test_portable_wheel_with_native_is_rejected(builder, inputs, tmp_path):
    path, house, lock = inputs
    row = lock["wheels"][0]
    archive_path = house / row["filename"]
    with zipfile.ZipFile(archive_path, "a") as archive:
        archive.writestr("demo_plugin/native.pyd", b"mock native")
    row["sha256"] = builder.digest(archive_path)
    save(path, lock)
    run = Mock()
    with pytest.raises(builder.BuildRequired, match="portable wheel"):
        builder.build_payload(path, house, tmp_path / "out", run=run)
    run.assert_not_called()


# pip 失败不会发布半个 payload，也不留 staging。
def test_pip_failure_is_atomic(builder, inputs, tmp_path):
    path, house, _lock = inputs
    run = Mock(side_effect=subprocess.CalledProcessError(1, "mock-pip"))
    with pytest.raises(subprocess.CalledProcessError):
        builder.build_payload(path, house, tmp_path / "out", run=run)
    assert not (tmp_path / "out").exists()
    assert not list(tmp_path.glob("payload-build-*"))


# runtime fixture 的解释器仅占位，不会被执行；URL 不会发起下载。
def runtime_inputs(tmp_path, archive_format="zip", malicious=None):
    filename = "runtime.zip" if archive_format == "zip" else "runtime.tar.gz"
    artifact = tmp_path / filename
    files = {"python.exe": b"not executable", "Lib/os.py": b"mock stdlib"}
    if malicious:
        files[malicious] = b"escape"
    if archive_format == "zip":
        with zipfile.ZipFile(artifact, "w") as archive:
            for name, data in files.items():
                info = zipfile.ZipInfo("placeholder")
                info.filename = name
                archive.writestr(info, data)
    else:
        with tarfile.open(artifact, "w:gz") as archive:
            for name, data in files.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
    lock = {"schema_version": 1, "target_tag": "cp312-cp312-win_amd64",
            "python_version": "3.12.14", "executable": "python.exe",
            "stdlib_paths": ["Lib"],
            "artifact": {"filename": artifact.name,
                         "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
                         **provenance(tmp_path)}}
    lock_path = tmp_path / "runtime.lock.json"
    save(lock_path, lock)
    sdk = tmp_path / "sdk"
    sdk.mkdir()
    (sdk / "bootstrap.py").write_bytes(b"# mock executor")
    return lock_path, artifact, sdk, lock


@pytest.mark.parametrize("archive_format", ["zip", "tar"])
# SDK 和解释器标准布局纳入库存，但没有真实运行或发布验收。
def test_runtime_artifact_materialization(
    builder, tmp_path, monkeypatch, archive_format
):
    lock_path, artifact, sdk, _lock = runtime_inputs(tmp_path, archive_format)
    spawn = Mock(side_effect=AssertionError("must not execute runtime or fetch"))
    monkeypatch.setattr(builder.subprocess, "run", spawn)
    out = tmp_path / "out"
    result = builder.build_runtime(lock_path, artifact, sdk, out)
    assert result["executable"] == "python/python.exe"
    assert result["provenance"]["release_verified"] is False
    inventory = json.loads((out / "inventory.json").read_text())
    assert inventory["files"]["executor/ohmymeme_plugin_sdk/bootstrap.py"] == (
        builder.digest(sdk / "bootstrap.py"))
    assert (out / "python" / "Lib" / "os.py").is_file()
    assert (out / "runtime.lock").read_bytes() == lock_path.read_bytes()
    spawn.assert_not_called()


@pytest.mark.parametrize("archive_format", ["zip", "tar"])
@pytest.mark.parametrize(
    "malicious", ["../escape", "/absolute", "C:/evil", "bad\\name",
                  ".. /escape", "NUL", "folder./data"])
# zip/tar 均严格拒绝路径逃逸，失败不发布目标。
def test_runtime_archive_paths(builder, tmp_path, archive_format, malicious):
    path, artifact, sdk, _lock = runtime_inputs(tmp_path, archive_format, malicious)
    with pytest.raises(builder.BuildRequired, match="path"):
        builder.build_runtime(path, artifact, sdk, tmp_path / "out")
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("archive_format", ["zip", "tar"])
# 原有拒绝用例改为真正越界链接，内部文件别名由下方新测试覆盖。
def test_runtime_archive_symlink(builder, tmp_path, archive_format):
    path, artifact, sdk, lock = runtime_inputs(tmp_path, archive_format)
    if archive_format == "zip":
        with zipfile.ZipFile(artifact, "a") as archive:
            info = zipfile.ZipInfo("link")
            info.external_attr = (0o120777 << 16)
            archive.writestr(info, "../host")
    else:
        with tarfile.open(artifact, "w:gz") as archive:
            info = tarfile.TarInfo("link")
            info.type = tarfile.SYMTYPE
            info.linkname = "../host"
            archive.addfile(info)
    lock["artifact"]["sha256"] = builder.digest(artifact)
    save(path, lock)
    with pytest.raises(builder.BuildRequired, match="link path"):
        builder.build_runtime(path, artifact, sdk, tmp_path / "out")


@pytest.mark.parametrize(
    "failure", ["hash", "license", "stdlib", "executable", "target"])
# artifact 摘要、许可和显式布局不满足时不能物化发布目录。
def test_runtime_invalid_inputs(builder, tmp_path, failure):
    path, artifact, sdk, lock = runtime_inputs(tmp_path)
    if failure == "hash":
        lock["artifact"]["sha256"] = "0" * 64
    elif failure == "license":
        lock["artifact"]["licenses"] = []
    elif failure == "stdlib":
        lock["stdlib_paths"] = ["missing"]
    elif failure == "executable":
        lock["executable"] = "../host.exe"
    else:
        lock["target_tag"] = "cp312-cp312-unknown"
    save(path, lock)
    with pytest.raises(builder.BuildRequired):
        builder.build_runtime(path, artifact, sdk, tmp_path / "out")
    assert not (tmp_path / "out").exists()


# 缺离线来源 CLI 明确返回 build_required，不生成虚构成功结果。
def test_cli_missing_inputs(builder, tmp_path, capsys):
    with pytest.raises(SystemExit) as error:
        builder.main(["payload", "--lock", str(tmp_path / "missing.json"),
                      "--wheelhouse", str(tmp_path), "--out", str(tmp_path / "out")])
    assert error.value.code == 2
    assert "build_required" in capsys.readouterr().err


# 构造 PBS 风格布局和显式归档链接，不在测试宿主创建实际链接。
def linked_runtime_inputs(
    tmp_path, archive_format, links, executable="python/bin/python"
):
    path, artifact, sdk, lock = runtime_inputs(tmp_path, archive_format)
    files = {"python/bin/python3.12": b"mock runtime executable",
             "python/lib/os.py": b"mock stdlib"}
    if archive_format == "zip":
        with zipfile.ZipFile(artifact, "w") as archive:
            for name, data in files.items():
                info = zipfile.ZipInfo(name)
                info.external_attr = (0o100755 << 16)
                archive.writestr(info, data)
            for name, _kind, value in links:
                info = zipfile.ZipInfo(name)
                info.external_attr = (0o120777 << 16)
                archive.writestr(info, value)
    else:
        with tarfile.open(artifact, "w:gz") as archive:
            for name, data in files.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                info.mode = 0o755
                archive.addfile(info, io.BytesIO(data))
            for name, kind, value in links:
                info = tarfile.TarInfo(name)
                info.type = tarfile.LNKTYPE if kind == "hardlink" else tarfile.SYMTYPE
                info.linkname = value
                archive.addfile(info)
    lock.update(target_tag="cp312-cp312-linux_x86_64", executable=executable,
                stdlib_paths=["python/lib"])
    lock["artifact"]["sha256"] = hashlib.sha256(artifact.read_bytes()).hexdigest()
    save(path, lock)
    return path, artifact, sdk, lock


@pytest.mark.parametrize("archive_format", ["zip", "tar"])
# 内部链式 python alias 可直接作为 executable，库存记录原目标和最终普通文件。
def test_runtime_internal_link_alias_executable(builder, tmp_path, archive_format):
    links = [("python/bin/python", "symlink", "python3"),
             ("python/bin/python3", "symlink", "python3.12")]
    path, artifact, sdk, _lock = linked_runtime_inputs(tmp_path, archive_format, links)
    out = tmp_path / "out"
    result = builder.build_runtime(path, artifact, sdk, out)
    assert result["executable"] == "python/python/bin/python"
    assert result["provenance"]["release_verified"] is False
    alias = out / result["executable"]
    assert alias.read_bytes() == b"mock runtime executable"
    assert not alias.is_symlink()
    inventory = json.loads((out / "inventory.json").read_text())
    declaration = inventory["links"]["python/python/bin/python"]
    assert declaration == {
        "kind": "symlink", "original_target": "python3",
        "target": "python/bin/python3", "resolved_target": "python/bin/python3.12",
        "materialized_as": "copy",
    }
    assert inventory["files"]["python/python/bin/python"] == builder.digest(alias)


# tar hardlink 的目标相对归档根，而非链接所在目录，允许其目标为内部 alias。
def test_runtime_internal_hardlink_executable(builder, tmp_path):
    links = [("python/bin/python", "hardlink", "python/bin/alias"),
             ("python/bin/alias", "symlink", "python3.12")]
    path, artifact, sdk, _lock = linked_runtime_inputs(tmp_path, "tar", links)
    out = tmp_path / "out"
    result = builder.build_runtime(path, artifact, sdk, out)
    inventory = json.loads((out / "inventory.json").read_text())
    assert inventory["links"]["python/python/bin/python"]["kind"] == "hardlink"
    assert (out / result["executable"]).read_bytes() == b"mock runtime executable"
    assert not (out / result["executable"]).is_symlink()


@pytest.mark.parametrize("archive_format", ["zip", "tar"])
@pytest.mark.parametrize("failure", [
    "escape", "absolute", "host_drive", "cycle", "self_cycle", "missing",
    "directory", "directory_parent",
])
# 不完整、越界、循环和目录链接均不允许发布，也不从宿主寻找目标。
def test_runtime_link_rejections(builder, tmp_path, archive_format, failure):
    values = {"escape": "../../../host", "absolute": "/usr/bin/python3",
              "host_drive": "C:/Windows/python.exe", "missing": "missing",
              "directory": "../lib", "self_cycle": "python"}
    if failure == "cycle":
        links = [("python/bin/python", "symlink", "other"),
                 ("python/bin/other", "symlink", "python")]
    elif failure == "directory_parent":
        links = [("python/lib", "symlink", "bin")]
    else:
        links = [("python/bin/python", "symlink", values[failure])]
    path, artifact, sdk, _lock = linked_runtime_inputs(tmp_path, archive_format, links)
    with pytest.raises(builder.BuildRequired, match="link"):
        builder.build_runtime(path, artifact, sdk, tmp_path / "out")
    assert not (tmp_path / "out").exists()
    assert not list(tmp_path.glob("runtime-build-*"))


@pytest.mark.parametrize("failure", ["escape", "cycle", "missing", "directory"])
# hardlink 同样受归档根约束，不能借 tar 语义访问主机或制造链接环。
def test_runtime_hardlink_rejections(builder, tmp_path, failure):
    targets = {"escape": "../host", "missing": "python/bin/missing",
               "directory": "python/lib", "cycle": "python/bin/other"}
    links = [("python/bin/python", "hardlink", targets[failure])]
    if failure == "cycle":
        links.append(("python/bin/other", "hardlink", "python/bin/python"))
    path, artifact, sdk, _lock = linked_runtime_inputs(tmp_path, "tar", links)
    with pytest.raises(builder.BuildRequired, match="link"):
        builder.build_runtime(path, artifact, sdk, tmp_path / "out")
    assert not (tmp_path / "out").exists()


# launcher fixture 只有合成 PE 头，绝不是可发布二进制或实际编译证据。
def launcher_inputs(tmp_path):
    path, artifact, sdk, lock = runtime_inputs(tmp_path)
    launcher = tmp_path / "worker-launcher.exe"
    image = bytearray(128)
    image[:2] = b"MZ"
    image[60:64] = (64).to_bytes(4, "little")
    image[64:68] = b"PE\0\0"
    image[68:70] = (0x8664).to_bytes(2, "little")
    launcher.write_bytes(image)
    lock["launcher"] = {
        "filename": launcher.name, "sha256": hashlib.sha256(image).hexdigest(),
        **provenance(tmp_path),
    }
    save(path, lock)
    return path, artifact, sdk, lock, launcher


# 显式 launcher 与 SDK、原始锁、许可证一同封存，不启动编译器或 launcher。
def test_runtime_launcher_input_sealed(builder, tmp_path, monkeypatch):
    path, artifact, sdk, lock, launcher = launcher_inputs(tmp_path)
    spawn = Mock(side_effect=AssertionError("no compiler or executable"))
    monkeypatch.setattr(builder.subprocess, "run", spawn)
    out = tmp_path / "out"
    result = builder.build_runtime(path, artifact, sdk, out, launcher_input=launcher)
    assert result["launcher"] == "launcher/worker-launcher.exe"
    assert result["launcher_sha256"] == lock["launcher"]["sha256"]
    assert (out / result["launcher"]).read_bytes() == launcher.read_bytes()
    inventory = json.loads((out / "inventory.json").read_text())
    assert inventory["files"][result["launcher"]] == builder.digest(launcher)
    assert "executor/ohmymeme_plugin_sdk/bootstrap.py" in inventory["files"]
    assert (out / "runtime.lock").read_bytes() == path.read_bytes()
    assert result["provenance"]["release_verified"] is False
    spawn.assert_not_called()


@pytest.mark.parametrize("failure", [
    "no_input", "no_lock", "digest", "source", "license", "license_digest",
    "filename", "source_not_compiled", "architecture", "target",
])
# 缺证据、源码伪装和不同架构 launcher 都不能混入 runtime。
def test_runtime_launcher_rejections(builder, tmp_path, failure):
    path, artifact, sdk, lock, launcher = launcher_inputs(tmp_path)
    if failure == "no_input":
        launcher = None
    elif failure == "no_lock":
        lock.pop("launcher")
    elif failure == "digest":
        launcher.write_bytes(b"changed")
    elif failure == "source":
        lock["launcher"].pop("source")
    elif failure == "license":
        lock["launcher"]["licenses"] = []
    elif failure == "license_digest":
        (tmp_path / "COPYING").write_bytes(b"changed")
    elif failure == "filename":
        lock["launcher"]["filename"] = "different.exe"
    elif failure == "source_not_compiled":
        launcher.write_bytes(b"int main(void) { return 0; }")
        lock["launcher"]["sha256"] = builder.digest(launcher)
    elif failure == "architecture":
        lock["target_tag"] = "cp312-cp312-win_arm64"
    else:
        lock["target_tag"] = "cp312-cp312-linux_x86_64"
    save(path, lock)
    with pytest.raises(builder.BuildRequired):
        builder.build_runtime(path, artifact, sdk, tmp_path / "out",
                              launcher_input=launcher)
    assert not (tmp_path / "out").exists()


# CLI 的 launcher 输入按显式参数传递，未配置时不会自动发现编译工具。
def test_runtime_launcher_cli_argument(builder, tmp_path, monkeypatch, capsys):
    path, artifact, sdk, _lock, launcher = launcher_inputs(tmp_path)
    out = tmp_path / "out"
    build = Mock(return_value={"release_verified": False})
    monkeypatch.setattr(builder, "build_runtime", build)
    builder.main(["runtime", "--lock", str(path), "--artifact", str(artifact),
                  "--sdk-root", str(sdk), "--out", str(out),
                  "--launcher-input", str(launcher)])
    build.assert_called_once_with(str(path), str(artifact), str(sdk), str(out),
                                  launcher_input=str(launcher))
    assert json.loads(capsys.readouterr().out)["release_verified"] is False


# 更新锁中的 wheel 摘要，使碰撞测试确实针对路径所有权而非旧 hash。
def add_wheel_members(house, row, members):
    path = house / row["filename"]
    with zipfile.ZipFile(path, "a") as archive:
        for name, value in members.items():
            archive.writestr(name, value)
    row["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("layout", [
    "root", "purelib", "platlib", "data", "scripts", "data_library",
    "file_directory", "entrypoint", "generated_record",
])
# 跨 wheel 的潜在目标覆盖在 pip 前拒绝，包括 .data spread 和生成脚本。
def test_payload_wheel_ownership_overlap(builder, inputs, tmp_path, layout):
    path, house, lock = inputs
    first, second = lock["wheels"][:2]
    left = {"shared.py": "first"}
    right = {"shared.py": "second"}
    if layout in ("purelib", "platlib", "data"):
        right = {f"dep-1.0.data/{layout}/shared.py": "second"}
    elif layout == "scripts":
        left = {"demo_plugin-1.0.data/scripts/tool": "first"}
        right = {"dep-1.0.data/data/bin/tool": "second"}
    elif layout == "data_library":
        right = {"dep-1.0.data/data/lib/python/shared.py": "second"}
    elif layout == "file_directory":
        left = {"shared": "file"}
        right = {"shared/module.py": "nested file"}
    elif layout == "entrypoint":
        left = {"demo_plugin-1.0.dist-info/entry_points.txt":
                "[console_scripts]\nshared = demo_plugin:main\n"}
        right = {"dep-1.0.data/scripts/shared": "second"}
    elif layout == "generated_record":
        left = {"dep-1.0.dist-info/INSTALLER": "not dep owner"}
        right = {}
    add_wheel_members(house, first, left)
    add_wheel_members(house, second, right)
    save(path, lock)
    run = Mock(side_effect=AssertionError("overlap must be rejected before pip"))
    with pytest.raises(builder.BuildRequired, match="overlap"):
        builder.build_payload(path, house, tmp_path / "out", run=run)
    run.assert_not_called()
    assert not (tmp_path / "out").exists()


# namespace 包共享目录而文件互不覆盖时仍可物化，不把目录共享误判为冲突。
def test_payload_wheel_ownership_namespace_allowed(builder, inputs, tmp_path):
    path, house, lock = inputs
    first, second = lock["wheels"][:2]
    add_wheel_members(house, first, {"namespace/first.py": "first"})
    add_wheel_members(house, second,
                      {"dep-1.0.data/platlib/namespace/second.py": "second"})
    save(path, lock)
    run = Mock(side_effect=fake_install)
    builder.build_payload(path, house, tmp_path / "out", run=run)
    run.assert_called_once()
