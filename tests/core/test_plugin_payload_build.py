import base64
import csv
import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path
from unittest.mock import Mock

import pytest


# 加载独立构建工具，不启动命令或导入插件。
@pytest.fixture
def builder(monkeypatch):
    path = Path(__file__).resolve().parents[2] / "plugins/tools/payload/runtime.py"
    monkeypatch.syspath_prepend(str(path.parents[1]))
    spec = importlib.util.spec_from_file_location("payload_builder_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    from payload.common import BuildRequired

    module.BuildRequired = BuildRequired
    return module


@pytest.fixture
def wheel_builder(builder):
    from payload import wheels

    return wheels


# 发布库存不保留临时路径，也不能误删独立工具。
def test_strip_build_paths(tmp_path, wheel_builder):
    info = tmp_path / "demo.dist-info"
    info.mkdir()
    (info / "direct_url.json").write_text("file:///private")
    (tmp_path / "bin").mkdir()
    python = tmp_path / "python.exe"
    (tmp_path / "bin/demo.exe").write_bytes(
        b"MZ#!" + str(tmp_path / "pythonw.exe").encode()
    )
    with zipfile.ZipFile(tmp_path / "bin/demo.exe", "a") as wrapper:
        wrapper.writestr("__main__.py", "pass")
    (tmp_path / "bin/sub").mkdir()
    script = tmp_path / "bin/sub/demo.py"
    script.write_bytes(b"#!" + str(python).encode() + b"\nprint(42)")
    (tmp_path / "bin/helper").write_bytes(b"standalone")
    record = info / "RECORD"
    record.write_text(
        "demo.dist-info/direct_url.json,,\n../../bin/demo.exe,,\n"
        "../../bin/helper,,\n../../bin/sub/demo.py,,\n"
    )
    wheel_builder.strip_build_paths(tmp_path, python)
    assert not (info / "direct_url.json").exists()
    assert not (tmp_path / "bin/demo.exe").exists()
    assert (tmp_path / "bin/helper").is_file()
    assert script.read_bytes() == b"#!python\nprint(42)"
    assert [row[0] for row in csv.reader(record.read_text().splitlines())] == [
        "bin/helper",
        "bin/sub/demo.py",
    ]


def test_payload_builder_responsibilities(builder, wheel_builder):
    for name in (
        "wheel_metadata",
        "wheel_target_paths",
        "claim_wheel_paths",
        "validate_wheels",
        "build_payload",
    ):
        assert not hasattr(builder, name)
        assert getattr(wheel_builder, name).__module__ == "payload.wheels"


# 写入真实字节锁，测试描述符必须使用原字节摘要。
def save(path, value):
    path.write_text(json.dumps(value), "utf-8")


# 构造带摘要的本地许可材料和仅记录的来源信息。
def provenance(tmp_path):
    license_file = tmp_path / "COPYING"
    license_file.write_bytes(b"fixture license material")
    return {
        "source": {"url": "https://example.invalid/source", "sha256": "a" * 64},
        "licenses": [
            {
                "path": "COPYING",
                "sha256": hashlib.sha256(license_file.read_bytes()).hexdigest(),
                "expression": "MIT",
            }
        ],
    }


# 最小 wheel 仅用于元数据校验，绝不交给真实 pip。
def wheel(house, name, version="1.0", requirements=(), tag="py3-none-any"):
    path = house / f"{name}-{version}-{tag}.whl"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            f"{name}-{version}.dist-info/METADATA",
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
            "Requires-Python: >=3.12\n"
            + "".join(f"Requires-Dist: {value}\n" for value in requirements),
        )
        archive.writestr(f"{name}/__init__.py", "")
    return {
        "filename": path.name,
        "distribution": name,
        "version": version,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


# 标准入口 wheel 依赖目标限定 dep 和由 runtime 供应的 SDK。
@pytest.fixture
def inputs(tmp_path):
    house = tmp_path / "wheelhouse"
    house.mkdir()
    evidence = provenance(tmp_path)
    plugin = wheel(
        house,
        "demo_plugin",
        requirements=[
            'dep[feature]>=1; sys_platform == "win32"',
            'other; sys_platform == "linux"',
            "ohmymeme-plugin-sdk>=2,<3",
        ],
    )
    dependency = wheel(house, "dep", requirements=['leaf==1.0; extra == "feature"'])
    leaf = wheel(house, "leaf")
    lock = {
        "schema_version": 1,
        "target_tag": "cp312-cp312-win_amd64",
        "python_version": "3.12.14",
        "sdk_version": "2.0.0",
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


# 构造含真实 RECORD 的离线安装输入。
def offline_wheel(tmp_path, target):
    house = tmp_path / "wheelhouse"
    house.mkdir()
    wheel_path = house / "demo_plugin-1.0-py3-none-any.whl"
    files = {
        "demo_plugin/__init__.py": b"value = 42\n",
        "demo_plugin-1.0.dist-info/METADATA": (
            b"Metadata-Version: 2.1\nName: demo-plugin\nVersion: 1.0\n\n"
        ),
        "demo_plugin-1.0.dist-info/WHEEL": (
            b"Wheel-Version: 1.0\nGenerator: fixture\n"
            b"Root-Is-Purelib: true\nTag: py3-none-any\n\n"
        ),
    }
    record = io.StringIO(newline="")
    writer = csv.writer(record, lineterminator="\n")
    for name, content in files.items():
        digest = (
            base64.urlsafe_b64encode(hashlib.sha256(content).digest())
            .rstrip(b"=")
            .decode()
        )
        writer.writerow((name, "sha256=" + digest, len(content)))
    writer.writerow(("demo_plugin-1.0.dist-info/RECORD", "", ""))
    with zipfile.ZipFile(wheel_path, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
        archive.writestr("demo_plugin-1.0.dist-info/RECORD", record.getvalue())
    evidence = provenance(tmp_path)
    lock = {
        "schema_version": 1,
        "target_tag": target,
        "python_version": "3.12.14",
        "sdk_version": "3.0.0",
        "plugin": {"distribution": "demo-plugin", "version": "1.0", **evidence},
        "wheels": [
            {
                "filename": wheel_path.name,
                "distribution": "demo-plugin",
                "version": "1.0",
                "sha256": hashlib.sha256(wheel_path.read_bytes()).hexdigest(),
                **evidence,
            }
        ],
    }
    lock_path = tmp_path / "payload.lock.json"
    save(lock_path, lock)
    return lock_path, wheel_path, files


# 真正的合成 wheel 经临时离线安装器展开，不依赖当前环境有 pip。
def test_payload_real_offline_wheel(builder, wheel_builder, tmp_path):
    lock_path, wheel_path, files = offline_wheel(tmp_path, "cp312-cp312-win_amd64")
    out = tmp_path / "output"
    wheel_builder.build_payload(lock_path, wheel_path.parent, out)
    assert (out / "site-packages/demo_plugin/__init__.py").read_bytes() == files[
        "demo_plugin/__init__.py"
    ]
    assert (
        json.loads((out / "inventory.json").read_text("utf-8"))["provenance"][
            "release_verified"
        ]
        is False
    )


# 贯通 CI 归档、真实离线安装、ZIP 命名和宿主静态准入，不导入入口。
def test_offline_archive_to_installable_zip(builder, tmp_path):
    from build import main

    from ohmymeme.adapters.plugins.package_store import PackageStore

    tag = "py3-none-any"
    path, wheel_file, files = offline_wheel(tmp_path, tag)
    plugin = tmp_path / "plugins/demo"
    plugin.mkdir(parents=True)
    sdk = tmp_path / "packages/plugin-sdk"
    sdk.mkdir(parents=True)
    (sdk / "pyproject.toml").write_text('[project]\nversion = "3.0.0"\n')
    (plugin / "pyproject.toml").write_text(
        '[project]\nname = "demo-plugin"\nversion = "1.0"\n'
        '[project.entry-points."ohmymeme.plugins.v3"]\n'
        '"vendor.demo" = "demo_plugin:create_plugin"\n'
    )
    save(
        plugin / "plugin.json",
        {
            "schema_version": 3,
            "id": "vendor.demo",
            "version": "1.0",
            "display_name": "Demo",
            "engines": {"host_api": ">=3,<4"},
            "runtime": {
                "entry_point": {
                    "group": "ohmymeme.plugins.v3",
                    "name": "vendor.demo",
                    "value": "demo_plugin:create_plugin",
                },
                "payloads": [{"tag": tag, "root": "payloads/portable"}],
            },
            "actions": [],
        },
    )
    archive = tmp_path / "inputs.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("revision", "a" * 40)
        for item in (path, wheel_file, tmp_path / "COPYING"):
            bundle.write(
                item, f"vendor.demo/{tag}/{item.relative_to(tmp_path).as_posix()}"
            )
    output = tmp_path / "out"
    main(
        [
            "checks",
            "--repository",
            str(tmp_path),
            "pack",
            "--inputs-archive",
            str(archive),
            "--inputs-sha256",
            builder.digest(archive),
            "--revision",
            "a" * 40,
            "--staging-root",
            str(tmp_path / "staging"),
            "--out",
            str(output),
        ]
    )
    package = output / f"OhMyMeme-extension-vendor.demo-v1.0-{tag}.zip"
    with PackageStore(tmp_path / "data").prepare_zip(package) as prepared:
        payload = prepared.package_dir / "payloads/portable"
        module = "demo_plugin/__init__.py"
        assert (payload / "site-packages" / module).read_bytes() == files[module]
        assert (payload / "dependencies.lock").read_bytes() == path.read_bytes()


# 通用插件不能借构建机环境决策，解释器锁也不能接受通用标签。
def test_portable_lock_rejects_platform_inputs(builder, wheel_builder, inputs):
    path, house, lock = inputs
    lock["target_tag"] = "py3-none-any"
    save(path, lock)
    with pytest.raises(ValueError, match="unsupported target tag"):
        builder.read_build_lock(path)
    with pytest.raises(ValueError, match="platform-dependent requirement"):
        wheel_builder.validate_wheels(path, house, lock)
    lock["wheel_platforms"] = ["win_amd64"]
    with pytest.raises(ValueError, match="cannot select native"):
        wheel_builder.validate_wheels(path, house, lock)


# 未启用的可选工具无需随包安装；实际输出仍须全部可移植。
def test_portable_output_guard(builder, wheel_builder, inputs, tmp_path):
    path, house, lock = inputs
    lock["target_tag"] = "py3-none-any"
    row = wheel(
        house,
        "demo_plugin",
        requirements=['dep; extra == "cli" and sys_platform == "win32"'],
    )
    lock["wheels"] = [{**lock["wheels"][0], **row}]
    save(path, lock)
    with pytest.raises(ValueError, match="native output"):
        wheel_builder.build_payload(path, house, tmp_path / "out", run=fake_install)
    assert not (tmp_path / "out").exists()
    row = wheel(house, "demo_plugin", requirements=['dep; python_version < "3.12"'])
    lock["wheels"][0].update(row)
    with pytest.raises(ValueError, match="platform-dependent"):
        wheel_builder.validate_wheels(path, house, lock)


# 镜像获取只在显式请求时使用，模拟响应并验证错误摘要不会落盘。
def test_explicit_mirror_fetch_is_hash_checked(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[2] / "plugins/tools")
    )
    from payload.wheels import DependencyError, fetch_wheelhouse

    filename = "demo-1.0-py3-none-any.whl"
    content = b"synthetic wheel bytes"
    rows = [{"filename": filename, "sha256": hashlib.sha256(content).hexdigest()}]
    calls = []

    def opener(url, timeout):
        calls.append(url)
        if url.endswith("/demo/"):
            return io.BytesIO(
                f'<a href="https://files.example/{filename}">wheel</a>'.encode()
            )
        return io.BytesIO(content)

    target = tmp_path / "downloaded"
    fetch_wheelhouse(
        rows,
        tmp_path / "empty",
        ["https://mirror.example/simple"],
        target,
        opener=opener,
    )
    assert (target / filename).read_bytes() == content
    assert len(calls) == 2
    rows[0]["sha256"] = "0" * 64
    with pytest.raises(DependencyError):
        fetch_wheelhouse(
            rows,
            tmp_path / "empty",
            ["https://mirror.example/simple"],
            tmp_path / "bad",
            opener=opener,
        )
    assert not (tmp_path / "bad").exists()


def test_build_mirror_fallback_rechecks_hash(wheel_builder, tmp_path):
    filename = "demo-1.0-py3-none-any.whl"
    data = b"verified wheel"
    rows = [{"filename": filename, "sha256": hashlib.sha256(data).hexdigest()}]
    seen = []

    def opener(url, timeout):
        seen.append(url)
        if url.endswith("/demo/"):
            return io.BytesIO(f'<a href="{filename}">wheel</a>'.encode())
        return io.BytesIO(b"tampered" if "first.example" in url else data)

    output = tmp_path / "output"
    wheel_builder.fetch_wheelhouse(
        rows,
        tmp_path / "local",
        ["https://first.example/simple", "https://second.example/simple"],
        output,
        opener=opener,
    )
    assert (output / filename).read_bytes() == data
    assert any("first.example" in url for url in seen)
    assert any("second.example" in url for url in seen)


@pytest.mark.parametrize(
    "index",
    [
        "http://example.com/simple",
        "https://user:secret@example.com/simple",
        "https://example.com/simple?query=1",
        "https://example.com/simple#fragment",
    ],
)
def test_build_mirror_rejects_unsafe_index(wheel_builder, tmp_path, index):
    with pytest.raises(wheel_builder.DependencyError, match="lock_invalid"):
        wheel_builder.fetch_wheelhouse(
            [], tmp_path / "local", [index], tmp_path / "out", opener=Mock()
        )
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    "filename,target,expected",
    [
        ("demo-1.0-py3-none-any.whl", "cp312-cp312-win_amd64", True),
        ("demo-1.0-cp38-abi3-win_amd64.whl", "cp312-cp312-win_amd64", True),
        ("demo-1.0-cp313-cp313-win_amd64.whl", "cp312-cp312-win_amd64", False),
        (
            "demo-1.0-cp312-cp312-manylinux_2_17_x86_64.whl",
            "cp312-cp312-linux_x86_64",
            True,
        ),
    ],
)
# 新构建库按目标检查 wheel，而非使用当前机器平台猜测。
def test_build_wheel_target_tags(filename, target, expected, monkeypatch):
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[2] / "plugins/tools")
    )
    from payload.wheels import wheel_matches_tag

    assert wheel_matches_tag(filename, target) is expected


@pytest.mark.parametrize(
    "filename,target,expected",
    [
        ("demo-1.0-py2-none-any.whl", "cp312-cp312-win_amd64", False),
        ("demo-1.0-py312-none-any.whl", "cp312-cp312-win_amd64", True),
        ("demo-1.0-py313-none-any.whl", "cp312-cp312-win_amd64", False),
        ("demo-1.0-cp313-abi3-win_amd64.whl", "cp312-cp312-win_amd64", False),
        ("demo-1.0-cp312-cp312-win_amd64.whl", "py3-none-any", False),
        (
            "demo-1.0-cp312-cp312-macosx_11_0_arm64.whl",
            "cp312-cp312-macosx_aarch64",
            True,
        ),
        (
            "demo-1.0-cp312-cp312-macosx_10_9_universal2.whl",
            "cp312-cp312-macosx_x86_64",
            True,
        ),
        ("demo.whl", "py3-none-any", False),
    ],
)
def test_build_wheel_additional_platform_tags(
    wheel_builder, filename, target, expected
):
    assert wheel_builder.wheel_matches_tag(filename, target) is expected


@pytest.mark.parametrize(
    "name",
    [
        "../escape.py",
        "/absolute.py",
        "demo/nul.py",
        "demo/trailing.",
        "demo:stream",
        "DEMO/__init__.py",
    ],
)
def test_build_wheel_archive_rejects_unsafe_members(wheel_builder, tmp_path, name):
    path = tmp_path / "demo-1.0-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as archive:
        for member in (
            "demo/__init__.py",
            "demo-1.0.dist-info/METADATA",
            "demo-1.0.dist-info/WHEEL",
            "demo-1.0.dist-info/RECORD",
            name,
        ):
            archive.writestr(member, "fixture")
    with pytest.raises(wheel_builder.DependencyError, match="wheel_unsafe"):
        wheel_builder.validate_wheel_archive(path)


@pytest.mark.parametrize("scheme", ["data", "unknown"])
def test_build_wheel_archive_rejects_unsafe_scheme(wheel_builder, tmp_path, scheme):
    path = tmp_path / "demo-1.0-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as archive:
        for member in (
            "demo-1.0.dist-info/METADATA",
            "demo-1.0.dist-info/WHEEL",
            "demo-1.0.dist-info/RECORD",
            f"demo-1.0.data/{scheme}/payload",
        ):
            archive.writestr(member, "fixture")
    with pytest.raises(wheel_builder.DependencyError, match="wheel_unsafe"):
        wheel_builder.validate_wheel_archive(path)


@pytest.mark.parametrize(
    "field,value",
    [("filename", "../demo.whl"), ("sha256", "A" * 64), ("tag", "invalid")],
)
def test_build_dependency_lock_rejects_invalid_fields(
    wheel_builder, tmp_path, field, value
):
    row = {
        "distribution": "demo",
        "version": "1.0",
        "filename": "demo-1.0-py3-none-any.whl",
        "sha256": "0" * 64,
        "tag": "py3-none-any",
    }
    row[field] = value
    path = tmp_path / "lock.json"
    save(path, {"schema_version": 1, "wheels": [row]})
    with pytest.raises(wheel_builder.DependencyError, match="lock_invalid"):
        wheel_builder.read_dependency_lock(path)


# 完整 closure 验证后才调用离线安装器，产物锁和所有文件可被运行期摘要校验消费。
def test_payload_locked_offline_build(builder, wheel_builder, inputs, tmp_path):
    lock_path, house, _lock = inputs
    run = Mock(side_effect=fake_install)
    out = tmp_path / "output"
    row = wheel_builder.build_payload(lock_path, house, out, "payload/win", run=run)
    argv = run.call_args.args[0]
    assert "installer" in Path(argv[0]).parts
    assert argv[1:5] == ["-m", "pip", "--isolated", "install"]
    assert {"--no-index", "--no-deps", "--no-compile"}.issubset(argv)
    assert argv[argv.index("--platform") + 1] == "win_amd64"
    assert argv[argv.index("--python-version") + 1] == "3.12.14"
    assert len([arg for arg in argv if arg.endswith(".whl")]) == 3
    assert row == {
        "tag": "cp312-cp312-win_amd64",
        "root": "payload/win",
        "lock_sha256": builder.digest(lock_path),
    }
    assert (out / "dependencies.lock").read_bytes() == lock_path.read_bytes()
    inventory = json.loads((out / "inventory.json").read_text("utf-8"))
    assert inventory["provenance"]["release_verified"] is False
    for name, digest in inventory["files"].items():
        assert builder.digest(out / name) == digest
    assert "site-packages/dep.pyd" in inventory["files"]
    assert "licenses/COPYING" in inventory["files"]
    assert json.loads((out / "runtime.env.json").read_text()) == {
        "schema_version": 1,
        "dll_dirs": [],
    }


@pytest.mark.parametrize(
    "failure",
    [
        "closure",
        "version",
        "wheel_hash",
        "plugin_missing",
        "tag",
        "unknown_target",
        "license",
        "license_hash",
        "source",
        "sdk",
        "extra_wheel",
        "portable_target",
        "python_version",
        "wheel_platform",
        "wheel_path",
        "dll_path",
        "host_wheel",
    ],
)
# 错误锁必须在 pip 前 fail-closed，DLL 输出错误则在 staging 中拒绝发布。
def test_invalid_payload_lock(builder, wheel_builder, inputs, tmp_path, failure):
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
        lock["wheels"][0].update(
            wheel(house, "demo_plugin", tag="cp312-cp312-linux_x86_64")
        )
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
        wheel_builder.build_payload(path, house, out, run=run)
    assert not out.exists()
    assert not list(tmp_path.glob("payload-build-*"))
    if failure != "dll_path":
        run.assert_not_called()


# 闭包中的 extras 继续传播到传递依赖，版本冲突不能因名称存在而放行。
def test_transitive_version_conflict(builder, wheel_builder, inputs, tmp_path):
    path, house, lock = inputs
    row = wheel(house, "leaf", version="2.0")
    lock["wheels"][2].update(row)
    save(path, lock)
    run = Mock()
    with pytest.raises(builder.BuildRequired, match="version mismatch"):
        wheel_builder.build_payload(path, house, tmp_path / "out", run=run)
    run.assert_not_called()


# 可移植 wheel 中偷带原生二进制即使摘要已锁定仍必须拒绝。
def test_portable_wheel_with_native_is_rejected(
    builder, wheel_builder, inputs, tmp_path
):
    path, house, lock = inputs
    row = lock["wheels"][0]
    archive_path = house / row["filename"]
    with zipfile.ZipFile(archive_path, "a") as archive:
        archive.writestr("demo_plugin/native.pyd", b"mock native")
    row["sha256"] = builder.digest(archive_path)
    save(path, lock)
    run = Mock()
    with pytest.raises(builder.BuildRequired, match="portable wheel"):
        wheel_builder.build_payload(path, house, tmp_path / "out", run=run)
    run.assert_not_called()


# pip 失败不会发布半个 payload，也不留 staging。
def test_pip_failure_is_atomic(builder, wheel_builder, inputs, tmp_path):
    path, house, _lock = inputs
    run = Mock(side_effect=subprocess.CalledProcessError(1, "mock-pip"))
    with pytest.raises(subprocess.CalledProcessError):
        wheel_builder.build_payload(path, house, tmp_path / "out", run=run)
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
    lock = {
        "schema_version": 1,
        "target_tag": "cp312-cp312-win_amd64",
        "python_version": "3.12.14",
        "executable": "python.exe",
        "stdlib_paths": ["Lib"],
        "artifact": {
            "filename": artifact.name,
            "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
            **provenance(tmp_path),
        },
    }
    lock_path = tmp_path / "runtime.lock.json"
    save(lock_path, lock)
    sdk = tmp_path / "sdk"
    sdk.mkdir()
    (sdk / "bootstrap.py").write_bytes(b"# mock executor")
    return lock_path, artifact, sdk, lock


# 终端别名只在锁明确要求时跳过，其他目录仍拒绝大小写冲突。
@pytest.mark.parametrize("directory", ["share/terminfo", "lib"])
def test_runtime_terminal_aliases(builder, tmp_path, directory):
    path, artifact, sdk, lock = runtime_inputs(tmp_path)
    with zipfile.ZipFile(artifact, "a") as archive:
        for name in ("E/Eterm", "e/eterm"):
            archive.writestr(f"python/{directory}/{name}", b"alias")
    lock["artifact"]["sha256"] = builder.digest(artifact)
    save(path, lock)
    out = tmp_path / "out"
    with pytest.raises(builder.BuildRequired, match="duplicate runtime archive path"):
        builder.build_runtime(path, artifact, sdk, out)
    lock["omit_terminfo"] = True
    save(path, lock)
    if directory == "lib":
        with pytest.raises(builder.BuildRequired, match="duplicate runtime archive path"):
            builder.build_runtime(path, artifact, sdk, out)
    else:
        builder.build_runtime(path, artifact, sdk, out)
        assert not (out / "python/python/share/terminfo").exists()


@pytest.mark.parametrize("archive_format", ["zip", "tar"])
# SDK 和解释器标准布局纳入库存，但没有真实运行或发布验收。
def test_runtime_artifact_materialization(
    builder, tmp_path, monkeypatch, archive_format
):
    lock_path, artifact, sdk, _lock = runtime_inputs(tmp_path, archive_format)
    spawn = Mock(side_effect=AssertionError("must not execute runtime or fetch"))
    monkeypatch.setattr(subprocess, "run", spawn)
    out = tmp_path / "out"
    result = builder.build_runtime(lock_path, artifact, sdk, out)
    assert result["executable"] == "python/python.exe"
    assert result["provenance"]["release_verified"] is False
    inventory = json.loads((out / "inventory.json").read_text())
    assert inventory["files"]["executor/ohmymeme_plugin_sdk/bootstrap.py"] == (
        builder.digest(sdk / "bootstrap.py")
    )
    assert (out / "python" / "Lib" / "os.py").is_file()
    assert (out / "runtime.lock").read_bytes() == lock_path.read_bytes()
    spawn.assert_not_called()


def test_managed_runtime_seals_explicit_uv_with_full_python(builder, tmp_path):
    lock_path, artifact, sdk, lock = runtime_inputs(tmp_path)
    with zipfile.ZipFile(artifact, "a") as archive:
        archive.writestr("Lib/venv/__init__.py", b"# mock full interpreter")
    lock["artifact"]["sha256"] = builder.digest(artifact)
    uv = tmp_path / "uv.exe"
    uv.write_bytes(b"synthetic uv")
    lock["managed_environment"] = {
        "offline": True,
        "uv": {"filename": uv.name, "sha256": builder.digest(uv), **provenance(tmp_path)},
    }
    save(lock_path, lock)
    out = tmp_path / "out"
    result = builder.build_runtime(lock_path, artifact, sdk, out, uv_input=uv)
    assert result["managed_environment"] == {
        "python": "python/python.exe", "uv": "tools/uv.exe", "offline": True, "indexes": [],
    }
    inventory = json.loads((out / "inventory.json").read_text())
    assert inventory["files"]["tools/uv.exe"] == builder.digest(uv)
    with pytest.raises(builder.BuildRequired, match="uv lock and input"):
        builder.build_runtime(lock_path, artifact, sdk, tmp_path / "missing")


@pytest.mark.parametrize("archive_format", ["zip", "tar"])
@pytest.mark.parametrize(
    "malicious",
    [
        "../escape",
        "/absolute",
        "C:/evil",
        "bad\\name",
        ".. /escape",
        "NUL",
        "folder./data",
    ],
)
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
            info.external_attr = 0o120777 << 16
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
    "failure", ["hash", "license", "stdlib", "executable", "target"]
)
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
def test_cli_missing_inputs(builder, tmp_path, capsys, monkeypatch):
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[2] / "plugins/tools")
    )
    from build import main

    with pytest.raises(SystemExit) as error:
        main(
            [
                "payload",
                "--lock",
                str(tmp_path / "missing.json"),
                "--wheelhouse",
                str(tmp_path),
                "--out",
                str(tmp_path / "out"),
            ]
        )
    assert error.value.code == 2
    assert "build_required" in capsys.readouterr().err


# 原型与锁定构建的参数不可混用，避免意外忽略安全输入。
def test_cli_rejects_mixed_input_modes(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[2] / "plugins/tools")
    )
    from build import main

    with pytest.raises(SystemExit) as error:
        main(
            [
                "payload",
                "--local-prototype",
                "--lock",
                "ignored",
                "--out",
                str(tmp_path / "out"),
            ]
        )
    assert error.value.code == 2
    assert not (tmp_path / "out").exists()


# 只有传入 --index 才从构建期来源准备 wheelhouse 并交给锁定构建器。
def test_cli_explicit_index_consumed(tmp_path, monkeypatch, capsys):
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[2] / "plugins/tools")
    )
    from build import main
    from payload import common, wheels

    calls = []
    monkeypatch.setattr(
        common,
        "read_build_lock",
        lambda path, *, payload: (path, {"wheels": [{"filename": "one.whl"}]}, b""),
    )

    def fetch(rows, local, indexes, out):
        calls.append((rows, local, indexes))
        return out

    monkeypatch.setattr(wheels, "fetch_wheelhouse", fetch)
    monkeypatch.setattr(
        wheels,
        "build_payload",
        lambda lock, house, out, root: {
            "release_verified": False,
            "wheelhouse": str(house),
        },
    )
    assert (
        main(
            [
                "payload",
                "--lock",
                "lock.json",
                "--wheelhouse",
                "local",
                "--index",
                "https://example.invalid/simple",
                "--out",
                str(tmp_path / "out"),
            ]
        )
        == 0
    )
    assert calls == [
        ([{"filename": "one.whl"}], "local", ["https://example.invalid/simple"])
    ]
    assert json.loads(capsys.readouterr().out)["release_verified"] is False


# 构造 PBS 风格布局和显式归档链接，不在测试宿主创建实际链接。
def linked_runtime_inputs(
    tmp_path, archive_format, links, executable="python/bin/python"
):
    path, artifact, sdk, lock = runtime_inputs(tmp_path, archive_format)
    files = {
        "python/bin/python3.12": b"mock runtime executable",
        "python/lib/os.py": b"mock stdlib",
    }
    if archive_format == "zip":
        with zipfile.ZipFile(artifact, "w") as archive:
            for name, data in files.items():
                info = zipfile.ZipInfo(name)
                info.external_attr = 0o100755 << 16
                archive.writestr(info, data)
            for name, _kind, value in links:
                info = zipfile.ZipInfo(name)
                info.external_attr = 0o120777 << 16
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
    lock.update(
        target_tag="cp312-cp312-linux_x86_64",
        executable=executable,
        stdlib_paths=["python/lib"],
    )
    lock["artifact"]["sha256"] = hashlib.sha256(artifact.read_bytes()).hexdigest()
    save(path, lock)
    return path, artifact, sdk, lock


@pytest.mark.parametrize("archive_format", ["zip", "tar"])
# 内部链式 python alias 可直接作为 executable，库存记录原目标和最终普通文件。
def test_runtime_internal_link_alias_executable(builder, tmp_path, archive_format):
    links = [
        ("python/bin/python", "symlink", "python3"),
        ("python/bin/python3", "symlink", "python3.12"),
    ]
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
        "kind": "symlink",
        "original_target": "python3",
        "target": "python/bin/python3",
        "resolved_target": "python/bin/python3.12",
        "materialized_as": "copy",
    }
    assert inventory["files"]["python/python/bin/python"] == builder.digest(alias)


# tar hardlink 的目标相对归档根，而非链接所在目录，允许其目标为内部 alias。
def test_runtime_internal_hardlink_executable(builder, tmp_path):
    links = [
        ("python/bin/python", "hardlink", "python/bin/alias"),
        ("python/bin/alias", "symlink", "python3.12"),
    ]
    path, artifact, sdk, _lock = linked_runtime_inputs(tmp_path, "tar", links)
    out = tmp_path / "out"
    result = builder.build_runtime(path, artifact, sdk, out)
    inventory = json.loads((out / "inventory.json").read_text())
    assert inventory["links"]["python/python/bin/python"]["kind"] == "hardlink"
    assert (out / result["executable"]).read_bytes() == b"mock runtime executable"
    assert not (out / result["executable"]).is_symlink()


@pytest.mark.parametrize("archive_format", ["zip", "tar"])
@pytest.mark.parametrize(
    "failure",
    [
        "escape",
        "absolute",
        "host_drive",
        "cycle",
        "self_cycle",
        "missing",
        "directory",
        "directory_parent",
    ],
)
# 不完整、越界、循环和目录链接均不允许发布，也不从宿主寻找目标。
def test_runtime_link_rejections(builder, tmp_path, archive_format, failure):
    values = {
        "escape": "../../../host",
        "absolute": "/usr/bin/python3",
        "host_drive": "C:/Windows/python.exe",
        "missing": "missing",
        "directory": "../lib",
        "self_cycle": "python",
    }
    if failure == "cycle":
        links = [
            ("python/bin/python", "symlink", "other"),
            ("python/bin/other", "symlink", "python"),
        ]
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
    targets = {
        "escape": "../host",
        "missing": "python/bin/missing",
        "directory": "python/lib",
        "cycle": "python/bin/other",
    }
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
        "filename": launcher.name,
        "sha256": hashlib.sha256(image).hexdigest(),
        **provenance(tmp_path),
    }
    save(path, lock)
    return path, artifact, sdk, lock, launcher


# 显式 launcher 与 SDK、原始锁、许可证一同封存，不启动编译器或 launcher。
def test_runtime_launcher_input_sealed(builder, tmp_path, monkeypatch):
    path, artifact, sdk, lock, launcher = launcher_inputs(tmp_path)
    spawn = Mock(side_effect=AssertionError("no compiler or executable"))
    monkeypatch.setattr(subprocess, "run", spawn)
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


@pytest.mark.parametrize(
    "failure",
    [
        "no_input",
        "no_lock",
        "digest",
        "source",
        "license",
        "license_digest",
        "filename",
        "source_not_compiled",
        "architecture",
        "target",
    ],
)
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
        builder.build_runtime(
            path, artifact, sdk, tmp_path / "out", launcher_input=launcher
        )
    assert not (tmp_path / "out").exists()


# CLI 的 launcher 输入按显式参数传递，未配置时不会自动发现编译工具。
def test_runtime_launcher_cli_argument(builder, tmp_path, monkeypatch, capsys):
    path, artifact, sdk, _lock, launcher = launcher_inputs(tmp_path)
    out = tmp_path / "out"
    build = Mock(return_value={"release_verified": False})
    monkeypatch.setattr(builder, "build_runtime", build)
    monkeypatch.setitem(sys.modules, "payload.runtime", builder)
    import payload

    monkeypatch.setattr(payload, "runtime", builder, raising=False)
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[2] / "plugins/tools")
    )
    from build import main

    main(
        [
            "runtime",
            "--lock",
            str(path),
            "--artifact",
            str(artifact),
            "--sdk-root",
            str(sdk),
            "--out",
            str(out),
            "--launcher-input",
            str(launcher),
        ]
    )
    build.assert_called_once_with(
        str(path), str(artifact), str(sdk), str(out), launcher_input=str(launcher)
    )
    assert json.loads(capsys.readouterr().out)["release_verified"] is False


# 更新锁中的 wheel 摘要，使碰撞测试确实针对路径所有权而非旧 hash。
def add_wheel_members(house, row, members):
    path = house / row["filename"]
    with zipfile.ZipFile(path, "a") as archive:
        for name, value in members.items():
            archive.writestr(name, value)
    row["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize(
    "layout",
    [
        "root",
        "purelib",
        "platlib",
        "data",
        "scripts",
        "data_library",
        "file_directory",
        "entrypoint",
        "generated_record",
    ],
)
# 跨 wheel 的潜在目标覆盖在 pip 前拒绝，包括 .data spread 和生成脚本。
def test_payload_wheel_ownership_overlap(
    builder, wheel_builder, inputs, tmp_path, layout
):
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
        left = {
            "demo_plugin-1.0.dist-info/entry_points.txt": (
                "[console_scripts]\nshared = demo_plugin:main\n"
            )
        }
        right = {"dep-1.0.data/scripts/shared": "second"}
    elif layout == "generated_record":
        left = {"dep-1.0.dist-info/INSTALLER": "not dep owner"}
        right = {}
    add_wheel_members(house, first, left)
    add_wheel_members(house, second, right)
    save(path, lock)
    run = Mock(side_effect=AssertionError("overlap must be rejected before pip"))
    with pytest.raises(builder.BuildRequired, match="overlap"):
        wheel_builder.build_payload(path, house, tmp_path / "out", run=run)
    run.assert_not_called()
    assert not (tmp_path / "out").exists()


# namespace 包共享目录而文件互不覆盖时仍可物化，不把目录共享误判为冲突。
def test_payload_wheel_ownership_namespace_allowed(
    builder, wheel_builder, inputs, tmp_path
):
    path, house, lock = inputs
    first, second = lock["wheels"][:2]
    add_wheel_members(house, first, {"namespace/first.py": "first"})
    add_wheel_members(
        house, second, {"dep-1.0.data/platlib/namespace/second.py": "second"}
    )
    save(path, lock)
    run = Mock(side_effect=fake_install)
    wheel_builder.build_payload(path, house, tmp_path / "out", run=run)
    run.assert_called_once()
