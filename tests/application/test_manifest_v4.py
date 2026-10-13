"""manifest v4（dir 字段）解析、向后兼容与两份实现一致性测试。"""

import pytest

from ohmymeme.app.manifest_service import ManifestService, ManifestValidationError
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
