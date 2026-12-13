import hashlib
import json
import os
from pathlib import Path

import pytest

from ohmymeme.adapters.filesystem.pull_commit import PullCommitService
from ohmymeme.ports.pull_commit import PullRemovalChanged, metadata_matches
from ohmymeme.adapters.filesystem.assets import AssetPaths

_ORIGINAL_HASH = hashlib.sha256(b"original").hexdigest()


class Database:
    def __init__(self):
        self.row = {"id": 1, "filename": "a.png", "rel_path": "", "file_hash": _ORIGINAL_HASH}
        self.fail = False

    def get_by_filename(self, _filename):
        return self.row

    def get_by_id(self, identifier):
        return self.row if self.row is not None and self.row["id"] == identifier else None

    def delete_pull_meme(self, identifier, filename, file_hash, rel_path):
        assert self.row == {
            "id": identifier,
            "filename": filename,
            "rel_path": rel_path,
            "file_hash": file_hash,
        }
        if self.fail:
            raise OSError("delete failed")
        self.row = None
        return True


def _service(assets, database, rebuilt):
    return PullCommitService(
        assets,
        None,
        None,
        lambda: rebuilt.append(True),
        lambda record: metadata_matches(database, record),
    )


def _approved_removal(service, database):
    entry = {"dir": "", "sha256": _ORIGINAL_HASH}
    return service.removal_plan(database, {"a.png": entry})["a.png"]


def test_remove_db_failure_restores_original(tmp_path):
    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    assets.cache_dir.mkdir(parents=True)
    target = assets.cache_dir / "a.png"
    target.write_bytes(b"original")
    database = Database()
    database.fail = True
    service = _service(assets, database, [])
    expected = _approved_removal(service, database)
    with pytest.raises(OSError, match="delete failed"):
        service.remove_local(database, "a.png", expected=expected)
    assert target.read_bytes() == b"original"
    assert not service.journal_path.exists()


@pytest.mark.parametrize("in_place", [False, True])
def test_remove_restores_file_changed_at_the_move_boundary(tmp_path, monkeypatch, in_place):
    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    assets.cache_dir.mkdir(parents=True)
    target = assets.cache_dir / "a.png"
    target.write_bytes(b"original")
    replacement = assets.cache_dir / "replacement.tmp"
    replacement.write_bytes(b"replaced")
    database = Database()
    service = _service(assets, database, [])
    expected = _approved_removal(service, database)
    if in_place:
        # 文件系统报告的属性不变时，仍要验证实际内容。
        monkeypatch.setattr(service, "_stamp", lambda _metadata: expected["stamp"])
    replace = os.replace

    def replace_at_boundary(source, destination):
        if Path(source) == target:
            if in_place:
                target.write_bytes(b"replaced")
            else:
                replace(replacement, target)
        replace(source, destination)

    monkeypatch.setattr(os, "replace", replace_at_boundary)
    with pytest.raises(PullRemovalChanged, match="重新预览"):
        service.remove_local(database, target.name, expected=expected)

    assert target.read_bytes() == b"replaced"
    assert database.row == {"id": 1, "filename": "a.png", "rel_path": "", "file_hash": _ORIGINAL_HASH}
    assert not service.journal_path.exists()
    assert not list(assets.cache_dir.glob("*.bak"))


@pytest.mark.parametrize("committed", [False, True])
def test_interrupted_removal_recovers_using_database_state(tmp_path, committed):
    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    assets.cache_dir.mkdir(parents=True)
    backup = assets.cache_dir / ".a.png.pull-test.bak"
    backup.write_bytes(b"original")
    database = Database()
    if committed:
        database.row = None
    rebuilt = []
    service = _service(assets, database, rebuilt)
    service.journal_path.parent.mkdir(parents=True, exist_ok=True)
    service.journal_path.write_text(json.dumps({
        "version": 2, "operation": "remove", "phase": "remove_pending",
        "cache_root": str(assets.cache_dir.resolve()), "filename": "a.png",
        "dir": "", "id": 1, "backup": backup.name,
    }), encoding="utf-8")
    assert service.recover()
    target = assets.cache_dir / "a.png"
    assert target.exists() is not committed
    if not committed:
        assert target.read_bytes() == b"original"
    assert bool(rebuilt) is committed
    assert not service.journal_path.exists()


def test_delete_commit_then_exception_reports_removed(tmp_path):
    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    assets.cache_dir.mkdir(parents=True)
    (assets.cache_dir / "a.png").write_bytes(b"original")
    database = Database()

    def delete_then_fail(*_identity):
        database.row = None
        raise OSError("after commit")

    database.delete_pull_meme = delete_then_fail
    rebuilt = []
    service = _service(assets, database, rebuilt)
    expected = _approved_removal(service, database)
    assert service.remove_local(database, "a.png", expected=expected)
    assert rebuilt == [True]
    assert not service.journal_path.exists()
    assert not (assets.cache_dir / "a.png").exists()
