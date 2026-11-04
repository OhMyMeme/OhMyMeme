import hashlib
import importlib.util
import json
import zipfile
from pathlib import Path

import pytest

from ohmymeme.core.plugins.dependency_install import prepare_dependencies
from ohmymeme.core.plugins.dependency_materializer import (
    DependencyError,
    LocalWheelSource,
    materialize,
)
from ohmymeme.core.plugins.isolated_runtime import payload_digest
from ohmymeme.core.plugins.package_store import PackageStore, PackageStoreError


# 加载独立打包工具，不运行 CLI 或任何插件。
@pytest.fixture
def packer():
    path = Path(__file__).resolve().parents[2] / "plugins/tools/plugin_extension_package.py"
    spec = importlib.util.spec_from_file_location("dependency_packer_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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
def build_wheel(directory, filename=None, members=None):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (filename or "demo-1.0-py3-none-any.whl")
    content = wheel_members() if members is None else members
    with zipfile.ZipFile(path, "w") as archive:
        for name, value in content.items():
            archive.writestr(name, value)
    return path


# 生成一条指向真实 wheel 文件的锁条目。
def lock_row(path, tag="py3-none-any"):
    return {
        "distribution": "demo",
        "version": "1.0",
        "filename": Path(path).name,
        "sha256": digest(path),
        "tag": tag,
    }


# 构造只声明依赖物化的扩展描述符。
def dependency_descriptor(plugin_id="acme.wheels", version="1.0.0", build=None):
    runtime = {
        "entry_point": {
            "group": "ohmymeme.plugins.v2",
            "name": plugin_id,
            "value": "acme_wheels:create_plugin",
        },
        "payloads": [{"tag": "py3-none-any", "root": "payloads/py3-none-any"}],
        "dependencies": {"lock": "dependencies.lock", "wheels": "wheels"},
    }
    if build is not None:
        runtime["dependencies"]["build"] = build
    return {
        "schema_version": 2,
        "id": plugin_id,
        "version": version,
        "display_name": "依赖扩展",
        "engines": {"host_api": {"min": 2, "max_exclusive": 3}},
        "runtime": runtime,
        "settings": {"version": 1, "schema": "schemas/settings.json"},
        "actions": [],
        "contributes": [
            {
                "id": "settings",
                "slot": "settings",
                "label": "设置",
                "view": {"kind": "iframe", "entry": "ui/index.html"},
                "actions": [],
            }
        ],
    }


# 写入声明文件、锁与自带 wheel 目录。
def write_plugin(plugin, document, rows):
    plugin.mkdir(parents=True, exist_ok=True)
    (plugin / "plugin.json").write_text(
        json.dumps(document, ensure_ascii=False, indent=2), "utf-8"
    )
    (plugin / "schemas").mkdir(exist_ok=True)
    (plugin / "schemas/settings.json").write_text(
        '{"type":"object","properties":{}}', "utf-8"
    )
    (plugin / "ui").mkdir(exist_ok=True)
    (plugin / "ui/index.html").write_text("<p>settings</p>", "utf-8")
    (plugin / "dependencies.lock").write_text(
        json.dumps({"schema_version": 1, "wheels": rows}, indent=2), "utf-8"
    )


# 构造一次自带 wheel 的依赖 ZIP 打包结果。
def dependency_archive(packer, tmp_path, document=None):
    plugin = tmp_path / "plugin"
    document = document or dependency_descriptor()
    wheel = build_wheel(plugin / "wheels")
    write_plugin(plugin, document, [lock_row(wheel)])
    return document, packer.pack_dependency_extension(
        plugin, ["py3-none-any"], tmp_path / "out"
    )


# 直接写出不经过打包器的依赖 ZIP，用于缺 wheel 与旧 payload 场景。
def manual_archive(path, document, rows=None, payload=None):
    entries = {
        "plugin.json": json.dumps(document, ensure_ascii=False, indent=2),
        "schemas/settings.json": '{"type":"object","properties":{}}',
        "ui/index.html": "<p>settings</p>",
    }
    if rows is not None:
        entries["dependencies.lock"] = json.dumps(
            {"schema_version": 1, "wheels": rows}, indent=2
        )
    entries.update(payload or {})
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        for name in sorted(entries):
            archive.writestr(name, entries[name])
    return path


# 列出只可能由物化产生的临时目录残留。
def leftovers(parent):
    return sorted(
        path.name
        for path in Path(parent).iterdir()
        if ".tmp-" in path.name or ".wheels-" in path.name
    )


# 缺 wheel 时不得改动暂存包目录。
def assert_no_payload(package_dir):
    assert not (package_dir / "payloads").exists()
    assert leftovers(package_dir) == []


# 只带锁与 wheel 的 ZIP 通过真实 prepare 解析且不含 payload 内容。
def test_dependency_package_bundles_lock_and_wheels(packer, tmp_path):
    document = dependency_descriptor()
    _document, report = dependency_archive(packer, tmp_path, document)
    assert report["mode"] == "dependencies"
    assert report["target"] == "py3-none-any"
    assert report["targets"] == ["py3-none-any"]
    assert report["release_verified"] is False
    assert report["license_approved"] is False
    assert report["report_tag"] == "prototype-package"
    assert report["lock_sha256"] == digest(tmp_path / "plugin/dependencies.lock")
    archive = Path(report["path"])
    assert archive.name == "OhMyMeme-extension-acme.wheels-v1.0.0-deps.zip"
    with zipfile.ZipFile(archive) as handle:
        names = set(handle.namelist())
        assert {
            "plugin.json",
            "package-report.json",
            "dependencies.lock",
            "wheels/demo-1.0-py3-none-any.whl",
            "schemas/settings.json",
            "ui/index.html",
        } <= names
        assert not any(name.startswith("payloads/") for name in names)
    assert (
        packer.pack_dependency_extension(
            tmp_path / "plugin", ["py3-none-any"], tmp_path / "out"
        )["sha256"]
        == report["sha256"]
    )
    store = PackageStore(tmp_path / "data")
    with store.prepare_zip(archive) as prepared:
        assert prepared.descriptor["runtime"]["dependencies"] == {
            "lock": "dependencies.lock",
            "wheels": "wheels",
        }
        assert prepared.raw_descriptor["id"] == document["id"]


# CLI 依赖模式只要求目标标签，不接收已物化 payload 根。
def test_dependency_package_cli(packer, tmp_path, capsys):
    plugin = tmp_path / "plugin"
    wheel = build_wheel(plugin / "wheels")
    write_plugin(plugin, dependency_descriptor(), [lock_row(wheel)])
    packer.main(
        [
            "--plugin-root",
            str(plugin),
            "--dependencies",
            "--target",
            "py3-none-any",
            "--out",
            str(tmp_path / "out"),
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "dependencies"
    assert Path(report["path"]).is_file()


# 目录中未出现在锁里的 wheel 不能进入 ZIP。
def test_dependency_package_rejects_unlocked_wheel(packer, tmp_path):
    plugin = tmp_path / "plugin"
    wheel = build_wheel(plugin / "wheels")
    write_plugin(plugin, dependency_descriptor(), [lock_row(wheel)])
    build_wheel(plugin / "wheels", filename="extra-1.0-py3-none-any.whl")
    with pytest.raises(packer.PackagingError, match="wheel not locked"):
        packer.pack_dependency_extension(plugin, ["py3-none-any"], tmp_path / "out")
    assert not (tmp_path / "out").exists()


# wheel 字节与锁摘要不一致时拒绝打包。
def test_dependency_package_rejects_wheel_hash_mismatch(packer, tmp_path):
    plugin = tmp_path / "plugin"
    wheel = build_wheel(plugin / "wheels")
    write_plugin(plugin, dependency_descriptor(), [lock_row(wheel)])
    build_wheel(
        plugin / "wheels", members={**wheel_members(), "demo/__init__.py": "X = 2\n"}
    )
    with pytest.raises(packer.PackagingError, match="wheel hash mismatch"):
        packer.pack_dependency_extension(plugin, ["py3-none-any"], tmp_path / "out")


# 依赖模式不携带已物化 payload，目录存在即拒绝。
def test_dependency_package_rejects_payload_content(packer, tmp_path):
    plugin = tmp_path / "plugin"
    wheel = build_wheel(plugin / "wheels")
    write_plugin(plugin, dependency_descriptor(), [lock_row(wheel)])
    layer = plugin / "payloads/py3-none-any/site-packages"
    layer.mkdir(parents=True)
    (layer / "demo.py").write_text("VALUE = 1\n", "utf-8")
    with pytest.raises(packer.PackagingError, match="payload content present"):
        packer.pack_dependency_extension(plugin, ["py3-none-any"], tmp_path / "out")


# 锁引用未声明标签时拒绝，避免打出无法运行的平台包。
def test_dependency_package_rejects_undeclared_lock_tag(packer, tmp_path):
    plugin = tmp_path / "plugin"
    wheel = build_wheel(
        plugin / "wheels", filename="demo-1.0-cp312-cp312-win_amd64.whl"
    )
    write_plugin(
        plugin, dependency_descriptor(), [lock_row(wheel, "cp312-cp312-win_amd64")]
    )
    with pytest.raises(packer.PackagingError, match="lock tag not declared"):
        packer.pack_dependency_extension(plugin, ["py3-none-any"], tmp_path / "out")


# 目标标签必须来自描述符声明的 payload。
def test_dependency_package_rejects_unknown_target(packer, tmp_path):
    plugin = tmp_path / "plugin"
    wheel = build_wheel(plugin / "wheels")
    write_plugin(plugin, dependency_descriptor(), [lock_row(wheel)])
    with pytest.raises(packer.PackagingError, match="dependency target not declared"):
        packer.pack_dependency_extension(
            plugin, ["cp312-cp312-win_amd64"], tmp_path / "out"
        )


# 锁格式违规与锁缺失同样不生成 ZIP。
def test_dependency_package_rejects_invalid_lock(packer, tmp_path):
    plugin = tmp_path / "plugin"
    wheel = build_wheel(plugin / "wheels")
    write_plugin(plugin, dependency_descriptor(), [lock_row(wheel)])
    (plugin / "dependencies.lock").write_text(
        json.dumps({"schema_version": 2, "wheels": []}), "utf-8"
    )
    with pytest.raises(packer.PackagingError, match="lock_invalid"):
        packer.pack_dependency_extension(plugin, ["py3-none-any"], tmp_path / "out")
    (plugin / "dependencies.lock").unlink()
    with pytest.raises(packer.PackagingError, match="dependency lock missing"):
        packer.pack_dependency_extension(plugin, ["py3-none-any"], tmp_path / "out")


# 归档结构不合规的 wheel 不能进入 ZIP。
def test_dependency_package_rejects_invalid_wheel(packer, tmp_path):
    plugin = tmp_path / "plugin"
    wheel = build_wheel(plugin / "wheels", members={"demo/__init__.py": "VALUE = 1\n"})
    write_plugin(plugin, dependency_descriptor(), [lock_row(wheel)])
    with pytest.raises(packer.PackagingError, match="wheel rejected"):
        packer.pack_dependency_extension(plugin, ["py3-none-any"], tmp_path / "out")


# 完整流程：自带 wheel 在 commit 前物化，安装后通过库存与运行时校验。
def test_prepare_dependencies_installs_before_commit(packer, tmp_path):
    document, report = dependency_archive(packer, tmp_path)
    store = PackageStore(tmp_path / "data")
    archive = Path(report["path"])
    with store.prepare_zip(archive) as prepared:
        before = prepared.revision
        result = prepare_dependencies(
            prepared, ("cp312-cp312-win_amd64", "py3-none-any"), lambda: []
        )
        assert result == {
            "status": "installed",
            "tag": "py3-none-any",
            "lock_sha256": digest(prepared.package_dir / "dependencies.lock"),
            "used": ["bundled"],
        }
        assert prepared.revision != before
        spec = store.commit(prepared)
        assert spec["active"] == prepared.revision
    payload = Path(spec["package_dir"]) / "payloads/py3-none-any"
    assert (payload / "site-packages/demo/__init__.py").read_text(
        "utf-8"
    ) == "VALUE = 1\n"
    assert payload_digest(payload) == digest(payload / "inventory.json")
    assert store.resolve(document["id"]) == spec


# 物化后未刷新指纹的暂存包不再接受 commit。
def test_commit_requires_refresh_after_materialize(packer, tmp_path):
    _document, report = dependency_archive(packer, tmp_path)
    store = PackageStore(tmp_path / "data")
    with store.prepare_zip(Path(report["path"])) as prepared:
        materialize(
            prepared.package_dir / "dependencies.lock",
            "py3-none-any",
            prepared.package_dir / "payloads/py3-none-any",
            [LocalWheelSource(prepared.package_dir / "wheels")],
        )
        with pytest.raises(PackageStoreError, match="prepared_package_changed"):
            store.commit(prepared)
    assert not store.root.exists()


# 缺 wheel 且无额外来源时报 wheel_missing，并且不残留任何暂存产物。
def test_missing_wheel_without_mirror(tmp_path):
    wheel = build_wheel(tmp_path / "elsewhere")
    document = dependency_descriptor()
    archive = manual_archive(tmp_path / "deps.zip", document, rows=[lock_row(wheel)])
    store = PackageStore(tmp_path / "data")
    with store.prepare_zip(archive) as prepared:
        with pytest.raises(DependencyError) as error:
            prepare_dependencies(prepared, ("py3-none-any",), lambda: [])
        assert error.value.reason == "wheel_missing"
        assert_no_payload(prepared.package_dir)


# 声明了构建入口时把缺 wheel 转换为 build_required。
def test_missing_wheel_with_declared_build(tmp_path):
    wheel = build_wheel(tmp_path / "elsewhere")
    document = dependency_descriptor(
        build=[
            {
                "tag": "py3-none-any",
                "script": "scripts/build.py",
                "output": "demo-1.0-py3-none-any.whl",
                "timeout_seconds": 60,
            }
        ]
    )
    archive = manual_archive(tmp_path / "deps.zip", document, rows=[lock_row(wheel)])
    store = PackageStore(tmp_path / "data")
    with store.prepare_zip(archive) as prepared:
        with pytest.raises(DependencyError) as error:
            prepare_dependencies(prepared, ("py3-none-any",), lambda: [])
        assert error.value.reason == "build_required"
        assert error.value.message == "py3-none-any"
        assert_no_payload(prepared.package_dir)


# 已带完整 payload 的旧包不需要安装期物化，也不触碰来源工厂。
def test_existing_payload_is_not_required(tmp_path):
    document = dependency_descriptor()

    # 异常来源工厂证明旧 payload 路径不会联网。
    def forbidden():
        raise AssertionError("sources_factory must not run")

    archive = manual_archive(
        tmp_path / "deps.zip",
        document,
        rows=[],
        payload={"payloads/py3-none-any/inventory.json": '{"schema_version":1}'},
    )
    store = PackageStore(tmp_path / "data")
    with store.prepare_zip(archive) as prepared:
        assert prepare_dependencies(prepared, ("py3-none-any",), forbidden) == {
            "status": "not_required"
        }


# 未声明 runtime.dependencies 的包保持既有行为。
def test_package_without_dependencies_is_not_required(tmp_path):
    document = dependency_descriptor()
    del document["runtime"]["dependencies"]

    # 无依赖声明时不得询问任何来源。
    def forbidden():
        raise AssertionError("sources_factory must not run")

    archive = manual_archive(tmp_path / "plain.zip", document, rows=[])
    store = PackageStore(tmp_path / "data")
    with store.prepare_zip(archive) as prepared:
        assert prepare_dependencies(prepared, ("py3-none-any",), forbidden) == {
            "status": "not_required"
        }


# 取消在物化前生效，暂存目录保持无 payload。
def test_cancelled_install_leaves_no_residue(packer, tmp_path):
    _document, report = dependency_archive(packer, tmp_path)
    store = PackageStore(tmp_path / "data")
    with store.prepare_zip(Path(report["path"])) as prepared:
        with pytest.raises(DependencyError) as error:
            prepare_dependencies(
                prepared, ("py3-none-any",), lambda: [], cancelled=lambda: True
            )
        assert error.value.reason == "cancelled"
        assert_no_payload(prepared.package_dir)


# 缺少自带 wheel 时按额外来源提供的类名记录使用情况。
def test_extra_source_reports_class_name(tmp_path):
    wheel = build_wheel(tmp_path / "mirror")
    archive = manual_archive(
        tmp_path / "deps.zip", dependency_descriptor(), rows=[lock_row(wheel)]
    )
    store = PackageStore(tmp_path / "data")
    with store.prepare_zip(archive) as prepared:
        result = prepare_dependencies(
            prepared,
            ("py3-none-any",),
            lambda: [LocalWheelSource(tmp_path / "mirror")],
        )
        assert result["status"] == "installed"
        assert result["used"] == ["LocalWheelSource"]
        assert (prepared.package_dir / "payloads/py3-none-any/inventory.json").is_file()
