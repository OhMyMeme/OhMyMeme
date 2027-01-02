import zipfile
from types import SimpleNamespace

from src.zip_source import iter_zip


def test_zip_keeps_labels_and_never_extracts_paths(tmp_path):
    path = tmp_path / "a.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("../../pack/001_[有名]报告__终稿.png", b"a")
        z.writestr("[无名]风景.jpg", b"b")
        z.writestr("metadata.json", "{}")
    totals = []
    ctx = SimpleNamespace(
        options={"archive": path}, set_total=totals.append, cancelled=lambda: False
    )
    assert list(iter_zip(ctx)) == [
        {"data": b"a", "name": "001_[有名]报告__终稿", "pack_name": "pack"},
        {"data": b"b", "name": "[无名]风景", "pack_name": ""},
    ]
    assert totals == [2] and list(tmp_path.iterdir()) == [path]
