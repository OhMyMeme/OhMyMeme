import pytest

from ohmymeme.adapters.sqlite.store import MemeDB


def test_write_unit_commits_multiple_records_without_reentering_lock(tmp_path):
    db = MemeDB(tmp_path / "memes.db")
    try:
        with db.write_unit() as conn:
            first = db.add_meme_in_unit(conn, filename="one.png", file_hash="a")
            second = db.add_meme_in_unit(conn, filename="two.png", file_hash="b")
        assert first != second
        assert db.get_by_hash("a")["id"] == first
        assert db.get_by_hash("b")["id"] == second
    finally:
        db.close()


def test_write_unit_rolls_back_all_records_on_error(tmp_path):
    db = MemeDB(tmp_path / "memes.db")
    try:
        with pytest.raises(RuntimeError):
            with db.write_unit() as conn:
                db.add_meme_in_unit(conn, filename="one.png", file_hash="a")
                raise RuntimeError("abort")
        assert db.get_by_hash("a") is None
    finally:
        db.close()


def test_add_meme_in_unit_requires_active_transaction(tmp_path):
    db = MemeDB(tmp_path / "memes.db")
    try:
        with pytest.raises(ValueError, match="active_write_unit_required"):
            db.add_meme_in_unit(db._get_conn(), filename="one.png")
    finally:
        db.close()


def test_nested_write_unit_fails_without_deadlocking(tmp_path):
    db = MemeDB(tmp_path / "memes.db")
    try:
        with db.write_unit():
            with pytest.raises(RuntimeError, match="nested_write_unit"):
                with db.write_unit():
                    pass
    finally:
        db.close()
