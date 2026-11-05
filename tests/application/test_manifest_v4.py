"""manifest v4（dir 字段）解析、兼容导出与原子写入测试。"""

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


def test_v5_round_trip_keeps_declared_directory():
    # Given: a v4 manifest declaring a nested directory
    projection = ManifestService().parse_data(_data(5, "group/sub"))

    # When: the projection is serialized and parsed again
    data = projection.to_data()
    reparsed = ManifestService().parse_data(data).to_data()

    # Then: the directory survives both directions and the version is 4
    assert data["version"] == 5
    assert data["memes"][0]["dir"] == "group/sub"
    assert reparsed == data


def test_v4_without_dir_reads_as_root_and_v3_is_rejected():
    projection = ManifestService().parse_data(_data(4))

    assert projection.to_data()["version"] == 5
    assert projection.to_data()["memes"][0]["dir"] == ""
    with pytest.raises(ManifestValidationError) as raised:
        ManifestService().parse_data(_data(3))
    assert raised.value.code == "unsupported_version"


def test_explicit_empty_directory_is_root_and_round_trips():
    projection = ManifestService().parse_data(_data(5, ""))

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
        ManifestService().parse_data(_data(5, dir_path))

    # Then: parsing fails closed with a dedicated code
    assert raised.value.code == "unsafe_dir"


def test_parse_tolerates_unknown_fields_around_dir():
    # Given: extra top-level and per-meme fields beside a valid directory
    data = _data(5, "group", {"extra": 1})
    data["unknown"] = {"nested": True}

    projection = ManifestService().parse_data(data)

    # Then: parsing succeeds and the public shape stays whitelisted
    assert projection.to_data() == {
        "version": 5,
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


@pytest.mark.parametrize("raw", [_data(4), _data(5, ""), _data(5, "group/sub")])
def test_both_manifest_implementations_agree(raw):
    # app 兼容入口与 core 使用同一个解析类型
    assert ManifestService is CoreManifestService
    app_projection = ManifestService().parse_data(raw).to_data()
    core_projection = CoreManifestService().parse_data(raw).to_data()

    # Then: both parse identical input to identical canonical data
    assert app_projection == core_projection


def test_both_manifest_implementations_reject_unsafe_directory():
    for service in (ManifestService(), CoreManifestService()):
        # 两个导入入口均以同一校验异常拒绝非法目录
        with pytest.raises(ValueError) as raised:
            service.parse_data(_data(5, "../up"))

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


@pytest.mark.parametrize("failure", ["serialize", "flush", "fsync", "replace"])
def test_atomic_write_failure_preserves_previous_manifest(tmp_path, monkeypatch, failure):
    # 各发布阶段失败均不覆盖旧清单，也不删除其他写入者的临时文件
    from ohmymeme.core import manifest
    from ohmymeme.core.assets import AssetPaths

    assets = AssetPaths(tmp_path, tmp_path / "cache")
    manifest._write(_data(5, "old"), assets=assets)
    previous = assets.manifest_path.read_bytes()
    foreign_tmp = assets.manifest_path.with_name(assets.manifest_path.name + ".other.tmp")
    foreign_tmp.write_bytes(b"other writer")

    def fail(*args, **kwargs):
        # 模拟序列化、刷新或替换失败
        raise OSError("write failed")

    if failure == "serialize":
        monkeypatch.setattr(manifest.json, "dump", fail)
    elif failure == "flush":
        original_dump = manifest.json.dump

        def fail_flush(data, output, **kwargs):
            # 写入正文后在显式 flush 阶段失败
            original_dump(data, output, **kwargs)
            output.flush = fail

        monkeypatch.setattr(manifest.json, "dump", fail_flush)
    else:
        monkeypatch.setattr(manifest.os, failure, fail)

    with pytest.raises(OSError, match="write failed"):
        manifest._write(_data(5, "new"), assets=assets)

    assert assets.manifest_path.read_bytes() == previous
    assert list(tmp_path.glob("*.tmp")) == [foreign_tmp]
    assert foreign_tmp.read_bytes() == b"other writer"


def test_explicit_manifest_dependencies_never_use_global_getters(tmp_path, monkeypatch):
    # 显式构建、写入与读取全部只消费调用方依赖
    from ohmymeme.core import manifest
    from ohmymeme.core.assets import AssetPaths

    def fail():
        # 若访问全局工厂立即失败
        raise AssertionError("global getter called")

    monkeypatch.setattr(manifest, "get_db", fail)
    monkeypatch.setattr(manifest, "get_config", fail)
    assets = AssetPaths(tmp_path, tmp_path / "cache")
    manifest.build(db=_ManifestDb([{"filename": "owned.png"}]), assets=assets)
    assert manifest.load(assets=assets)["memes"][0]["filename"] == "owned.png"


def test_partial_manifest_dependencies_are_rejected(tmp_path):
    # 不完整注入不得偷偷混用全局依赖
    from ohmymeme.core import manifest
    from ohmymeme.core.assets import AssetPaths

    with pytest.raises(ValueError, match="supplied together"):
        manifest.build(db=_ManifestDb([]))
    with pytest.raises(ValueError, match="supplied together"):
        manifest.build(assets=AssetPaths(tmp_path, tmp_path / "cache"))


def test_concurrent_atomic_writes_use_distinct_temporary_files(tmp_path, monkeypatch):
    # 即使两个兼容调用直接写同一路径，也只发布完整文件并清理自己的临时文件
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from ohmymeme.core import manifest
    from ohmymeme.core.assets import AssetPaths

    assets = AssetPaths(tmp_path, tmp_path / "cache")
    barrier = threading.Barrier(2)
    temporary_names = set()
    names_lock = threading.Lock()
    original_dump = manifest.json.dump

    def overlapping_dump(data, output, **kwargs):
        # 在两份临时文件都打开时重叠写入
        with names_lock:
            temporary_names.add(output.name)
        barrier.wait(timeout=5)
        original_dump(data, output, **kwargs)

    monkeypatch.setattr(manifest.json, "dump", overlapping_dump)
    with ThreadPoolExecutor(max_workers=2) as executor:
        jobs = [
            executor.submit(manifest._write, _data(5, name), assets=assets)
            for name in ("first", "second")
        ]
        for job in jobs:
            job.result(timeout=10)

    assert len(temporary_names) == 2
    assert not list(tmp_path.glob("*.tmp"))
    assert manifest.load(assets=assets)["memes"][0]["dir"] in ("first", "second")
