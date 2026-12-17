import json
from contextlib import closing

import pytest
from PIL import Image

from ohmymeme.adapters.config_store import Config
from ohmymeme.adapters.filesystem.assets import AssetPaths
from ohmymeme.adapters.filesystem.collection_files import snapshot
from ohmymeme.adapters.filesystem.delete_journal import DeleteJournal
from ohmymeme.adapters.filesystem.folder_moves import FolderMover
from ohmymeme.adapters.filesystem.media_deletion import MediaDeletion
from ohmymeme.adapters.sqlite.library import MemeDbLibraryPort
from ohmymeme.adapters.sqlite.store import MemeDB
from ohmymeme.application.library.delete import DeleteMedia
from ohmymeme.application.library.service import LibraryService
from ohmymeme.application.library.transactions import LibraryWriteGate


def _make_png(color):
    from io import BytesIO

    buf = BytesIO()
    Image.new("RGB", (4, 4), color).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def env(tmp_path):
    # 仅使用隔离目录与 SQLite，不启动应用或 GUI。
    config = Config(tmp_path / "config.json", tmp_path / "data")
    assets = AssetPaths(config.data_dir, config.cache_dir)
    assets.cache_dir.mkdir(parents=True, exist_ok=True)
    assets.thumbnail_dir.mkdir(parents=True, exist_ok=True)
    db = MemeDB(config.db_path)
    gate = LibraryWriteGate(config.data_dir)
    rebuilt = []
    forgotten = []
    media_cleanup = MediaDeletion(
        lambda: assets.thumbnail_dir, lambda name, rel: forgotten.append((name, rel))
    )
    mover = FolderMover(assets, db)
    service = LibraryService(
        config,
        MemeDbLibraryPort(db),
        lambda: rebuilt.append("service"),
        mutation_coordinator=gate,
        folder_mover=mover,
    )
    journal = DeleteJournal(
        assets, db, lambda: rebuilt.append("journal"), media_cleanup.cleanup
    )
    deletion = DeleteMedia(service, gate, journal)
    yield {
        "tmp_path": tmp_path,
        "config": config,
        "assets": assets,
        "db": db,
        "gate": gate,
        "mover": mover,
        "service": service,
        "journal": journal,
        "deletion": deletion,
        "rebuilt": rebuilt,
        "forgotten": forgotten,
        "cleanup": media_cleanup,
    }
    db.close()
    gate.close()


def _put_meme(
    assets,
    db,
    rel_path,
    filename,
    color,
    file_hash,
    *,
    tags=(),
    favorite=False,
    sort_order=None,
):
    directory = assets.cache_dir / rel_path if rel_path else assets.cache_dir
    directory.mkdir(parents=True, exist_ok=True)
    payload = _make_png(color)
    (directory / filename).write_bytes(payload)
    mid = db.add_meme(
        filename,
        file_hash=file_hash,
        original_name=filename,
        tags=list(tags),
        rel_path=rel_path,
    )
    if favorite:
        db.toggle_favorite(mid)
    if sort_order is not None:
        with db.write_unit() as conn:
            conn.execute("UPDATE memes SET sort_order=? WHERE id=?", (sort_order, mid))
    return mid, payload


def _link(db, meme_id, collection_id, sort_order, source_mask):
    with db.write_unit() as conn:
        conn.execute(
            "INSERT INTO meme_collections "
            "(meme_id, collection_id, sort_order, source_mask) VALUES (?, ?, ?, ?)",
            (meme_id, collection_id, sort_order, source_mask),
        )


def _membership_rows(db, collection_id):
    with db.write_unit() as conn:
        return [
            tuple(row)
            for row in conn.execute(
                "SELECT meme_id, sort_order, source_mask FROM meme_collections "
                "WHERE collection_id=? ORDER BY sort_order ASC, meme_id ASC",
                (collection_id,),
            )
        ]


def _setup_ab_packs(env, shared_owner="A"):
    # 按文档示例构造：batch/A 含 [1, 2, 3]，batch/B 含 [4, 3, 5]。
    assets, db = env["assets"], env["db"]
    batch = db.create_collection("TG-2026-12-17-153246", derived=1)
    pack_a = db.create_collection("packA", batch, derived=1)
    pack_b = db.create_collection("packB", batch, derived=1)
    path_a = "TG-2026-12-17-153246/packA"
    path_b = "TG-2026-12-17-153246/packB"
    m1, b1 = _put_meme(assets, db, path_a, "1.png", (10, 0, 0), "h1", tags=["t1"])
    m2, b2 = _put_meme(assets, db, path_a, "2.png", (20, 0, 0), "h2", tags=["t2"])
    owner_path = path_a if shared_owner == "A" else path_b
    m3, b3 = _put_meme(
        assets,
        db,
        owner_path,
        "3.png",
        (30, 0, 0),
        "h3",
        tags=["shared", "cute"],
        favorite=True,
        sort_order=42,
    )
    m4, b4 = _put_meme(assets, db, path_b, "4.png", (40, 0, 0), "h4", tags=["t4"])
    m5, b5 = _put_meme(assets, db, path_b, "5.png", (50, 0, 0), "h5", tags=["t5"])
    _link(db, m1, pack_a, 0, 1)
    _link(db, m2, pack_a, 1, 1)
    _link(db, m3, pack_a, 2, 1 if shared_owner == "A" else 2)
    _link(db, m4, pack_b, 0, 1)
    _link(db, m3, pack_b, 1, 2 if shared_owner == "A" else 1)
    _link(db, m5, pack_b, 2, 1)
    return {
        "batch": batch,
        "pack_a": pack_a,
        "pack_b": pack_b,
        "path_a": path_a,
        "path_b": path_b,
        "ids": (m1, m2, m3, m4, m5),
        "bytes": (b1, b2, b3, b4, b5),
    }


@pytest.mark.parametrize("shared_owner", ["A", "B"])
def test_ab_member_then_tree_delete_preserves_other_pack_both_owners(env, shared_owner):
    # 文档示例正序：先在 A 删图 3，再删 A 整组；无论图 3 原存于 A 或 B 都一致。
    assets, db, service, deletion = (
        env["assets"],
        env["db"],
        env["service"],
        env["deletion"],
    )
    data = _setup_ab_packs(env, shared_owner=shared_owner)
    m1, m2, m3, m4, m5 = data["ids"]
    _, _, b3, b4, b5 = data["bytes"]
    pack_a, pack_b = data["pack_a"], data["pack_b"]
    path_a, path_b = data["path_a"], data["path_b"]

    assert service.delete_collection_memes(pack_a, [m3]) is True
    assert db.count() == 5
    assert [r["id"] for r in db.search(collection_id=pack_a)] == [m1, m2]
    assert [r["id"] for r in db.search(collection_id=pack_b)] == [m4, m3, m5]
    # B 中图 3 的顺序不变，且若原图迁入 B 则 source_mask 置位 1。
    expected_mask = 3 if shared_owner == "A" else 1
    assert _membership_rows(db, pack_b) == [
        (m4, 0, 1),
        (m3, 1, expected_mask),
        (m5, 2, 1),
    ]
    row3 = db.get_by_id(m3)
    assert row3["rel_path"] == path_b
    assert row3["sort_order"] == 42
    assert (assets.cache_dir / row3["rel_path"] / row3["filename"]).read_bytes() == b3
    assert set(db.get_meme_tags(m3)) == {"shared", "cute"}
    assert db.is_favorite(m3) is True

    # 再删除 A 整组及其内容：仅删 1、2，B 保持 4、3、5。
    preview = deletion.preview_collection_delete(pack_a, path_a)
    assert preview["ok"] is True
    assert deletion.confirm_collection_delete(
        pack_a, path_a, preview["token"], False
    ) == {"ok": True}
    assert db.count() == 3
    assert db.get_by_id(m1) is None and db.get_by_id(m2) is None
    assert not (assets.cache_dir / path_a).exists()
    assert [r["id"] for r in db.search(collection_id=pack_b)] == [m4, m3, m5]
    assert (assets.cache_dir / path_b / "4.png").read_bytes() == b4
    assert (assets.cache_dir / path_b / "5.png").read_bytes() == b5
    assert (assets.cache_dir / path_b / row3["filename"]).read_bytes() == b3
    assert set(db.get_meme_tags(m3)) == {"shared", "cute"}
    assert db.is_favorite(m3) is True


@pytest.mark.parametrize("shared_owner", ["A", "B"])
def test_ab_reverse_direction_tree_delete_preserves_surviving_pack(env, shared_owner):
    # 直接删 B 整组，无论图 3 原存于 A 或 B，A 的成员与顺序/标签/收藏不变。
    assets, db, deletion = env["assets"], env["db"], env["deletion"]
    data = _setup_ab_packs(env, shared_owner=shared_owner)
    m1, m2, m3, m4, m5 = data["ids"]
    _, _, b3, _, _ = data["bytes"]
    pack_a, pack_b = data["pack_a"], data["pack_b"]
    path_a, path_b = data["path_a"], data["path_b"]

    # 共享图缩略图不应随删除 B 被误删，独有图缩略图应被清理。
    thumb3 = assets.thumbnail_dir / f"{m3}_150.png"
    thumb4 = assets.thumbnail_dir / f"{m4}_150.png"
    thumb3.write_bytes(b"thumb3")
    thumb4.write_bytes(b"thumb4")

    preview = deletion.preview_collection_delete(pack_b, path_b)
    assert preview["ok"] is True
    assert deletion.confirm_collection_delete(
        pack_b, path_b, preview["token"], False
    ) == {"ok": True}
    assert db.count() == 3
    assert db.get_by_id(m4) is None and db.get_by_id(m5) is None
    assert not (assets.cache_dir / path_b).exists()
    assert [r["id"] for r in db.search(collection_id=pack_a)] == [m1, m2, m3]
    expected_mask = 1 if shared_owner == "A" else 3
    assert _membership_rows(db, pack_a) == [
        (m1, 0, 1),
        (m2, 1, 1),
        (m3, 2, expected_mask),
    ]
    row3 = db.get_by_id(m3)
    assert row3["rel_path"] == path_a
    assert (assets.cache_dir / path_a / row3["filename"]).read_bytes() == b3
    assert set(db.get_meme_tags(m3)) == {"shared", "cute"}
    assert db.is_favorite(m3) is True
    assert thumb3.exists()
    assert not thumb4.exists()


def test_root_original_survives_last_member_and_tree_delete(env):
    # 根目录原图复用进分组后，移除最后引用或删整组都必须保留原图并回到未分类。
    assets, db, service, deletion = (
        env["assets"],
        env["db"],
        env["service"],
        env["deletion"],
    )
    root_a, bytes_a = _put_meme(
        assets, db, "", "root_a.png", (1, 2, 3), "hra", tags=["root"], favorite=True
    )
    root_b, bytes_b = _put_meme(
        assets, db, "", "root_b.png", (4, 5, 6), "hrb", tags=["root2"]
    )
    group = db.create_collection("pack", derived=1)
    (assets.cache_dir / "pack").mkdir()
    excl, _ = _put_meme(assets, db, "pack", "excl.png", (7, 8, 9), "he")
    _link(db, root_a, group, 0, 2)
    _link(db, root_b, group, 1, 2)
    _link(db, excl, group, 2, 1)

    # 在组内删除根目录图 root_a：仅解除成员，原图留在根目录并回到未分类。
    assert service.delete_collection_memes(group, [root_a]) is True
    assert db.get_by_id(root_a)["rel_path"] == ""
    assert (assets.cache_dir / "root_a.png").read_bytes() == bytes_a
    assert db.meme_collection_ids(root_a) == []
    assert [r["id"] for r in db.search(uncategorized_only=True)] == [root_a]
    assert db.get_meme_tags(root_a) == ["root"]
    assert db.is_favorite(root_a) is True

    # 删除整组：独有图 excl 被永久删除，根目录图 root_b 保留并回到未分类。
    preview = deletion.preview_collection_delete(group, "pack")
    assert deletion.confirm_collection_delete(
        group, "pack", preview["token"], False
    ) == {"ok": True}
    assert db.get_by_id(excl) is None
    assert not (assets.cache_dir / "pack").exists()
    assert db.get_by_id(root_b)["rel_path"] == ""
    assert (assets.cache_dir / "root_b.png").read_bytes() == bytes_b
    assert {r["id"] for r in db.search(uncategorized_only=True)} == {root_a, root_b}


def test_subtree_delete_excludes_internal_refs_and_preserves_external_refs(env):
    # 删除父组整树时，仅子树内互引的原图永久删除，子树外引用的原图安全迁出并保留顺序。
    assets, db, deletion = env["assets"], env["db"], env["deletion"]
    parent = db.create_collection("batch", derived=1)
    child_a = db.create_collection("A", parent, derived=1)
    child_b = db.create_collection("B", parent, derived=1)
    outside = db.create_collection("keep", derived=1)

    # 仅在父子间共享 -> 整树删除时应永久删除。
    m_pc, _ = _put_meme(
        assets, db, "batch/A", "pc.png", (1, 1, 1), "hpc", tags=["only"]
    )
    _link(db, m_pc, parent, 0, 2)
    _link(db, m_pc, child_a, 0, 1)

    # 仅在兄弟子组间共享 -> 整树删除时应永久删除。
    m_ab, _ = _put_meme(assets, db, "batch/A", "ab.png", (2, 2, 2), "hab")
    _link(db, m_ab, child_a, 1, 1)
    _link(db, m_ab, child_b, 0, 2)

    # 物理在子组 A 且被子树外 keep 引用，且 keep 目录已有同名文件 -> 避让重名安全迁出。
    m_keep_existing, bytes_keep_existing = _put_meme(
        assets, db, "keep", "dup.png", (9, 9, 9), "hke"
    )
    m_ext, bytes_ext = _put_meme(
        assets,
        db,
        "batch/A",
        "dup.png",
        (3, 3, 3),
        "hext",
        tags=["survive"],
        favorite=True,
    )
    # 物理在子组 B 的同名文件也被 keep 引用 -> 两个同名文件分别避让。
    m_ext2, bytes_ext2 = _put_meme(assets, db, "batch/B", "dup.png", (4, 4, 4), "hext2")
    # 物理在 keep 的文件被子组 B 引用 -> 留在 keep 原位。
    m_in_keep, bytes_in_keep = _put_meme(
        assets, db, "keep", "stay.png", (5, 5, 5), "hstay"
    )
    _link(db, m_keep_existing, outside, 0, 1)
    _link(db, m_ext, outside, 1, 2)
    _link(db, m_in_keep, outside, 2, 1)
    _link(db, m_ext2, outside, 3, 2)
    _link(db, m_ext, child_a, 2, 1)
    _link(db, m_ext2, child_b, 1, 1)
    _link(db, m_in_keep, child_b, 2, 2)

    preview = deletion.preview_collection_delete(parent, "batch")
    assert preview["ok"] is True and preview["has_children"] is True
    assert deletion.confirm_collection_delete(
        parent, "batch", preview["token"], False
    ) == {"ok": True}
    assert not (assets.cache_dir / "batch").exists()
    assert db.get_by_id(m_pc) is None
    assert db.get_by_id(m_ab) is None
    assert "only" not in db.get_all_tags()
    assert "survive" in db.get_all_tags()
    # keep 原顺序不变，迁入的 m_ext / m_ext2 source_mask 均置位 1。
    assert _membership_rows(db, outside) == [
        (m_keep_existing, 0, 1),
        (m_ext, 1, 3),
        (m_in_keep, 2, 1),
        (m_ext2, 3, 3),
    ]
    assert (assets.cache_dir / "keep" / "dup.png").read_bytes() == bytes_keep_existing
    row_ext = db.get_by_id(m_ext)
    row_ext2 = db.get_by_id(m_ext2)
    assert row_ext["rel_path"] == "keep" and row_ext2["rel_path"] == "keep"
    assert len({"dup.png", row_ext["filename"], row_ext2["filename"]}) == 3
    assert (assets.cache_dir / "keep" / row_ext["filename"]).read_bytes() == bytes_ext
    assert (assets.cache_dir / "keep" / row_ext2["filename"]).read_bytes() == bytes_ext2
    assert (assets.cache_dir / "keep" / "stay.png").read_bytes() == bytes_in_keep
    assert db.is_favorite(m_ext) is True


def test_delete_child_tree_migrates_parent_shared_file_to_parent(env):
    # 删除子组时，父组共享原图安全迁往父组并保留排序且 source_mask |= 1。
    assets, db, deletion = env["assets"], env["db"], env["deletion"]
    parent = db.create_collection("parent", derived=1)
    child = db.create_collection("child", parent, derived=1)
    p1, _ = _put_meme(assets, db, "parent", "p1.png", (1, 1, 1), "hp1")
    shared, bytes_shared = _put_meme(
        assets, db, "parent/child", "shared.png", (2, 2, 2), "hs"
    )
    _link(db, p1, parent, 0, 1)
    _link(db, shared, parent, 1, 2)
    _link(db, shared, child, 0, 1)

    assert deletion.delete_collection_tree(child, "parent/child") is True
    assert not (assets.cache_dir / "parent" / "child").exists()
    row = db.get_by_id(shared)
    assert row["rel_path"] == "parent"
    assert (assets.cache_dir / "parent" / row["filename"]).read_bytes() == bytes_shared
    assert _membership_rows(db, parent) == [(p1, 0, 1), (shared, 1, 3)]


def test_preview_fingerprint_detects_shared_ref_and_scope_changes(env):
    # 预览后新增/移除外部共享引用或改名引用组，确认令牌均必须失效。
    assets, db, deletion = env["assets"], env["db"], env["deletion"]
    group_a = db.create_collection("A", derived=1)
    group_b = db.create_collection("B", derived=1)
    m1, bytes1 = _put_meme(assets, db, "A", "1.png", (1, 2, 3), "h1")
    _link(db, m1, group_a, 0, 1)

    preview1 = deletion.preview_collection_delete(group_a, "A")
    # 预览后新增外部共享引用。
    _link(db, m1, group_b, 0, 2)
    res1 = deletion.confirm_collection_delete(group_a, "A", preview1["token"], False)
    assert res1["ok"] is False and "变化" in res1["error"]
    assert (assets.cache_dir / "A" / "1.png").read_bytes() == bytes1

    # 重新预览后，外部引用组 B 改名 -> 令牌失效。
    preview2 = deletion.preview_collection_delete(group_a, "A")
    db.rename_collection(group_b, "B2")
    res2 = deletion.confirm_collection_delete(group_a, "A", preview2["token"], False)
    assert res2["ok"] is False and "变化" in res2["error"]

    # 重新预览后确认 -> 原图迁移至 B2。
    preview3 = deletion.preview_collection_delete(group_a, "A")
    assert deletion.confirm_collection_delete(
        group_a, "A", preview3["token"], False
    ) == {"ok": True}
    assert db.get_by_id(m1)["rel_path"] == "B2"
    assert (assets.cache_dir / "B2" / "1.png").read_bytes() == bytes1
    assert _membership_rows(db, group_b) == [(m1, 0, 3)]


def test_delete_leaf_keep_preserves_other_groups_and_sets_source_mask(env):
    # 仅删叶组：物理入父组写 1，已有父组成员保序并 |= 1，外部原图写 2，他组不变。
    assets, db, service = env["assets"], env["db"], env["service"]
    parent = db.create_collection("parent", derived=1)
    child = db.create_collection("child", parent, derived=1)
    other = db.create_collection("other", derived=1)

    p_only, _ = _put_meme(assets, db, "parent", "p0.png", (1, 1, 1), "hp0")
    m_in_both_phys, b_bp = _put_meme(
        assets, db, "parent/child", "bp.png", (2, 2, 2), "hbp"
    )
    m_new_phys, b_np = _put_meme(
        assets, db, "parent/child", "np.png", (3, 3, 3), "hnp", tags=["keep"]
    )
    m_ext, b_ext = _put_meme(assets, db, "other", "ext.png", (4, 4, 4), "hext")
    m_other_only, _ = _put_meme(assets, db, "other", "o0.png", (5, 5, 5), "ho0")

    _link(db, p_only, parent, 0, 1)
    _link(db, m_in_both_phys, parent, 1, 2)
    _link(db, m_in_both_phys, child, 0, 1)
    _link(db, m_new_phys, child, 1, 1)
    _link(db, m_new_phys, other, 1, 2)
    _link(db, m_ext, child, 2, 2)
    _link(db, m_ext, other, 2, 1)
    _link(db, m_other_only, other, 0, 1)

    assert service.delete_collection(child) is True
    assert not (assets.cache_dir / "parent" / "child").exists()
    # parent 已有成员保留原 sort_order (0, 1)，m_in_both_phys source_mask 2 -> 3；
    # 新增物理成员 m_new_phys 写 1，新增外部引用 m_ext 写 2。
    assert _membership_rows(db, parent) == [
        (p_only, 0, 1),
        (m_in_both_phys, 1, 3),
        (m_new_phys, 2, 1),
        (m_ext, 3, 2),
    ]
    # other 组顺序和 source_mask 完全不受影响。
    assert _membership_rows(db, other) == [
        (m_other_only, 0, 1),
        (m_new_phys, 1, 2),
        (m_ext, 2, 1),
    ]
    assert db.get_by_id(m_in_both_phys)["rel_path"] == "parent"
    assert db.get_by_id(m_new_phys)["rel_path"] == "parent"
    assert db.get_by_id(m_ext)["rel_path"] == "other"
    assert (assets.cache_dir / "parent" / "bp.png").read_bytes() == b_bp
    assert (assets.cache_dir / "parent" / "np.png").read_bytes() == b_np
    assert (assets.cache_dir / "other" / "ext.png").read_bytes() == b_ext
    assert db.get_meme_tags(m_new_phys) == ["keep"]


def test_delete_top_level_leaf_keep_preserves_other_group_membership(env):
    # 顶层叶组仅删分组：独有图回未分类，共享图移回根目录且另一分组关系和顺序不变。
    assets, db, service = env["assets"], env["db"], env["service"]
    group_a = db.create_collection("A", derived=1)
    group_b = db.create_collection("B", derived=1)
    m_excl, b_excl = _put_meme(assets, db, "A", "excl.png", (1, 1, 1), "he")
    m_shared, b_shared = _put_meme(assets, db, "A", "shared.png", (2, 2, 2), "hs")
    m_b, _ = _put_meme(assets, db, "B", "b.png", (3, 3, 3), "hb")
    _link(db, m_excl, group_a, 0, 1)
    _link(db, m_shared, group_a, 1, 1)
    _link(db, m_b, group_b, 0, 1)
    _link(db, m_shared, group_b, 1, 2)

    assert service.delete_collection(group_a) is True
    assert not (assets.cache_dir / "A").exists()
    assert db.get_by_id(m_excl)["rel_path"] == ""
    assert db.get_by_id(m_shared)["rel_path"] == ""
    assert (assets.cache_dir / "excl.png").read_bytes() == b_excl
    assert (assets.cache_dir / "shared.png").read_bytes() == b_shared
    assert db.meme_collection_ids(m_excl) == []
    assert _membership_rows(db, group_b) == [(m_b, 0, 1), (m_shared, 1, 2)]


def test_batch_delete_members_mixed_and_rejects_non_direct_members(env):
    # 批量组内删除混合独有、物理共享、外部共享与根目录图，并拒绝任何非直接成员。
    assets, db, service = env["assets"], env["db"], env["service"]
    group_a = db.create_collection("A", derived=1)
    child_a = db.create_collection("sub", group_a, derived=1)
    # 不预建 B 目录，验证迁移自动建目录。
    group_b = db.create_collection("B", derived=1)

    m_excl, _ = _put_meme(assets, db, "A", "excl.png", (1, 0, 0), "he", tags=["orphan"])
    m_stay, b_stay = _put_meme(assets, db, "A", "stay.png", (2, 0, 0), "hs")
    m_sh_a, b_sh_a = _put_meme(
        assets, db, "A", "sh_a.png", (3, 0, 0), "hsa", tags=["kept"], favorite=True
    )
    m_sh_b, b_sh_b = _put_meme(assets, db, "B2", "sh_b.png", (4, 0, 0), "hsb")
    group_b2 = db.create_collection("B2", derived=1)
    m_root, b_root = _put_meme(assets, db, "", "root.png", (5, 0, 0), "hr")
    m_child_only, b_child = _put_meme(assets, db, "A/sub", "c.png", (6, 0, 0), "hc")

    _link(db, m_excl, group_a, 0, 1)
    _link(db, m_stay, group_a, 1, 1)
    _link(db, m_sh_a, group_a, 2, 1)
    _link(db, m_sh_a, group_b, 5, 2)
    _link(db, m_sh_b, group_a, 3, 2)
    _link(db, m_sh_b, group_b2, 0, 1)
    _link(db, m_root, group_a, 4, 2)
    _link(db, m_child_only, child_a, 0, 1)

    # 包含非直接成员（子组成员或不存在 ID）整批拒绝且无副作用。
    assert service.delete_collection_memes(group_a, [m_excl, m_child_only]) is False
    assert service.delete_collection_memes(group_a, [m_excl, 999999]) is False
    assert service.delete_collection_memes(group_a, []) is False
    assert db.get_by_id(m_excl) is not None
    assert (assets.cache_dir / "A" / "excl.png").exists()

    # 合法批量（含重复 ID）一次提交。
    assert (
        service.delete_collection_memes(
            group_a, [m_excl, m_excl, m_sh_a, m_sh_b, m_root]
        )
        is True
    )
    assert db.get_by_id(m_excl) is None
    assert not (assets.cache_dir / "A" / "excl.png").exists()
    assert "orphan" not in db.get_all_tags()
    assert "kept" in db.get_all_tags()
    assert _membership_rows(db, group_a) == [(m_stay, 1, 1)]
    assert (assets.cache_dir / "A" / "stay.png").read_bytes() == b_stay
    assert _membership_rows(db, group_b) == [(m_sh_a, 5, 3)]
    assert db.get_by_id(m_sh_a)["rel_path"] == "B"
    assert (assets.cache_dir / "B" / "sh_a.png").read_bytes() == b_sh_a
    assert db.is_favorite(m_sh_a) is True
    assert _membership_rows(db, group_b2) == [(m_sh_b, 0, 1)]
    assert (assets.cache_dir / "B2" / "sh_b.png").read_bytes() == b_sh_b
    assert db.get_by_id(m_root)["rel_path"] == ""
    assert (assets.cache_dir / "root.png").read_bytes() == b_root
    assert db.meme_collection_ids(m_root) == []
    assert (assets.cache_dir / "A" / "sub" / "c.png").read_bytes() == b_child


def test_late_collision_mid_stage_rolls_back_earlier_shared_moves(env):
    # 迁移两张共享图时第二张遇到后发同名文件，第一张必须完整回滚，不覆盖第三方文件。
    assets, db, journal = env["assets"], env["db"], env["journal"]
    group_a = db.create_collection("A", derived=1)
    group_b = db.create_collection("B", derived=1)
    (assets.cache_dir / "B").mkdir()
    m1, b1 = _put_meme(assets, db, "A", "1.png", (1, 1, 1), "h1")
    m2, b2 = _put_meme(assets, db, "A", "2.png", (2, 2, 2), "h2")
    _link(db, m1, group_a, 0, 1)
    _link(db, m2, group_a, 1, 1)
    _link(db, m1, group_b, 0, 2)
    _link(db, m2, group_b, 1, 2)

    record = journal.prepare_members(group_a, [m1, m2])
    # 预留后第三方在目标目录写入 2.png。
    (assets.cache_dir / "B" / "2.png").write_bytes(b"third-party")
    with pytest.raises(RuntimeError, match="delete_stage_conflict"):
        journal.stage(record)
    assert journal.recover() is False
    assert (assets.cache_dir / "B" / "2.png").read_bytes() == b"third-party"
    assert not (assets.cache_dir / "B" / "1.png").exists()
    assert (assets.cache_dir / "A" / "1.png").read_bytes() == b1
    assert (assets.cache_dir / "A" / "2.png").read_bytes() == b2
    assert not journal.path.exists()
    assert _membership_rows(db, group_a) == [(m1, 0, 1), (m2, 1, 1)]


@pytest.mark.parametrize(
    "stage_point", ["after_move_before_rename", "after_stage", "after_commit"]
)
def test_restart_recovery_for_shared_tree_delete(env, stage_point):
    # 模拟整树删除在不同中断点崩溃并重启（关闭重开 DB 与新 Journal）。
    assets, db, config = env["assets"], env["db"], env["config"]
    group_a = db.create_collection("A", derived=1)
    group_b = db.create_collection("B", derived=1)
    m_excl, b_excl = _put_meme(assets, db, "A", "excl.png", (1, 1, 1), "he")
    m_shared, b_shared = _put_meme(assets, db, "A", "shared.png", (2, 2, 2), "hs")
    _link(db, m_excl, group_a, 0, 1)
    _link(db, m_shared, group_a, 1, 1)
    _link(db, m_shared, group_b, 7, 2)

    journal = env["journal"]
    record = journal.prepare_collection(group_a, "A")
    if stage_point == "after_move_before_rename":
        # 仅完成共享原图迁移，目录尚未改名即中断。
        move = record["moves"][0]
        src, dst = journal._paths(record, move)
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.rename(dst)
    else:
        journal.stage(record)
        if stage_point == "after_commit":
            journal.commit_collection(record)

    db.close()
    rebuilt = []
    with closing(MemeDB(config.db_path)) as reopened:
        restarted = DeleteJournal(assets, reopened, lambda: rebuilt.append(True))
        committed = stage_point == "after_commit"
        assert restarted.recover() is committed
        assert restarted.recover() is False
        assert not restarted.path.exists()
        assert not list(assets.cache_dir.glob(".delete-*.tmp"))
        assert not list(assets.data_dir.glob(".ohmymeme-cleanup-*.json"))
        if committed:
            assert rebuilt == [True]
            assert reopened.get_by_id(m_excl) is None
            assert not (assets.cache_dir / "A").exists()
            assert reopened.get_by_id(m_shared)["rel_path"] == "B"
            assert (assets.cache_dir / "B" / "shared.png").read_bytes() == b_shared
            assert _membership_rows(reopened, group_b) == [(m_shared, 7, 3)]
        else:
            assert not rebuilt
            assert reopened.get_by_id(m_excl)["rel_path"] == "A"
            assert reopened.get_by_id(m_shared)["rel_path"] == "A"
            assert (assets.cache_dir / "A" / "excl.png").read_bytes() == b_excl
            assert (assets.cache_dir / "A" / "shared.png").read_bytes() == b_shared
            assert not (assets.cache_dir / "B" / "shared.png").exists()
            assert _membership_rows(reopened, group_b) == [(m_shared, 7, 2)]


@pytest.mark.parametrize("committed", [False, True])
def test_restart_recovery_for_delete_members(env, committed):
    # 模拟组内批量删除在数据库提交前后崩溃重启，恢复后不丢共享图且幂等。
    assets, db, config = env["assets"], env["db"], env["config"]
    group_a = db.create_collection("A", derived=1)
    group_b = db.create_collection("B", derived=1)
    m_excl, b_excl = _put_meme(assets, db, "A", "excl.png", (1, 1, 1), "he")
    m_shared, b_shared = _put_meme(assets, db, "A", "shared.png", (2, 2, 2), "hs")
    _link(db, m_excl, group_a, 0, 1)
    _link(db, m_shared, group_a, 1, 1)
    _link(db, m_shared, group_b, 3, 2)

    journal = env["journal"]
    record = journal.prepare_members(group_a, [m_excl, m_shared])
    journal.stage(record)
    if committed:
        journal.commit_collection(record)

    db.close()
    rebuilt = []
    with closing(MemeDB(config.db_path)) as reopened:
        restarted = DeleteJournal(assets, reopened, lambda: rebuilt.append(True))
        assert restarted.recover() is committed
        assert restarted.recover() is False
        assert not restarted.path.exists()
        assert not list(assets.cache_dir.glob(".delete-*.tmp"))
        if committed:
            assert rebuilt == [True]
            assert reopened.get_by_id(m_excl) is None
            assert reopened.get_by_id(m_shared)["rel_path"] == "B"
            assert (assets.cache_dir / "B" / "shared.png").read_bytes() == b_shared
            assert _membership_rows(reopened, group_a) == []
            assert _membership_rows(reopened, group_b) == [(m_shared, 3, 3)]
        else:
            assert not rebuilt
            assert (assets.cache_dir / "A" / "excl.png").read_bytes() == b_excl
            assert (assets.cache_dir / "A" / "shared.png").read_bytes() == b_shared
            assert not (assets.cache_dir / "B" / "shared.png").exists()
            assert _membership_rows(reopened, group_a) == [
                (m_excl, 0, 1),
                (m_shared, 1, 1),
            ]
            assert _membership_rows(reopened, group_b) == [(m_shared, 3, 2)]


def test_db_commit_failure_rolls_back_shared_moves_and_keeps_integrity(env):
    # 数据库提交触发异常时，已迁移共享图与暂存独有图全部回滚。
    assets, db, service = env["assets"], env["db"], env["service"]
    group_a = db.create_collection("A", derived=1)
    group_b = db.create_collection("B", derived=1)
    m_excl, b_excl = _put_meme(assets, db, "A", "excl.png", (1, 1, 1), "he")
    m_shared, b_shared = _put_meme(assets, db, "A", "shared.png", (2, 2, 2), "hs")
    _link(db, m_excl, group_a, 0, 1)
    _link(db, m_shared, group_a, 1, 1)
    _link(db, m_shared, group_b, 2, 2)

    with db.write_unit() as conn:
        conn.execute(
            "CREATE TRIGGER abort_member_delete BEFORE DELETE ON meme_collections "
            "BEGIN SELECT RAISE(ABORT, 'synthetic_abort'); END"
        )
    assert service.delete_collection_memes(group_a, [m_excl, m_shared]) is False
    assert (assets.cache_dir / "A" / "excl.png").read_bytes() == b_excl
    assert (assets.cache_dir / "A" / "shared.png").read_bytes() == b_shared
    assert not (assets.cache_dir / "B" / "shared.png").exists()
    assert not env["journal"].path.exists()
    assert _membership_rows(db, group_a) == [(m_excl, 0, 1), (m_shared, 1, 1)]
    assert _membership_rows(db, group_b) == [(m_shared, 2, 2)]


def test_missing_shared_original_fails_closed(env):
    # 共享原图在磁盘缺失时拒绝迁移与删除，不破坏任何记录。
    assets, db, service, deletion = (
        env["assets"],
        env["db"],
        env["service"],
        env["deletion"],
    )
    group_a = db.create_collection("A", derived=1)
    group_b = db.create_collection("B", derived=1)
    m_shared, _ = _put_meme(assets, db, "A", "missing.png", (1, 1, 1), "hm")
    _link(db, m_shared, group_a, 0, 1)
    _link(db, m_shared, group_b, 0, 2)
    (assets.cache_dir / "A" / "missing.png").unlink()

    assert service.delete_collection_memes(group_a, [m_shared]) is False
    preview = deletion.preview_collection_delete(group_a, "A")
    res = deletion.confirm_collection_delete(group_a, "A", preview["token"], False)
    assert res["ok"] is False and "缺失" in res["error"]
    assert db.get_by_id(m_shared)["rel_path"] == "A"
    assert _membership_rows(db, group_a) == [(m_shared, 0, 1)]
    assert _membership_rows(db, group_b) == [(m_shared, 0, 2)]
    assert not env["journal"].path.exists()


def test_recovery_target_conflict_preserves_marker_until_resolved(env):
    # 回滚时原位被新文件占用不得覆盖，保留日志并在冲突解除后成功恢复。
    assets, db, journal = env["assets"], env["db"], env["journal"]
    group_a = db.create_collection("A", derived=1)
    group_b = db.create_collection("B", derived=1)
    m_shared, b_shared = _put_meme(assets, db, "A", "shared.png", (2, 2, 2), "hs")
    _link(db, m_shared, group_a, 0, 1)
    _link(db, m_shared, group_b, 0, 2)

    record = journal.prepare_members(group_a, [m_shared])
    journal.stage(record)
    conflict = assets.cache_dir / "A" / "shared.png"
    conflict.write_bytes(b"blocker")

    with pytest.raises(RuntimeError, match="delete_target_conflict"):
        journal.recover()
    assert journal.path.exists()
    assert conflict.read_bytes() == b"blocker"
    assert (assets.cache_dir / "B" / "shared.png").read_bytes() == b_shared

    # 解除冲突后再次恢复成功。
    conflict.unlink()
    assert journal.recover() is False
    assert (assets.cache_dir / "A" / "shared.png").read_bytes() == b_shared
    assert not (assets.cache_dir / "B" / "shared.png").exists()
    assert not journal.path.exists()


@pytest.mark.parametrize("committed", [False, True])
def test_legacy_v3_tree_journal_recovery_and_cleanup_remain_supported(env, committed):
    # 保留旧版 v3 目录删除日志的回滚、前滚及独立清理凭据路径。
    assets, db, journal = env["assets"], env["db"], env["journal"]
    group = db.create_collection("legacy", derived=1)
    m1, b1 = _put_meme(assets, db, "legacy", "old.png", (9, 8, 7), "hold")
    stage_name = f".delete-{'a' * 32}.tmp"
    stage_dir = assets.cache_dir / stage_name
    (assets.cache_dir / "legacy").rename(stage_dir)
    folders, files = snapshot(stage_dir, "legacy")
    v3_record = {
        "version": 3,
        "cache_root": str(assets.cache_dir.resolve()),
        "collection": {"id": group, "path": "legacy"},
        "entries": [
            {"id": m1, "filename": "old.png", "dir": "legacy", "file_hash": "hold"}
        ],
        "folders": folders,
        "files": files,
        "extra": [],
        "has_children": False,
        "stage": stage_name,
    }
    journal.path.write_text(json.dumps(v3_record), encoding="utf-8")
    if committed:
        db.delete_meme(m1)
        db.delete_collection(group)

    assert journal.recover() is committed
    assert not journal.path.exists()
    assert not stage_dir.exists()
    assert not list(assets.data_dir.glob(".ohmymeme-cleanup-*.json"))
    if committed:
        assert not (assets.cache_dir / "legacy").exists()
    else:
        assert (assets.cache_dir / "legacy" / "old.png").read_bytes() == b1


def test_legacy_v3_cleanup_marker_resumes_cleanly(env):
    # 仅留旧版 v3 清理凭据时，resume_cleanup 正常回收暂存且不影响外部文件。
    assets, journal = env["assets"], env["journal"]
    stage_name = f".delete-{'b' * 32}.tmp"
    stage_dir = assets.cache_dir / stage_name
    stage_dir.mkdir()
    (stage_dir / "old.png").write_bytes(b"old")
    folders, files = snapshot(stage_dir, "legacy")
    cleanup_marker = assets.data_dir / f".ohmymeme-cleanup-{'b' * 32}.json"
    cleanup_marker.write_text(
        json.dumps(
            {
                "version": 3,
                "cache_root": str(assets.cache_dir.resolve()),
                "collection": {"id": 99, "path": "legacy"},
                "folders": folders,
                "files": files,
                "stage": stage_name,
            }
        ),
        encoding="utf-8",
    )
    journal.resume_cleanup()
    assert not stage_dir.exists()
    assert not cleanup_marker.exists()
