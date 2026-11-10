import json
import stat
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from ohmymeme.adapters.plugins import package_store
from ohmymeme.adapters.plugins.package_store import PackageStore, PackageStoreError


# 未知 ID 的 SDK3 描述符不依赖任何官方表或前缀。
def _descriptor(plugin_id="acme.unusual", version="1.0.0"):
    return {
        "schema_version": 3,
        "id": plugin_id,
        "version": version,
        "display_name": "自定义扩展",
        "engines": {"host_api": ">=3.0,<4"},
        "runtime": {
            "entry_point": {
                "group": "ohmymeme.plugins.v3",
                "name": plugin_id,
                "value": "acme_extension:create_plugin",
            },
            "payloads": [{"tag": "py3-none-any", "root": "payload"}],
        },
        "settings": {"version": 1, "schema": "schemas/settings.json"},
        "actions": [],
        "contributes": [
            {
                "id": "settings",
                "point": "settings.section",
                "label": "自定义设置",
                "view": {
                    "kind": "iframe",
                    "entry": "ui/index.html",
                    "assets_root": "ui",
                },
                "actions": [],
            }
        ],
    }


# 打包资源含不能执行的模块，安装不得 import 插件。
def _archive(path, document=None, content="original"):
    document = document or _descriptor()
    raw = json.dumps(document, ensure_ascii=False, indent=2).encode("utf-8")
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("plugin.json", raw)
        archive.writestr("schemas/settings.json", '{"type":"object","properties":{}}')
        archive.writestr("ui/index.html", "<p>settings</p>")
        archive.writestr(
            "payload/acme_extension.py", "raise AssertionError('executed')"
        )
        archive.writestr("payload/.libs/native.bin", content)
    return path, raw


# 直接写既有安装状态，验证不是建立第二套注册表。
def _state(data_dir, state):
    path = data_dir / "plugins" / "installed.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state), encoding="utf-8")
    return path


# 准备阶段只解包，保留原始描述符字节和所有资源。
def test_unknown_v3_prepare_commit_resources_and_cleanup(tmp_path):
    store = PackageStore(tmp_path / "data")
    archive, raw = _archive(tmp_path / "extension.zip")
    with store.prepare_zip(archive) as prepared:
        temporary = prepared.package_dir
        assert prepared.raw_descriptor == _descriptor()
        assert prepared.descriptor["settings"]["schema"]["type"] == "object"
        assert not store.state_path.exists()
        assert not store.root.exists()
        spec = store.commit(prepared)
        assert prepared.package_dir == temporary
    assert not temporary.exists()
    assert spec["id"] == "acme.unusual"
    assert spec["schema_version"] == 3
    assert spec["entry"] == "acme_extension:create_plugin"
    installed = Path(spec["package_dir"])
    assert installed.parent == store.root / "acme.unusual"
    assert installed.name == spec["active"]
    assert (installed / "plugin.json").read_bytes() == raw
    assert (installed / "ui/index.html").read_text() == "<p>settings</p>"
    assert (installed / "payload/.libs/native.bin").read_text() == "original"
    assert store.resolve("acme.unusual") == spec
    row = store.list()[0]
    assert row["display_name"] == "自定义扩展"
    assert row["engines"] == _descriptor()["engines"]
    assert row["api_version"] == 3
    assert row["upgrade_required"] is False
    assert "kind" not in row
    assert list(store.root.glob("*.json")) == [store.state_path]


def test_source_metadata_is_recorded_outside_raw_descriptor(tmp_path):
    # 来源证据属于安装事务，不污染插件原声明，也不执行安装包入口。
    store = PackageStore(tmp_path / "data")
    archive, raw = _archive(tmp_path / "source.zip")
    source = {
        "kind": "github-release",
        "repo": "example/project",
        "release_verified": False,
    }
    with store.prepare_zip(archive) as prepared:
        with pytest.raises(ValueError, match="invalid_source_metadata"):
            store.commit(prepared, source={1: "ambiguous-key"})
        assert not store.state_path.exists()
        spec = store.commit(prepared, source=source)
    assert store.list()[0]["source"] == source
    assert (Path(spec["package_dir"]) / "plugin.json").read_bytes() == raw
    source["repo"] = "changed/after-commit"
    assert store.list()[0]["source"]["repo"] == "example/project"


# SDK1 记录列举、激活、卸载均不能调用 SDK 或执行模块。
def test_legacy_is_lazy_and_never_resolves_as_v2(tmp_path, monkeypatch):
    store = PackageStore(tmp_path)
    _state(
        tmp_path,
        {
            "schema_version": 1,
            "plugins": {
                "source.old": {
                    "active": "old",
                    "versions": {
                        "old": {
                            "version": "0.1",
                            "entry": "bad:create_plugin",
                            "name": "旧扩展",
                            "source": {"kind": "zip"},
                        }
                    },
                }
            },
        },
    )
    (store.root / "source.old" / "old").mkdir(parents=True)

    # 任何解析器调用均为旧记录的惰性边界违规。
    def forbidden(*args, **kwargs):
        raise AssertionError("SDK1 must not load")

    monkeypatch.setattr(package_store, "load_descriptor", forbidden)
    assert store.list()[0]["upgrade_required"] is True
    assert store.list()[0]["source"] == {"kind": "zip"}
    assert store.activate("source.old", "old")["upgrade_required"] is True
    with pytest.raises(PackageStoreError, match="upgrade_required"):
        store.resolve("source.old")
    assert store.uninstall("source.old")


# 状态写失败时旧活动版本与预先存在的候选均不被删除。
def test_commit_failure_preserves_active_and_existing_candidate(tmp_path, monkeypatch):
    store = PackageStore(tmp_path / "data")
    old_zip, _ = _archive(tmp_path / "old.zip")
    new_zip, _ = _archive(tmp_path / "new.zip", content="new")
    with store.prepare_zip(old_zip) as prepared:
        old = store.commit(prepared)
    with store.prepare_zip(new_zip) as prepared:
        new = store.commit(prepared)
    store.activate(old["id"], old["active"])
    before = store.state_path.read_bytes()

    # 精确模拟原子状态替换失败，不影响版本目录的发布步骤。
    def fail_replace(source, target):
        if Path(target) == store.state_path:
            raise OSError("state replace failed")
        return original_replace(source, target)

    original_replace = package_store.os.replace
    monkeypatch.setattr(package_store.os, "replace", fail_replace)
    with store.prepare_zip(new_zip) as prepared:
        with pytest.raises(OSError, match="state replace failed"):
            store.commit(prepared)
    assert store.state_path.read_bytes() == before
    assert Path(old["package_dir"]).is_dir()
    assert Path(new["package_dir"]).is_dir()
    assert store.resolve(old["id"])["active"] == old["active"]
    assert not list(store.root.glob(".installed-*"))


# 发布新候选后状态写失败，旧指针不变，重试可以复用完整候选。
def test_new_revision_write_failure_can_be_retried(tmp_path, monkeypatch):
    store = PackageStore(tmp_path / "data")
    first_zip, _ = _archive(tmp_path / "old.zip")
    next_zip, _ = _archive(tmp_path / "next.zip", content="new")
    with store.prepare_zip(first_zip) as prepared:
        first = store.commit(prepared)
    before = store.state_path.read_bytes()

    # 注入状态故障，不通过改动其他安装器制造失败。
    def fail(state):
        raise OSError("state unavailable")

    with store.prepare_zip(next_zip) as prepared:
        with monkeypatch.context() as scoped:
            scoped.setattr(store, "_write_state", fail)
            with pytest.raises(OSError, match="state unavailable"):
                store.commit(prepared)
        assert store.state_path.read_bytes() == before
        assert store.resolve(first["id"])["active"] == first["active"]
        second = store.commit(prepared)
    assert second["active"] != first["active"]


# 重新导入已存在的内容版本时保留宿主记录的通用来源信息。
def test_reuse_keeps_existing_source_metadata(tmp_path):
    store = PackageStore(tmp_path / "data")
    archive, _ = _archive(tmp_path / "extension.zip")
    with store.prepare_zip(archive) as prepared:
        spec = store.commit(prepared)
        state = json.loads(store.state_path.read_text(encoding="utf-8"))
        version = state["plugins"][spec["id"]]["versions"][spec["active"]]
        version["source"] = {"kind": "local", "label": "原始来源"}
        _state(store.data_dir, state)
        store.commit(prepared)
    assert store.list()[0]["source"] == {"kind": "local", "label": "原始来源"}


# 相同版本不同内容拥有不同 revision，相同内容复用而不替换目录。
def test_repeated_version_never_replaces_active_directory(tmp_path):
    store = PackageStore(tmp_path / "data")
    first_zip, _ = _archive(tmp_path / "one.zip")
    next_zip, _ = _archive(tmp_path / "two.zip", content="changed")
    with store.prepare_zip(first_zip) as prepared:
        first = store.commit(prepared)
    sentinel = Path(first["package_dir"]) / "payload/.libs/native.bin"
    inode = sentinel.stat().st_ino
    with store.prepare_zip(first_zip) as prepared:
        assert store.commit(prepared)["active"] == first["active"]
    assert sentinel.stat().st_ino == inode
    with store.prepare_zip(next_zip) as prepared:
        second = store.commit(prepared)
    assert second["version"] == first["version"]
    assert second["active"] != first["active"]
    assert sentinel.read_text() == "original"
    assert store.activate(first["id"], first["active"])["active"] == first["active"]


# 失败准备不创建安装状态，也不遗留本次临时解包目录。
def test_missing_schema_preparation_leaves_state_unchanged(tmp_path):
    store = PackageStore(tmp_path / "data")
    archive, _ = _archive(tmp_path / "good.zip")
    with store.prepare_zip(archive) as prepared:
        store.commit(prepared)
    before = store.state_path.read_bytes()
    with zipfile.ZipFile(tmp_path / "bad.zip", "w") as archive:
        archive.writestr("plugin.json", json.dumps(_descriptor()))
    with pytest.raises(ValueError):
        store.prepare_zip(tmp_path / "bad.zip")
    assert store.state_path.read_bytes() == before


@pytest.mark.parametrize(
    "member",
    [
        "../outside",
        "/outside",
        "C:/outside",
        "a\\outside",
        "a/../outside",
        "a//outside",
        "nul.txt",
        "a/trailing.",
        "a:stream",
        "a/./outside",
    ],
)
# 路径与 Windows 别名在任何写盘前拒绝。
def test_unsafe_zip_paths(tmp_path, member):
    with zipfile.ZipFile(tmp_path / "unsafe.zip", "w") as archive:
        info = zipfile.ZipInfo(member)
        info.filename = member
        archive.writestr(info, "bad")
    with pytest.raises(PackageStoreError, match="unsafe_zip_member"):
        PackageStore(tmp_path / "data").prepare_zip(tmp_path / "unsafe.zip")
    assert not (tmp_path / "data").exists()


@pytest.mark.parametrize(
    "names",
    [
        ("same", "same"),
        ("Name", "name"),
        ("dir/", "dir"),
        ("file", "file/child"),
    ],
)
# 重复文件、大小写别名以及文件目录冲突均拒绝。
def test_duplicate_and_conflicting_members(tmp_path, names):
    with zipfile.ZipFile(tmp_path / "bad.zip", "w") as archive:
        for name in names:
            archive.writestr(name, "bad")
    with pytest.raises(PackageStoreError, match="(?:duplicate|conflicting)_zip_member"):
        PackageStore(tmp_path / "data").prepare_zip(tmp_path / "bad.zip")


# ZIP symlink 与其他特殊文件不得解包。
def test_symlink_rejected(tmp_path):
    info = zipfile.ZipInfo("link")
    info.create_system = 3
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(tmp_path / "link.zip", "w") as archive:
        archive.writestr(info, "../outside")
    with pytest.raises(PackageStoreError, match="unsafe_zip_member"):
        PackageStore(tmp_path / "data").prepare_zip(tmp_path / "link.zip")


@pytest.mark.parametrize(
    "quota,value",
    [
        ("MAX_FILE_BYTES", 1),
        ("MAX_TOTAL_BYTES", 2),
        ("MAX_MEMBERS", 1),
    ],
)
# 配额常量可在小夹具上验证，不生成大型测试文件。
def test_explicit_zip_quotas(tmp_path, monkeypatch, quota, value):
    assert package_store.MAX_FILE_BYTES == 128 * 1024 * 1024
    assert package_store.MAX_TOTAL_BYTES == 512 * 1024 * 1024
    assert package_store.MAX_MEMBERS == 20000
    archive, _ = _archive(tmp_path / "quota.zip")
    monkeypatch.setattr(package_store, quota, value)
    with pytest.raises(PackageStoreError, match="quota_exceeded"):
        PackageStore(tmp_path / "data").prepare_zip(archive)


# 卸载只回收对应版本根，凭据、图库和其他插件目录均保留。
def test_uninstall_keeps_plugin_data_and_user_files(tmp_path):
    store = PackageStore(tmp_path / "data")
    archive, _ = _archive(tmp_path / "extension.zip")
    with store.prepare_zip(archive) as prepared:
        spec = store.commit(prepared)
    credentials = store.data_dir / "plugin-data" / spec["id"] / "settings.json"
    credentials.parent.mkdir(parents=True)
    credentials.write_text("private")
    library = store.data_dir / "cache" / "picture.png"
    library.parent.mkdir()
    library.write_bytes(b"picture")
    assert store.uninstall(spec["id"])
    assert credentials.read_text() == "private"
    assert library.read_bytes() == b"picture"
    assert not (store.root / spec["id"]).exists()
    assert store.list() == []


@pytest.mark.parametrize(
    "plugin_id", ["../cache", "..", "C:\\cache", "nul", "installed.json"]
)
# 非法标识不得触发路径解析与删除。
def test_invalid_ids_cannot_delete_user_files(tmp_path, plugin_id):
    with pytest.raises(PackageStoreError, match="invalid_plugin_id"):
        PackageStore(tmp_path).uninstall(plugin_id)
    assert not (tmp_path / "plugins").exists()


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", "../cache"),
        ("id", "nul"),
        ("version", "../cache"),
        ("version", "C:/cache"),
        ("version", "trailing."),
    ],
)
# SDK 与存储单段校验共同约束 ID 和版本目录名称。
def test_invalid_descriptor_identity_never_installs(tmp_path, field, value):
    document = _descriptor()
    document[field] = value
    if field == "id":
        document["runtime"]["entry_point"]["name"] = value
    archive, _ = _archive(tmp_path / "bad.zip", document)
    store = PackageStore(tmp_path / "data")
    with pytest.raises(ValueError):
        store.prepare_zip(archive)
    assert not store.root.exists()


# 准备后改动暂存资源不能以旧指纹安装。
def test_prepared_package_tampering_rejected(tmp_path):
    store = PackageStore(tmp_path / "data")
    archive, _ = _archive(tmp_path / "extension.zip")
    with store.prepare_zip(archive) as prepared:
        (prepared.package_dir / "ui/index.html").write_text("changed")
        with pytest.raises(PackageStoreError, match="prepared_package_changed"):
            store.commit(prepared)
    assert not store.root.exists()


# 每个独立实例共用路径锁，读改写串行且不会丢失其他插件。
def test_concurrent_commits_keep_all_state(tmp_path):
    data = tmp_path / "data"
    archives = [
        _archive(tmp_path / f"{index}.zip", _descriptor(f"acme.extension{index}"))[0]
        for index in range(8)
    ]

    # 使用独立 store 实例模拟并行安装请求。
    def install(archive):
        store = PackageStore(data)
        with store.prepare_zip(archive) as prepared:
            return store.commit(prepared)["id"]

    with ThreadPoolExecutor(max_workers=4) as executor:
        installed = set(executor.map(install, archives))
    assert {row["id"] for row in PackageStore(data).list()} == installed


@pytest.mark.parametrize(
    "text",
    [
        "{broken",
        '{"schema_version":1,"plugins":[]}',
        '{"schema_version":1,"plugins":{},"plugins":{}}',
    ],
)
# 失效 JSON 不得被空状态覆盖。
def test_corrupt_state_is_not_reset(tmp_path, text):
    store = PackageStore(tmp_path / "data")
    store.root.mkdir(parents=True)
    store.state_path.write_text(text)
    archive, _ = _archive(tmp_path / "extension.zip")
    with store.prepare_zip(archive) as prepared:
        with pytest.raises(PackageStoreError):
            store.commit(prepared)
    assert store.state_path.read_text() == text
