import os
from unittest.mock import Mock

import pytest

from ohmymeme.adapters.filesystem.assets import AssetPaths
from ohmymeme.adapters.filesystem.manifest_store import ManifestFiles
from ohmymeme.application.library.manifest import build, load


def test_build_uses_injected_media_and_publishes_before_pruning():
    db = Mock()
    db.search.side_effect = lambda **kwargs: (
        [] if "collection_id" in kwargs else [{"filename": "a.png", "id": 1}]
    )
    db.get_collections.return_value = [(3, "manual", None, 0)]
    db.derived_collection_ids.return_value = set()
    files = Mock()
    files.modified_times.return_value = {("", "a.png"): "17"}
    files.publish.side_effect = lambda _data: db.delete_collection.assert_not_called()

    result = build(db, files)

    assert result[0]["mtime"] == "17"
    files.modified_times.assert_called_once_with([("", "a.png")])
    files.publish.assert_called_once()
    db.delete_collection.assert_called_once_with(3)


def test_portable_duplicate_does_not_link_losing_group_to_winner():
    # 扁平索引只能声明一份同名原图，淘汰行的分组不能指向另一张图。
    rows = [
        {"id": 1, "filename": "Café.png", "rel_path": "A"},
        {"id": 2, "filename": "Cafe\u0301.PNG", "rel_path": "B"},
    ]
    db, files = Mock(), Mock()
    db.search.side_effect = lambda **kw: (
        [rows[kw["collection_id"] - 1]] if "collection_id" in kw else rows
    )
    db.get_collections.return_value = [(1, "A", None, 0), (2, "B", None, 1)]
    db.derived_collection_ids.return_value = set()
    files.modified_times.return_value = {}
    build(db, files)
    data = files.publish.call_args.args[0]
    assert data["version"] == 5
    assert data["collections"] == [{"name": "A", "filenames": ["Café.png"]}]
    db.delete_collection.assert_not_called()


def test_failed_publish_does_not_prune_and_read_failure_returns_empty():
    db = Mock()
    db.search.return_value = []
    db.get_collections.return_value = [(3, "manual", None, 0)]
    db.derived_collection_ids.return_value = set()
    files = Mock()
    files.publish.side_effect = OSError("unavailable")
    files.read.side_effect = OSError("unavailable")
    with pytest.raises(OSError):
        build(db, files)
    db.delete_collection.assert_not_called()
    assert load(files) == {"version": 5, "memes": [], "collections": []}


def test_manifest_mtimes_scan_each_directory_once_and_prefer_direct_path(
    tmp_path, monkeypatch
):
    assets = AssetPaths(tmp_path)
    root = assets.cache_dir
    locations = {
        f".delete-{'a' * 32}.tmp/nested/missing.png": 9,
        "duplicate.png": 10,
        "nested/duplicate.png": 20,
        "nested/one.png": 30,
        "nested/two.png": 40,
    }
    for path, stamp in locations.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
        os.utime(target, (stamp, stamp))
    calls = []
    real_scandir = os.scandir

    def count_scandir(path):
        calls.append(path)
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", count_scandir)
    files = ManifestFiles(assets, Mock())
    assert files.modified_times(
        [
            ("nested", "duplicate.png"),
            ("nested", "one.png"),
            ("old", "duplicate.png"),
            ("old", "two.png"),
            ("", "missing.png"),
            ("..", "unsafe.png"),
        ]
    ) == {
        ("nested", "duplicate.png"): "20",
        ("nested", "one.png"): "30",
        ("old", "duplicate.png"): "10",
        ("old", "two.png"): "40",
    }
    assert calls == [root / "nested", root / "old", root]


def test_build_selects_v5_for_single_group_and_v6_for_shared_or_root_grouped():
    published = []
    files = Mock()
    files.modified_times.return_value = {}
    files.publish.side_effect = published.append

    single_db = Mock()
    single_db.derived_collection_ids.return_value = {1, 2}
    single_db.get_collections.return_value = [
        (1, "TG-1", None, 0),
        (2, "pack-a", 1, 0),
    ]
    single_db.search.side_effect = lambda **kwargs: (
        [{"id": 1, "filename": "1.webp", "rel_path": "TG-1/pack-a"}]
        if kwargs.get("collection_id") == 2
        else []
        if "collection_id" in kwargs
        else [{"id": 1, "filename": "1.webp", "rel_path": "TG-1/pack-a"}]
    )

    build(single_db, files)
    assert published[-1]["version"] == 5

    shared_db = Mock()
    shared_db.derived_collection_ids.return_value = {1, 2, 3}
    shared_db.get_collections.return_value = [
        (1, "TG-1", None, 0),
        (2, "pack-a", 1, 0),
        (3, "pack-b", 1, 1),
    ]
    rows = [
        {"id": 1, "filename": "1.webp", "rel_path": "TG-1/pack-a"},
        {"id": 2, "filename": "2.webp", "rel_path": "TG-1/pack-a"},
        {"id": 3, "filename": "3.webp", "rel_path": "TG-1/pack-a"},
        {"id": 4, "filename": "4.webp", "rel_path": "TG-1/pack-b"},
        {"id": 5, "filename": "5.webp", "rel_path": "TG-1/pack-b"},
    ]
    by_collection = {
        1: [],
        2: [rows[0], rows[1], rows[2]],
        3: [rows[3], rows[2], rows[4]],
    }
    shared_db.search.side_effect = lambda **kwargs: (
        by_collection[kwargs["collection_id"]]
        if "collection_id" in kwargs
        else rows
    )

    build(shared_db, files)
    assert published[-1]["version"] == 6
    assert len(published[-1]["memes"]) == 5
    children = published[-1]["collections"][0]["children"]
    assert children == [
        {"name": "pack-a", "filenames": ["1.webp", "2.webp", "3.webp"]},
        {"name": "pack-b", "filenames": ["4.webp", "3.webp", "5.webp"]},
    ]

    root_grouped_db = Mock()
    root_grouped_db.derived_collection_ids.return_value = {1}
    root_grouped_db.get_collections.return_value = [(1, "pack-a", None, 0)]
    root_grouped_db.search.side_effect = lambda **kwargs: (
        [{"id": 1, "filename": "root.webp", "rel_path": ""}]
        if kwargs.get("collection_id") == 1 or "collection_id" not in kwargs
        else []
    )

    build(root_grouped_db, files)
    assert published[-1]["version"] == 6
