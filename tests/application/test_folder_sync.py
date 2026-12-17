# pyright: basic

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.adapters.filesystem.folder_moves import FolderMover
from ohmymeme.application.library import folder_convergence
from ohmymeme.application.library.folders import FolderRebuilder as _FolderRebuilder, FolderSyncService as _FolderSyncService
from ohmymeme.adapters.filesystem.folder_scan import FolderScanner
from ohmymeme.adapters.sqlite.folders import FolderPersistence
from ohmymeme.adapters.config_store import Config
from ohmymeme.adapters.sqlite.store import MemeDB


def converge_duplicate_names(cache_dir, db):
    return folder_convergence.converge_duplicate_names(db, FolderMover(cache_dir, db))


def FolderSyncService(config, db, *args, **kwargs):
    kwargs.setdefault("converge_names", lambda root: converge_duplicate_names(root, db))
    kwargs.setdefault("mutation_coordinator", SimpleNamespace(mutation=lambda _name: nullcontext(None)))
    return _FolderSyncService(config, FolderPersistence(db), FolderScanner(), *args, **kwargs)


def FolderRebuilder(cache_dir, db, *args):
    return _FolderRebuilder(cache_dir, FolderPersistence(db), FolderScanner(), *args)


def test_convergence_dependencies_required(tmp_path):
    config, _, db = _setup(tmp_path)
    try:
        with pytest.raises(RuntimeError, match="folder_mutation_coordinator_required"):
            _FolderSyncService(config, FolderPersistence(db), FolderScanner()).rebuild()
        with pytest.raises(RuntimeError, match="folder_convergence_required"):
            _FolderSyncService(
                config, FolderPersistence(db), FolderScanner(),
                mutation_coordinator=SimpleNamespace(mutation=lambda _name: nullcontext(None)),
            ).rebuild()
    finally:
        db.close()


def test_scanner_rejects_link_and_unsafe_directory(tmp_path, monkeypatch):
    # 模拟链接判定，避免依赖 Windows 创建符号链接的权限。
    from ohmymeme.adapters.filesystem import folder_scan

    (tmp_path / "link").mkdir()
    (tmp_path / ".unsafe").mkdir()
    (tmp_path / "good").mkdir()
    original = folder_scan.os.path.islink
    monkeypatch.setattr(
        folder_scan.os.path, "islink",
        lambda path: str(path).endswith("link") or original(path),
    )
    directories, _, skipped = FolderScanner().snapshot(tmp_path)
    assert directories == {"", "good"}
    assert skipped == 2


def test_cache_scan_excludes_root_delete_stage(tmp_path):
    staged = tmp_path / f".delete-{'a' * 32}.tmp" / "nested" / "staged.png"
    staged.parent.mkdir(parents=True)
    staged.touch()
    live = tmp_path / "live.png"
    live.touch()

    scanner = FolderScanner()
    assert scanner.snapshot(tmp_path) == ({""}, {("", live.name): str(live)}, 0)
    assert list(scanner.import_candidates(tmp_path)) == [(live, live.name, "")]


def test_persistence_translates_only_sqlite_errors():
    import sqlite3

    from ohmymeme.ports.library import FolderPersistenceError

    db = Mock()
    persistence = FolderPersistence(db)
    db.update_meme.side_effect = sqlite3.OperationalError("fixture")
    with pytest.raises(FolderPersistenceError):
        persistence.update_meme(1, rel_path="group")
    db.sync_disk_collection_members.side_effect = sqlite3.OperationalError("fixture")
    with pytest.raises(FolderPersistenceError):
        persistence.sync_disk_collection_members(1, [1])
    db.update_meme.side_effect = ValueError("unexpected")
    with pytest.raises(ValueError, match="unexpected"):
        persistence.update_meme(1, rel_path="group")


def test_rebuild_matches_unicode_identity_and_preserves_disk_spelling(tmp_path):
    _, cache_dir, db = _setup(tmp_path)
    directory = cache_dir / "STRASSE"
    directory.mkdir()
    (directory / "É.PNG").write_bytes(b"image")
    meme_id = db.add_meme("e\u0301.png", rel_path="Straße")
    group_id = db.create_collection("Straße")
    try:
        rebuilder = FolderRebuilder(cache_dir, db)
        rebuilder.run()
        meme = db.get_by_id(meme_id)
        assert (meme["filename"], meme["rel_path"]) == ("É.PNG", "STRASSE")
        assert db.meme_collection_ids(meme_id) == [group_id]
        assert db.get_collections()[0][1] == "Straße"
        rebuilder.run()
        assert db.meme_collection_ids(meme_id) == [group_id]
    finally:
        db.close()


def test_convergence_alone_publishes_once(tmp_path, monkeypatch):
    # 只有收敛阶段改变持久状态时，外层也必须统一发布一次。
    config, cache_dir, db = _setup(tmp_path)
    publish = Mock()
    names = {"renamed": 1, "skipped": 0}
    rebuilder = Mock()
    rebuilder.return_value.run.return_value = {"removed": 0}
    monkeypatch.setattr("ohmymeme.application.library.folders.FolderRebuilder", rebuilder)
    service = FolderSyncService(config, db, publish, converge_names=Mock(return_value=names))
    service.rebuild()
    publish.assert_called_once_with()
    assert rebuilder.call_args.args[0] == cache_dir
    assert not service._manifest_pending


def test_publish_failure_is_pending_without_further_changes(tmp_path, monkeypatch):
    # 第一次发布失败后，即使下轮各阶段都无变更也必须重试发布。
    config, _, db = _setup(tmp_path)
    publish = Mock(side_effect=[OSError("publish failed"), None])
    names = Mock(
            side_effect=[
                {"renamed": 1, "skipped": 0},
                {"renamed": 0, "skipped": 0},
                {"renamed": 0, "skipped": 0},
            ]
        )
    monkeypatch.setattr(_FolderRebuilder, "run", Mock(return_value={}))
    service = FolderSyncService(config, db, publish, converge_names=names)
    with pytest.raises(OSError, match="publish failed"):
        service.rebuild()
    assert service._manifest_pending
    assert service.rebuild() == {"manifest_published": 1}
    assert not service._manifest_pending
    assert publish.call_count == 2
    assert service.rebuild() == {}
    assert publish.call_count == 2


def test_scan_owns_one_raw_service_and_decoder(tmp_path, monkeypatch):
    # 应用层扫描固定一个 raw service，传入解码器并保留原路径过滤。
    config, cache_dir, db = _setup(tmp_path)
    (cache_dir / "group").mkdir()
    for name in ("one.png", "two.png", "pair.gif", "pair.webp", "skip.txt"):
        (cache_dir / "group" / name).write_bytes(b"fixture")
    (cache_dir / "thumbnails").mkdir()
    (cache_dir / "thumbnails" / "skip.png").write_bytes(b"fixture")
    service = Mock()
    service.register_existing_path.return_value = SimpleNamespace(imported_ids=(1,))
    factory = Mock(return_value=service)
    decode = Mock(return_value=b"original")
    publish = Mock()
    folders = FolderSyncService(
        config, db, publish, import_service_factory=factory, decode_stego=decode
    )
    monkeypatch.setattr(folders, "_rebuild", Mock(return_value={}))
    assert folders.scan_and_rebuild() == (3, {})
    factory.assert_called_once()
    decoder = factory.call_args.args[0]
    assert decoder(b"STG3") == b"original"
    decode.assert_called_once_with(b"STG3")
    paths = [
        call.args[0].path for call in service.register_existing_path.call_args_list
    ]
    assert {path.name for path in paths} == {"one.png", "two.png", "pair.webp"}
    assert all(path.parent == cache_dir / "group" for path in paths)
    publish.assert_called_once_with()


def test_scan_decoder_failure_retains_old_none_sentinel(tmp_path):
    # 旧扫描入口会把任意隐写解码错误转换为 None，而非放行载体。
    config, cache_dir, db = _setup(tmp_path)
    (cache_dir / "one.gif").write_bytes(b"fixture")
    factory = Mock()
    factory.return_value.register_existing_path.return_value = SimpleNamespace(
        imported_ids=()
    )
    folders = FolderSyncService(
        config,
        db,
        Mock(),
        import_service_factory=factory,
        decode_stego=Mock(side_effect=RuntimeError("bad stego")),
    )
    folders.scan_and_rebuild()
    assert factory.call_args.args[0](b"STG3") is None


def _setup(tmp_path):
    config = Config(tmp_path / "config.json", tmp_path / "data")
    cache_dir = config.cache_dir
    return config, cache_dir, MemeDB(config.db_path)


def _place(cache_dir, db, rel_path, filename, file_hash):
    # 在缓存目录落一个文件并登记对应元数据行
    directory = cache_dir / rel_path if rel_path else cache_dir
    directory.mkdir(parents=True, exist_ok=True)
    (directory / filename).write_bytes(filename.encode("utf-8"))
    return db.add_meme(filename, file_hash=file_hash, rel_path=rel_path)


def _groups(db):
    # 分组名 -> (id, parent_id)
    return {name: (cid, parent) for cid, name, parent, _ in db.get_collections()}


def _member_ids(db, collection_id):
    return sorted(
        row["id"] for row in db.search(collection_id=collection_id, limit=999)
    )


def test_rebuild_mirrors_deep_directories_as_derived_groups(tmp_path):
    # Given: nested cache directories deeper than the manual three-level limit
    _config, cache_dir, db = _setup(tmp_path)
    deep = _place(cache_dir, db, "a/b/c/d", "deep.png", "hash-deep")
    top = _place(cache_dir, db, "a", "top.png", "hash-top")
    root = _place(cache_dir, db, "", "root.png", "hash-root")

    # When: the rebuilder scans the tree
    summary = FolderRebuilder(cache_dir, db).run()

    # Then: every directory maps to a derived group with mirrored depth
    groups = _groups(db)
    assert set(groups) == {"a", "b", "c", "d"}
    assert groups["a"][1] is None
    assert groups["b"][1] == groups["a"][0]
    assert groups["c"][1] == groups["b"][0]
    assert groups["d"][1] == groups["c"][0]
    assert db.derived_collection_ids() == {cid for cid, _ in groups.values()}
    assert summary["created"] == 4
    # Then: members are only the files directly inside each directory
    assert _member_ids(db, groups["a"][0]) == [top]
    assert _member_ids(db, groups["b"][0]) == []
    assert _member_ids(db, groups["d"][0]) == [deep]
    # Then: root files stay ungrouped because the root directory has no group
    members = {mid for cid, _ in groups.values() for mid in _member_ids(db, cid)}
    assert root not in members
    assert db.get_by_id(root)["rel_path"] == ""


def test_external_move_updates_rel_path_membership_and_keeps_group(tmp_path):
    # Given: a registered file in "alpha" and an existing empty "beta" directory
    _config, cache_dir, db = _setup(tmp_path)
    meme = _place(cache_dir, db, "alpha", "one.png", "hash-one")
    (cache_dir / "beta").mkdir()
    FolderRebuilder(cache_dir, db).run()
    groups = _groups(db)

    # When: the user moves the file to "beta" outside the application
    (cache_dir / "alpha" / "one.png").replace(cache_dir / "beta" / "one.png")
    summary = FolderRebuilder(cache_dir, db).run()

    # Then: rel_path self-heals, membership follows, and the emptied group remains
    assert db.get_by_id(meme)["rel_path"] == "beta"
    assert summary["aligned"] == 1
    assert _member_ids(db, groups["alpha"][0]) == []
    assert _member_ids(db, groups["beta"][0]) == [meme]
    assert groups["alpha"][0] in db.derived_collection_ids()


def test_scan_preserves_shared_members_across_moves_and_restart(tmp_path):
    # 真实扫描管线中，空目录、已消失目录和根目录都可能有显式关系。
    from PIL import Image

    from ohmymeme.composition.container import Container

    container = Container(tmp_path)
    try:
        root = container.assets.cache_dir
        (root / "A").mkdir(parents=True)
        (root / "B").mkdir()
        (root / "shared").mkdir()
        Image.new("RGB", (2, 2), "red").save(root / "A" / "one.png")
        Image.new("RGB", (2, 2), "blue").save(root / "root.png")
        scan = container.folders.scan_and_rebuild
        assert scan()[0] == 2
        db = container.db
        groups = _groups(db)
        a, b, shared = (groups[name][0] for name in ("A", "B", "shared"))
        rows = {row["rel_path"]: row for row in db.search()}
        item, loose = rows["A"]["id"], rows[""]["id"]
        for group in (a, b, shared):
            db.add_to_collection(loose, group)
        db.add_to_collection(item, shared)
        (root / "shared").rmdir()
        assert scan() == (0, {})
        assert (root / rows[""]["filename"]).is_file()
        name = rows["A"]["filename"]
        (root / "A" / name).replace(root / "B" / name)
        (root / "A").rmdir()
        added, summary = scan()
        assert added == 0
        assert summary["members"] == summary["removed"] == summary["aligned"] == 1
        assert set(db.meme_collection_ids(item)) == {b, shared}
        assert db.get_by_id(item)["rel_path"] == "B"
    finally:
        container._delete_cleanup.shutdown()
        container.db.close()
        container.remote_mutations.close()

    container = Container(tmp_path)
    try:
        scan = container.folders.scan_and_rebuild
        assert scan() == (0, {})
        db = container.db
        assert set(db.meme_collection_ids(loose)) == {a, b, shared}
        assert set(db.meme_collection_ids(item)) == {b, shared}
        (root / "B" / name).replace(root / name)
        assert scan()[1]["removed"] == 1
        assert db.meme_collection_ids(item) == [shared]
        assert db.get_by_id(item)["rel_path"] == ""
        assert scan() == (0, {})
    finally:
        container._delete_cleanup.shutdown()
        container.db.close()
        container.remote_mutations.close()


def test_sidebar_copy_then_move_keeps_one_original_after_restart(tmp_path):
    # 复制后再把原组移动到已有目标，重启重扫仍保留其他组且不复活原组成员。
    from PIL import Image

    from ohmymeme.composition.container import Container

    container = Container(tmp_path)
    try:
        root = container.assets.cache_dir
        for name in ("source", "target", "other"):
            (root / name).mkdir(parents=True)
        Image.new("RGB", (2, 2), "red").save(root / "source" / "one.png")
        assert container.folders.scan_and_rebuild()[0] == 1
        db = container.db
        groups = _groups(db)
        source, target, other = (
            groups[key][0] for key in ("source", "target", "other")
        )
        item = db.search()[0]["id"]
        for group in (target, other):
            assert container.catalog.batch_add_to_collection([item], group) == 1
        assert db.get_by_id(item)["rel_path"] == "source"
        assert container.catalog.batch_move_to_collection([item], source, target) == 1
    finally:
        container._delete_cleanup.shutdown()
        container.db.close()
        container.remote_mutations.close()

    container = Container(tmp_path)
    try:
        assert container.folders.scan_and_rebuild()[0] == 0
        db = container.db
        assert _groups(db)["source"][0] == source
        assert set(db.meme_collection_ids(item)) == {target, other}
        row = db.get_by_id(item)
        assert row["rel_path"] == "target"
        assert list(root.rglob("*.png")) == [root / "target" / row["filename"]]
    finally:
        container._delete_cleanup.shutdown()
        container.db.close()
        container.remote_mutations.close()


def test_scan_keeps_independent_group_order_when_members_change(tmp_path):
    # 两组共享原图并采用不同手排，移除中间成员时保留剩余排序值。
    config, root, db = _setup(tmp_path)
    try:
        one, two, three = [
            _place(root, db, "A", f"{n}.png", f"hash-{n}") for n in range(3)
        ]
        (root / "B").mkdir()
        service = FolderSyncService(config, db)
        service.rebuild()
        groups = _groups(db)
        a, b = groups["A"][0], groups["B"][0]
        db.set_collection_members(a, [three, two, one])
        db.set_collection_members(b, [one, three])
        (root / "A" / "1.png").replace(root / "B" / "1.png")
        assert service.rebuild() == {"aligned": 1, "members": 1, "removed": 1}
        assert service.rebuild() == {}
        rows = db._get_conn().execute(
            "SELECT collection_id, meme_id, sort_order, source_mask "
            "FROM meme_collections"
        )
        assert {tuple(row) for row in rows} == {
            (a, three, 0, 1),
            (a, one, 2, 1),
            (b, one, 0, 2),
            (b, three, 1, 2),
            (b, two, 2, 1),
        }
    finally:
        db.close()


def test_disk_scan_maintains_dual_source_mask_and_order(tmp_path):
    # 双来源按位1增删：命中 OR 1，移走或删目录只清位1，保留显式关系和顺序。
    config, root, db = _setup(tmp_path)
    try:
        m0 = _place(root, db, "A", "m0.png", "hash-0")
        m1 = _place(root, db, "", "m1.png", "hash-1")
        m2 = _place(root, db, "B", "m2.png", "hash-2")
        service = FolderSyncService(config, db)
        service.rebuild()
        groups = _groups(db)
        a, b = groups["A"][0], groups["B"][0]
        db.add_to_collection(m1, a)
        db.add_to_collection(m1, b)
        db.reorder_collection_members(a, [m1, m0])
        db.reorder_collection_members(b, [m2, m1])

        def snapshot():
            rows = db._get_conn().execute(
                "SELECT collection_id, meme_id, sort_order, source_mask "
                "FROM meme_collections"
            )
            return {(cid, mid): (order, mask) for cid, mid, order, mask in rows}

        assert snapshot() == {
            (a, m1): (0, 2),
            (a, m0): (1, 1),
            (b, m2): (0, 1),
            (b, m1): (1, 2),
        }
        assert service.rebuild() == {}

        # 根文件移入已有显式关系的 A：source_mask 从 2 升级为 3，顺序保持 0。
        (root / "m1.png").replace(root / "A" / "m1.png")
        assert service.rebuild() == {"aligned": 1}
        assert snapshot()[(a, m1)] == (0, 3)
        assert snapshot()[(b, m1)] == (1, 2)
        assert service.rebuild() == {}

        # 从 A 移入同样有显式关系的 B：A 清位1降为 2，B 命中升为 3，顺序均不变。
        (root / "A" / "m1.png").replace(root / "B" / "m1.png")
        assert service.rebuild() == {"aligned": 1}
        assert snapshot()[(a, m1)] == (0, 2)
        assert snapshot()[(b, m1)] == (1, 3)
        assert service.rebuild() == {}

        # 从 B 移入无显式关系的新目录 C：B 保留显式(2)，C 新增纯磁盘成员(1)。
        (root / "C").mkdir()
        (root / "B" / "m1.png").replace(root / "C" / "m1.png")
        assert service.rebuild() == {"created": 1, "aligned": 1, "members": 1}
        c = _groups(db)["C"][0]
        assert snapshot()[(b, m1)] == (1, 2)
        assert snapshot()[(c, m1)] == (0, 1)

        # C 中同时存在显式(m0)、双来源(m3)与纯磁盘(m1)成员；删除目录后仅移除纯磁盘。
        m3 = _place(root, db, "C", "m3.png", "hash-3")
        db.add_to_collection(m0, c)
        with db.write_unit() as conn:
            conn.execute(
                "INSERT INTO meme_collections "
                "(meme_id, collection_id, sort_order, source_mask) "
                "VALUES (?, ?, 2, 3)",
                (m3, c),
            )
        db.reorder_collection_members(c, [m0, m3, m1])
        assert snapshot()[(c, m0)] == (0, 2)
        assert snapshot()[(c, m3)] == (1, 3)
        assert snapshot()[(c, m1)] == (2, 1)

        (root / "C" / "m1.png").unlink()
        (root / "C" / "m3.png").unlink()
        (root / "C").rmdir()
        assert service.rebuild() == {"removed": 1}
        assert (c, m1) not in snapshot()
        assert snapshot()[(c, m0)] == (0, 2)
        assert snapshot()[(c, m3)] == (1, 2)
        assert c in db.derived_collection_ids()
        assert service.rebuild() == {}
    finally:
        db.close()


def test_manual_group_without_directory_is_untouched(tmp_path):
    # Given: a manual group holding a member whose file is not on disk
    _config, cache_dir, db = _setup(tmp_path)
    manual = db.create_collection("manual")
    meme = db.add_meme("loose.png", file_hash="hash-loose", rel_path="")
    db.add_to_collection(meme, manual)
    _place(cache_dir, db, "docs", "in-docs.png", "hash-docs")

    # When: the rebuilder runs against the cache tree
    FolderRebuilder(cache_dir, db).run()

    # Then: the manual group keeps its membership and is not marked derived
    assert manual not in db.derived_collection_ids()
    assert _member_ids(db, manual) == [meme]


def test_manual_group_matching_directory_becomes_derived_with_disk_members(tmp_path):
    # Given: a manual group whose name matches a cache directory
    _config, cache_dir, db = _setup(tmp_path)
    manual = db.create_collection("photos")
    stray = db.add_meme("stray.png", file_hash="hash-stray", rel_path="")
    db.add_to_collection(stray, manual)
    kept = _place(cache_dir, db, "photos", "kept.png", "hash-kept")

    # When: the rebuilder aligns the directory with the existing group
    summary = FolderRebuilder(cache_dir, db).run()

    # 目录匹配只追加物理成员，保留原根目录图片的显式关系。
    assert manual in db.derived_collection_ids()
    assert summary["updated"] == 1
    assert _member_ids(db, manual) == [stray, kept]


def test_second_run_reports_no_changes(tmp_path):
    # Given: an already aligned cache tree with a manifest recorder
    _config, cache_dir, db = _setup(tmp_path)
    _place(cache_dir, db, "a/b", "one.png", "hash-one")
    _place(cache_dir, db, "a", "two.png", "hash-two")
    calls = []
    FolderRebuilder(cache_dir, db, lambda: calls.append(True)).run()

    # When: the rebuilder runs again
    second = FolderRebuilder(cache_dir, db, lambda: calls.append(True)).run()

    # Then: nothing changes and the manifest is not rebuilt again
    assert second == {
        "created": 0,
        "updated": 0,
        "aligned": 0,
        "renamed": 0,
        "members": 0,
        "removed": 0,
        "stale_skipped": 0,
    }
    assert calls == [True]


def test_legacy_collections_table_gains_derived_column(tmp_path):
    # Given: a legacy collections table without the derived column
    import sqlite3

    db_path = tmp_path / "legacy.db"
    legacy = sqlite3.connect(db_path)
    legacy.execute(
        "CREATE TABLE collections ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "name TEXT NOT NULL COLLATE NOCASE)"
    )
    legacy.execute("INSERT INTO collections (name) VALUES ('old')")
    legacy.commit()
    legacy.close()

    # When: the isolated legacy database is explicitly migrated before opening
    from ohmymeme.adapters.sqlite.repository import SqliteMemeRepository

    candidate = SqliteMemeRepository(db_path)
    candidate.open(migrate=True)
    candidate.close()
    db = MemeDB(db_path)

    # Then: the column exists with a manual default of 0 and reopens idempotently
    columns = {
        row[1] for row in db._get_conn().execute("PRAGMA table_info(collections)")
    }
    assert "derived" in columns
    assert db.derived_collection_ids() == set()
    db.close()
    assert MemeDB(db_path).derived_collection_ids() == set()


def test_missing_cache_directory_reports_no_changes(tmp_path):
    # Given: a cache root that does not exist on disk
    _config, cache_dir, db = _setup(tmp_path)
    cache_dir.rmdir()

    # When/Then: the rebuilder returns an empty summary without raising
    assert FolderRebuilder(cache_dir, db).run()["stale_skipped"] == 0
    assert db.get_collections() == []


def test_build_manifest_exempts_empty_derived_group(tmp_path, monkeypatch):
    # Given: an empty derived directory and an empty manual group
    config, cache_dir, db = _setup(tmp_path)
    (cache_dir / "empty_derived").mkdir()
    FolderRebuilder(cache_dir, db).run()
    db.create_collection("empty_manual")
    from ohmymeme.adapters.filesystem.assets import AssetPaths

    # When: the manifest is rebuilt
    from ohmymeme.application.library.manifest import build
    from ohmymeme.adapters.filesystem.manifest_store import ManifestFiles
    from ohmymeme.adapters.filesystem.journal import atomic_json_write

    build(db, ManifestFiles(AssetPaths(config.data_dir, config.cache_dir), atomic_json_write))

    # Then: the derived empty group survives while the manual one is pruned
    remaining = {name for _, name, _, _ in db.get_collections()}
    assert "empty_derived" in remaining
    assert "empty_manual" not in remaining
    assert (config.data_dir / "meme-index.json").exists()


def test_removed_directory_clears_ghost_members_but_keeps_group(tmp_path):
    # Given: a derived group with a member whose directory later disappears
    _config, cache_dir, db = _setup(tmp_path)
    meme = _place(cache_dir, db, "gone", "one.png", "hash-one")
    FolderRebuilder(cache_dir, db).run()
    group = _groups(db)["gone"][0]
    assert _member_ids(db, group) == [meme]

    # When: the directory is removed on disk and the rebuilder runs again
    (cache_dir / "gone" / "one.png").unlink()
    (cache_dir / "gone").rmdir()
    summary = FolderRebuilder(cache_dir, db).run()

    # Then: the group survives as an empty derived group without ghost members
    assert group in db.derived_collection_ids()
    assert _member_ids(db, group) == []
    assert summary["removed"] == 1


def test_folder_sync_service_converges_rebuilds_and_reports(tmp_path):
    # Given: 两个不同目录下的同名文件与记录调用的 manifest 注入
    config, cache_dir, db = _setup(tmp_path)
    first = _place(cache_dir, db, "alpha", "same.png", "a" * 64)
    second = _place(cache_dir, db, "beta", "same.png", "b" * 64)
    calls = []
    service = FolderSyncService(config, db, lambda: calls.append(True))

    # When: 执行一次目录同步管线
    summary = service.rebuild()

    # Then: 重名被收敛、两文件各归所在派生分组、manifest 注入只调用一次
    assert summary["renamed"] == 1
    assert summary["created"] == 2
    assert summary["members"] == 2
    groups = _groups(db)
    assert _member_ids(db, groups["alpha"][0]) == [first]
    assert _member_ids(db, groups["beta"][0]) == [second]
    assert calls == [True]

    # Then: 再次执行无变更且不再重建 manifest
    assert service.rebuild() == {}
    assert calls == [True]


def test_same_basename_in_different_directories_both_become_members(tmp_path):
    # Given: 两个不同目录下的同名文件（旧库残留的重名行）
    _config, cache_dir, db = _setup(tmp_path)
    first = _place(cache_dir, db, "alpha", "same.png", "hash-a")
    second = _place(cache_dir, db, "beta", "same.png", "hash-b")

    # When: 先收敛重名，再跑目录重建
    converged = converge_duplicate_names(cache_dir, db)
    FolderRebuilder(cache_dir, db).run()

    # Then: 两个文件各自成为所在目录分组的成员（修复前会丢掉一个）
    assert converged == {"renamed": 1, "skipped": 0}
    groups = _groups(db)
    assert _member_ids(db, groups["alpha"][0]) == [first]
    assert _member_ids(db, groups["beta"][0]) == [second]
    assert db.get_by_id(first)["filename"] == "same.png"
    assert db.get_by_id(second)["rel_path"] == "beta"
    assert db.get_by_id(second)["filename"] != "same.png"


def test_manifest_declares_converged_same_basename_files(tmp_path, monkeypatch):
    # Given: 两个不同目录下的同名文件，先收敛重名再重建目录
    config, cache_dir, db = _setup(tmp_path)
    _place(cache_dir, db, "alpha", "same.png", "a" * 64)
    _place(cache_dir, db, "beta", "same.png", "b" * 64)
    converge_duplicate_names(cache_dir, db)
    FolderRebuilder(cache_dir, db).run()
    from ohmymeme.adapters.filesystem.assets import AssetPaths

    # When: manifest 重建
    from ohmymeme.application.library.manifest import build
    from ohmymeme.adapters.filesystem.manifest_store import ManifestFiles
    from ohmymeme.adapters.filesystem.journal import atomic_json_write

    memes = build(db, ManifestFiles(AssetPaths(config.data_dir, config.cache_dir), atomic_json_write))

    # Then: 两条都进 manifest，各自带自己的目录，不再丢一个
    assert sorted((m["filename"], m["dir"]) for m in memes) == [
        ("b" * 24 + ".png", "beta"),
        ("same.png", "alpha"),
    ]
