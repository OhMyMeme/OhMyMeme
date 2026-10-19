import hashlib
import json
import stat
import warnings
import zipfile
from pathlib import Path

import pytest

from ohmymeme.core.plugins.dependency_materializer import (
    DependencyError,
    LocalWheelSource,
    fetch_verified,
    materialize,
    read_lock,
    validate_wheel_archive,
    wheel_matches_tag,
)
from ohmymeme.core.plugins.isolated_runtime import IsolatedRuntime, payload_digest


# 计算测试文件摘要。
def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# 生成最小合规的 wheel 成员集合。
def wheel_members(distribution="demo", version="1.0", module="demo"):
    dist_info = f"{distribution}-{version}.dist-info"
    return {
        f"{module}/__init__.py": "VALUE = 1\n",
        f"{dist_info}/METADATA": (
            f"Metadata-Version: 2.1\nName: {distribution}\nVersion: {version}\n"
        ),
        f"{dist_info}/WHEEL": (
            "Wheel-Version: 1.0\nGenerator: test\n"
            "Root-Is-Purelib: true\nTag: py3-none-any\n"
        ),
        f"{dist_info}/RECORD": "",
    }


# 写入合成 wheel 并返回路径。
def build_wheel(
    directory,
    filename=None,
    members=None,
    distribution="demo",
    version="1.0",
    module="demo",
):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    filename = filename or f"{distribution}-{version}-py3-none-any.whl"
    path = directory / filename
    content = (
        wheel_members(distribution, version, module) if members is None else members
    )
    with zipfile.ZipFile(path, "w") as archive:
        for name, value in content.items():
            archive.writestr(name, value)
    return path


# 生成锁条目，可按需覆盖字段。
def lock_row(path, tag="py3-none-any", distribution="demo", version="1.0"):
    return {
        "distribution": distribution,
        "version": version,
        "filename": Path(path).name,
        "sha256": digest(path),
        "tag": tag,
    }


# 写入依赖锁并返回原始字节。
def write_lock(path, rows):
    raw = json.dumps(
        {"schema_version": 1, "wheels": rows}, ensure_ascii=False, indent=2
    ).encode("utf-8")
    Path(path).write_bytes(raw)
    return raw


# 列出只可能由物化产生的临时目录残留。
def leftovers(parent):
    return sorted(
        path.name
        for path in Path(parent).iterdir()
        if ".tmp-" in path.name or ".wheels-" in path.name
    )


# 构造不启动解释器的 runtime 根。
def runtime_fixture(tmp_path):
    root = tmp_path / "runtime"
    (root / "python").mkdir(parents=True)
    (root / "python" / "python.exe").write_bytes(b"fixture")
    bootstrap = root / "executor" / "ohmymeme_plugin_sdk" / "bootstrap.py"
    bootstrap.parent.mkdir(parents=True)
    bootstrap.write_text("", "utf-8")
    (root / "runtime.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "executable": "python/python.exe",
                "sdk_root": "executor",
                "python_version": "3.12",
                "revision": "fixture",
                "stdlib_paths": ["python"],
            }
        ),
        "utf-8",
    )
    return IsolatedRuntime(root)


# 成功物化后库存摘要与描述符解析都必须通过。
def test_materialize_success_matches_runtime_checks(tmp_path):
    wheel = build_wheel(
        tmp_path / "wheels",
        members={
            **wheel_members(),
            "demo-1.0.data/purelib/demo_extra.py": "EXTRA = 2\n",
        },
    )
    lock = tmp_path / "dependencies.lock"
    raw = write_lock(lock, [lock_row(wheel)])
    target = tmp_path / "payloads" / "py3-none-any"
    result = materialize(
        lock, "py3-none-any", target, [LocalWheelSource(tmp_path / "wheels")]
    )
    lock_sha256 = hashlib.sha256(raw).hexdigest()
    assert result == {"tag": "py3-none-any", "lock_sha256": lock_sha256, "root": target}
    site = target / "site-packages"
    assert (site / "demo" / "__init__.py").read_text("utf-8") == "VALUE = 1\n"
    assert (site / "demo_extra.py").read_text("utf-8") == "EXTRA = 2\n"
    assert (site / "demo-1.0.dist-info" / "RECORD").is_file()
    assert (target / "dependencies.lock").read_bytes() == raw
    assert json.loads((target / "runtime.env.json").read_text("utf-8")) == {
        "schema_version": 1,
        "dll_dirs": [],
    }
    inventory = json.loads((target / "inventory.json").read_text("utf-8"))
    assert inventory["schema_version"] == 1
    assert inventory["provenance"] == {
        "kind": "installed-wheels",
        "release_verified": False,
        "runtime_execution": "untested",
        "lock_sha256": lock_sha256,
    }
    assert inventory["files"]["site-packages/demo/__init__.py"] == digest(
        site / "demo" / "__init__.py"
    )
    assert "inventory.json" not in inventory["files"]
    assert payload_digest(target) == digest(target / "inventory.json")
    descriptor = {
        "id": "demo.plugin",
        "runtime": {
            "payloads": [
                {
                    "tag": "py3-none-any",
                    "root": "payloads/py3-none-any",
                    "lock_sha256": lock_sha256,
                }
            ]
        },
    }
    spec = runtime_fixture(tmp_path).resolve_descriptor(descriptor, tmp_path)
    assert spec.payloadroot == target
    assert leftovers(tmp_path / "payloads") == []


# 锁摘要不符时拒绝并清理全部临时产物。
def test_hash_mismatch_removes_outputs(tmp_path):
    wheel = build_wheel(tmp_path / "wheels")
    row = lock_row(wheel)
    row["sha256"] = "0" * 64
    lock = tmp_path / "dependencies.lock"
    write_lock(lock, [row])
    target = tmp_path / "payload"
    with pytest.raises(DependencyError) as error:
        materialize(
            lock, "py3-none-any", target, [LocalWheelSource(tmp_path / "wheels")]
        )
    assert error.value.reason == "hash_mismatch"
    assert not target.exists()
    assert leftovers(tmp_path) == []


# 目标标签与 wheel 文件名不匹配时不下载也不落盘。
def test_tag_mismatch_before_fetch(tmp_path):
    filename = "demo-1.0-cp312-cp312-manylinux_2_17_x86_64.whl"
    wheel = build_wheel(tmp_path / "wheels", filename=filename)
    lock = tmp_path / "dependencies.lock"
    write_lock(lock, [lock_row(wheel, tag="cp312-cp312-win_amd64")])
    target = tmp_path / "payload"
    with pytest.raises(DependencyError) as error:
        materialize(
            lock,
            "cp312-cp312-win_amd64",
            target,
            [LocalWheelSource(tmp_path / "wheels")],
        )
    assert error.value.reason == "tag_mismatch"
    assert not target.exists()
    assert leftovers(tmp_path) == []


# 所有来源都缺 wheel 时统一报 wheel_missing。
def test_missing_wheel_in_all_sources(tmp_path):
    wheel = build_wheel(tmp_path / "wheels")
    lock = tmp_path / "dependencies.lock"
    write_lock(lock, [lock_row(wheel)])
    with pytest.raises(DependencyError) as error:
        materialize(
            lock,
            "py3-none-any",
            tmp_path / "payload",
            [
                LocalWheelSource(tmp_path / "first"),
                LocalWheelSource(tmp_path / "second"),
            ],
        )
    assert error.value.reason == "wheel_missing"
    assert leftovers(tmp_path) == []


# 首个来源缺 wheel 时按顺序使用后续来源。
def test_later_source_supplies_wheel(tmp_path):
    wheel = build_wheel(tmp_path / "wheels")
    lock = tmp_path / "dependencies.lock"
    write_lock(lock, [lock_row(wheel)])
    target = tmp_path / "payload"
    materialize(
        lock,
        "py3-none-any",
        target,
        [LocalWheelSource(tmp_path / "empty"), LocalWheelSource(tmp_path / "wheels")],
    )
    assert (target / "site-packages" / "demo" / "__init__.py").is_file()


@pytest.mark.parametrize(
    "name",
    [
        "../escape.py",
        "/absolute.py",
        "demo/nul.py",
        "demo/trailing.",
        "demo:stream",
    ],
)
# 归档成员路径在任何解压前拒绝。
def test_unsafe_member_names_rejected(tmp_path, name):
    path = tmp_path / "demo-1.0-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as archive:
        for member, value in wheel_members().items():
            archive.writestr(member, value)
        archive.writestr(name, "bad")
    with pytest.raises(DependencyError) as error:
        validate_wheel_archive(path)
    assert error.value.reason == "wheel_unsafe"


# ZIP 符号链接不得被当作普通文件解压。
def test_symlink_member_rejected(tmp_path):
    path = tmp_path / "demo-1.0-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as archive:
        for member, value in wheel_members().items():
            archive.writestr(member, value)
        info = zipfile.ZipInfo("demo/link.py")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(info, "demo/__init__.py")
    with pytest.raises(DependencyError) as error:
        validate_wheel_archive(path)
    assert error.value.reason == "wheel_unsafe"


# 大小写重复成员同样视为重复。
def test_duplicate_member_rejected(tmp_path):
    path = tmp_path / "demo-1.0-py3-none-any.whl"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with zipfile.ZipFile(path, "w") as archive:
            for member, value in wheel_members().items():
                archive.writestr(member, value)
            archive.writestr("DEMO/__init__.py", "duplicate")
    with pytest.raises(DependencyError) as error:
        validate_wheel_archive(path)
    assert error.value.reason == "wheel_unsafe"


@pytest.mark.parametrize("scheme", ["data", "unknown"])
# 未知数据目录与 data scheme 仍拒绝。
def test_data_scheme_members_rejected(tmp_path, scheme):
    members = wheel_members()
    members[f"demo-1.0.data/{scheme}/payload.txt"] = "x"
    path = build_wheel(tmp_path / "wheels", members=members)
    with pytest.raises(DependencyError) as error:
        validate_wheel_archive(path)
    assert error.value.reason == "wheel_unsafe"


# scripts 数据目录成员校验后跳过，不写入 site-packages。
def test_data_scripts_skipped(tmp_path):
    members = wheel_members()
    members["demo-1.0.data/scripts/tool.py"] = "print('tool')\n"
    wheel = build_wheel(tmp_path / "wheels", members=members)
    lock = tmp_path / "dependencies.lock"
    write_lock(lock, [lock_row(wheel)])
    target = tmp_path / "payload"
    result = materialize(
        lock, "py3-none-any", target, [LocalWheelSource(tmp_path / "wheels")]
    )
    site = target / "site-packages"
    assert result["root"] == target
    assert not (site / "tool.py").exists()
    assert not any(path.name == "tool.py" for path in site.rglob("*"))
    assert payload_digest(target) == digest(target / "inventory.json")


# headers 数据目录成员校验后跳过，不影响物化摘要。
def test_data_headers_skipped(tmp_path):
    members = wheel_members()
    members["demo-1.0.data/headers/demo.h"] = "#pragma once\n"
    wheel = build_wheel(tmp_path / "wheels", members=members)
    lock = tmp_path / "dependencies.lock"
    write_lock(lock, [lock_row(wheel)])
    target = tmp_path / "payload"
    materialize(lock, "py3-none-any", target, [LocalWheelSource(tmp_path / "wheels")])
    site = target / "site-packages"
    assert not any(path.suffix == ".h" for path in site.rglob("*"))
    assert payload_digest(target) == digest(target / "inventory.json")


# data 数据目录在物化阶段仍整体拒绝。
def test_data_scheme_data_rejected_on_materialize(tmp_path):
    members = wheel_members()
    members["demo-1.0.data/data/x.txt"] = "x"
    wheel = build_wheel(tmp_path / "wheels", members=members)
    lock = tmp_path / "dependencies.lock"
    write_lock(lock, [lock_row(wheel)])
    with pytest.raises(DependencyError) as error:
        materialize(
            lock,
            "py3-none-any",
            tmp_path / "payload",
            [LocalWheelSource(tmp_path / "wheels")],
        )
    assert error.value.reason == "wheel_unsafe"


# 原生目标标签可带纯 Python wheel 完成物化。
def test_pure_python_wheel_materializes_for_native_tag(tmp_path):
    wheel = build_wheel(tmp_path / "wheels")
    lock = tmp_path / "dependencies.lock"
    write_lock(lock, [lock_row(wheel, tag="cp312-cp312-win_amd64")])
    target = tmp_path / "payloads" / "cp312-cp312-win_amd64"
    result = materialize(
        lock,
        "cp312-cp312-win_amd64",
        target,
        [LocalWheelSource(tmp_path / "wheels")],
    )
    assert result["tag"] == "cp312-cp312-win_amd64"
    assert (target / "site-packages" / "demo" / "__init__.py").is_file()


# 两个 wheel 写同一路径时整体拒绝且不留目标目录。
def test_conflicting_wheels_rejected(tmp_path):
    wheels = tmp_path / "wheels"
    first = build_wheel(wheels, distribution="alpha", module="shared")
    second = build_wheel(wheels, distribution="beta", module="shared")
    lock = tmp_path / "dependencies.lock"
    write_lock(lock, [lock_row(first), lock_row(second, distribution="beta")])
    target = tmp_path / "out" / "payload"
    with pytest.raises(DependencyError) as error:
        materialize(lock, "py3-none-any", target, [LocalWheelSource(wheels)])
    assert error.value.reason == "wheel_unsafe"
    assert not target.exists()
    assert list(target.parent.iterdir()) == []


# 取消在开始前生效，同样不留任何临时目录。
def test_cancelled_materialize_leaves_no_residue(tmp_path):
    wheel = build_wheel(tmp_path / "wheels")
    lock = tmp_path / "dependencies.lock"
    write_lock(lock, [lock_row(wheel)])
    target = tmp_path / "payload"
    with pytest.raises(DependencyError) as error:
        materialize(
            lock,
            "py3-none-any",
            target,
            [LocalWheelSource(tmp_path / "wheels")],
            cancelled=lambda: True,
        )
    assert error.value.reason == "cancelled"
    assert not target.exists()
    assert leftovers(tmp_path) == []


# 已存在的目标目录不被覆盖。
def test_target_exists_is_preserved(tmp_path):
    wheel = build_wheel(tmp_path / "wheels")
    lock = tmp_path / "dependencies.lock"
    write_lock(lock, [lock_row(wheel)])
    target = tmp_path / "payload"
    target.mkdir()
    (target / "keep.txt").write_text("keep", "utf-8")
    with pytest.raises(DependencyError) as error:
        materialize(
            lock, "py3-none-any", target, [LocalWheelSource(tmp_path / "wheels")]
        )
    assert error.value.reason == "target_exists"
    assert (target / "keep.txt").read_text("utf-8") == "keep"
    assert leftovers(tmp_path) == []


# 下载回调接口按文件名返回字节块并复用摘要校验。
def test_fetch_verified_streams_from_opener(tmp_path):
    data = b"wheel-content"

    # 仅返回内存块，不访问网络。
    def opener(filename):
        assert filename == "demo-1.0-py3-none-any.whl"
        return [data[:5], data[5:]]

    path = fetch_verified(
        opener,
        tmp_path / "downloads",
        "demo-1.0-py3-none-any.whl",
        hashlib.sha256(data).hexdigest(),
    )
    assert path.read_bytes() == data


# 读取锁保留原始字节。
def test_read_lock_returns_raw_bytes(tmp_path):
    wheel = build_wheel(tmp_path / "wheels")
    lock = tmp_path / "dependencies.lock"
    raw = write_lock(lock, [lock_row(wheel)])
    document, actual = read_lock(lock)
    assert actual == raw
    assert document["wheels"][0]["filename"] == wheel.name


# 生成可用于参数化锁条目的默认行。
def _row(**changes):
    value = {
        "distribution": "demo",
        "version": "1.0",
        "filename": "demo-1.0-py3-none-any.whl",
        "sha256": "0" * 64,
        "tag": "py3-none-any",
    }
    value.update(changes)
    return value


@pytest.mark.parametrize(
    "document",
    [
        {"schema_version": 2, "wheels": []},
        {"schema_version": 1, "wheels": {}},
        {"schema_version": 1, "wheels": [{"filename": "demo.whl"}]},
        {"schema_version": 1, "wheels": [_row(filename="../demo.whl")]},
        {"schema_version": 1, "wheels": [_row(filename="demo-1.0.zip")]},
        {"schema_version": 1, "wheels": [_row(sha256="A" * 64)]},
        {"schema_version": 1, "wheels": [_row(tag="invalid")]},
        {"schema_version": 1, "wheels": [_row(), _row()]},
    ],
)
# 锁字段类型、文件名、摘要与重复项违规统一报 lock_invalid。
def test_read_lock_rejects_invalid_documents(tmp_path, document):
    path = tmp_path / "dependencies.lock"
    path.write_text(json.dumps(document), "utf-8")
    with pytest.raises(DependencyError) as error:
        read_lock(path)
    assert error.value.reason == "lock_invalid"


@pytest.mark.parametrize(
    "filename,tag,expected",
    [
        ("demo-1.0-py3-none-any.whl", "py3-none-any", True),
        ("demo-1.0-py2.py3-none-any.whl", "py3-none-any", True),
        ("demo-1.0-cp312-cp312-win_amd64.whl", "cp312-cp312-win_amd64", True),
        ("demo-1.0-cp312-cp312-win32.whl", "cp312-cp312-win_amd64", False),
        ("demo-1.0-cp312-cp312-win_amd64.whl", "cp312-cp312-linux_x86_64", False),
        (
            "demo-1.0-cp312-cp312-manylinux_2_17_x86_64.whl",
            "cp312-cp312-linux_x86_64",
            True,
        ),
        (
            "demo-1.0-cp312-cp312-musllinux_1_2_x86_64.whl",
            "cp312-cp312-linux_x86_64",
            True,
        ),
        (
            "demo-1.0-cp312-cp312-linux_x86_64.whl",
            "cp312-cp312-linux_x86_64",
            True,
        ),
        (
            "demo-1.0-cp312-cp312-manylinux_2_17_aarch64.whl",
            "cp312-cp312-linux_x86_64",
            False,
        ),
        (
            "demo-1.0-cp312-cp312-macosx_11_0_arm64.whl",
            "cp312-cp312-macosx_aarch64",
            True,
        ),
        (
            "demo-1.0-cp312-cp312-macosx_11_0_x86_64.whl",
            "cp312-cp312-macosx_aarch64",
            False,
        ),
        (
            "demo-1.0-cp312-cp312-macosx_10_9_universal2.whl",
            "cp312-cp312-macosx_x86_64",
            True,
        ),
        (
            "demo-1.0-cp312-cp312-macosx_10_9_universal2.whl",
            "cp312-cp312-macosx_aarch64",
            True,
        ),
        ("demo-1.0-cp38-abi3-win_amd64.whl", "cp312-cp312-win_amd64", True),
        ("demo-1.0-cp312-abi3-win_amd64.whl", "cp312-cp312-win_amd64", True),
        ("demo-1.0-cp313-abi3-win_amd64.whl", "cp312-cp312-win_amd64", False),
        ("demo-1.0-cp312-cp312-win_amd64.whl", "py3-none-any", False),
        ("demo-1.0-py3-none-any.whl", "cp312-cp312-win_amd64", True),
        ("demo-1.0-py2.py3-none-any.whl", "cp312-cp312-win_amd64", True),
        ("demo-1.0-py3-none-any.whl", "cp312-cp312-linux_x86_64", True),
        ("demo-1.0-py2.py3-none-any.whl", "cp312-cp312-linux_x86_64", True),
        ("demo-1.0-py3-none-any.whl", "cp312-cp312-macosx_aarch64", True),
        ("demo-1.0-py2.py3-none-any.whl", "cp312-cp312-macosx_aarch64", True),
        ("demo-1.0-py2-none-any.whl", "cp312-cp312-win_amd64", False),
        ("demo-1.0-py312-none-any.whl", "cp312-cp312-win_amd64", True),
        ("demo-1.0-py313-none-any.whl", "cp312-cp312-win_amd64", False),
        ("demo-1.0-cp311-cp311-win_amd64.whl", "cp312-cp312-win_amd64", False),
        ("demo-1.0-cp310-abi3-win_amd64.whl", "cp312-cp312-win_amd64", True),
        (
            "demo-1.0-cp312.cp313-cp312-win_amd64.whl",
            "cp312-cp312-win_amd64",
            True,
        ),
        (
            "demo-1.0-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
            "cp312-cp312-linux_x86_64",
            True,
        ),
        ("demo-1.0-1-py3-none-any.whl", "py3-none-any", True),
        ("demo.whl", "py3-none-any", False),
    ],
)
# wheel 标签匹配覆盖纯包、abi3、Linux 发行版族与 macOS 架构族。
def test_wheel_matches_tag_table(filename, tag, expected):
    assert wheel_matches_tag(filename, tag) is expected
