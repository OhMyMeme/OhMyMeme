from pathlib import Path

from src.qq_labels import label_for


def test_label_priority_and_marked_names():
    assert label_for(Path("abc.jpg"), {"abc": "收到"}) == "收到"
    assert label_for(Path("a" * 32 + ".jpg"), {}) == ""
    assert label_for(Path("点赞.jpg"), {}) == "点赞"
    assert label_for(Path("001_[有名]点赞__ab_c12345_2.jpg"), {}) == "点赞"
    assert label_for(Path("001_[有名]hello__world__abcd1234.jpg"), {}) == "hello__world"
