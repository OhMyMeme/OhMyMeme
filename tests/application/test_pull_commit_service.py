import hashlib
import io
import json

import pytest
from PIL import Image

from ohmymeme.domain.manifest import (
    ManifestMeme,
    ManifestProjection,
    ManifestService,
)
from ohmymeme.adapters.filesystem.pull_commit import PullCommitService
from ohmymeme.ports.pull_commit import PullCommitError
from ohmymeme.adapters.filesystem.assets import AssetPaths


def _png(color):
    output = io.BytesIO()
    Image.new("RGBA", (1, 1), color).save(output, "PNG")
    return output.getvalue()


def _projection(data):
    digest = hashlib.sha256(data).hexdigest()
    raw = json.dumps(
        {
            "version": 5,
            "memes": [
                {
                    "filename": "asset.png",
                    "name": "asset",
                    "sha256": digest,
                    "file_size": len(data),
                    "mtime": "1",
                    "sort_order": 0,
                    "dir": "",
                }
            ],
            "collections": [],
        }
    ).encode()
    return ManifestService().parse_json(raw)


def _download(data):
    def download(_meme, destination):
        destination.write_bytes(data)
        return True

    return download


def test_commit_restores_existing_file_and_leaves_durable_journal_when_metadata_fails(tmp_path):
    data_dir = tmp_path / "data"
    assets = AssetPaths(data_dir, data_dir / "cache")
    assets.cache_dir.mkdir(parents=True)
    target = assets.cache_dir / "asset.png"
    target.write_bytes(b"old")
    service = PullCommitService(
        assets,
        lambda _projection: (_ for _ in ()).throw(OSError("db unavailable")),
        lambda _projection: None,
        lambda: None,
    )

    with pytest.raises(PullCommitError, match="metadata_failed"):
        service.commit(_projection(_png((255, 0, 0, 255))), _download(_png((255, 0, 0, 255))))

    assert target.read_bytes() == b"old"
    assert json.loads(service.journal_path.read_text(encoding="utf-8"))["phase"] == "needs_recovery"


def test_commit_keeps_database_and_rebuilds_manifest_on_restart_after_manifest_failure(tmp_path):
    data_dir = tmp_path / "data"
    assets = AssetPaths(data_dir, data_dir / "cache")
    writes = []
    metadata = []
    service = PullCommitService(
        assets,
        metadata.append,
        lambda _projection: (_ for _ in ()).throw(OSError("manifest replace failed")),
        lambda: writes.append("rebuilt"),
    )
    data = _png((0, 255, 0, 255))

    with pytest.raises(PullCommitError, match="manifest_failed"):
        service.commit(_projection(data), _download(data))

    assert (assets.cache_dir / "asset.png").read_bytes() == data
    assert metadata
    assert service.recover() is True
    assert writes == ["rebuilt"]
    assert not service.journal_path.exists()


def test_invalid_staging_has_no_file_or_metadata_mutation(tmp_path):
    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    metadata = []
    writes = []
    service = PullCommitService(assets, metadata.append, writes.append, lambda: None)
    projection = _projection(_png((0, 0, 255, 255)))

    with pytest.raises(PullCommitError, match="invalid_staged_asset"):
        service.commit(projection, _download(b"not an image"))

    assert metadata == []
    assert writes == []
    assert not list(assets.cache_dir.glob(".pull-stage-*.tmp"))
    assert not service.journal_path.exists()


def test_mismatched_remote_hash_has_no_file_or_metadata_mutation(tmp_path):
    # Given: a staged image declared with a different canonical remote digest
    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    data = _png((0, 0, 255, 255))
    metadata = []
    writes = []
    service = PullCommitService(assets, metadata.append, writes.append, lambda: None)
    projection = ManifestService().parse_data(
        {
            "version": 5,
            "memes": [
                {
                    "filename": "asset.png",
                    "name": "asset",
                    "sha256": "a" * 64,
                    "file_size": len(data),
                    "mtime": "1",
                    "sort_order": 0,
                    "dir": "",
                }
            ],
            "collections": [],
        }
    )

    # When: staged byte verification compares actual content to that digest
    with pytest.raises(PullCommitError, match="invalid_staged_asset"):
        service.commit(projection, _download(data))

    # Then: no target, metadata, manifest, or journal is created
    assert not (assets.cache_dir / "asset.png").exists()
    assert metadata == []
    assert writes == []
    assert not service.journal_path.exists()


@pytest.mark.parametrize("error", [ValueError("download failed"), KeyboardInterrupt()])
def test_download_exception_cleans_all_owned_staging(tmp_path, error):
    # 下载中断同时回收已验证文件和当前尚未登记的暂存文件。
    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    metadata = []
    writes = []
    service = PullCommitService(assets, metadata.append, writes.append, lambda: None)
    data = _png((0, 0, 255, 255))
    projection = _projection(data)
    document = projection.to_data()
    document["memes"].append(
        dict(document["memes"][0], filename="second.png", sort_order=1)
    )
    projection = ManifestService().parse_data(document)
    calls = []

    def download(meme, destination):
        # 第二次下载失败时，第一张图片也尚未发布。
        destination.write_bytes(data)
        calls.append(meme.filename)
        if len(calls) == 2:
            raise error
        return True

    with pytest.raises(type(error)):
        service.commit(projection, download)

    assert calls == ["asset.png", "second.png"]
    assert metadata == []
    assert writes == []
    assert not list(assets.cache_dir.glob(".pull-stage-*.tmp"))
    assert not list(assets.cache_dir.glob("*.png"))
    assert not service.journal_path.exists()


def test_staging_cleanup_failure_preserves_download_error(tmp_path, monkeypatch):
    # 单个文件被占用时继续回收其余暂存，并保留原始下载异常。
    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    service = PullCommitService(assets, lambda _: None, lambda _: None, lambda: None)
    stages = []
    unlink = type(assets.cache_dir).unlink

    def fail_owned_unlink(path, *args, **kwargs):
        # 仅模拟本次下载产生的暂存文件被占用。
        if path in stages:
            raise PermissionError("stage busy")
        return unlink(path, *args, **kwargs)

    def download(_meme, destination):
        # 下载已经写入部分数据后失败。
        destination.write_bytes(b"partial")
        stages.append(destination)
        raise ValueError("download interrupted")

    monkeypatch.setattr(type(assets.cache_dir), "unlink", fail_owned_unlink)
    with pytest.raises(ValueError, match="download interrupted"):
        service.commit(_projection(_png((0, 0, 255, 255))), download)
    assert stages[0].exists()
    assert not service.journal_path.exists()


def test_cancel_after_file_replacement_finishes_durable_commit(tmp_path, monkeypatch):
    # 发布边界后不再抛取消，以免把已提交的数据伪报为无变更。
    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    metadata = []
    writes = []
    service = PullCommitService(assets, metadata.append, writes.append, lambda: None)
    requested = []
    replace = service._replace_staged

    def replace_then_cancel(record):
        # 模拟文件发布完成时收到取消请求。
        replace(record)
        requested.append(True)

    monkeypatch.setattr(service, "_replace_staged", replace_then_cancel)
    data = _png((0, 0, 255, 255))
    result = service.commit(
        _projection(data), _download(data), cancelled=lambda: bool(requested)
    )

    assert result["ok"] is True
    assert metadata and writes
    assert (assets.cache_dir / "asset.png").read_bytes() == data
    assert not service.journal_path.exists()
    assert not list(assets.cache_dir.glob(".pull-stage-*.tmp"))


def test_cancel_at_pull_precommit_boundary_leaves_no_ghosts(tmp_path):
    # Given: a fully valid staged pull and a cancellation at the documented pre-commit boundary
    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    data = _png((0, 0, 255, 255))
    metadata = []
    writes = []
    service = PullCommitService(assets, metadata.append, writes.append, lambda: None)

    # When: cancellation is observed after validation but before journal/file replacement
    with pytest.raises(PullCommitError, match="cancelled"):
        service.commit(_projection(data), _download(data), cancelled=lambda: True)

    # Then: every durable state remains untouched and staging is removed
    assert metadata == []
    assert writes == []
    assert not (assets.cache_dir / "asset.png").exists()
    assert not list(assets.cache_dir.glob(".pull-stage-*.tmp"))
    assert not service.journal_path.exists()


def test_cleanup_failure_retains_only_a_recoverable_cleanup_marker(tmp_path, monkeypatch):
    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    data = _png((20, 30, 40, 255))
    service = PullCommitService(assets, lambda _projection: None, lambda _projection: None, lambda: None)
    monkeypatch.setattr(service, "_cleanup", lambda _record: (_ for _ in ()).throw(OSError("cleanup")))

    result = service.commit(_projection(data), _download(data))

    assert result == {"ok": True, "cleanup_pending": True, "skipped": []}
    assert json.loads(service.journal_path.read_text(encoding="utf-8"))["phase"] == "cleanup_pending"


def test_corrupt_journal_fails_closed_without_deleting_cache(tmp_path):
    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    assets.cache_dir.mkdir(parents=True)
    target = assets.cache_dir / "keep.png"
    target.write_bytes(b"keep")
    service = PullCommitService(assets, lambda _projection: None, lambda _projection: None, lambda: None)
    service.journal_path.parent.mkdir(parents=True)
    service.journal_path.write_text("{", encoding="utf-8")

    with pytest.raises(PullCommitError, match="invalid_journal"):
        service.recover()

    assert target.read_bytes() == b"keep"
    assert service.journal_path.exists()


def test_forged_journal_stage_cannot_delete_unrelated_cache_file(tmp_path):
    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    assets.cache_dir.mkdir(parents=True)
    keep = assets.cache_dir / "keep.png"
    keep.write_bytes(b"keep")
    service = PullCommitService(assets, lambda _projection: None, lambda _projection: None, lambda: None)
    service.journal_path.parent.mkdir(parents=True)
    service.journal_path.write_text(
        json.dumps({"version": 1, "phase": "staged", "entries": [{"filename": "asset.png", "stage": "keep.png", "backup": "", "had_original": False}]}),
        encoding="utf-8",
    )

    with pytest.raises(PullCommitError, match="invalid_journal"):
        service.recover()

    assert keep.read_bytes() == b"keep"


def _projection_in_dir(data, dir_path, filename="asset.png"):
    digest = hashlib.sha256(data).hexdigest()
    return ManifestService().parse_data(
        {
            "version": 5,
            "memes": [
                {
                    "filename": filename,
                    "name": "asset",
                    "sha256": digest,
                    "file_size": len(data),
                    "mtime": "1",
                    "sort_order": 0,
                    "dir": dir_path,
                }
            ],
            "collections": [],
        }
    )


def test_commit_lands_file_inside_declared_directory(tmp_path):
    # Given: a v4 projection declaring a nested target directory
    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    data = _png((10, 20, 30, 255))
    service = PullCommitService(assets, lambda _p: None, lambda _p: None, lambda: None)

    # When: the entry is committed
    result = service.commit(_projection_in_dir(data, "group/sub"), _download(data))

    # Then: the file lands in the nested directory and nowhere else
    assert result == {"ok": True, "cleanup_pending": False, "skipped": []}
    assert (assets.cache_dir / "group" / "sub" / "asset.png").read_bytes() == data
    assert not (assets.cache_dir / "asset.png").exists()


def test_commit_skips_unsafe_directory_without_failing_other_entries(tmp_path):
    # Given: one entry with a traversal directory and one valid entry
    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    safe = _png((1, 2, 3, 255))
    unsafe = _png((4, 5, 6, 255))
    projection = ManifestProjection(
        (
            ManifestMeme(
                "bad.png",
                "bad",
                hashlib.sha256(unsafe).hexdigest(),
                len(unsafe),
                "1",
                0,
                "../escape",
            ),
            ManifestMeme(
                "good.png",
                "good",
                hashlib.sha256(safe).hexdigest(),
                len(safe),
                "1",
                1,
                "group",
            ),
        ),
        (),
    )
    service = PullCommitService(assets, lambda _p: None, lambda _p: None, lambda: None)

    def download(meme, destination):
        destination.write_bytes(unsafe if meme.filename == "bad.png" else safe)
        return True

    # When: the batch is committed
    result = service.commit(projection, download)

    # Then: only the unsafe entry is skipped and reported
    assert result["skipped"] == [
        {"filename": "bad.png", "status": "error", "error": "远端目录非法，已跳过"}
    ]
    assert (assets.cache_dir / "group" / "good.png").read_bytes() == safe
    assert not (assets.cache_dir / "bad.png").exists()
    assert not list(assets.cache_dir.glob(".pull-stage-*.tmp"))


def test_recover_restores_directory_entry_recorded_in_journal(tmp_path):
    # Given: an interrupted replace inside a directory with a staged backup
    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    target_dir = assets.cache_dir / "group"
    target_dir.mkdir(parents=True)
    target = target_dir / "asset.png"
    target.write_bytes(b"new")
    backup = assets.cache_dir / ".asset.png.pull-abc.bak"
    backup.write_bytes(b"old")
    service = PullCommitService(assets, lambda _p: None, lambda _p: None, lambda: None)
    service.journal_path.parent.mkdir(parents=True)
    service.journal_path.write_text(
        json.dumps(
            {
                "version": 2,
                "cache_root": str(assets.cache_dir.resolve()),
                "phase": "files_replaced",
                "metadata": {
                    "version": 5,
                    "memes": [
                        {
                            "filename": "asset.png",
                            "name": "asset",
                            "sha256": "a" * 64,
                            "file_size": 1,
                            "mtime": "1",
                            "sort_order": 0,
                            "dir": "group",
                        }
                    ],
                    "collections": [],
                },
                "entries": [
                    {
                        "filename": "asset.png",
                        "dir": "group",
                        "stage": ".pull-stage-1.tmp",
                        "backup": ".asset.png.pull-abc.bak",
                        "state": "replaced",
                        "had_original": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    # When: recovery runs
    assert service.recover() is True

    # Then: the nested target is restored and the journal cleared
    assert target.read_bytes() == b"old"
    assert not backup.exists()
    assert not service.journal_path.exists()




def test_remote_dir_map_takes_deepest_group_and_keeps_declared_dir():
    from ohmymeme.application.sync.plan import _remote_dir_map

    # Given: the same filename inside several groups and a v4 declared directory
    duplicate = {
        "version": 4,
        "memes": [{"filename": "dup.png"}],
        "collections": [
            {
                "name": "A",
                "filenames": ["dup.png"],
                "children": [
                    {
                        "name": "B",
                        "filenames": ["dup.png"],
                        "children": [{"name": "C", "filenames": ["dup.png"]}],
                    }
                ],
            },
            {"name": "Z", "filenames": ["dup.png"]},
        ],
    }
    tied = {
        "version": 4,
        "memes": [{"filename": "dup.png"}],
        "collections": [
            {"name": "First", "filenames": ["dup.png"]},
            {"name": "Second", "filenames": ["dup.png"]},
        ],
    }
    declared = {
        "version": 4,
        "memes": [{"filename": "dup.png", "dir": "Explicit"}],
        "collections": [{"name": "A", "filenames": ["dup.png"]}],
    }

    # When/Then: deepest wins, ties keep the first occurrence, declarations win
    assert _remote_dir_map(duplicate) == {"dup.png": "A/B/C"}
    assert _remote_dir_map(tied) == {"dup.png": "First"}
    assert _remote_dir_map(declared) == {"dup.png": "Explicit"}
