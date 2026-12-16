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
