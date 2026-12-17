import inspect
import os
from collections import Counter
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from ohmymeme.composition.container import Container
from ohmymeme.presentation.desktop.api.facades import JsApi, SettingsApi
from ohmymeme.presentation.desktop.window_manager import WebUI


class RejectingDatabase:
    def __getattr__(self, name):
        raise AssertionError(f"presentation bypassed library via database.{name}")


@pytest.fixture
def bridge(tmp_path):
    # 仅装配临时对象图和模拟窗口能力，不启动应用或 GUI。
    container = Container(tmp_path)
    catalog = Mock(wraps=container.catalog)
    owner = SimpleNamespace(
        _cfg=container.config,
        _db=RejectingDatabase(),
        _container=container,
        _library=catalog,
        _file_cache={},
        _resolve_media=container.assets.resolve,
        _locate_media=container.assets.locate,
        _folder_watch=None,
        _update_debug=False,
        _pywebview=Mock(),
        _do_import=Mock(return_value={"ids": [4, 5], "rejected": 1}),
        schedule_hide=Mock(),
        close_settings=Mock(),
        open_settings=Mock(),
        hide=Mock(),
    )
    main = JsApi(owner, catalog, container.settings)
    settings = SettingsApi(owner, container.settings)
    yield container, owner, catalog, main, settings
    container._delete_cleanup.shutdown()
    container.db.close()
    container.remote_mutations.close()


def _add(container, name, rel_path=""):
    # 使用真实 DB 身份和磁盘相对路径构造合成媒体。
    parent = container.config.cache_dir / rel_path
    parent.mkdir(parents=True, exist_ok=True)
    (parent / name).write_bytes(b"image")
    return container.db.add_meme(name, original_name=name, rel_path=rel_path)


def test_image_info_roundtrip_and_identity_guard(bridge):
    # 从桌面入口保存并回读，验证错误身份不能覆盖现有草稿。
    container, _, _, api, _ = bridge
    mid = _add(container, "cat.png", "动物")
    group = container.db.create_collection("动物")
    container.db.add_to_collection(mid, group)
    original = api.get_meme_info(mid)["data"]
    assert original["groups"] == ["动物"]
    assert original["description"] == ""
    digest = original["file_hash"]
    assert api.save_meme_info(mid, digest, " 小猫 ", "趴键盘", ["困", " 困 "])["ok"]
    assert not api.save_meme_info(mid, "changed", "其他", "", [])["ok"]
    assert not api.save_meme_info(mid, digest, "  ", "", [])["ok"]
    assert not api.save_meme_info(mid, digest, "猫\t猫", "覆盖", [])["ok"]
    assert api.get_meme_info(mid)["data"] == {
        **original, "name": "小猫", "description": "趴键盘", "tags": ["困"]
    }
    assert not api.get_meme_info(mid + 1)["ok"]


def test_batch_add_to_collection_appends_and_preserves_physical_ownership(
    bridge, monkeypatch
):
    container, _, _, api, _ = bridge
    db = container.db
    root = container.assets.cache_dir
    source = db.create_collection("source")
    target = db.create_collection("target")
    unused = db.create_collection("unused")
    shared = _add(container, "shared.png", "source")
    ungrouped = _add(container, "ungrouped.png")
    first = _add(container, "first.png", "target")
    second = _add(container, "second.png", "target")
    db.add_to_collection(shared, source)
    db.add_to_collection(first, target)
    db.add_to_collection(second, target)
    db.reorder_collection_members(target, [second, first])
    build_manifest = container.build_manifest
    snapshots = []

    def capture_manifest_progress(**kwargs):
        # 通过主窗契约读取正在发布的批次，验证写入期间仍能查询。
        snapshots.append(api.collection_add_progress()["data"])
        return build_manifest(**kwargs)

    publish = Mock(wraps=capture_manifest_progress)
    monkeypatch.setattr(container, "build_manifest", publish)
    start = container.remote_mutations.generation

    result = api.batch_add_to_collection(
        [ungrouped, first, shared, shared, 9999], target
    )

    assert result["data"] == 2
    assert snapshots == [
        {"collection_id": target, "stage": "manifest", "done": 0, "total": 0}
    ]
    assert api.collection_add_progress()["data"] == {}
    assert [row["id"] for row in db.search(collection_id=target)] == [
        second,
        first,
        ungrouped,
        shared,
    ]
    assert set(db.meme_collection_ids(shared)) == {source, target}
    assert db.get_by_id(shared)["rel_path"] == "source"
    assert list(root.rglob("shared.png")) == [root / "source/shared.png"]
    assert db.get_by_id(ungrouped)["rel_path"] == "target"
    assert list(root.rglob("ungrouped.png")) == [root / "target/ungrouped.png"]
    assert [
        tuple(row)
        for row in db._get_conn().execute(
            "SELECT meme_id, source_mask FROM meme_collections WHERE collection_id=? "
            "ORDER BY sort_order",
            (target,),
        )
    ] == [(second, 1), (first, 1), (ungrouped, 1), (shared, 2)]
    assert unused in {row[0] for row in db.get_collections()}
    assert container.assets.manifest_path.is_file()
    assert api.batch_add_to_collection([shared, 9999], target)["data"] == 0
    assert api.batch_add_to_collection([], target)["data"] == 0
    assert container.remote_mutations.generation == start + 1
    publish.assert_called_once_with(prune_empty=False)


@pytest.mark.parametrize("stage", ["move", "database", "manifest"])
def test_batch_add_to_collection_compensates_failure(bridge, monkeypatch, stage):
    container, _, _, api, _ = bridge
    db = container.db
    root = container.assets.cache_dir
    parent = db.create_collection("parent")
    target = db.create_collection("target", parent)
    first = _add(container, "first.png")
    second = _add(container, "second.png")
    if stage == "move":
        (root / "second.png").unlink()
    if stage == "database":
        db._get_conn().executescript(f"""
            CREATE TRIGGER fail_batch BEFORE INSERT ON meme_collections
            WHEN NEW.meme_id = {second}
            BEGIN SELECT RAISE(ABORT, 'fixture'); END;
        """)
    publish = Mock(side_effect=OSError("fixture"))
    monkeypatch.setattr(container, "build_manifest", publish)

    result = api.batch_add_to_collection([first, second], target)

    assert result["error"]["code"] == "operation_failed"
    assert (root / "first.png").read_bytes() == b"image"
    assert (root / "second.png").is_file() == (stage != "move")
    assert not (root / "parent").exists()
    for meme_id in (first, second):
        assert db.get_by_id(meme_id)["rel_path"] == ""
        assert db.meme_collection_ids(meme_id) == []
    assert publish.call_count == (1 if stage == "manifest" else 0)
    assert container.remote_mutations.generation == 0


def test_batch_add_to_collection_rejects_invalid_or_missing_target(bridge):
    _, _, _, api, _ = bridge
    for target in (0, -4, 9999):
        assert (
            api.batch_add_to_collection([], target)["error"]["code"]
            == "operation_failed"
        )
    assert (
        api.batch_add_to_collection([True], 1)["error"]["code"] == "contract_violation"
    )
    assert (
        api.batch_add_to_collection([1], True)["error"]["code"] == "contract_violation"
    )


def test_batch_add_to_collection_restores_filename_after_collision(bridge, monkeypatch):
    container, _, _, api, _ = bridge
    db = container.db
    root = container.assets.cache_dir
    target = db.create_collection("target")
    existing = _add(container, "same.png", "target")
    db.add_to_collection(existing, target)
    incoming = _add(container, "same.png")
    (root / "same.png").write_bytes(b"incoming")
    monkeypatch.setattr(container, "build_manifest", Mock(side_effect=OSError))

    assert (
        api.batch_add_to_collection([incoming], target)["error"]["code"]
        == "operation_failed"
    )
    assert db.get_by_id(incoming)["filename"] == "same.png"
    assert db.meme_collection_ids(incoming) == []
    assert (root / "same.png").read_bytes() == b"incoming"
    assert list((root / "target").iterdir()) == [root / "target/same.png"]
    assert (root / "target/same.png").read_bytes() == b"image"


@pytest.mark.parametrize("collision", [False, True])
def test_batch_add_keeps_original_link_when_source_reoccupied(
    bridge, monkeypatch, collision
):
    # 下一张失败前模拟外部同步占用旧路径，不能覆盖它或把它当作原图。
    container, _, _, api, _ = bridge
    db = container.db
    root = container.assets.cache_dir
    target = db.create_collection("target")
    if collision:
        _add(container, "first.png", "target")
    first = _add(container, "first.png")
    second = _add(container, "second.png")
    (root / "first.png").write_bytes(b"original")
    replace = os.replace

    def fail_second(source, destination):
        # 文件系统事件发生在同一批的两次移动之间。
        if source == root / "second.png":
            (root / "first.png").write_bytes(b"external")
            raise OSError("fixture")
        replace(source, destination)

    monkeypatch.setattr(os, "replace", fail_second)
    assert not api.batch_add_to_collection([first, second], target)["ok"]
    row = db.get_by_id(first)
    assert row["rel_path"] == "target"
    assert (root / "target" / row["filename"]).read_bytes() == b"original"
    assert (root / "first.png").read_bytes() == b"external"
    if collision:
        assert (root / "target/first.png").read_bytes() == b"image"


@pytest.mark.parametrize("already_grouped", [False, True])
def test_batch_add_to_collection_query_count_and_progress(bridge, already_grouped):
    # 同时约束两条常见路径的 SQLite 往返和实际搬图进度。
    container, _, _, _, _ = bridge
    db = container.db
    target = db.create_collection("target")
    source = db.create_collection("source") if already_grouped else None
    ids = [
        _add(container, f"image-{index}.png", "source" if already_grouped else "")
        for index in range(420)
    ]
    if source is not None:
        assert db.add_memes_to_collection(ids, source) == len(ids)

    statements = Counter()
    progress = Mock()
    conn = db._get_conn()
    conn.set_trace_callback(lambda sql: statements.update([sql.lstrip().split()[0]]))
    try:
        assert (
            container.catalog.batch_add_to_collection(ids, target, progress=progress)
            == 420
        )
    finally:
        conn.set_trace_callback(None)

    assert statements["SELECT"] <= 15, statements
    assert statements["COMMIT"] == (1 if already_grouped else 15), statements
    total = 0 if already_grouped else 420
    expected = [("moving", 0, total)]
    if total:
        expected.extend(("moving", done, total) for done in range(32, total, 32))
        expected.append(("moving", total, total))
    expected.extend([("saving", 0, 0), ("manifest", 0, 0)])
    assert [call.args for call in progress.call_args_list] == expected


def test_batch_add_restores_committed_and_uncommitted_file_batches(bridge, monkeypatch):
    # 第二批路径事务失败，第一批已提交，第二批已移动的文件都必须归位。
    container, _, _, _, _ = bridge
    db = container.db
    root = container.assets.cache_dir
    target = db.create_collection("target")
    ids = [_add(container, f"image-{index}.png") for index in range(34)]
    # 旧库记录的路径可能失效，回滚应恢复实际找到的文件位置。
    (root / "fallback").mkdir()
    (root / "image-0.png").rename(root / "fallback/image-0.png")
    db._get_conn().executescript(f"""
        CREATE TRIGGER fail_second_path_batch BEFORE UPDATE OF rel_path ON memes
        WHEN NEW.id = {ids[-1]} AND NEW.rel_path = 'target'
        BEGIN SELECT RAISE(ABORT, 'fixture'); END;
    """)
    progress = Mock()
    publish = Mock()
    monkeypatch.setattr(container, "build_manifest", publish)

    assert (
        container.catalog.batch_add_to_collection(ids, target, progress=progress)
        is False
    )

    assert [call.args for call in progress.call_args_list] == [
        ("moving", 0, 34),
        ("moving", 32, 34),
        ("rollback", 0, 0),
    ]
    assert (root / "fallback/image-0.png").is_file()
    assert not (root / "image-0.png").exists()
    assert not (root / "target").exists()
    assert all((root / f"image-{index}.png").is_file() for index in range(1, 34))
    assert all(row["rel_path"] == "" for row in db.get_by_ids(ids).values())
    assert not db.search(collection_id=target)
    assert container.remote_mutations.generation == 0
    publish.assert_not_called()


def _membership_rows(db):
    # 直接核对来源位及手排，包含图库查询不会返回的空分组状态。
    return [
        tuple(row)
        for row in db._get_conn().execute(
            "SELECT meme_id, collection_id, sort_order, source_mask "
            "FROM meme_collections ORDER BY meme_id, collection_id"
        )
    ]


@pytest.mark.parametrize("upward", [False, True])
def test_batch_move_direct_members_across_parent_and_child(bridge, monkeypatch, upward):
    container, _, _, _, _ = bridge
    db = container.db
    root = container.assets.cache_dir
    parent = db.create_collection("parent")
    child = db.create_collection("child", parent)
    other = db.create_collection("other")
    source, target = (child, parent) if upward else (parent, child)
    source_rel, target_rel = (
        ("parent/child", "parent") if upward else ("parent", "parent/child")
    )
    physical = _add(container, "physical.png", source_rel)
    linked = _add(container, "linked.png", "other")
    target_only = _add(container, "target-only.png", target_rel)
    for mid, cid in (
        (physical, source),
        (physical, target),
        (physical, other),
        (linked, other),
        (linked, source),
        (target_only, target),
    ):
        db.add_to_collection(mid, cid)
    db.reorder_collection_members(target, [target_only, physical])
    publish = Mock(wraps=container.build_manifest)
    monkeypatch.setattr(container, "build_manifest", publish)

    assert container.catalog.batch_move_to_collection([physical], source, source) == 0
    publish.assert_not_called()
    assert (
        container.catalog.batch_move_to_collection(
            [physical, target_only, linked, physical, 9999], source, target
        )
        == 2
    )
    assert _membership_rows(db) == sorted(
        [
            (physical, target, 1, 3),
            (physical, other, 0, 2),
            (linked, other, 1, 1),
            (linked, target, 2, 2),
            (target_only, target, 0, 1),
        ]
    )
    assert list(root.rglob("physical.png")) == [root / target_rel / "physical.png"]
    assert list(root.rglob("linked.png")) == [root / "other/linked.png"]
    assert source in {row[0] for row in db.get_collections()}
    publish.assert_called_once_with(prune_empty=False)

    # 下一轮目录重建应维护目标的磁盘位，原来源和仅引用组不得复活。
    container.folders.rebuild()
    assert set(db.meme_collection_ids(physical)) == {target, other}
    assert set(db.meme_collection_ids(linked)) == {target, other}


@pytest.mark.parametrize("to_parent", [False, True])
def test_batch_move_resolves_parent_view_mixed_members(bridge, to_parent):
    container, _, _, _, _ = bridge
    db = container.db
    parent = db.create_collection("parent")
    child = db.create_collection("child", parent)
    sibling = db.create_collection("sibling", parent)
    other = db.create_collection("other")
    target = parent if to_parent else db.create_collection("target")
    target_rel = "parent" if to_parent else "target"
    direct = _add(container, "direct.png", "parent/child")
    descendant = _add(container, "descendant.png", "parent/child")
    linked = _add(container, "linked.png", "other")
    ambiguous = _add(container, "ambiguous.png", "other")
    outside = _add(container, "outside.png", "other")
    for mid, group_ids in (
        (direct, [parent, child]),
        (descendant, [child, sibling, other]),
        (linked, [child, other]),
        (ambiguous, [child, sibling, other]),
        (outside, [other]),
    ):
        for cid in group_ids:
            db.add_to_collection(mid, cid)

    assert container.catalog.batch_move_to_collection(
        [direct, descendant, linked, ambiguous, outside], parent, target
    ) == (3 if to_parent else 4)
    assert db.get_by_id(direct)["rel_path"] == "parent/child"
    assert set(db.meme_collection_ids(direct)) == {child, target}
    assert db.get_by_id(descendant)["rel_path"] == target_rel
    assert set(db.meme_collection_ids(descendant)) == {sibling, other, target}
    assert db.get_by_id(linked)["rel_path"] == "other"
    assert set(db.meme_collection_ids(linked)) == {other, target}
    assert db.get_by_id(ambiguous)["rel_path"] == "other"
    assert set(db.meme_collection_ids(ambiguous)) == {child, sibling, other, target}
    assert db.meme_collection_ids(outside) == [other]


def test_batch_move_resolves_automatic_sources_per_image(bridge):
    container, _, _, _, _ = bridge
    db = container.db
    root = container.assets.cache_dir
    source = db.create_collection("source")
    other = db.create_collection("other")
    target = db.create_collection("target")
    physical = _add(container, "physical.png", "source")
    target_physical = _add(container, "target-physical.png", "target")
    single = _add(container, "single.png")
    shared = _add(container, "shared.png")
    ambiguous_existing = _add(container, "ambiguous-existing.png")
    ungrouped = _add(container, "ungrouped.png")
    for mid, group_ids in (
        (physical, [source, other]),
        (target_physical, [target, source]),
        (single, [other]),
        (shared, [source, other]),
        (ambiguous_existing, [source, target]),
    ):
        for cid in group_ids:
            db.add_to_collection(mid, cid)

    assert (
        container.catalog.batch_move_to_collection(
            [physical, target_physical, single, shared, ambiguous_existing, ungrouped],
            0,
            target,
        )
        == 4
    )
    assert (root / "target/physical.png").is_file()
    assert (root / "target/ungrouped.png").is_file()
    assert (root / "single.png").is_file()
    assert (root / "shared.png").is_file()
    assert set(db.meme_collection_ids(physical)) == {target, other}
    assert set(db.meme_collection_ids(target_physical)) == {target, source}
    assert db.meme_collection_ids(single) == [target]
    assert set(db.meme_collection_ids(shared)) == {source, other, target}
    assert set(db.meme_collection_ids(ambiguous_existing)) == {source, target}
    assert db.meme_collection_ids(ungrouped) == [target]


@pytest.mark.parametrize("stage", ["move", "database", "manifest"])
def test_batch_move_restores_paths_order_and_source_masks(bridge, monkeypatch, stage):
    container, _, _, _, _ = bridge
    db = container.db
    root = container.assets.cache_dir
    source = db.create_collection("source")
    target = db.create_collection("target")
    collision = _add(container, "same.png", "target")
    existing = _add(container, "same.png", "source")
    new = _add(container, "new.png", "source")
    for mid, cid in (
        (collision, target),
        (existing, target),
        (existing, source),
        (new, source),
    ):
        db.add_to_collection(mid, cid)
    db.reorder_collection_members(source, [new, existing])
    db.reorder_collection_members(target, [existing, collision])
    db._get_conn().execute(
        "UPDATE memes SET updated_at='2025-09-08 01:02:03' WHERE id=?", (existing,)
    )
    db._get_conn().commit()
    before = _membership_rows(db)
    (root / "source/same.png").write_bytes(b"original")
    if stage == "move":
        (root / "source/new.png").unlink()
    if stage == "database":
        db._get_conn().executescript(f"""
            CREATE TRIGGER fail_move_batch BEFORE INSERT ON meme_collections
            WHEN NEW.meme_id = {new}
            BEGIN SELECT RAISE(ABORT, 'fixture'); END;
        """)
    publish = Mock(side_effect=OSError("fixture"))
    progress = Mock()
    monkeypatch.setattr(container, "build_manifest", publish)

    assert (
        container.catalog.batch_move_to_collection(
            [existing, new], source, target, progress=progress
        )
        is False
    )
    assert _membership_rows(db) == before
    assert db.get_by_id(existing)["filename"] == "same.png"
    assert db.get_by_id(existing)["rel_path"] == "source"
    assert db.get_by_id(existing)["updated_at"] == "2025-09-08 01:02:03"
    assert db.get_by_id(new)["rel_path"] == "source"
    assert (root / "source/same.png").read_bytes() == b"original"
    assert (root / "source/new.png").is_file() == (stage != "move")
    assert list((root / "target").iterdir()) == [root / "target/same.png"]
    assert (root / "target/same.png").read_bytes() == b"image"
    assert progress.call_args.args == ("rollback", 0, 0)
    assert publish.call_count == int(stage == "manifest")
    assert container.remote_mutations.generation == 0


@pytest.mark.parametrize(
    "physical,conflicts,commits", [(False, 0, 1), (True, 0, 15), (True, 40, 54)]
)
def test_batch_move_query_count_and_progress(bridge, physical, conflicts, commits):
    container, _, _, _, _ = bridge
    db = container.db
    source = db.create_collection("source")
    target = db.create_collection("target")
    directory = "source" if physical else ""
    ids = [_add(container, f"image-{index}.png", directory) for index in range(420)]
    assert db.add_memes_to_collection(ids, source) == len(ids)
    if conflicts:
        collisions = [
            _add(container, f"image-{index}.png", "target")
            for index in range(conflicts)
        ]
        assert db.add_memes_to_collection(collisions, target) == len(collisions)

    statements = Counter()
    progress = Mock()
    conn = db._get_conn()
    conn.set_trace_callback(lambda sql: statements.update([sql.lstrip().split()[0]]))
    try:
        assert (
            container.catalog.batch_move_to_collection(
                ids, source, target, progress=progress
            )
            == 420
        )
    finally:
        conn.set_trace_callback(None)

    assert statements["SELECT"] <= 15, statements
    # 重名时立刻登记新文件名，其余图片仍按每 32 张批量提交路径。
    assert statements["COMMIT"] == commits, statements
    total = 420 if physical else 0
    expected = [("moving", 0, total)]
    if total:
        expected.extend(("moving", done, total) for done in range(32, total, 32))
        expected.append(("moving", total, total))
    expected.extend([("saving", 0, 0), ("manifest", 0, 0)])
    assert [call.args for call in progress.call_args_list] == expected


def test_rescan_moves_only_confirmed_duplicates_and_oversized_images(bridge):
    # 启动、监听和手动重扫复用同一条管线，隔离目录不能被下一轮扫回。
    container, owner, _, api, _ = bridge
    owner.rescan_cache = lambda: WebUI.rescan_cache(owner)
    root = container.assets.cache_dir
    root.mkdir(exist_ok=True)
    Image.new("RGB", (3, 2)).save(root / "original.png")
    assert api.rescan_cache()["data"] is True
    original = next(root.glob("*.png"))
    data = original.read_bytes()
    folder = root / "pets"
    folder.mkdir()
    (folder / "copy.png").write_bytes(data)
    Image.new("RGB", (2561, 2)).save(folder / "large.png")
    large = (folder / "large.png").read_bytes()
    (folder / "broken.png").write_bytes(b"broken")
    added, summary = container.folders.scan_and_rebuild()
    assert added == 0 and summary["duplicates"] == summary["oversized"] == 1
    quarantine = container.assets.data_dir / "scan-quarantine"
    assert (quarantine / "duplicates/pets/copy.png").read_bytes() == data
    assert (quarantine / "oversized/pets/large.png").read_bytes() == large
    assert [p.name for p in folder.iterdir()] == ["broken.png"]
    assert original.read_bytes() == data
    assert api.rescan_cache()["data"] is True
    assert len(list(quarantine.rglob("*.png"))) == 2
    assert container.db.count() == 1


def test_delete_preview_and_confirm_use_physical_count(bridge):
    # 经过真实契约验证预览、过期拒绝、子目录删除和缓存失效。
    container, owner, _, api, _ = bridge
    group = container.db.create_collection("pets")
    item = _add(container, "registered.png", "pets")
    folder = container.assets.cache_dir / "pets"
    owner._file_cache[("pets", "registered.png")] = folder / "registered.png"
    image = Image.new("RGB", (2, 2))
    image.save(folder / "registered.png")
    initial = api.preview_collection_delete(group, "pets")["data"]
    (folder / "sub").mkdir()
    image.save(folder / "sub/copy.png")
    stale = api.confirm_collection_delete(group, "pets", initial["token"], False)
    assert not stale["data"]["ok"] and "变化" in stale["data"]["error"]
    preview = api.preview_collection_delete(group, "pets")["data"]
    assert preview["has_children"] and preview["total"] == 2
    assert preview["unregistered"] == 1
    assert api.confirm_collection_delete(group, "pets", preview["token"], False)[
        "data"
    ]["ok"]
    assert not folder.exists() and not owner._file_cache
    assert container.db.get_by_id(item) is None


def test_delete_tree_uses_exact_directory_and_removes_nested_media(bridge):
    # 文件归属按目录判断，覆盖未建立成员关联、同名前缀和空子目录。
    container, _, _, api, _ = bridge
    db = container.db
    root = container.assets.cache_dir
    top = db.create_collection("猫_%")
    child = db.create_collection("小猫", top)
    first = _add(container, "one.png", "猫_%")
    second = _add(container, "two.png", "猫_%/小猫")
    other = _add(container, "two.png", "猫_%副本")
    (root / "猫_%/空目录").mkdir()
    db.add_to_collection(first, top)
    db.toggle_favorite(second)
    assert api.delete_collection_tree(top, "猫_%副本")["status"] == "error"
    assert api.delete_collection_tree(-4, "")["status"] == "error"
    assert api.delete_collection_tree(top, "猫_%")["data"] is True
    assert not (root / "猫_%").exists()
    assert (root / "猫_%副本/two.png").is_file()
    assert set(db.get_by_ids([first, second, other])) == {other}
    assert not {top, child}.intersection(row[0] for row in db.get_collections())


@pytest.mark.parametrize("failure", ["foreign_file", "database"])
def test_delete_tree_rolls_back_directories_and_files(bridge, monkeypatch, failure):
    # 子目录已移除后失败，空目录和表情一起恢复。
    container, _, _, api, _ = bridge
    db = container.db
    group = db.create_collection("pets")
    item = _add(container, "dog.png", "pets/dogs")
    folder = container.assets.cache_dir / "pets"
    (folder / "empty").mkdir()
    if failure == "foreign_file":
        (folder / "notes.txt").write_text("keep", encoding="utf-8")
    else:
        monkeypatch.setattr(db, "delete_collection_tree", Mock(side_effect=OSError))
    assert api.delete_collection_tree(group, "pets")["status"] == "error"
    assert (folder / "dogs/dog.png").read_bytes() == b"image"
    assert (folder / "empty").is_dir()
    assert db.get_by_id(item)["rel_path"] == "pets/dogs"
    if failure == "foreign_file":
        assert (folder / "notes.txt").read_text(encoding="utf-8") == "keep"


def test_delete_empty_tree(bridge):
    # 没有媒体记录也应删除目录和分组。
    container, _, _, api, _ = bridge
    group = container.db.create_collection("empty")
    folder = container.assets.cache_dir / "empty"
    folder.mkdir(parents=True)
    assert api.delete_collection_tree(group, "empty")["data"] is True
    assert not folder.exists()


def test_gallery_pages_project_favorites_in_the_sql_query(bridge):
    container, _, _, api, _ = bridge
    conn = container.db._get_conn()
    with container.db.write_unit() as write:
        write.executemany(
            "INSERT INTO memes (filename, sort_order) VALUES (?, ?)",
            [(f"{i}.png", i) for i in range(2_000)],
        )
    first, second = 1001, 1002
    assert api.toggle_favorite(first)["data"] is True
    container.db.record_use(first)
    container.db.record_use(second)
    statements = []
    conn.set_trace_callback(statements.append)
    try:
        page = api.search_memes(offset=1_000)["data"]
        recent = api.search_memes(collection_id=-3)["data"]
    finally:
        conn.set_trace_callback(None)
    assert len(statements) == 2
    assert len(page) == 200
    assert [(row["id"], row["favorited"]) for row in page[:2]] == [
        (first, True),
        (second, False),
    ]
    assert {row["id"]: row["favorited"] for row in recent} == {
        first: True,
        second: False,
    }
    plan = conn.execute(f"EXPLAIN QUERY PLAN {statements[0]}")
    assert any("idx_memes_page" in row[3] for row in plan)


def test_delete_rechecks_new_membership_before_staging(bridge):
    # 确认期间新增引用，旧路径列表不得授权删除原图。
    container, _, _, api, _ = bridge
    mid = _add(container, "shared.png", "left")
    paths = api.get_meme_collection_paths([mid])["data"]
    container.db.add_to_collection(mid, container.db.create_collection("new"))
    rejected = api.delete_memes_confirmed([mid], paths)
    assert rejected.get("data") == {
        "ok": False,
        "deleted": 0,
        "changed": True,
    }, rejected
    assert container.db.get_by_id(mid)
    assert (container.assets.cache_dir / "left/shared.png").exists()
    latest = api.get_meme_collection_paths([mid])["data"]
    result = api.delete_memes_confirmed([mid], latest)
    assert result.get("data") == {"ok": True, "deleted": 1}, result


def test_bridge_batch_delete_scans_thumbnails_once_and_forgets_exact_path(
    bridge, monkeypatch
):
    container, owner, _, api, _ = bridge
    first = _add(container, "shared.png", "left")
    second = _add(container, "second.png", "left")
    other = _add(container, "shared.png", "right")
    directory = container.config.thumbnail_dir
    for name in (f"{first}_50.png", f"{second}_150.png", f"{other}_50.png", "keep.png"):
        (directory / name).write_bytes(b"thumb")
    owner._file_cache = {
        ("left", "shared.png"): "left path",
        ("right", "shared.png"): "right path",
    }
    scans = []
    real_scandir = os.scandir

    def count_scans(path):
        if path == directory:
            scans.append(path)
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", count_scans)
    assert api.delete_memes([first, first, second])["data"] == {
        "ok": True,
        "deleted": 2,
    }
    assert scans == [directory]
    assert {path.name for path in directory.iterdir()} == {
        f"{other}_50.png",
        "keep.png",
    }
    assert owner._file_cache == {("right", "shared.png"): "right path"}
    assert (container.assets.cache_dir / "right/shared.png").exists()


def test_batch_delete_recovers_committed_rows_after_manifest_failure(
    bridge, monkeypatch
):
    from ohmymeme.adapters.filesystem.manifest_store import ManifestFiles

    container, owner, _, api, _ = bridge
    deleted = _add(container, "delete.png", "nested")
    remaining = _add(container, "keep.png")
    thumb = container.config.thumbnail_dir / f"{deleted}_150.png"
    thumb.write_bytes(b"thumb")
    owner._file_cache[("nested", "delete.png")] = "cached"
    original_publish = ManifestFiles.publish

    def fail_publish(*_args):
        raise OSError("synthetic manifest failure")

    monkeypatch.setattr(ManifestFiles, "publish", fail_publish)
    assert api.delete_memes([deleted])["ok"] is False
    assert container.db.get_by_id(deleted) is None
    journal = container.assets.data_dir / ".ohmymeme-delete-recovery.json"
    assert journal.exists()
    assert thumb.exists()

    monkeypatch.setattr(ManifestFiles, "publish", original_publish)
    assert api.delete_memes([deleted])["data"] == {"ok": True, "deleted": 0}
    assert not journal.exists()
    assert not thumb.exists()
    assert owner._file_cache == {}
    assert container.db.get_by_id(remaining) is not None


def test_favorite_bridge_distinguishes_busy_from_unfavorite(bridge):
    container, _, _, api, _ = bridge
    meme_id = _add(container, "favorite.png")
    assert api.toggle_favorite(meme_id)["data"] is True
    with container.remote_mutations.mutation("test.busy"):
        assert api.toggle_favorite(meme_id)["ok"] is False
    assert container.db.is_favorite(meme_id)
    assert api.toggle_favorite(meme_id)["data"] is False
    assert not container.db.is_favorite(meme_id)


def test_gallery_webp_uses_directory_identity_and_invalidates(
    bridge, tmp_path, monkeypatch
):
    container, _, _, api, _ = bridge
    frames = [Image.new("RGB", (2, 2), color) for color in ("red", "blue")]

    def write_webp(path, animate):
        path.parent.mkdir(parents=True, exist_ok=True)
        if animate:
            frames[0].save(path, save_all=True, append_images=frames[1:], duration=100)
        else:
            frames[0].save(path)

    root = container.assets.cache_dir
    locations = [("left", "same.webp"), ("right", "same.webp"), ("", "missing.webp")]
    left, right, missing = [
        container.db.add_meme(
            name, file_hash=directory or "missing", rel_path=directory
        )
        for directory, name in locations
    ]
    write_webp(root / "left/same.webp", animate=True)
    write_webp(root / "right/same.webp", animate=False)
    (root / "missing.webp").write_bytes(b"RIFF")
    opened = []
    real_open = type(root).open

    def count_reads(path, mode="r", *args, **kwargs):
        if path.suffix == ".webp" and mode == "rb":
            opened.append(path)
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(type(root), "open", count_reads)

    def animations():
        return {row["id"]: row["is_animated"] for row in api.search_memes()["data"]}

    assert animations() == {left: True, right: False, missing: False}
    assert animations() == {left: True, right: False, missing: False}
    assert len(opened) == 4
    write_webp(root / "missing.webp", animate=True)
    write_webp(root / "right/replacement.webp", animate=True)
    os.replace(root / "right/replacement.webp", root / "right/same.webp")
    assert animations() == {left: True, right: True, missing: True}

    new = tmp_path / "new-root"
    write_webp(new / "left/same.webp", animate=False)
    container.config.set("cache_dir", str(new))
    with container.remote_mutations.mutation("test.rebind") as lease:
        container.rebind_storage(lease)
    assert animations() == {left: False, right: False, missing: False}


def test_bridge_when_library_mutations_run_then_only_library_service_owns_persistence(
    bridge, tmp_path
):
    # 图库操作经真实 LibraryService，选择器及导入能力为受控替身。
    container, owner, catalog, api, _ = bridge
    first, second, third, recent = (_add(container, f"{n}.png") for n in range(4))
    folder = tmp_path / "memes"
    folder.mkdir()
    (folder / "one.png").write_bytes(b"image")
    owner._pywebview.file_dialog.return_value = (str(folder),)
    catalog.add_imported_to_collection.return_value = 17
    catalog.get_collection_members.return_value = [{"id": 1}]
    catalog.set_collection_members.return_value = True

    assert api.set_meme_tags(first, ["tag"])["data"] is True
    assert api.get_meme_tags(first)["data"] == ["tag"]
    assert api.rename_meme(first, "renamed")["data"] is True
    assert api.delete_meme(first)["data"] is True
    assert api.delete_memes([second, second, third])["data"] == {
        "ok": True,
        "deleted": 2,
    }
    assert api.import_folder(True)["data"] == {
        "ok": True,
        "imported": 2,
        "rejected": 1,
        "collection_id": 17,
        "collection_name": "memes",
    }
    assert api.record_meme_use(recent)["data"] is True
    assert api.remove_from_recent(recent)["data"] is True
    assert api.clear_recent()["data"] is True
    assert api.get_collection_members(17)["data"] == [{"id": 1}]
    assert api.set_collection_members(17, [recent])["data"] is True
    assert catalog.delete_memes.call_args_list[0].args == ([first],)
    assert catalog.delete_memes.call_args_list[0].kwargs["lease"] is not None
    assert catalog.delete_memes.call_args_list[1].args == ([second, third],)
    catalog.add_imported_to_collection.assert_called_once_with("memes", [4, 5])
    owner._do_import.assert_called_once_with([str(folder / "one.png")], ["one"])
    assert all(container.db.get_by_id(mid) is None for mid in (first, second, third))


def test_bridge_when_library_contract_is_inspected_then_public_signatures_stay_frozen():
    # Bridge 对外签名不因控制器拆分而变化。
    methods = (
        "get_meme_tags",
        "set_meme_tags",
        "rename_meme",
        "delete_meme",
        "delete_memes",
        "get_collection_members",
        "set_collection_members",
        "record_meme_use",
        "remove_from_recent",
        "clear_recent",
        "import_folder",
    )
    signatures = {
        name: str(inspect.signature(getattr(JsApi, name))) for name in methods
    }
    assert signatures == {
        "get_meme_tags": "(self, meme_id)",
        "set_meme_tags": "(self, meme_id, tags)",
        "rename_meme": "(self, meme_id: int, new_name: str) -> bool",
        "delete_meme": "(self, meme_id: int) -> bool",
        "delete_memes": "(self, meme_ids: list) -> dict",
        "get_collection_members": "(self, collection_id: int) -> list",
        "set_collection_members": "(self, collection_id: int, meme_ids: list) -> bool",
        "record_meme_use": "(self, meme_id: int) -> bool",
        "remove_from_recent": "(self, meme_id: int) -> bool",
        "clear_recent": "(self) -> bool",
        "import_folder": "(self, make_collection=True) -> dict",
    }


def test_bridge_rename_and_delete_each_project_once(
    bridge,
):
    # 重命名和删除各发布一次 manifest，恢复路径不重复发布。
    container, _, _, api, _ = bridge
    meme_id = _add(container, "one.png")
    project = Mock(wraps=container.build_manifest)
    container.build_manifest = project
    container.catalog._build_manifest = project
    api = JsApi(api._webui, api._catalog, container.settings)
    assert api.rename_meme(meme_id, "renamed")["data"] is True
    assert api.delete_meme(meme_id)["data"] is True
    assert container.db.get_by_id(meme_id) is None
    assert project.call_count == 2


@pytest.mark.parametrize("cls", [JsApi, SettingsApi, WebUI])
def test_bridge_sources_do_not_bypass_library_service(cls):
    # 窗口和 facade 不直接访问数据库或调用 manifest 构建。
    source = inspect.getsource(cls)
    assert not any(
        marker in source
        for marker in (
            "self._db",
            "self._webui._db",
            "self._container.build_manifest",
            "self._webui._container.build_manifest",
        )
    )


def test_settings_delete_all_uses_library_and_projects_once(
    bridge,
):
    # 清空操作经图库服务且仅发布一次 manifest。
    container, _, catalog, _, api = bridge
    meme_id = _add(container, "meme.png")
    project = Mock(wraps=container.build_manifest)
    container.build_manifest = project
    api = SettingsApi(api._webui, container.settings)
    assert api.delete_all_local()["data"] == {"ok": True}
    catalog.delete_all_metadata.assert_called_once()
    assert container.db.get_by_id(meme_id) is None
    assert not (container.config.cache_dir / "meme.png").exists()
    assert project.call_count == 1


def test_bridge_when_original_file_removal_fails_then_metadata_delete_is_skipped(
    bridge, monkeypatch
):
    # journal 换出原图失败时不得删除 DB 行。
    container, _, _, api, _ = bridge
    meme_id = _add(container, "one.png")
    target = container.config.cache_dir / "one.png"
    replace = os.replace

    def deny(source, destination):
        if os.fspath(source) == os.fspath(target):
            raise PermissionError("file locked")
        return replace(source, destination)

    monkeypatch.setattr(os, "replace", deny)
    assert api.delete_meme(meme_id)["status"] == "error"
    assert container.db.get_by_id(meme_id) is not None
    assert target.is_file()


def test_settings_bridge_when_delete_all_runs_then_nested_files_go_before_metadata(
    bridge,
):
    # 根目录和嵌套目录均完成文件换出及元数据删除。
    container, _, _, _, api = bridge
    first = _add(container, "one.png", "group")
    second = _add(container, "two.png")
    assert api.delete_all_local()["data"] == {"ok": True}
    assert container.db.get_by_id(first) is None
    assert container.db.get_by_id(second) is None
    assert not list(container.config.cache_dir.rglob("*.png"))


def test_settings_bridge_when_delete_all_cannot_remove_a_file_then_metadata_survives(
    bridge, monkeypatch
):
    # 文件换出失败时原图和数据库均保留。
    container, _, _, _, api = bridge
    meme_id = _add(container, "one.png", "group")
    target = container.config.cache_dir / "group" / "one.png"
    replace = os.replace

    def deny(source, destination):
        if os.fspath(source) == os.fspath(target):
            raise PermissionError("file locked")
        return replace(source, destination)

    monkeypatch.setattr(os, "replace", deny)
    assert api.delete_all_local()["status"] == "error"
    assert container.db.get_by_id(meme_id) is not None
    assert target.is_file()


def test_bridge_when_two_groups_share_a_filename_then_id_resolution_keeps_the_other(
    bridge,
):
    # 同 basename 的两条记录必须按 ID 解析和删除。
    container, _, _, api, _ = bridge
    left = _add(container, "same.png", "left")
    right = _add(container, "same.png", "right")
    left_result = api.get_meme_path(left)
    assert left_result["status"] == "success", left_result
    assert left_result["data"] == str(container.config.cache_dir / "left" / "same.png")
    assert api.get_meme_path(right)["data"] == str(
        container.config.cache_dir / "right" / "same.png"
    )
    assert api.delete_meme(right)["data"] is True
    assert (container.config.cache_dir / "left" / "same.png").is_file()
    assert not (container.config.cache_dir / "right" / "same.png").exists()
    assert container.db.get_by_id(left) is not None
    assert container.db.get_by_id(right) is None
