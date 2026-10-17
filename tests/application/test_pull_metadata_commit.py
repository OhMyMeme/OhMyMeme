import hashlib
import io
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from ohmymeme.app.container import Container
from ohmymeme.app.pull_commit_service import PullCommitError, PullCommitService
from ohmymeme.app.remote_mutation_coordinator import RemoteMutationCoordinator
from ohmymeme.core.assets import AssetPaths
from ohmymeme.core.config import Config
from ohmymeme.core.database import MemeDB
from ohmymeme.core.manifest import _write, build
from ohmymeme.core.manifest_format import ManifestService
from ohmymeme.services.sync import service as sync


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
        "version": 4,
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
        # 只提供远端索引存在性
        return str(path).endswith("meme-index.json")

    def download_file(self, remote, destination):
        # 将内存数据写入真实临时暂存文件
        filename = str(remote).rsplit("/", 1)[-1]
        if filename == "meme-index.json":
            Path(destination).write_text(json.dumps(self.manifest), encoding="utf-8")
        else:
            Path(destination).write_bytes(self.files[filename])
        return True


@pytest.fixture
def env(tmp_path):
    # 所有真实 SQLite 和文件均位于 pytest 临时目录
    config = Config(tmp_path / "config.json", tmp_path / "data")
    database = MemeDB(config.db_path)
    assets = AssetPaths(config.data_dir, config.cache_dir)
    coordinator = RemoteMutationCoordinator(config.data_dir)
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
    return build(db=env.db, assets=env.assets)


def _service(env, apply):
    # 注入与生产及 Container 相同的恢复判据
    return PullCommitService(
        env.assets,
        apply,
        lambda projection: _write(projection.to_data(), assets=env.assets),
        lambda: _rebuild(env),
        lambda record: Container._pull_metadata_committed(env, record),
        previous_location=lambda filename: (env.db.get_by_filename(filename) or {}).get(
            "rel_path"
        ),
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
    from ohmymeme.app import pull_commit_service as module

    old, new = _png("red"), _png("blue")
    _, source = _existing(env, old)
    replace = module.os.replace

    def fail_stage(source_path, target_path):
        # 仅注入发布暂存文件的故障，不阻止恢复原始位置。
        if Path(source_path).name.startswith(".pull-stage-"):
            raise OSError("replace failed")
        return replace(source_path, target_path)

    monkeypatch.setattr(module.os, "replace", fail_stage)
    service = _service(env, env.db.apply_remote_pull_metadata)
    with pytest.raises(PullCommitError, match="file_replace_failed"):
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
    monkeypatch.setattr(sync, "_get_backend", lambda: backend)
    service = sync.SyncService(
        env.config,
        env.db,
        lambda: _rebuild(env),
        lambda data: _write(data, assets=env.assets),
        env.coordinator,
    )
    statements = []
    env.db._get_conn().set_trace_callback(statements.append)

    result = service.pull(False)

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


def test_production_legacy_pull_derives_deepest_group_and_commits_member_order(
    env, monkeypatch
):
    # 生产旧清单继续按既有规则补目录，并分别保持全局与组内顺序
    data = _png("blue")
    remote = _manifest(data)
    remote["version"] = 3
    remote["memes"].append(_meme("b.png", data, "A/B", 1))
    for entry in remote["memes"]:
        del entry["dir"]
    remote["collections"][0]["filenames"].append("b.png")
    remote["collections"][0]["children"][0]["filenames"] = ["b.png", "a.png"]
    backend = _Backend(remote, {"a.png": data, "b.png": data})
    monkeypatch.setattr(sync, "_get_backend", lambda: backend)
    service = sync.SyncService(
        env.config,
        env.db,
        lambda: _rebuild(env),
        lambda value: _write(value, assets=env.assets),
        env.coordinator,
    )

    assert service.pull(False)["downloaded"] == 2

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
    remote = {"version": 3, "memes": [_meme("a.png", data, "")], "collections": []}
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
    assert PullCommitService.metadata_matches(env.db, record)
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

    assert not PullCommitService.metadata_matches(env.db, record)
    assert not Container._pull_metadata_committed(env, record)
    assert not conn.in_transaction


def test_legacy_ambiguous_commit_keeps_journal_and_backups(env):
    # 旧版不含期望信息的模糊阶段不能伪装成精确 receipt 或删除现场
    target = env.assets.resolve("a.png")
    target.write_bytes(b"new")
    backup = env.assets.cache_dir / ".a.png.pull-old.bak"
    backup.write_bytes(b"old")
    service = _service(env, lambda _projection: None)
    record = {
        "version": 1,
        "cache_root": str(env.assets.cache_dir.resolve()),
        "phase": "metadata_committing",
        "entries": [
            {
                "filename": "a.png",
                "stage": ".pull-stage-old.tmp",
                "backup": backup.name,
                "state": "replaced",
                "had_original": True,
            }
        ],
    }
    service.journal_path.write_text(json.dumps(record), encoding="utf-8")

    with pytest.raises(PullCommitError, match="legacy_metadata_commit_unknown"):
        service.recover()

    assert target.read_bytes() == b"new"
    assert backup.read_bytes() == b"old"
    assert service.journal_path.exists()
    assert not Container._pull_metadata_committed(env, record)


@pytest.mark.parametrize("phase", ["files_replaced", "db_committed"])
def test_legacy_known_phases_still_roll_back_or_forward(env, phase):
    # 旧版已明确提交阶段不需要伪造期望，也仍可按原契约恢复
    data = _png("blue")
    _existing(env, data, directory="")
    target = env.assets.resolve("a.png")
    target.write_bytes(b"replacement")
    backup = env.assets.cache_dir / ".a.png.pull-old.bak"
    backup.write_bytes(data)
    service = _service(env, lambda _projection: None)
    record = {
        "version": 1,
        "cache_root": str(env.assets.cache_dir.resolve()),
        "phase": phase,
        "entries": [
            {
                "filename": "a.png",
                "stage": ".pull-stage-old.tmp",
                "backup": backup.name,
                "state": "replaced",
                "had_original": True,
            }
        ],
    }
    service.journal_path.write_text(json.dumps(record), encoding="utf-8")

    assert service.recover()

    assert target.read_bytes() == (
        data if phase == "files_replaced" else b"replacement"
    )
    assert not backup.exists()
    assert not service.journal_path.exists()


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
