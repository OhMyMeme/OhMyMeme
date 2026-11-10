from unittest.mock import Mock

import pytest

from ohmymeme.application.library.manifest import build, load


def test_build_uses_injected_media_and_publishes_before_pruning():
    db = Mock()
    db.search.side_effect = lambda **kwargs: (
        [] if "collection_id" in kwargs else [{"filename": "a.png", "id": 1}]
    )
    db.get_collections.return_value = [(3, "manual", None, 0)]
    db.derived_collection_ids.return_value = set()
    files = Mock()
    files.modified_time.return_value = "17"
    files.publish.side_effect = lambda _data: db.delete_collection.assert_not_called()

    result = build(db, files)

    assert result[0]["mtime"] == "17"
    files.modified_time.assert_called_once_with("a.png", "")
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
