# pyright: basic

import os

from ohmymeme.adapters.filesystem.folder_moves import FolderMover
from ohmymeme.adapters.filesystem.assets import AssetPaths
from ohmymeme.application.library import folder_convergence
from ohmymeme.application.library.service import LibraryService
from ohmymeme.adapters.sqlite.library import MemeDbLibraryPort
from ohmymeme.adapters.config_store import Config
from ohmymeme.adapters.sqlite.store import MemeDB


def converge_duplicate_names(cache_dir, db):
    return folder_convergence.converge_duplicate_names(db, FolderMover(cache_dir, db))


def test_duplicate_rename_rolls_back_on_database_error(tmp_path, monkeypatch):
    import sqlite3

    cache_dir, db, mover, _ = _service(tmp_path)
    source = cache_dir / "original.png"
    source.write_bytes(b"fixture")

    def fail(*_args, **_kwargs):
        raise sqlite3.OperationalError("fixture")

    monkeypatch.setattr(db, "update_meme", fail)
    assert not mover.rename_duplicate("original.png", 7, "", "a" * 64)
    assert source.read_bytes() == b"fixture"
    assert sorted(path.name for path in cache_dir.iterdir()) == ["original.png"]
    db.close()


def test_mover_follows_rebound_assets(tmp_path):
    cache_dir, db, _, _ = _service(tmp_path)
    assets = AssetPaths(tmp_path / "data", cache_dir)
    mover = FolderMover(assets, db)
    new_root = tmp_path / "new-cache"
    new_root.mkdir()
    assets.rebind_cache(new_root)
    assert mover.ensure_dir("group") is None
    assert (new_root / "group").is_dir()
    assert not (cache_dir / "group").exists()
    db.close()


def _service(tmp_path):
    config = Config(tmp_path / "config.json", tmp_path / "data")
    cache_dir = config.cache_dir
    cache_dir.mkdir(parents=True, exist_ok=True)
    db = MemeDB(config.db_path)
    mover = FolderMover(cache_dir, db)
    service = LibraryService(
        config,
        MemeDbLibraryPort(db),
        lambda: None,
        folder_mover=mover,
    )
    return cache_dir, db, mover, service


def _place(cache_dir, db, rel_path, filename, file_hash):
    # 在缓存目录落一个文件并登记对应元数据行
    directory = cache_dir / rel_path if rel_path else cache_dir
    directory.mkdir(parents=True, exist_ok=True)
    (directory / filename).write_bytes(f"content-{file_hash}".encode("utf-8"))
    return db.add_meme(filename, file_hash=file_hash, rel_path=rel_path)


def _group_ids(db):
    # 分组名 -> id
    return {name: cid for cid, name, _, _ in db.get_collections()}


def test_add_to_collection_moves_file_and_writes_membership(tmp_path):
    # Given: a meme registered at the cache root
    cache_dir, db, _mover, service = _service(tmp_path)
    meme = _place(cache_dir, db, "", "one.png", "hash-one")

    # When: it is added to a new group
    assert service.add_to_collection(meme, "pets") is True

    # Then: the file moved into the group directory and the row follows
    collection = _group_ids(db)["pets"]
    assert (cache_dir / "pets" / "one.png").is_file()
    assert not (cache_dir / "one.png").exists()
    assert db.get_by_id(meme)["rel_path"] == "pets"
    assert db.meme_collection_ids(meme) == [collection]

    # Then: repeating the same add is a no-op without a second move
    assert service.add_to_collection(meme, "pets") is True
    assert (cache_dir / "pets" / "one.png").is_file()


def test_shared_manual_edit_preserves_other_order_and_relocates_only_owner(tmp_path):
    # 两组共享一张原图，编辑任意一组不改变另一组的顺序。
    root, db, _, service = _service(tmp_path)
    shared = _place(root, db, "", "shared.png", "shared")
    first = _place(root, db, "", "first.png", "first")
    assert service.add_to_collection(shared, "A")
    assert service.add_to_collection(first, "B")
    assert service.add_to_collection(shared, "B")
    groups = _group_ids(db)
    assert service.get_meme_collection_paths([shared, first]) == ["A", "B"]
    assert list(root.rglob("shared.png")) == [root / "A" / "shared.png"]
    assert service.set_collection_members(groups["B"], [first])
    assert (root / "A" / "shared.png").is_file()
    assert service.set_collection_members(groups["B"], [first, shared])
    assert service.remove_from_collection(shared, groups["A"])
    assert list(root.rglob("shared.png")) == [root / "B" / "shared.png"]
    assert [r["id"] for r in db.search(collection_id=groups["B"])] == [first, shared]
    assert service.get_meme_collection_paths([shared]) == ["B"]


def test_target_name_collision_uses_unique_hash_name(tmp_path):
    # Given: two different files sharing one basename, one already grouped
    cache_dir, db, _mover, service = _service(tmp_path)
    first = _place(cache_dir, db, "", "abc.png", "aaaa")
    assert service.add_to_collection(first, "pets") is True
    second = _place(cache_dir, db, "", "abc.png", "bbbb")

    # When: the same-named file joins the occupied directory
    assert service.add_to_collection(second, "pets") is True

    # Then: the newcomer is renamed after its hash and content is preserved
    row = db.get_by_id(second)
    assert row["filename"].startswith("bbbb")
    assert row["filename"].endswith(".png")
    assert row["rel_path"] == "pets"
    assert (cache_dir / "pets" / row["filename"]).read_bytes() == b"content-bbbb"
    assert (cache_dir / "pets" / "abc.png").read_bytes() == b"content-aaaa"


def test_move_failure_keeps_file_and_database_unchanged(tmp_path, monkeypatch):
    # Given: a group whose move will fail at the rename step
    cache_dir, db, _mover, service = _service(tmp_path)
    meme = _place(cache_dir, db, "", "one.png", "hash-one")
    collection = db.create_collection("pets")

    def fail_replace(*_args, **_kwargs):
        raise OSError("replace unavailable")

    monkeypatch.setattr(os, "replace", fail_replace)

    # When: the membership change moves the file
    result = service.add_to_existing_collection(meme, collection)

    # Then: nothing changed on disk or in the database
    assert result is False
    assert (cache_dir / "one.png").is_file()
    assert db.get_by_id(meme)["rel_path"] == ""
    assert db.meme_collection_ids(meme) == []


def test_rename_collection_renames_directory_and_descendant_rel_paths(tmp_path):
    # Given: a parent and child group with files in nested directories
    cache_dir, db, _mover, service = _service(tmp_path)
    parent = db.create_collection("pets")
    db.create_collection("dogs", parent)
    top = _place(cache_dir, db, "pets", "one.png", "h1")
    nested = _place(cache_dir, db, "pets/dogs", "two.png", "h2")

    # When: the parent group is renamed
    assert service.rename_collection(parent, "animals") is True

    # Then: the directory follows and every descendant rel_path is rewritten
    assert not (cache_dir / "pets").exists()
    assert (cache_dir / "animals" / "one.png").is_file()
    assert (cache_dir / "animals" / "dogs" / "two.png").is_file()
    assert db.get_by_id(top)["rel_path"] == "animals"
    assert db.get_by_id(nested)["rel_path"] == "animals/dogs"


def test_rename_collection_rejects_existing_target_directory(tmp_path):
    # Given: a group and an unrelated directory already using the new name
    cache_dir, db, _mover, service = _service(tmp_path)
    group = db.create_collection("pets")
    meme = _place(cache_dir, db, "pets", "one.png", "h1")
    (cache_dir / "animals").mkdir()

    # When: the rename targets the occupied name
    result = service.rename_collection(group, "animals")

    # Then: nothing changed
    assert result is False
    assert _group_ids(db) == {"pets": group}
    assert (cache_dir / "pets" / "one.png").is_file()
    assert db.get_by_id(meme)["rel_path"] == "pets"


def test_create_paths_create_their_directories(tmp_path):
    # Given: one meme per creation path
    cache_dir, db, _mover, service = _service(tmp_path)
    first = _place(cache_dir, db, "", "one.png", "h1")
    second = _place(cache_dir, db, "", "two.png", "h2")

    # When: each application creation entrypoint runs
    assert service.add_to_collection(first, "alpha") is True
    created = service.create_collection_members("beta", [second])
    sub = service.create_subcollection("inner", _group_ids(db)["alpha"])

    # Then: every group has a matching directory
    assert (cache_dir / "alpha").is_dir()
    assert created["ok"] is True
    assert (cache_dir / "beta").is_dir()
    assert sub["ok"] is True
    assert (cache_dir / "alpha" / "inner").is_dir()


def test_empty_collection_created_for_sidebar_is_directory_backed(tmp_path):
    cache_dir, db, _mover, service = _service(tmp_path)
    result = service.create_collection_members("empty", [])

    assert result["ok"] is True
    assert (cache_dir / "empty").is_dir()
    assert result["id"] in db.derived_collection_ids()

    # 等待拖入图片的空子组也需要在首次扫描前保留。
    parent = result["id"]
    child = service.create_subcollection("kitten", parent)
    assert child["ok"] and child["id"] in db.derived_collection_ids()
    assert not service.create_subcollection("KITTEN", parent)["ok"]
    assert _group_ids(db)["kitten"] == child["id"]

    # 同名文件阻止建目录时，不留下无效的拖放目标。
    occupied = cache_dir / "empty" / "occupied"
    occupied.write_bytes(b"keep")
    assert not service.create_subcollection("occupied", parent)["ok"]
    assert not db.collection_exists("occupied", parent)
    assert occupied.read_bytes() == b"keep"


def test_invalid_group_names_are_rejected(tmp_path):
    # Given: a meme and group names which cannot be single directory segments
    cache_dir, db, _mover, service = _service(tmp_path)
    meme = _place(cache_dir, db, "", "one.png", "h1")
    top = db.create_collection("top")
    invalid = ("a/b", ".", "..", "thumbnails", "", "a\\b", "a:b")

    # When/Then: every creation and rename entrypoint refuses them
    for name in invalid:
        assert service.add_to_collection(meme, name) is False
        assert service.create_collection_members(name, [meme])["ok"] is False
        assert service.create_subcollection(name, top)["ok"] is False
        assert service.rename_collection(top, name) is False
    assert not (cache_dir / "a").exists()
    assert db.get_by_id(meme)["rel_path"] == ""


def test_delete_collection_moves_members_to_parent_and_removes_dir(tmp_path):
    # Given: a child group holding one file under a parent group
    cache_dir, db, _mover, service = _service(tmp_path)
    parent = db.create_collection("pets")
    child = db.create_collection("dogs", parent)
    nested = _place(cache_dir, db, "pets/dogs", "two.png", "h2")
    db.add_to_collection(nested, child)

    # When: the child group is deleted
    assert service.delete_collection(child) is True

    # Then: the member moved up into the parent directory and the empty dir went away
    assert not (cache_dir / "pets" / "dogs").exists()
    assert (cache_dir / "pets" / "two.png").is_file()
    assert db.get_by_id(nested)["rel_path"] == "pets"
    assert db.meme_collection_ids(nested) == [parent]
    assert db.get_child_collections(parent) == []
    assert [row["id"] for row in db.search(collection_id=parent)] == [nested]


def test_delete_top_level_collection_moves_members_to_uncategorized(tmp_path):
    cache_dir, db, _mover, service = _service(tmp_path)
    group = db.create_collection("pets")
    member = _place(cache_dir, db, "pets", "one.png", "h1")
    db.add_to_collection(member, group)

    assert service.delete_collection(group) is True

    assert not (cache_dir / "pets").exists()
    assert (cache_dir / "one.png").read_bytes() == b"content-h1"
    assert db.get_by_id(member)["rel_path"] == ""
    assert db.meme_collection_ids(member) == []
    assert group not in _group_ids(db).values()
    assert [row["id"] for row in db.search(uncategorized_only=True)] == [member]


def test_delete_collection_with_subdirectory_is_rejected_and_rolled_back(tmp_path):
    # Given: a parent group which still contains a child directory
    cache_dir, db, _mover, service = _service(tmp_path)
    parent = db.create_collection("pets")
    sub = service.create_subcollection("dogs", parent)
    assert sub["ok"] is True
    member = _place(cache_dir, db, "pets", "one.png", "h1")
    db.add_to_collection(member, parent)

    # When: the parent group is deleted while its child directory remains
    result = service.delete_collection(parent)

    # Then: both groups and the member survive
    assert result is False
    assert (cache_dir / "pets" / "one.png").is_file()
    assert db.get_by_id(member)["rel_path"] == "pets"
    assert parent in _group_ids(db).values()
    assert db.get_child_collections(parent)[0]["id"] == sub["id"]


def test_delete_collection_rejects_child_group_without_directory(tmp_path):
    cache_dir, db, _mover, service = _service(tmp_path)
    parent = db.create_collection("pets")
    child = db.create_collection("dogs", parent)
    member = _place(cache_dir, db, "pets", "one.png", "h1")
    db.add_to_collection(member, parent)

    assert service.delete_collection(parent) is False

    assert (cache_dir / "pets" / "one.png").is_file()
    assert db.meme_collection_ids(member) == [parent]
    assert db.get_child_collections(parent)[0]["id"] == child


def test_delete_collection_never_moves_same_name_from_another_folder(tmp_path):
    # 本组原图缺失时，其他目录的同名文件必须留在原位。
    cache, db, _, service = _service(tmp_path)
    group = db.create_collection("pets")
    member = _place(cache, db, "pets", "one.png", "missing")
    db.add_to_collection(member, group)
    (cache / "pets/one.png").unlink()
    _place(cache, db, "other", "one.png", "other")
    assert service.delete_collection(group) is False
    assert (cache / "other/one.png").read_bytes() == b"content-other"
    assert db.meme_collection_ids(member) == [group]


def test_delete_collection_with_untracked_file_rolls_back_moves(tmp_path):
    cache_dir, db, _mover, service = _service(tmp_path)
    group = db.create_collection("pets")
    member = _place(cache_dir, db, "pets", "one.png", "h1")
    db.add_to_collection(member, group)
    untracked = cache_dir / "pets" / "notes.txt"
    untracked.write_text("notes", encoding="utf-8")

    assert service.delete_collection(group) is False

    assert untracked.read_text(encoding="utf-8") == "notes"
    assert (cache_dir / "pets" / "one.png").is_file()
    assert not (cache_dir / "one.png").exists()
    assert db.get_by_id(member)["rel_path"] == "pets"
    assert db.meme_collection_ids(member) == [group]
    assert group in _group_ids(db).values()


def test_delete_collection_database_failure_rolls_back_membership_and_files(tmp_path):
    cache_dir, db, _mover, service = _service(tmp_path)
    parent = db.create_collection("pets")
    child = db.create_collection("dogs", parent)
    member = _place(cache_dir, db, "pets/dogs", "one.png", "h1")
    db.add_to_collection(member, child)
    with db.write_unit() as conn:
        conn.execute(
            "CREATE TRIGGER fail_group_delete BEFORE DELETE ON collections "
            "BEGIN SELECT RAISE(ABORT, 'fixture'); END"
        )

    assert service.delete_collection(child) is False

    assert (cache_dir / "pets" / "dogs" / "one.png").read_bytes() == b"content-h1"
    assert not (cache_dir / "pets" / "one.png").exists()
    assert db.get_by_id(member)["rel_path"] == "pets/dogs"
    assert db.meme_collection_ids(member) == [child]
    assert db.get_child_collections(parent)[0]["id"] == child


def test_remove_from_collection_moves_file_back_to_root(tmp_path):
    # Given: a grouped meme
    cache_dir, db, _mover, service = _service(tmp_path)
    meme = _place(cache_dir, db, "", "one.png", "h1")
    assert service.add_to_collection(meme, "pets") is True
    collection = _group_ids(db)["pets"]

    # When: the meme is removed from the group
    assert service.remove_from_collection(meme, collection) is True

    # Then: its file returns to the root and the relation is dropped
    assert (cache_dir / "one.png").is_file()
    assert db.get_by_id(meme)["rel_path"] == ""
    assert db.meme_collection_ids(meme) == []


def test_set_collection_members_moves_members_in_and_out(tmp_path):
    # Given: one member inside the group and one candidate outside
    cache_dir, db, _mover, service = _service(tmp_path)
    inside = _place(cache_dir, db, "pets", "one.png", "h1")
    outside = _place(cache_dir, db, "", "two.png", "h2")
    collection = db.create_collection("pets")
    db.add_to_collection(inside, collection)

    # When: the membership list is replaced
    assert service.set_collection_members(collection, [outside]) is True

    # Then: the newcomer moved in while the dropped member moved back out
    assert (cache_dir / "pets" / "two.png").is_file()
    assert (cache_dir / "one.png").is_file()
    assert db.get_by_id(outside)["rel_path"] == "pets"
    assert db.get_by_id(inside)["rel_path"] == ""
    assert db.meme_collection_ids(outside) == [collection]
    assert db.meme_collection_ids(inside) == []


def test_converge_duplicate_names_renames_later_rows_in_place(tmp_path):
    # Given: 两个不同目录下的同名文件，内容不同
    cache_dir, db, _mover, service = _service(tmp_path)
    first = _place(cache_dir, db, "alpha", "same.png", "a" * 64)
    second = _place(cache_dir, db, "beta", "same.png", "b" * 64)

    # When: 重名收敛
    summary = converge_duplicate_names(cache_dir, db)

    # Then: 最早 id 保留原名，另一行在原目录改用 24 位哈希前缀并同步 DB
    assert summary == {"renamed": 1, "skipped": 0}
    assert db.get_by_id(first)["filename"] == "same.png"
    row = db.get_by_id(second)
    assert row["filename"] == "b" * 24 + ".png"
    assert row["rel_path"] == "beta"
    assert (cache_dir / "alpha" / "same.png").read_bytes() == b"content-" + b"a" * 64
    assert (cache_dir / "beta" / ("b" * 24 + ".png")).read_bytes() == (
        b"content-" + b"b" * 64
    )

    # Then: 名字唯一后幂等，再次运行零变更
    assert converge_duplicate_names(cache_dir, db) == {"renamed": 0, "skipped": 0}


def test_converge_duplicate_names_keeps_same_content_rows(tmp_path):
    # Given: 同名同内容的两行，分处不同目录
    cache_dir, db, _mover, service = _service(tmp_path)
    first = _place(cache_dir, db, "alpha", "same.png", "a" * 64)
    second = _place(cache_dir, db, "beta", "same.png", "a" * 64)

    # When: 重名收敛
    summary = converge_duplicate_names(cache_dir, db)

    # Then: 两行都保留，只有后一条改名，两份文件都还在
    assert summary == {"renamed": 1, "skipped": 0}
    names = {db.get_by_id(first)["filename"], db.get_by_id(second)["filename"]}
    assert names == {"same.png", "a" * 24 + ".png"}
    assert (cache_dir / "alpha" / "same.png").is_file()
    assert (cache_dir / "beta" / ("a" * 24 + ".png")).is_file()
    assert db.get_by_id(first)["rel_path"] == "alpha"
    assert db.get_by_id(second)["rel_path"] == "beta"


def test_converge_duplicate_names_falls_back_to_id_without_hash(tmp_path):
    # Given: 同名两行且都没有内容哈希
    cache_dir, db, _mover, service = _service(tmp_path)
    _first = _place(cache_dir, db, "", "same.png", "")
    second = _place(cache_dir, db, "beta", "same.png", "")

    # When: 重名收敛
    summary = converge_duplicate_names(cache_dir, db)

    # Then: 无哈希时用 id 生成唯一名且文件仍在原目录
    assert summary == {"renamed": 1, "skipped": 0}
    assert db.get_by_id(second)["filename"] == f"same-{second}.png"
    assert db.get_by_id(second)["rel_path"] == "beta"
    assert (cache_dir / "beta" / f"same-{second}.png").is_file()
    assert (cache_dir / "same.png").is_file()
