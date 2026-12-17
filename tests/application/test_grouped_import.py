import json
from contextlib import closing
from unittest.mock import Mock
from zipfile import ZipFile

import pytest
from PIL import Image

from ohmymeme.adapters.filesystem.assets import AssetPaths
from ohmymeme.adapters.filesystem.import_files import ImportFiles
from ohmymeme.adapters.media.import_decoder import ImportDecoder
from ohmymeme.adapters.sqlite.events import EventStore
from ohmymeme.adapters.sqlite.imports import ImportMetadata
from ohmymeme.adapters.sqlite.store import MemeDB
from ohmymeme.application.imports.service import HostImportSink, ImageImportService
from ohmymeme.application.library.transactions import LibraryWriteGate
from ohmymeme.composition.container import Container
from ohmymeme.domain import TaskKind
from ohmymeme.ports.imports import ImportPath


@pytest.fixture
def library(tmp_path):
    db = MemeDB(tmp_path / "memes.db")
    assets = AssetPaths(tmp_path)
    gate = LibraryWriteGate(tmp_path)
    service = ImageImportService(
        ImportMetadata(db, None),
        ImportFiles(assets),
        lambda: assets.manifest_path.write_text("rebuilt"),
        ImportDecoder(),
        gate,
    )
    try:
        yield db, assets, service
    finally:
        db.close()
        gate.close()


def item(root, name, color, **options):
    path = root / f"{name}.png"
    Image.new("RGB", (3, 3), color).save(path)
    return ImportPath(path, path.name), dict(client_id=name, **options)


def members(db, group):
    with db.write_unit() as conn:
        return [
            tuple(row)
            for row in conn.execute(
                "SELECT meme_id,sort_order FROM meme_collections "
                "WHERE collection_id=? ORDER BY sort_order",
                (group,),
            )
        ]


def members_with_mask(db, group):
    with db.write_unit() as conn:
        return [
            tuple(row)
            for row in conn.execute(
                "SELECT meme_id,sort_order,source_mask FROM meme_collections "
                "WHERE collection_id=? ORDER BY sort_order",
                (group,),
            )
        ]


def test_mixed_group_retry_and_all_linked(library, tmp_path):
    db, assets, service = library
    sink = HostImportSink(service)
    old = item(tmp_path, "old", "red", tags=[" new "], position=2)
    (original,) = sink.import_path(old[0]).imported_ids
    db.toggle_favorite(original)
    db.set_meme_tags(original, ["old"])
    root_file = assets.cache_dir / db.get_by_id(original)["filename"]
    new = item(tmp_path, "new", "green", tags=["fresh"], position=0)
    copy = item(tmp_path, "copy", "green", tags=["ignored-dup"], position=3)
    missing = (ImportPath(tmp_path / "missing", "x.png"), {"client_id": "missing"})
    path = ["batch", "pack"]
    result = sink.import_grouped_batch([old, missing, new, copy], path)
    assert [r["status"] for r in result["results"]] == [
        "linked",
        "rejected",
        "imported",
        "already_member",
    ]
    assert result["results"][1]["reason"]
    added = result["results"][2]["meme_id"]
    assert added == result["results"][3]["meme_id"]
    assert root_file.read_bytes() == old[0].path.read_bytes()
    assert db.get_by_id(original)["rel_path"] == ""
    assert set(db.get_meme_tags(original)) == {"new", "old"}
    assert set(db.get_meme_tags(added)) == {"fresh"}
    assert db.is_favorite(original)
    assert db.get_by_id(added)["rel_path"] == "batch/pack"
    assert len(list((assets.cache_dir / "batch/pack").iterdir())) == 1
    mid = item(tmp_path, "mid", "blue", position=1)
    retry_copy = item(
        tmp_path, "copy-retry", "green", tags=["ignored-retry"], position=9
    )
    group = result["collection_id"]
    retry = sink.import_grouped_batch(
        [retry_copy, mid], path, parent_id=result["parent_id"], collection_id=group
    )
    assert retry["results"][0]["status"] == "already_member"
    assert set(db.get_meme_tags(added)) == {"fresh"}
    order = [
        (added, 0, 1),
        (retry["results"][1]["meme_id"], 1, 1),
        (original, 2, 2),
    ]
    assert members_with_mask(db, group) == order
    other = sink.import_grouped_batch([old, new], path)
    assert other["collection_path"] == ["batch-2", "pack"]
    assert all(r["status"] == "linked" for r in other["results"])
    assert members_with_mask(db, other["collection_id"]) == [
        (added, 0, 2),
        (original, 2, 2),
    ]
    assert members_with_mask(db, group) == order
    assert not list((assets.cache_dir / "batch-2/pack").iterdir())


def test_insert_grouped_rejects_portable_identity_group_collision(library, tmp_path):
    db, _assets, service = library
    db.create_collection("Straße")
    with pytest.raises(RuntimeError, match="collection_changed"):
        service._metadata.insert_grouped(
            {
                "parent_id": None,
                "collection_id": None,
                "collection_path": ["STRASSE", "pack"],
            },
            [],
            [],
            "op-collision",
            0,
        )


@pytest.mark.parametrize("owner", ["A", "B"])
def test_shared_batch_backup_rescan_delete_and_reopen(tmp_path, owner):
    # 两包共用第三张图片，交换导入顺序覆盖原图迁出和只解除引用。
    packs = {"A": [1, 2, 3], "B": [4, 3, 5]}
    source = Container(tmp_path / "source")
    groups = {}
    ids = {}
    try:
        sink = source.create_import_sink()
        parent = None
        for name in (owner, "B" if owner == "A" else "A"):
            inputs = [
                item(tmp_path, str(i), (i * 30, 10, 20), position=pos)
                for pos, i in enumerate(packs[name])
            ]
            result = sink.import_grouped_batch(inputs, ["batch", name], parent_id=parent)
            parent = result["parent_id"]
            groups[name] = result["collection_id"]
            ids[name] = [r["meme_id"] for r in result["results"]]
        shared = ids["A"][2]
        assert shared == ids["B"][1]
        assert source.db.count() == 5
        assert source.catalog.set_meme_tags(shared, ["saved"])
        assert source.catalog.toggle_favorite(shared)
        assert source.backups.start()["ok"]
        source.operations.wait(TaskKind.BACKUP_CREATE, 5)
        state = source.backups.get_progress()
        assert state["status"] == "done", state
        archive = source.backups.directory / state["result"]["path"]
        with ZipFile(archive) as backup:
            assert len([p for p in backup.namelist() if p.startswith("files/")]) == 5
    finally:
        source.close()

    root = tmp_path / "restored"
    restored = Container(root)
    try:
        assert restored.backups.start(str(archive))["ok"]
        restored.operations.wait(TaskKind.BACKUP_RESTORE, 5)
        assert restored.backups.get_progress()["status"] == "done"
        restored.folders.scan_and_rebuild()
        for name in packs:
            assert members(restored.db, groups[name]) == list(zip(ids[name], range(3)))
        assert restored.catalog.delete_collection_memes(groups["A"], [shared])
    finally:
        restored.close()

    reopened = Container(root)
    try:
        reopened.folders.scan_and_rebuild()
        assert reopened.db.count() == 5
        assert members(reopened.db, groups["A"]) == list(zip(ids["A"][:2], range(2)))
        assert members(reopened.db, groups["B"]) == list(zip(ids["B"], range(3)))
        assert reopened.db.get_meme_tags(shared) == ["saved"]
        assert reopened.db.is_favorite(shared)
        row = reopened.db.get_by_id(shared)
        path = reopened.assets.resolve(row["filename"], row["rel_path"])
        assert path.read_bytes() == (tmp_path / "3.png").read_bytes()
        assert len(list(reopened.assets.cache_dir.rglob("*.png"))) == 5
    finally:
        reopened.close()


def test_member_delete_replays_manifest_before_removing_journal(tmp_path, monkeypatch):
    # 数据库已提交但清单发布失败，重启后应补发清单并清理缩略图。
    root = tmp_path / "library"
    source = Container(root)
    try:
        result = source.create_import_sink().import_grouped_batch(
            [item(tmp_path, "one", "red")], ["batch", "A"]
        )
        mid = result["results"][0]["meme_id"]
        thumb = source.assets.thumbnail_dir / f"{mid}_test.png"
        thumb.parent.mkdir(parents=True, exist_ok=True)
        thumb.write_bytes(b"cached")
        marker = source.assets.data_dir / ".ohmymeme-delete-recovery.json"
        monkeypatch.setattr(source.catalog, "_build_manifest", Mock(side_effect=OSError))
        assert not source.catalog.delete_collection_memes(result["collection_id"], [mid])
        assert source.db.count() == 0 and marker.exists() and thumb.exists()
    finally:
        source.close()
    restored = Container(root)
    try:
        assert not marker.exists() and not thumb.exists()
        saved = json.loads(restored.assets.manifest_path.read_text(encoding="utf-8"))
        assert saved["memes"] == []
    finally:
        restored.close()


def test_delete_whole_batch_preserves_new_link_and_external_original(tmp_path):
    # 首次预览之后新增跨批引用，重新确认后只回收没有外部引用的原图。
    root = tmp_path / "library"
    source = Container(root)
    try:
        sink = source.create_import_sink()
        shared = item(tmp_path, "shared", "red", position=1)
        unique = item(tmp_path, "unique", "blue", position=0)
        first = sink.import_grouped_batch([unique, shared], ["first", "A"])
        parent = first["parent_id"]
        mid = first["results"][1]["meme_id"]
        media = source.create_media_controller(source.catalog, Mock())
        before = media.preview_collection_delete(parent, "first")
        second = sink.import_grouped_batch(
            [item(tmp_path, "other", "green", position=0), shared], ["second", "B"]
        )
        assert not media.confirm_collection_delete(parent, "first", before["token"], False)["ok"]
        assert source.db.count() == 3
        actual = media.preview_collection_delete(parent, "first")
        assert actual["removed_members"] == 2
        assert actual["preserved_originals"] == actual["deleted_files"] == 1
        other = media.preview_collection_delete(second["parent_id"], "second")
        assert other["total"] == other["deleted_files"] == 1
        assert other["removed_members"] == 2 and other["preserved_originals"] == 1
        assert media.confirm_collection_delete(parent, "first", actual["token"], False)["ok"]
    finally:
        source.close()
    restored = Container(root)
    try:
        restored.folders.scan_and_rebuild()
        assert restored.db.count() == 2
        assert members(restored.db, second["collection_id"])[1] == (mid, 1)
        row = restored.db.get_by_id(mid)
        assert row["rel_path"] == "second/B"
        assert restored.assets.resolve(row["filename"], row["rel_path"]).read_bytes() == (
            tmp_path / "shared.png"
        ).read_bytes()
    finally:
        restored.close()


def test_group_identity_rename_collision_and_deletion(library, tmp_path):
    db, assets, service = library
    (assets.cache_dir / "batch").mkdir(parents=True)
    request = [item(tmp_path, "a", "blue")]
    path = ["batch", "pack"]
    first = service.import_grouped_batch(request, path)
    parent = first["parent_id"]
    assert first["collection_path"] == ["batch-2", "pack"]
    second = service.import_grouped_batch(request, path, parent_id=parent)
    group = second["collection_id"]
    assert second["collection_path"] == ["batch-2", "pack-2"]
    db.rename_collection(group, "renamed")
    (assets.cache_dir / "batch-2/pack-2").rename(assets.cache_dir / "batch-2/renamed")
    bound = dict(parent_id=parent, collection_id=group)
    assert service.import_grouped_batch(request, path, **bound)["collection_path"] == [
        "batch-2",
        "renamed",
    ]
    wrong = db.create_collection("other")
    with pytest.raises(ValueError, match="collection_changed"):
        service.import_grouped_batch(
            request, path, parent_id=wrong, collection_id=group
        )
    db.delete_collection(group)
    with pytest.raises(ValueError, match="collection_changed"):
        service.import_grouped_batch(request, path, **bound)


def test_bound_link_rejected_before_journal_and_normalized_collision(library, tmp_path, monkeypatch):
    # 等价名称须提前避让，续批遇到被替换的目录不能留下阻塞导入的日志。
    db, assets, service = library
    db.create_collection("Café")
    names = ["Cafe\u0301", "pack"]
    first = service.import_grouped_batch([item(tmp_path, "a", "red")], names)
    assert first["collection_path"] == ["Cafe\u0301-2", "pack"]
    target = assets.cache_dir.joinpath(*first["collection_path"])
    original = type(target).is_symlink
    with monkeypatch.context() as patch:
        patch.setattr(type(target), "is_symlink", lambda p: p == target or original(p))
        with pytest.raises(RuntimeError, match="invalid_group_path"):
            service.import_grouped_batch(
                [item(tmp_path, "b", "blue")], names,
                parent_id=first["parent_id"], collection_id=first["collection_id"],
            )
    assert service._files.read_journal() is None
    assert service.import_grouped_batch([item(tmp_path, "b", "blue")], names)["parent_id"]


def test_bound_case_drift_never_blocks_later_imports(library, tmp_path):
    # 目录被外部改名，拒绝旧身份写入后允许原名恢复并续批。
    _, assets, service = library
    names = ["batch", "pack"]
    first = service.import_grouped_batch([item(tmp_path, "a", "red")], names)
    bound = {key: first[key] for key in ("parent_id", "collection_id")}
    target = assets.cache_dir.joinpath(*names)
    changed = target.with_name("PACK")
    target.rename(target.with_name("temporary")).rename(changed)
    batch = [item(tmp_path, "b", "blue")]
    with pytest.raises(RuntimeError, match="invalid_group_path"):
        service.import_grouped_batch(batch, names, **bound)
    assert service._files.read_journal() is None
    changed.rename(target.with_name("temporary")).rename(target)
    assert service.import_grouped_batch(batch, names, **bound)["collection_id"] == bound["collection_id"]


def test_invalid_original_and_cancel_never_create_groups(library, tmp_path):
    db, assets, service = library
    old = item(tmp_path, "a", "blue")
    (mid,) = service.import_path(old[0]).imported_ids
    file = assets.cache_dir / db.get_by_id(mid)["filename"]
    file.write_bytes(b"corrupt")
    for _ in range(2):
        result = service.import_grouped_batch([old], ["main", "child"])
        assert result["results"] == [
            dict(client_id="a", status="rejected", reason="invalid_original")
        ]
        assert result["parent_id"] is result["collection_id"] is None
        file.unlink(missing_ok=True)
    result = service.import_grouped_batch(
        [item(tmp_path, "b", "red")], ["main", "child"], cancelled=lambda: True
    )
    assert result["results"][0]["reason"] == "cancelled"
    assert not db.get_collections() and not list(assets.cache_dir.iterdir())


def test_cancel_after_file_publish_preserves_prior_batch(library, tmp_path):
    db, assets, service = library
    path = ["main", "child"]
    first = service.import_grouped_batch([item(tmp_path, "a", "red")], path)
    result = service.import_grouped_batch(
        [item(tmp_path, "b", "blue")],
        path,
        parent_id=first["parent_id"],
        cancelled=lambda: (assets.cache_dir / "main/child-2").exists(),
    )
    assert result["results"][0]["reason"] == "cancelled"
    assert db.count() == 1 and len(db.get_collections()) == 2
    assert not (assets.cache_dir / "main/child-2").exists()
    assert not assets.recovery_marker_path.exists()


def test_late_sql_failure_rolls_back_mixed_batch(library, tmp_path):
    db, assets, service = library
    old = item(tmp_path, "a", "blue", tags=["added"])
    (mid,) = service.import_path(old[0]).imported_ids
    with db.write_unit() as conn:
        conn.execute(
            "CREATE TRIGGER fail BEFORE INSERT ON operation_receipts BEGIN SELECT RAISE(ABORT,'fail'); END"
        )
    with pytest.raises(RuntimeError, match="import_metadata_failed"):
        service.import_grouped_batch(
            [old, item(tmp_path, "b", "green")], ["main", "child"]
        )
    assert not db.get_collections() and not db.get_meme_tags(mid)
    assert db.count() == 1 and len(list(assets.cache_dir.iterdir())) == 1
    assert not assets.recovery_marker_path.exists()


@pytest.mark.parametrize("reuse", [True, False])
@pytest.mark.parametrize("committed", [True, False])
def test_crash_around_commit(library, tmp_path, monkeypatch, reuse, committed):
    db, assets, service = library
    old = item(tmp_path, "a", "blue")
    service.import_path(old[0])
    requests = [old] if reuse else [old, item(tmp_path, "b", "green")]
    insert = service._metadata.insert_grouped

    def interrupt(*args):
        if committed:
            insert(*args)
        raise SystemExit

    monkeypatch.setattr(service._metadata, "insert_grouped", interrupt)
    with pytest.raises(SystemExit):
        service.import_grouped_batch(requests, ["main", "child"])
    marker = json.loads(assets.recovery_marker_path.read_text())
    assert marker["phase"] == "metadata_committing" and bool(marker["entries"]) != reuse
    db.close()
    with closing(MemeDB(tmp_path / "memes.db")) as reopened:
        service._metadata = ImportMetadata(reopened, None)
        assert service.recover() and not service.recover()
        assert reopened.count() == 1 + int(committed and not reuse)
        assert bool(reopened.get_collections()) == committed
        assert (assets.cache_dir / "main/child").exists() == committed
        assert len(list(assets.cache_dir.glob("*.png"))) == 1
        assert not service._metadata.receipt_exists(marker["operation_id"])


def test_manifest_failure_holds_events_until_recovery(library, tmp_path, monkeypatch):
    db, assets, service = library
    events = EventStore(db, lambda topic: ["subscriber"])
    service._metadata = ImportMetadata(db, events)
    request = item(tmp_path, "a", "blue")

    def fail():
        raise OSError("manifest")

    with monkeypatch.context() as patch:
        patch.setattr(service, "_build_manifest", fail)
        with pytest.raises(OSError, match="manifest"):
            service.import_grouped_batch([request], ["main", "child"])
    with pytest.raises(RuntimeError, match="import_recovery_required"):
        service.import_path(request[0])
    with db.write_unit() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM event_outbox WHERE state='held'"
            ).fetchone()[0]
            == 2
        )
    assert service.recover() and assets.manifest_path.exists()
    with db.write_unit() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM event_outbox WHERE state='ready'"
            ).fetchone()[0]
            == 2
        )
