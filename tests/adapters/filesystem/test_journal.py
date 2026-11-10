import json

import pytest

from ohmymeme.core.adapters.filesystem.journal import atomic_json_write


def test_json_write_replaces_existing_value(tmp_path):
    path = tmp_path / "journal.json"
    path.write_text("old")
    atomic_json_write(path, {"phase": "prepared", "name": "目录"})
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "phase": "prepared",
        "name": "目录",
    }
    assert list(tmp_path.iterdir()) == [path]


def test_failed_publish_preserves_old_value_and_foreign_temporary(
    tmp_path, monkeypatch
):
    path = tmp_path / "journal.json"
    path.write_text("old")
    foreign = tmp_path / "journal.json.foreign.tmp"
    foreign.write_text("foreign")

    def fail_replace(*_args):
        raise OSError("replace failed")

    monkeypatch.setattr(
        "ohmymeme.core.adapters.filesystem.journal.os.replace", fail_replace
    )
    with pytest.raises(OSError, match="replace failed"):
        atomic_json_write(path, {"phase": "next"})
    assert path.read_text() == "old"
    assert foreign.read_text() == "foreign"
    assert set(tmp_path.iterdir()) == {path, foreign}


def test_serialization_failure_creates_no_files(tmp_path):
    with pytest.raises(TypeError):
        atomic_json_write(tmp_path / "journal.json", object())
    assert not list(tmp_path.iterdir())
