import sqlite3

import pytest
from PIL import Image

from ohmymeme.adapters.filesystem.assets import AssetPaths
from ohmymeme.adapters.filesystem.delete_journal import DeleteJournal
from ohmymeme.adapters.sqlite.store import MemeDB
from ohmymeme.application.library.delete import DeleteMedia
from ohmymeme.application.library.transactions import LibraryWriteGate


@pytest.fixture
def removal(tmp_path):
    # 仅使用隔离数据库和临时目录，不启动应用。
    data = tmp_path / "data"
    data.mkdir()
    cache = data / "cache"
    cache.mkdir()
    assets = AssetPaths(data, cache)
    db = MemeDB(data / "memes.db")
    gate = LibraryWriteGate(data)
    ids = [db.add_meme("a.png", file_hash="a"), db.add_meme("b.png", file_hash="b")]
    for name in ("a.png", "b.png"):
        (cache / name).write_bytes(name.encode())
    journal = DeleteJournal(assets, db, lambda: None)

    class Catalog:
        def delete_memes(self, values, lease=None):
            gate.validate_lease(lease)
            db.delete_memes(values)
            return True

        def delete_all_metadata(self, lease=None):
            gate.validate_lease(lease)
            db.delete_all()
            return True

    yield assets, db, gate, ids, journal, Catalog()
    db.close()
    gate.close()


def test_delete_batch_commits_and_cleans_journal(removal):
    # 文件换出及 DB 单事务完成后才清理暂存。
    assets, db, gate, ids, journal, catalog = removal
    result = DeleteMedia(catalog, gate, journal).delete_many([ids[0], ids[0], ids[1]])
    assert result == {"ok": True, "deleted": 2}
    assert all(db.get_by_id(mid) is None for mid in ids)
    assert not (assets.cache_dir / "a.png").exists()
    assert not journal.path.exists()
    assert not list(assets.cache_dir.glob(".delete-*.tmp"))


def test_metadata_failure_restores_files(removal):
    # 元数据提交前失败时按仍存在的原行恢复文件。
    assets, db, gate, ids, journal, catalog = removal
    catalog.delete_memes = lambda *_args, **_kwargs: (_ for _ in ()).throw(
        RuntimeError("db")
    )
    with pytest.raises(RuntimeError, match="db"):
        DeleteMedia(catalog, gate, journal).delete_many(ids)
    assert all(db.get_by_id(mid) for mid in ids)
    assert (assets.cache_dir / "a.png").read_bytes() == b"a.png"
    assert not journal.path.exists()


def test_interrupted_stage_recovers_idempotently(removal):
    # 换出一部分后中断，重复恢复不丢失任何原图。
    assets, db, gate, ids, journal, catalog = removal
    record = journal.prepare(ids)
    target, staged = journal._paths(record, record["entries"][0])
    target.replace(staged)
    assert journal.recover() is False
    assert journal.recover() is False
    assert (assets.cache_dir / "a.png").read_bytes() == b"a.png"
    assert all(db.get_by_id(mid) for mid in ids)


@pytest.mark.parametrize("keep", [False, True])
def test_confirm_includes_duplicate_and_oversized_images(removal, keep):
    # 同名重复图和超尺寸图都保留原始字节，不能通过哈希影响其他目录。
    assets, db, gate, _, journal, catalog = removal
    service = DeleteMedia(catalog, gate, journal)
    group = db.create_collection("pets")
    root = assets.cache_dir
    folder = root / "pets"
    folder.mkdir()
    Image.new("RGB", (2, 2)).save(root / "a.png")
    duplicate = (root / "a.png").read_bytes()
    (folder / "a.png").write_bytes(duplicate)
    Image.new("RGB", (3000, 2)).save(folder / "big.png")
    large = (folder / "big.png").read_bytes()
    preview = service.preview_collection_delete(group, "pets")
    assert preview["total"] == preview["unregistered"] == 2
    assert service.confirm_collection_delete(group, "pets", preview["token"], keep) == {
        "ok": True
    }
    assert not folder.exists()
    assert (root / "a.png").read_bytes() == duplicate
    assert (root / "a-1.png").exists() is keep
    assert (root / "big.png").exists() is keep
    if keep:
        assert (root / "a-1.png").read_bytes() == duplicate
        assert (root / "big.png").read_bytes() == large
    assert not db.get_by_filename("big.png")


def test_keep_reserves_missing_parent_record_and_rejects_late_collision(removal):
    # 父目录缺失的 a.png 仍有记录，预留 a-1.png 后第三方也可能写入。
    assets, db, _, _, journal, _ = removal
    root = assets.cache_dir
    (root / "a.png").unlink()
    group = db.create_collection("pets")
    folder = root / "pets"
    folder.mkdir()
    Image.new("RGB", (2, 2)).save(folder / "a.png")
    token = journal.preview_collection(group, "pets")["token"]
    record = journal.prepare_collection(group, "pets", keep=True, token=token)
    assert record["moves"][0]["destination"] == "a-1.png"
    (root / "a-1.png").write_bytes(b"new")
    with pytest.raises(RuntimeError, match="delete_stage_conflict"):
        journal.stage(record)
    assert not journal.recover()
    assert (root / "a-1.png").read_bytes() == b"new"
    assert (folder / "a.png").exists() and not (root / "a.png").exists()


def test_changed_staged_folder_rolls_back_before_commit(removal):
    # 换出前后出现新文件也不能永久删除。
    assets, db, _, _, journal, _ = removal
    group = db.create_collection("pets")
    folder = assets.cache_dir / "pets"
    folder.mkdir()
    record = journal.prepare_collection(group, "pets")
    (folder / "notes.txt").write_bytes(b"keep")
    journal.stage(record)
    with pytest.raises(RuntimeError, match="collection_changed"):
        journal.commit_collection(record)
    assert not journal.recover()
    assert (folder / "notes.txt").read_bytes() == b"keep"


def test_preview_rejects_foreign_files_and_stale_confirmation(removal):
    # 伪装为图片的文本和预览后新增文件均不得被换出。
    assets, db, gate, _, journal, catalog = removal
    service = DeleteMedia(catalog, gate, journal)
    group = db.create_collection("pets")
    folder = assets.cache_dir / "pets"
    folder.mkdir()
    token = service.preview_collection_delete(group, "pets")["token"]
    (folder / "fake.png").write_text("notes")
    assert "非图片" in service.preview_collection_delete(group, "pets")["error"]
    Image.new("RGB", (1, 1)).save(folder / "fake.png")
    assert (
        "变化"
        in service.confirm_collection_delete(group, "pets", token, False)["error"]
    )
    assert (folder / "fake.png").exists() and not journal.path.exists()


def test_cleanup_resumes_without_touching_recreated_group(removal):
    # 模拟数据库提交后退出，清理只处理独立凭据中的旧目录。
    assets, db, gate, _, journal, catalog = removal
    queued = []
    journal = DeleteJournal(
        assets, db, lambda: None, submit=lambda *args: queued.append(args)
    )
    group = db.create_collection("pets")
    folder = assets.cache_dir / "pets"
    folder.mkdir()
    Image.new("RGB", (2, 2)).save(folder / "cat.png")
    service = DeleteMedia(catalog, gate, journal)
    token = service.preview_collection_delete(group, "pets")["token"]
    assert service.confirm_collection_delete(group, "pets", token, False)["ok"]
    assert queued and not journal.path.exists()
    stage = next(assets.cache_dir.glob(".delete-*.tmp"))
    assert (stage / "cat.png").exists()
    folder.mkdir()
    (folder / "cat.png").write_bytes(b"new")
    DeleteJournal(assets, db, lambda: None).resume_cleanup()
    assert (folder / "cat.png").read_bytes() == b"new"
    assert not stage.exists()
    assert not list(assets.data_dir.glob(".ohmymeme-cleanup-*.json"))


@pytest.mark.parametrize("committed", [False, True])
def test_interrupted_folder_delete_recovers_by_database_state(removal, committed):
    # 模拟目录已回收、数据库提交前后分别中断，重建日志对象再恢复。
    assets, db, _, _, journal, _ = removal
    group = db.create_collection("pets")
    folder = assets.cache_dir / "pets"
    (folder / "empty").mkdir(parents=True)
    (folder / "cat.png").write_bytes(b"cat")
    item = db.add_meme("cat.png", rel_path="pets")
    record = journal.prepare_collection(group, "pets")
    journal.stage(record)
    if committed:
        journal.commit_collection(record)
    assert not folder.exists()
    assert (assets.cache_dir / record["stage"] / "empty").is_dir()
    restarted = DeleteJournal(assets, db, lambda: None)
    assert restarted.recover() is committed
    assert restarted.recover() is False
    assert not list(assets.cache_dir.glob(".delete-*.tmp"))
    assert (db.get_by_id(item) is None) is committed
    if committed:
        assert not folder.exists()
    else:
        assert (folder / "empty").is_dir()
        assert (folder / "cat.png").read_bytes() == b"cat"


@pytest.mark.parametrize("committed", [False, True])
def test_interrupted_leaf_move_preserves_both_same_named_files(removal, committed):
    # 根目录已有 a.png，恢复应准确区分原图与避让后的文件。
    assets, db, _, _, journal, _ = removal
    group = db.create_collection("pets")
    folder = assets.cache_dir / "pets"
    folder.mkdir()
    (folder / "a.png").write_bytes(b"cat")
    item = db.add_meme("a.png", rel_path="pets", file_hash="cat")
    db.add_to_collection(item, group)
    record = journal.prepare_collection(group, "pets", keep=True)
    journal.stage(record)
    if committed:
        journal.commit_collection(record)
    else:
        folder.rmdir()
    assert DeleteJournal(assets, db, lambda: None).recover() is committed
    assert (assets.cache_dir / "a.png").read_bytes() == b"a.png"
    row = db.get_by_id(item)
    assert row["rel_path"] == ("" if committed else "pets")
    assert db.meme_collection_ids(item) == ([] if committed else [group])
    assert (assets.cache_dir / row["rel_path"] / row["filename"]).read_bytes() == b"cat"
    assert not journal.path.exists()


def test_interrupted_after_db_commit_rolls_forward(removal):
    # 提交后、清理前中断按 ID 缺失前滚，不通过文件名猜测。
    assets, db, gate, ids, journal, catalog = removal
    record = journal.prepare(ids)
    journal.stage(record)
    db.delete_memes(ids)
    assert journal.recover() is True
    assert not journal.path.exists()
    assert not list(assets.cache_dir.glob(".delete-*.tmp"))


def test_changed_identity_preserves_evidence(removal):
    # 同一 ID 的身份被改变时拒绝自动恢复。
    assets, db, gate, ids, journal, catalog = removal
    record = journal.prepare(ids)
    journal.stage(record)
    db.update_meme(ids[0], file_hash="changed")
    with pytest.raises(RuntimeError, match="identity_conflict"):
        journal.recover()
    assert journal.path.exists()
    assert list(assets.cache_dir.glob(".delete-*.tmp"))


def test_delete_all_uses_same_journal(removal):
    # 清空入口同样使用持久换出，DB 删除后清理 staging。
    assets, db, gate, ids, journal, catalog = removal
    refreshed = []
    actions = DeleteMedia(
        catalog,
        gate,
        journal,
        lambda: ids,
        lambda: None,
        lambda: refreshed.append(True),
        lambda: None,
    )
    assert actions.delete_all() == {"ok": True}
    assert all(db.get_by_id(mid) is None for mid in ids)
    assert not list(assets.cache_dir.glob(".delete-*.tmp"))
    assert refreshed == [True]


def test_recovery_conflict_preserves_marker_until_retry(removal):
    # 原位置出现冲突时绝不覆盖；移除冲突后可重入恢复。
    assets, db, gate, ids, journal, catalog = removal
    record = journal.prepare([ids[0]])
    journal.stage(record)
    target = assets.cache_dir / "a.png"
    target.write_bytes(b"conflict")
    with pytest.raises(RuntimeError, match="target_conflict"):
        journal.recover()
    assert journal.path.exists()
    assert target.read_bytes() == b"conflict"
    target.unlink()
    assert journal.recover() is False
    assert target.read_bytes() == b"a.png"
    assert not journal.path.exists()


def test_new_row_same_path_is_not_evidence_of_old_identity(removal):
    # 原 ID 消失后路径被新记录占用时保留暂存，不误删新身份所需文件。
    assets, db, gate, ids, journal, catalog = removal
    record = journal.prepare([ids[0]])
    journal.stage(record)
    db.delete_meme(ids[0])
    replacement = db.add_meme("A.png", file_hash="replacement")
    assert replacement != ids[0]
    with pytest.raises(RuntimeError, match="identity_conflict"):
        journal.recover()
    assert journal.path.exists()
    assert list(assets.cache_dir.glob(".delete-*.tmp"))


def test_delete_across_sqlite_batches_rolls_back_all_ids(removal):
    assets, db, gate, _, journal, catalog = removal
    with db.write_unit() as conn:
        conn.executemany(
            "INSERT INTO memes (filename) VALUES (?)",
            [(f"synthetic-{index}.png",) for index in range(901)],
        )
        ids = [row[0] for row in conn.execute("SELECT id FROM memes ORDER BY id")]
        conn.execute(
            "CREATE TRIGGER abort_large_delete BEFORE DELETE ON memes "
            f"WHEN OLD.id = {ids[-1]} "
            "BEGIN SELECT RAISE(ABORT, 'late delete failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="late delete failure"):
        DeleteMedia(catalog, gate, journal).delete_many(ids)
    assert len(db.get_by_ids(ids)) == len(ids)
    assert (assets.cache_dir / "a.png").read_bytes() == b"a.png"
    assert (assets.cache_dir / "b.png").read_bytes() == b"b.png"
    assert not journal.path.exists()
