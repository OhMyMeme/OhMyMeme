import hashlib
import io
import json
import shutil
import sqlite3
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from ohmymeme.composition.container import Container
from ohmymeme.application.operations.coordinator import OperationCoordinator
from ohmymeme.adapters.filesystem.pull_commit import PullCommitService
from ohmymeme.ports.pull_commit import (
    PullCommitError,
    PullRemovalChanged,
    metadata_matches,
)
from ohmymeme.application.library.transactions import LibraryWriteGate
from ohmymeme.adapters.filesystem.assets import AssetPaths
from ohmymeme.adapters.config_store import Config
from ohmymeme.adapters.sqlite.store import MemeDB
from ohmymeme.application.library.manifest import write, build
from ohmymeme.adapters.filesystem.manifest_store import ManifestFiles
from ohmymeme.adapters.filesystem.journal import atomic_json_write
from ohmymeme.domain.manifest import ManifestService
from ohmymeme.application.sync import service as sync


class _Crash(BaseException):
    pass


def _png(color):
    # 生成完全本地的小图片，假后端不访问网络
    output = io.BytesIO()
    Image.new("RGB", (2, 2), color).save(output, "PNG")
    return output.getvalue()


def _meme(filename, data, directory, order=0):
    # 构造合法 v4 图片条目
    return {
        "filename": filename,
        "name": filename,
        "sha256": hashlib.sha256(data).hexdigest(),
        "file_size": len(data),
        "mtime": "",
        "sort_order": order,
        "dir": directory,
    }


def _manifest(data, directory="A/B"):
    # 同一图片重复引用父子分组，最终仅归最深目录分组
    return {
        "version": 5,
        "memes": [_meme("a.png", data, directory)],
        "collections": [
            {
                "name": "A",
                "filenames": ["a.png"],
                "children": [{"name": "B", "filenames": ["a.png"]}],
            }
        ],
    }


class _Backend:
    def __init__(self, manifest, files):
        # 保存内存文件和清单
        self.manifest = manifest
        self.files = files

    def connect(self):
        # 假连接没有外部副作用
        pass

    def close(self):
        # 假连接无需清理
        pass

    def file_exists(self, path):
        # 已上传的原图可供后续增量比较。
        return str(path).endswith("meme-index.json") or Path(path).name in self.files

    def list_files(self, path):
        return list(self.files) if path == "/memes" else ["meme-index.json"]

    def download_file(self, remote, destination):
        # 将内存数据写入真实临时暂存文件
        filename = str(remote).rsplit("/", 1)[-1]
        if filename == "meme-index.json":
            Path(destination).write_text(json.dumps(self.manifest), encoding="utf-8")
        else:
            Path(destination).write_bytes(self.files[filename])
        return True


class _Owner:
    # 使用真实对象存储适配器与隔离工作区模拟插件服务。
    def __init__(self, directory, backend):
        self.scope = SimpleNamespace(
            workspace=Path(tempfile.mkdtemp(prefix="fake-owner-", dir=directory)),
            revision="fixture",
            generation=0,
            settings={},
        )
        self.backend = backend

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        shutil.rmtree(self.scope.workspace)

    def open(self, arguments=None):
        return self

    def close(self):
        pass

    def finish_upload(self, arguments, deadline):
        # 已上传原图后的索引收尾使用独立调用。
        return self.call("upload_file", arguments)

    def call(self, method, arguments=None, timeout=60):
        arguments = arguments or {}
        if method == "file_exists":
            return self.backend.file_exists(arguments["key"])
        if method == "list_files":
            return self.backend.list_files(arguments["prefix"])
        if method == "upload_file":
            filename = arguments["key"].rsplit("/", 1)[-1]
            content = (self.scope.workspace / arguments["path"]).read_bytes()
            if filename == "meme-index.json":
                self.backend.manifest = json.loads(content)
            else:
                assert filename not in self.backend.files
                self.backend.files[filename] = content
            return True
        if method == "download_file":
            return self.backend.download_file(
                arguments["key"], self.scope.workspace / arguments["path"]
            )
        assert method in {"connect", "clear_directory_cache", "ensure_remote_dir"}
        return True


class _Host:
    # 操作协调器和服务引用均按生产生命周期接入。
    def __init__(self, env, backend):
        self.coordinator = OperationCoordinator()
        self.directory = env.config.data_dir
        self.backend = backend

    def service_owner(self, plugin_id, service_id, operation, *, migrate=True):
        assert (plugin_id, service_id) == ("test.store", "object-store")
        return _Owner(self.directory, self.backend)


def _sync_service(env, backend):
    env.config.set(
        "sync_connection",
        {"plugin_id": "test.store", "service_id": "object-store", "arguments": {}},
    )
    service = sync.SyncService(
        env.config,
        env.db,
        lambda: _rebuild(env),
        lambda value: write(value, ManifestFiles(env.assets, atomic_json_write)),
        env.coordinator,
        _service(env, lambda projection: env.db.apply_remote_pull_metadata(projection.to_data()), lambda _: _rebuild(env)),
        env.assets.locate,
    )
    host = _Host(env, backend)
    service.bind_extensions(host)
    return service, host


@pytest.fixture
def env(tmp_path):
    # 所有真实 SQLite 和文件均位于 pytest 临时目录
    config = Config(tmp_path / "config.json", tmp_path / "data")
    database = MemeDB(config.db_path)
    assets = AssetPaths(config.data_dir, config.cache_dir)
    coordinator = LibraryWriteGate(config.data_dir)
    try:
        yield SimpleNamespace(
            config=config, db=database, assets=assets, coordinator=coordinator
        )
    finally:
        database.close()
        coordinator.close()


def _existing(env, data, directory="old", filename="a.png"):
    # 登记已有图片及旧分组，后续更新必须保留原 id
    path = env.assets.resolve(filename, directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    meme_id = env.db.add_meme(
        filename,
        hashlib.sha256(data).hexdigest(),
        file_size=len(data),
        original_name=filename,
        rel_path=directory,
    )
    collection_id = env.db.create_collection("old")
    env.db.add_to_collection(meme_id, collection_id)
    return meme_id, path


def _rebuild(env):
    # 显式注入真实数据库，立即重建而不启动 watcher
    return build(env.db, ManifestFiles(env.assets, atomic_json_write), prune_empty=False)


def _service(env, apply, write_manifest=None):
    # 注入与生产及 Container 相同的恢复判据
    return PullCommitService(
        env.assets,
        apply,
        write_manifest or (lambda projection: write(projection.to_data(), ManifestFiles(env.assets, atomic_json_write))),
        lambda: _rebuild(env),
        lambda record: Container._pull_metadata_committed(env, record),
        previous_location=env.db.get_by_filename,
    )


def _download(data):
    # 使用本地字节模拟下载
    def download(_meme, destination):
        # 写入待校验图片
        destination.write_bytes(data)
        return True

    return download


def test_replace_failure_cleans_staging_only_after_source_restored(env, monkeypatch):
    # 回滚成功后清除本轮暂存；清理失败时仍保留 journal 可重试。
    from ohmymeme.adapters.filesystem import pull_commit as module

    old, new = _png("red"), _png("blue")
    _, source = _existing(env, old)
    link = module.os.link

    def fail_stage(source_path, target_path):
        # 仅注入发布暂存文件的故障，不阻止恢复原始位置。
        if Path(source_path).name.startswith(".pull-stage-") and Path(target_path).name == "a.png":
            raise OSError("replace failed")
        return link(source_path, target_path)

    monkeypatch.setattr(module.os, "link", fail_stage)
    service = _service(env, env.db.apply_remote_pull_metadata)
    with pytest.raises(PullCommitError, match="目标卷上创建硬链接"):
        service.commit(ManifestService().parse_data(_manifest(new)), _download(new))
    assert source.read_bytes() == old
    assert not service.journal_path.exists()
    assert not list(env.assets.cache_dir.glob(".pull-stage-*"))
    assert not list(env.assets.cache_dir.glob(".a.png.pull-*"))


def test_production_pull_updates_existing_directory_and_unique_membership(
    env, monkeypatch
):
    # 运行实际 SyncService.pull，只替换网络后端
    old, new = _png("red"), _png("blue")
    meme_id, old_path = _existing(env, old)
    env.db.toggle_favorite(meme_id)
    remote = _manifest(new)
    backend = _Backend(remote, {"a.png": new})
    service, host = _sync_service(env, backend)
    statements = []
    apply = env.db.apply_remote_pull_metadata

    def traced_apply(data):
        env.db._get_conn().set_trace_callback(statements.append)
        return apply(data)

    monkeypatch.setattr(env.db, "apply_remote_pull_metadata", traced_apply)

    try:
        result = service.pull(False)
    finally:
        host.coordinator.shutdown(timeout=2, child_grace=0)

    assert result["downloaded"] == 1
    row = env.db.get_by_filename("a.png")
    assert row["id"] == meme_id
    assert row["rel_path"] == "A/B"
    assert row["file_hash"] == hashlib.sha256(new).hexdigest()
    assert not old_path.exists()
    assert env.assets.resolve("a.png", "A/B").read_bytes() == new
    groups = {name: cid for cid, name, _, _ in env.db.get_collections()}
    assert env.db.meme_collection_ids(meme_id) == [groups["B"]]
    assert env.db.pull_metadata_matches(remote)
    assert sum(sql == "COMMIT" for sql in statements) == 1
    assert _rebuild(env)[0]["dir"] == "A/B"
    assert env.db.search(favorite_only=True)[0]["id"] == meme_id


def test_production_pull_commits_declared_directory_and_member_order(
    env, monkeypatch
):
    # v5 以显式目录落盘，并分别保持全局与组内顺序。
    data = _png("blue")
    other = _png("green")
    remote = _manifest(data)
    remote["memes"].append(_meme("b.png", other, "A/B", 1))
    remote["collections"][0]["filenames"].append("b.png")
    remote["collections"][0]["children"][0]["filenames"] = ["b.png", "a.png"]
    backend = _Backend(remote, {"a.png": data, "b.png": other})
    service, host = _sync_service(env, backend)

    try:
        assert service.pull(False)["downloaded"] == 2
    finally:
        host.coordinator.shutdown(timeout=2, child_grace=0)

    groups = {name: cid for cid, name, _, _ in env.db.get_collections()}
    rows = env.db.search(limit=10)
    assert [(row["filename"], row["rel_path"]) for row in rows] == [
        ("a.png", "A/B"),
        ("b.png", "A/B"),
    ]
    assert [row["filename"] for row in env.db.search(collection_id=groups["B"])] == [
        "b.png",
        "a.png",
    ]
    assert env.db.search(collection_id=groups["A"]) == []
    assert all(len(env.db.meme_collection_ids(row["id"])) == 1 for row in rows)


def test_shared_pull_refuses_unlisted_disk_membership_before_download(env):
    # 未声明的物理组在重扫后会凭空出现，下载前须拒绝。
    remote = _manifest(_png("red"))
    remote["version"] = 6
    remote["collections"][0]["children"] = []
    service, host = _sync_service(env, _Backend(remote, {}))
    try:
        with pytest.raises(sync.SyncError, match="missing_disk_membership"):
            service.pull(False)
        assert env.db.count() == 0
    finally:
        host.coordinator.shutdown(timeout=2, child_grace=0)


def test_shared_pull_restores_both_orders_and_checks_every_reference(env):
    # A、B 的同图顺序相反，根目录图也可以被两组同时引用。
    images = {"a.png": _png("blue"), "b.png": _png("green")}
    remote = _manifest(images["a.png"])
    remote["version"] = 6
    remote["memes"].append(_meme("b.png", images["b.png"], "", 1))
    parent = remote["collections"][0]
    parent["filenames"].append("b.png")
    parent["children"][0]["filenames"] = ["b.png", "a.png"]
    service, host = _sync_service(env, _Backend(remote, images))
    try:
        assert service.pull(False)["downloaded"] == 2
    finally:
        host.coordinator.shutdown(timeout=2, child_grace=0)
    saved = json.loads(env.assets.manifest_path.read_text(encoding="utf-8"))
    assert saved["version"] == 6
    assert saved["collections"] == remote["collections"]
    groups = {name: cid for cid, name, _, _ in env.db.get_collections()}
    for name, expected in (("A", ["a.png", "b.png"]), ("B", ["b.png", "a.png"])):
        rows = env.db.search(collection_id=groups[name])
        assert [row["filename"] for row in rows] == expected
    assert env.db.pull_metadata_matches(remote)
    with pytest.raises(ValueError, match="多分组"):
        env.db.apply_remote_metadata({**remote, "version": 5})
    assert env.db.pull_metadata_matches(remote)
    env.db.remove_from_collection(env.db.get_by_filename("a.png")["id"], groups["A"])
    assert not env.db.pull_metadata_matches(remote)
    env.db.apply_remote_metadata(remote)
    assert env.db.pull_metadata_matches(remote)


def test_shared_push_upgrade_and_remove_one_reference_without_remote_delete(env):
    # 用空的旧版远端验证升级和往返，禁止重复上传及误删仍在使用的原图。
    mid, path = _existing(env, _png("red"))
    other = env.db.create_collection("other")
    env.db.add_to_collection(mid, other)
    _rebuild(env)
    backend = _Backend({"version": 5, "memes": [], "collections": []}, {})
    service, host = _sync_service(env, backend)
    try:
        preview = service.preview("push", True)
        assert preview["target_version"] == 6
        result = service.push(True, approval=preview["approval"])
        assert result.get("uploaded") == 1, result
        assert result["final_manifest_committed"], result
        assert backend.files == {"a.png": path.read_bytes()}
        assert backend.manifest["version"] == 6
        assert len(backend.manifest["collections"]) == 2
        env.db.remove_from_collection(mid, other)
        _rebuild(env)
        preview = service.preview("pull", False)
        assert service.pull(False, approval=preview["approval"])["committed"]
        assert len(env.db.meme_collection_ids(mid)) == 2
        env.db.remove_from_collection(mid, other)
        _rebuild(env)
        preview = service.preview("push", True)
        assert preview["delete_count"] == 0
        assert service.push(True, approval=preview["approval"])["final_manifest_committed"]
        assert backend.files == {"a.png": path.read_bytes()}
        assert backend.manifest["version"] == 5
        assert backend.manifest["collections"] == [{"name": "old", "filenames": ["a.png"]}]
    finally:
        host.coordinator.shutdown(timeout=2, child_grace=0)


def test_production_pull_reports_commit_when_cancelled_after_metadata(env, monkeypatch):
    # 发布后的取消不得回报无变更，也不得继续执行可选本地删除。
    old, new = _png("red"), _png("blue")
    _existing(env, old, filename="old.png")
    _rebuild(env)
    service, host = _sync_service(env, _Backend(_manifest(new), {"a.png": new}))
    apply = env.db.apply_remote_pull_metadata

    def cancel_after_commit(data):
        apply(data)
        operation = sync._runtime().operation
        host.coordinator.cancel(operation._record.kind)

    monkeypatch.setattr(env.db, "apply_remote_pull_metadata", cancel_after_commit)
    try:
        preview = service.preview("pull", True)
        assert preview["delete_count"] == 1
        result = service.pull(True, approval=preview["approval"])
    finally:
        host.coordinator.shutdown(timeout=2, child_grace=0)

    assert result["committed"] is True
    assert result["removal_interrupted"] is True
    assert env.db.get_by_filename("a.png") is not None
    assert env.db.get_by_filename("old.png") is not None
    assert result["cancelled"] is True
    assert service.get_sync_progress()["status"] == "cancelled"


def test_confirmed_pull_reports_committed_download_when_final_index_write_fails(env, monkeypatch):
    remote = _png("blue")
    service, host = _sync_service(env, _Backend(_manifest(remote), {"a.png": remote}))

    def fail_index(_projection):
        raise OSError("index unavailable")

    monkeypatch.setattr(service._pull_commit, "_write_manifest", fail_index)
    try:
        preview = service.preview("pull", False)
        result = service.pull(False, approval=preview["approval"])
    finally:
        host.coordinator.shutdown(timeout=2, child_grace=0)

    assert result["committed"] is True
    assert result["partial"] is True
    assert result["downloaded"] == 1
    assert result["final_manifest_committed"] is False
    assert env.db.get_by_filename("a.png") is not None


def test_confirmed_pull_counts_deleted_file_when_cleanup_is_pending(env, monkeypatch):
    _existing(env, _png("red"), filename="old.png")
    _rebuild(env)
    remote = _png("blue")
    service, host = _sync_service(env, _Backend(_manifest(remote), {"a.png": remote}))

    def fail_rebuild():
        raise OSError("index unavailable")

    monkeypatch.setattr(service._pull_commit, "_rebuild_manifest", fail_rebuild)
    try:
        preview = service.preview("pull", True)
        result = service.pull(True, approval=preview["approval"])
    finally:
        host.coordinator.shutdown(timeout=2, child_grace=0)

    assert result["removed_local"] == 1
    assert result["partial"] is True
    assert result["cleanup_pending"] is True
    assert result["final_manifest_committed"] is False
    assert env.db.get_by_filename("old.png") is None


@pytest.mark.parametrize("field", ["filename", "file_hash", "rel_path", "both"])
def test_pull_preview_requires_exact_sqlite_row_even_when_original_matches(env, field):
    original = _png("red")
    meme_id, target = _existing(env, original, directory="album")
    _rebuild(env)
    other_hash = hashlib.sha256(_png("blue")).hexdigest()
    changes = {
        "filename": {"filename": "A.png"},
        "file_hash": {"file_hash": other_hash},
        "rel_path": {"rel_path": "ALBUM"},
        "both": {"filename": "A.png", "file_hash": other_hash},
    }
    env.db.update_meme(meme_id, **changes[field])
    row = env.db.get_by_filename("a.png")
    assert row["id"] == meme_id
    backend = _Backend({"version": 5, "memes": [], "collections": []}, {})
    service, host = _sync_service(env, backend)
    try:
        with pytest.raises(sync.SyncError, match="图库记录与索引不一致"):
            service.preview("pull", True)
        with pytest.raises(sync.SyncError, match="图库记录与索引不一致"):
            service.pull(True)
    finally:
        host.coordinator.shutdown(timeout=2, child_grace=0)
    assert env.db.get_by_id(meme_id) == row
    assert target.read_bytes() == original
    assert not service._pull_commit.journal_path.exists()


@pytest.mark.parametrize("field", ["filename", "file_hash", "rel_path", None])
def test_pull_removal_checks_sqlite_identity_in_the_delete_statement(
    env, monkeypatch, field
):
    original = _png("red")
    meme_id, target = _existing(env, original, directory="album")
    service = _service(env, env.db.apply_remote_pull_metadata)
    entry = _meme("a.png", original, "album")
    expected = service.removal_plan(env.db, {"a.png": entry})["a.png"]
    delete = env.db.delete_pull_meme
    changes = {
        "filename": "A.png",
        "file_hash": hashlib.sha256(_png("blue")).hexdigest(),
        "rel_path": "ALBUM",
    }

    def delete_after_row_update(*identity):
        # 注入适配器复核后的 SQLite 更新，条件删除必须保留变更过的行。
        assert not target.exists()
        env.db.update_meme(meme_id, **{field: changes[field]})
        return delete(*identity)

    if field is not None:
        monkeypatch.setattr(env.db, "delete_pull_meme", delete_after_row_update)
        with pytest.raises(PullRemovalChanged, match="重新预览"):
            service.remove_local(env.db, "a.png", expected=expected)
        assert env.db.get_by_id(meme_id)[field] == changes[field]
        assert target.read_bytes() == original
    else:
        assert service.remove_local(env.db, "a.png", expected=expected)
        assert env.db.get_by_id(meme_id) is None
        assert not target.exists()
    assert not service.journal_path.exists()
    assert not list(env.assets.cache_dir.glob(".a.png.pull-*.bak"))


@pytest.mark.parametrize("changed", ["row_name", "row_hash", "alias", "backup"])
def test_pull_removal_recovery_preserves_journal_on_identity_conflict(env, changed):
    original = _png("red")
    meme_id, target = _existing(env, original, directory="album")
    service = _service(env, env.db.apply_remote_pull_metadata)
    backup = env.assets.cache_dir / ".a.png.pull-recovery.bak"
    target.replace(backup)
    service._write_journal(
        {
            "version": 2,
            "operation": "remove",
            "phase": "remove_pending",
            "cache_root": str(env.assets.cache_dir.resolve()),
            "filename": "a.png",
            "dir": "album",
            "id": meme_id,
            "sha256": hashlib.sha256(original).hexdigest(),
            "backup": backup.name,
        }
    )
    other = _png("blue")
    if changed == "row_name":
        env.db.update_meme(meme_id, filename="renamed.png")
    elif changed == "row_hash":
        env.db.update_meme(meme_id, file_hash=hashlib.sha256(other).hexdigest())
    elif changed == "alias":
        env.db.delete_meme(meme_id)
        meme_id = env.db.add_meme("A.png", hashlib.sha256(other).hexdigest())
    elif changed == "backup":
        env.db.delete_meme(meme_id)
        backup.write_bytes(other)
    row = env.db.get_by_id(meme_id)

    with pytest.raises(PullCommitError, match="remove_(backup_)?identity_conflict"):
        service.recover()

    assert service.journal_path.exists()
    assert backup.read_bytes() == (other if changed == "backup" else original)
    assert env.db.get_by_id(meme_id) == row
    assert not target.exists()


@pytest.mark.parametrize("local_name,remote_name", [("A.PNG", "a.png"), ("Cafe\u0301.png", "Café.png")])
def test_confirmed_pull_updates_portable_alias_without_deleting_updated_row(env, local_name, remote_name):
    before, after = _png("red"), _png("blue")
    meme_id, _ = _existing(env, before, directory="", filename=local_name)
    _rebuild(env)
    remote = {"version": 5, "memes": [_meme(remote_name, after, "")], "collections": []}
    service, host = _sync_service(env, _Backend(remote, {remote_name: after}))
    try:
        preview = service.preview("pull", True)
        assert (preview["replace_count"], preview["delete_count"]) == (1, 0)
        result = service.pull(True, approval=preview["approval"])
    finally:
        host.coordinator.shutdown(timeout=2, child_grace=0)
    assert (result["downloaded"], result["removed_local"]) == (1, 0)
    assert env.db.get_by_filename(remote_name)["id"] == meme_id
    assert env.db.get_by_filename(remote_name)["filename"] == remote_name
    assert {path.name for path in env.assets.cache_dir.iterdir() if path.is_file() and not path.name.startswith(".")} == {remote_name}
    assert env.assets.resolve(remote_name).read_bytes() == after


def test_pull_recovery_restores_original_spelling_of_replaced_alias(env, monkeypatch):
    before, after = _png("red"), _png("blue")
    _existing(env, before, directory="", filename="A.PNG")
    projection = ManifestService().parse_data({"version": 5, "memes": [_meme("a.png", after, "")], "collections": []})
    service = _service(env, lambda value: env.db.apply_remote_pull_metadata(value.to_data()))
    write_journal = service._write_journal

    def crash_after_replacement(record):
        write_journal(record)
        if record["phase"] == "files_replaced":
            raise _Crash()

    monkeypatch.setattr(service, "_write_journal", crash_after_replacement)
    with pytest.raises(_Crash):
        service.commit(projection, _download(after))
    assert service.recover()
    assert {path.name for path in env.assets.cache_dir.iterdir() if path.is_file() and not path.name.startswith(".")} == {"A.PNG"}
    assert env.assets.resolve("A.PNG").read_bytes() == before
    assert env.db.get_by_filename("a.png")["filename"] == "A.PNG"


def test_confirmed_pull_previews_untracked_target_and_rejects_new_target_before_download(env):
    before, after = _png("red"), _png("blue")
    document = {"version": 5, "memes": [_meme("a.png", after, "")], "collections": []}
    service, host = _sync_service(env, _Backend(document, {"a.png": after}))
    target = env.assets.resolve("a.png")
    try:
        clean = service.preview("pull", False)
        assert clean["replace_count"] == 0
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(before)
        failed = service.pull(False, approval=clean["approval"])
        assert failed["outcome"] == "failed"
        assert target.read_bytes() == before
        assert env.db.get_by_filename("a.png") is None
        current = service.preview("pull", False)
        assert current["replace_count"] == 1
        assert service.pull(False, approval=current["approval"])["downloaded"] == 1
        assert target.read_bytes() == after
    finally:
        host.coordinator.shutdown(timeout=2, child_grace=0)


def test_confirmed_pull_rechecks_after_staging_and_reports_inflight_progress(env, monkeypatch):
    before, after = _png("red"), _png("blue")
    document = {"version": 5, "memes": [_meme("a.png", after, "")], "collections": []}
    backend = _Backend(document, {"a.png": after})
    service, host = _sync_service(env, backend)
    target = env.assets.resolve("a.png")
    download = backend.download_file
    observed = []

    def appear_during_stage(path, destination):
        result = download(path, destination)
        if path.endswith("a.png"):
            target.write_bytes(before)
        return result

    original_plan = service._pull_commit.replacement_plan

    def capture_progress(projection):
        if target.is_file():
            observed.append(service.get_sync_progress())
        return original_plan(projection)

    monkeypatch.setattr(backend, "download_file", appear_during_stage)
    monkeypatch.setattr(service._pull_commit, "replacement_plan", capture_progress)
    try:
        preview = service.preview("pull", False)
        result = service.pull(False, approval=preview["approval"])
    finally:
        host.coordinator.shutdown(timeout=2, child_grace=0)
    assert result["outcome"] == "failed"
    assert "重新预览" in result["error"]
    assert target.read_bytes() == before
    assert env.db.get_by_filename("a.png") is None
    assert not service._pull_commit.journal_path.exists()
    assert not list(target.parent.glob(".pull-stage-*"))
    assert observed[0]["files_done"] == 1
    assert observed[0]["bytes_done"] == len(after)


def test_preserving_pull_immediately_projects_all_files_into_next_push(env):
    _existing(env, _png("red"), filename="local-only.png")
    _rebuild(env)
    remote = _png("blue")
    service, host = _sync_service(env, _Backend(_manifest(remote), {"a.png": remote}))
    try:
        pull_preview = service.preview("pull", False)
        result = service.pull(False, approval=pull_preview["approval"])
        assert result["final_manifest_committed"] is True
        push_preview = service.preview("push", False)
    finally:
        host.coordinator.shutdown(timeout=2, child_grace=0)
    assert {entry["filename"] for entry in service.load_manifest()["memes"]} == {"local-only.png", "a.png"}
    assert push_preview["transfer_candidates"] == 2
    assert env.coordinator.generation == 1


def test_commit_creates_directory_group_without_declared_collection_tree(env):
    # v4 的目录无需在 collections 中重复声明，也必须立即形成唯一分组
    data = _png("blue")
    remote = _manifest(data)
    remote["collections"] = []

    env.db.apply_remote_pull_metadata(remote)

    row = env.db.get_by_filename("a.png")
    groups = {name: cid for cid, name, _, _ in env.db.get_collections()}
    assert row["rel_path"] == "A/B"
    assert env.db.meme_collection_ids(row["id"]) == [groups["B"]]
    assert env.db.pull_metadata_matches(remote)


def test_pull_metadata_transaction_rolls_back_all_rows_groups_and_members(env):
    # 第二张图片写入失败时，第一张更新和新分组也必须回滚
    old, new = _png("red"), _png("blue")
    meme_id, _ = _existing(env, old)
    remote = _manifest(new)
    remote["memes"].append(_meme("b.png", new, "A/B", 1))
    conn = env.db._get_conn()
    conn.execute(
        "CREATE TEMP TRIGGER fail_pull BEFORE INSERT ON memes "
        "WHEN NEW.filename='b.png' BEGIN SELECT RAISE(ABORT, 'fixture'); END"
    )
    original = env.db.get_by_id(meme_id)
    groups = env.db.get_collections()
    members = env.db.meme_collection_ids(meme_id)

    with pytest.raises(sqlite3.IntegrityError, match="fixture"):
        env.db.apply_remote_pull_metadata(remote)

    assert env.db.get_by_id(meme_id) == original
    assert env.db.get_by_filename("b.png") is None
    assert env.db.get_collections() == groups
    assert env.db.meme_collection_ids(meme_id) == members
    assert not conn.in_transaction


def test_missing_dir_keeps_root_default_and_clears_old_membership(env):
    # 直接旧格式输入缺 dir 时保持根目录默认，不猜测旧 DB 所在目录
    data = _png("red")
    meme_id, _ = _existing(env, data)
    remote = {"version": 5, "memes": [_meme("a.png", data, "")], "collections": []}
    del remote["memes"][0]["dir"]

    env.db.apply_remote_pull_metadata(remote)

    assert env.db.get_by_id(meme_id)["rel_path"] == ""
    assert env.db.meme_collection_ids(meme_id) == []
    assert env.db.pull_metadata_matches(remote)


@pytest.mark.parametrize("committed", [False, True])
def test_metadata_committing_recovery_distinguishes_existing_basename(env, committed):
    # 模拟 DB 提交之前或之后断电；两种现场中 basename 都早已存在
    old, new = _png("red"), _png("blue")
    meme_id, old_path = _existing(env, old)
    remote = _manifest(new)
    projection = ManifestService().parse_data(remote, strict_hash=True)

    def apply(value):
        # BaseException 模拟进程终止，不进入常规补偿分支
        if committed:
            env.db.apply_remote_pull_metadata(value.to_data())
        raise _Crash()

    service = _service(env, apply)
    with pytest.raises(_Crash):
        service.commit(projection, _download(new))
    record = json.loads(service.journal_path.read_text(encoding="utf-8"))
    assert record["version"] == 2
    assert record["phase"] == "metadata_committing"
    assert bool(Container._pull_metadata_committed(env, record)) is committed

    assert _service(env, lambda _projection: None).recover()

    target = env.assets.resolve("a.png", "A/B")
    assert not service.journal_path.exists()
    assert env.db.get_by_filename("a.png")["id"] == meme_id
    if committed:
        assert target.read_bytes() == new
        assert not old_path.exists()
        assert _rebuild(env)[0]["dir"] == "A/B"
    else:
        assert old_path.read_bytes() == old
        assert not target.exists()
        assert env.db.get_by_id(meme_id)["rel_path"] == "old"
        assert env.db.get_by_id(meme_id)["file_hash"] == hashlib.sha256(old).hexdigest()


@pytest.mark.parametrize(
    "change",
    ["hash", "dir", "order", "member_order", "extra_member", "group_order"],
)
def test_recovery_expectation_checks_hash_directory_order_and_membership(env, change):
    # 单独改变任一提交字段，都不能再把已有 basename 当作成功证据
    remote = _manifest(_png("blue"))
    env.db.apply_remote_pull_metadata(remote)
    record = {"version": 2, "metadata": remote}
    assert metadata_matches(env.db, record)
    conn = env.db._get_conn()
    statements = {
        "hash": "UPDATE memes SET file_hash='wrong'",
        "dir": "UPDATE memes SET rel_path='elsewhere'",
        "order": "UPDATE memes SET sort_order=9",
        "member_order": "UPDATE meme_collections SET sort_order=9",
        "extra_member": (
            "INSERT INTO meme_collections (meme_id, collection_id) "
            "SELECT m.id, c.id FROM memes m, collections c WHERE c.name='A'"
        ),
        "group_order": "UPDATE collections SET sort_order=9 WHERE name='B'",
    }
    conn.execute(statements[change])
    conn.commit()

    assert not metadata_matches(env.db, record)
    assert not Container._pull_metadata_committed(env, record)
    assert not conn.in_transaction





def test_directory_move_crash_during_replace_restores_source_and_existing_target(
    env, monkeypatch
):
    # staged 内部已替换文件时崩溃也必须回滚，不能清理掉两份原件备份
    old, new = _png("red"), _png("blue")
    _meme_id, source = _existing(env, old)
    target = env.assets.resolve("a.png", "A/B")
    target.parent.mkdir(parents=True)
    target.write_bytes(b"previous destination")
    projection = ManifestService().parse_data(_manifest(new), strict_hash=True)
    service = _service(
        env, lambda value: env.db.apply_remote_pull_metadata(value.to_data())
    )
    write_journal = service._write_journal

    def interrupt(record):
        # 写完条目状态、尚未推进批次阶段时模拟断电
        write_journal(record)
        if record["phase"] == "staged" and record["entries"][0]["state"] == "replaced":
            raise _Crash()

    monkeypatch.setattr(service, "_write_journal", interrupt)
    with pytest.raises(_Crash):
        service.commit(projection, _download(new))

    assert _service(env, lambda _projection: None).recover()

    assert source.read_bytes() == old
    assert target.read_bytes() == b"previous destination"
    assert not service.journal_path.exists()


def test_lan_v5_ignores_parent_rollup_and_preserves_disk_source(env):
    # 父组汇总项不能变成额外引用，否则下次 v5 合并会被自身挡住。
    data = _png("red")
    mid = env.db.add_meme("a.png", rel_path="A/B")
    remote = _manifest(data, "a/b")
    remote["collections"][0]["children"][0]["filenames"] = ["A.PNG"]
    env.db.apply_remote_metadata(remote)
    env.db.apply_remote_metadata(remote)
    rows = env.db._get_conn().execute(
        "SELECT c.name, mc.source_mask FROM meme_collections mc "
        "JOIN collections c ON c.id=mc.collection_id WHERE mc.meme_id=?",
        (mid,),
    )
    assert list(map(tuple, rows)) == [("B", 1)]


@pytest.mark.parametrize("version", [3, 5])
def test_lan_legacy_direct_merge_without_directory_keeps_group(env, version):
    # 老格式直接调用时，缺少目录字段仍按分组列表合并。
    mid = env.db.add_meme("a.png")
    env.db.apply_remote_metadata(
        {
            "version": version,
            "memes": [{"filename": "a.png"}],
            "collections": [{"name": "A", "filenames": ["a.png"]}],
        }
    )
    assert env.db.meme_collection_ids(mid) == [env.db.get_collections()[0][0]]


def test_lan_partial_merge_preserves_local_slots_and_combines_sources(env):
    # 全局、同级分组和组内各自只交换远端命中的槽位。
    db = env.db
    a = db.add_meme("a")
    local = db.add_meme("x", rel_path="A")
    b = db.add_meme("b", rel_path="A")
    first, extra, last = [db.create_collection(name) for name in ("A", "X", "B")]
    db.reorder_collections([first, extra, last])
    db.reorder_memes([a, local, b])
    db.set_collection_members(first, [a, local, b])
    db.add_to_collection(a, extra)
    db.update_meme(a, rel_path="A")
    remote = {
        "version": 6,
        "memes": [{"filename": "b", "dir": "B"}, {"filename": "a", "dir": "A"}],
        "collections": [
            {"name": "B", "filenames": ["b"]},
            {"name": "A", "filenames": ["b", "a"]},
        ],
    }
    db.apply_remote_metadata(remote)
    assert [row["id"] for row in db.search()] == [b, local, a]
    assert [row[0] for row in db.get_collections()] == [last, extra, first]
    assert [row["id"] for row in db.search(collection_id=first)] == [b, local, a]
    rows = db._get_conn().execute(
        "SELECT meme_id, collection_id, source_mask FROM meme_collections"
    )
    assert set(map(tuple, rows)) == {
        (a, first, 3),
        (local, first, 1),
        (b, first, 1),
        (a, extra, 2),
        (b, last, 2),
    }
