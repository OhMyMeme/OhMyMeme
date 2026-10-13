"""manifest v4（dir 字段）解析、向后兼容与两份实现一致性测试。"""

import pytest

from ohmymeme.app.manifest_service import ManifestService, ManifestValidationError
from ohmymeme.core.config import Config
from ohmymeme.core.manifest_format import ManifestService as CoreManifestService


def _data(version, dir_path=None, extra=None):
    entry = {
        "filename": "a.png",
        "name": "a",
        "sha256": "a" * 64,
        "file_size": 1,
        "mtime": "1",
        "sort_order": 0,
    }
    if dir_path is not None:
        entry["dir"] = dir_path
    if extra:
        entry.update(extra)
    return {"version": version, "memes": [entry], "collections": []}


def test_v4_round_trip_keeps_declared_directory():
    # Given: a v4 manifest declaring a nested directory
    projection = ManifestService().parse_data(_data(4, "group/sub"))

    # When: the projection is serialized and parsed again
    data = projection.to_data()
    reparsed = ManifestService().parse_data(data).to_data()

    # Then: the directory survives both directions and the version is 4
    assert data["version"] == 4
    assert data["memes"][0]["dir"] == "group/sub"
    assert reparsed == data


def test_v2_and_v3_without_dir_are_read_as_root():
    for version in (2, 3):
        projection = ManifestService().parse_data(_data(version))

        assert projection.to_data()["version"] == 4
        assert projection.to_data()["memes"][0]["dir"] == ""


def test_explicit_empty_directory_is_root_and_round_trips():
    projection = ManifestService().parse_data(_data(4, ""))

    assert projection.to_data()["memes"][0]["dir"] == ""


@pytest.mark.parametrize(
    "dir_path",
    [
        "/abs",
        "a\\b",
        "../up",
        "a//b",
        ".hidden",
        "a/./b",
        "C:",
        "C:/x",
        "a/../b",
        "x" * 65,
        "/".join(["a" * 60] * 5),
        5,
    ],
)
def test_parse_rejects_unsafe_directory(dir_path):
    # Given/When: a manifest declaring an unsafe relative directory
    with pytest.raises(ManifestValidationError) as raised:
        ManifestService().parse_data(_data(4, dir_path))

    # Then: parsing fails closed with a dedicated code
    assert raised.value.code == "unsafe_dir"


def test_parse_tolerates_unknown_fields_around_dir():
    # Given: extra top-level and per-meme fields beside a valid directory
    data = _data(4, "group", {"extra": 1})
    data["unknown"] = {"nested": True}

    projection = ManifestService().parse_data(data)

    # Then: parsing succeeds and the public shape stays whitelisted
    assert projection.to_data() == {
        "version": 4,
        "memes": [
            {
                "filename": "a.png",
                "name": "a",
                "sha256": "a" * 64,
                "file_size": 1,
                "mtime": "1",
                "sort_order": 0,
                "dir": "group",
            }
        ],
        "collections": [],
    }


@pytest.mark.parametrize("raw", [_data(2), _data(3, ""), _data(4, "group/sub")])
def test_both_manifest_implementations_agree(raw):
    # Given: the app-layer service and the legacy core duplicate
    app_projection = ManifestService().parse_data(raw).to_data()
    core_projection = CoreManifestService().parse_data(raw).to_data()

    # Then: both parse identical input to identical canonical data
    assert app_projection == core_projection


def test_both_manifest_implementations_reject_unsafe_directory():
    for service in (ManifestService(), CoreManifestService()):
        # 两份实现各自定义校验异常，均以 ValueError 子类与同一 code 拒绝
        with pytest.raises(ValueError) as raised:
            service.parse_data(_data(4, "../up"))

        assert raised.value.code == "unsafe_dir"


class _ManifestDb:
    """build() 所需的最小假数据库。"""

    def __init__(self, rows):
        self._rows = rows

    def search(self, keyword="", tags=None, limit=999999, collection_id=None):
        return list(self._rows)

    def get_collections(self):
        return []

    def delete_collection(self, collection_id):
        pass


def _build_memes(tmp_path, monkeypatch, rows):
    # 用最小假库驱动 build()，返回写出的 memes 列表
    from ohmymeme.core.manifest import build

    config = Config(tmp_path / "config.json", tmp_path / "data")
    monkeypatch.setattr("ohmymeme.core.manifest.get_config", lambda: config)
    monkeypatch.setattr("ohmymeme.core.manifest.get_db", lambda: _ManifestDb(rows))
    return build()


def test_build_declares_distinct_directories_for_distinct_filenames(tmp_path, monkeypatch):
    # Given: 两个不同目录下的不同文件名（收敛后的常态）
    rows = [
        {"id": 1, "filename": "one.png", "rel_path": "alpha"},
        {"id": 2, "filename": "two.png", "rel_path": "beta"},
    ]

    # When: manifest 重建
    memes = _build_memes(tmp_path, monkeypatch, rows)

    # Then: 两条都进 manifest，各自带自己的目录
    assert sorted((m["filename"], m["dir"]) for m in memes) == [
        ("one.png", "alpha"),
        ("two.png", "beta"),
    ]


def test_build_guards_unconverged_duplicate_names(tmp_path, monkeypatch, caplog):
    # Given: 未收敛的同名两行，分处不同目录且深度并列
    import logging

    rows = [
        {"id": 3, "filename": "dup.png", "rel_path": "alpha"},
        {"id": 7, "filename": "dup.png", "rel_path": "beta"},
    ]

    # When: 未收敛就直接重建 manifest
    with caplog.at_level(logging.WARNING, "ohmymeme.core.manifest"):
        memes = _build_memes(tmp_path, monkeypatch, rows)

    # Then: 只声明最小 id 的一条并告警，避免远端扁平目录互相覆盖
    assert [(m["filename"], m["dir"]) for m in memes] == [("dup.png", "alpha")]
    assert any("同名未收敛" in message for message in caplog.messages)
