import errno
import hashlib
import io
import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest
from PIL import Image

from ohmymeme.domain.manifest import (
    ManifestMeme,
    ManifestProjection,
    ManifestService,
)
from ohmymeme.adapters.filesystem.pull_commit import PullCommitService
from ohmymeme.adapters.filesystem import pull_commit as pull_commit_module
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


def test_new_target_created_at_before_write_is_never_overwritten(tmp_path):
    assets = AssetPaths(tmp_path / "data", tmp_path / "custom-cache")
    apply = Mock()
    service = PullCommitService(assets, apply, Mock(), Mock())
    target = assets.cache_dir / "asset.png"
    data = _png((255, 0, 0, 255))
    with pytest.raises(PullCommitError, match="重新预览"):
        service.commit(_projection(data), _download(data), before_write=lambda: target.write_bytes(b"foreign"))
    assert target.read_bytes() == b"foreign"
    assert not service.journal_path.exists()
    assert not list(assets.cache_dir.glob(".pull-stage-*"))
    apply.assert_not_called()


def test_second_target_conflict_rolls_back_only_published_first_file(tmp_path, monkeypatch):
    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    service = PullCommitService(assets, Mock(), Mock(), Mock())
    data = _png((255, 0, 0, 255))
    document = _projection(data).to_data()
    document["memes"].append({**document["memes"][0], "filename": "second.png", "sort_order": 1})
    projection = ManifestService().parse_data(document)
    real_link = os.link

    def conflict(source, destination):
        if Path(destination).name == "second.png":
            Path(destination).write_bytes(data)
        real_link(source, destination)

    monkeypatch.setattr(os, "link", conflict)
    with pytest.raises(PullCommitError, match="重新预览"):
        service.commit(projection, _download(data))
    assert not (assets.cache_dir / "asset.png").exists()
    assert (assets.cache_dir / "second.png").read_bytes() == data
    assert not service.journal_path.exists()
    assert not list(assets.cache_dir.glob(".pull-stage-*"))


def test_rollback_rechecks_identity_if_first_target_is_swapped_during_rollback(tmp_path, monkeypatch):
    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    service = PullCommitService(assets, Mock(), Mock(), Mock())
    data = _png((255, 0, 0, 255))
    document = _projection(data).to_data()
    document["memes"].append({**document["memes"][0], "filename": "second.png", "sort_order": 1})
    real_link, real_replace = os.link, os.replace

    def second_conflict(source, destination):
        if Path(destination).name == "second.png":
            Path(destination).write_bytes(b"second foreign file")
        real_link(source, destination)

    def swap_first(source, destination):
        if Path(destination).suffix == ".rollback":
            Path(source).unlink()
            Path(source).write_bytes(data)
        real_replace(source, destination)

    monkeypatch.setattr(os, "link", second_conflict)
    monkeypatch.setattr(os, "replace", swap_first)
    with pytest.raises(PullCommitError, match="重新预览"):
        service.commit(ManifestService().parse_data(document), _download(data))
    assert (assets.cache_dir / "asset.png").read_bytes() == data
    assert (assets.cache_dir / "second.png").read_bytes() == b"second foreign file"
    assert not service.journal_path.exists()
    assert not list(assets.cache_dir.glob(".pull-stage-*"))


def test_backup_and_foreign_target_survive_conflict_until_recovery_can_restore(tmp_path, monkeypatch):
    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    assets.cache_dir.mkdir()
    target = assets.cache_dir / "asset.png"
    target.write_bytes(b"original")
    service = PullCommitService(assets, Mock(), Mock(), Mock())
    data = _png((255, 0, 0, 255))
    real_link = os.link

    def conflict(source, destination):
        if Path(source).name.startswith(".pull-stage-") and Path(destination) == target:
            assert not target.exists()
            target.write_bytes(b"foreign")
        real_link(source, destination)

    monkeypatch.setattr(os, "link", conflict)
    with pytest.raises(PullCommitError, match="保留原件备份"):
        service.commit(_projection(data), _download(data))
    backup = next(assets.cache_dir.glob(".asset.png.pull-*.bak"))
    assert backup.read_bytes() == b"original"
    with pytest.raises(PullCommitError, match="保留原件备份"):
        service.recover()
    assert target.read_bytes() == b"foreign"
    assert service.journal_path.exists()

    target.rename(assets.cache_dir / "foreign.png")
    assert service.recover()
    assert target.read_bytes() == b"original"
    assert (assets.cache_dir / "foreign.png").read_bytes() == b"foreign"
    assert not service.journal_path.exists()


def test_hardlink_success_before_journal_update_is_recoverable(tmp_path, monkeypatch):
    class Crash(BaseException):
        pass

    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    service = PullCommitService(assets, Mock(), Mock(), Mock())
    data = _png((255, 0, 0, 255))
    write = service._write_journal

    def interrupt(record):
        if record["entries"][0]["state"] == "replaced":
            raise Crash()
        write(record)

    monkeypatch.setattr(service, "_write_journal", interrupt)
    with pytest.raises(Crash):
        service.commit(_projection(data), _download(data))
    assert json.loads(service.journal_path.read_text(encoding="utf-8"))["entries"][0]["state"] == "pending"
    assert (assets.cache_dir / "asset.png").read_bytes() == data
    assert service.recover()
    assert not (assets.cache_dir / "asset.png").exists()
    assert not list(assets.cache_dir.glob(".pull-stage-*"))


@pytest.mark.parametrize("has_original", [False, True])
def test_unsupported_hardlink_does_not_fall_back_to_replacing_target(tmp_path, monkeypatch, has_original):
    assets = AssetPaths(tmp_path / "data", tmp_path / "custom-cache")
    service = PullCommitService(assets, Mock(), Mock(), Mock())
    data = _png((255, 0, 0, 255))
    target = assets.cache_dir / "asset.png"
    if has_original:
        assets.cache_dir.mkdir()
        target.write_bytes(b"original")

    def unsupported(source, destination):
        parent = Path(source).parent
        assert parent == Path(destination).parent
        assert parent == assets.cache_dir or parent.parent == assets.cache_dir
        raise OSError(errno.EXDEV, "different volume")

    monkeypatch.setattr(os, "link", unsupported)
    monkeypatch.setattr(pull_commit_module, "_rename_noreplace", unsupported)
    with pytest.raises(PullCommitError, match="原子排他重命名"):
        service.commit(_projection(data), _download(data))
    if has_original:
        assert target.read_bytes() == b"original"
    else:
        assert not target.exists()
    assert not service.journal_path.exists()
    assert not list(assets.cache_dir.glob(".asset.png.pull-*.bak"))


def _without_hardlinks(monkeypatch):
    def unsupported(_source, _destination):
        raise OSError(errno.ENOTSUP, "hardlinks unavailable")

    monkeypatch.setattr(os, "link", unsupported)


@pytest.mark.parametrize("has_original", [False, True])
def test_exclusive_rename_publishes_when_cache_does_not_support_links(tmp_path, monkeypatch, has_original):
    _without_hardlinks(monkeypatch)
    assets = AssetPaths(tmp_path / "data", tmp_path / "custom-cache")
    target = assets.cache_dir / "asset.png"
    if has_original:
        assets.cache_dir.mkdir()
        target.write_bytes(b"original")
    service = PullCommitService(assets, Mock(), Mock(), Mock())
    data = _png((255, 0, 0, 255))
    normal = 1_700_000_000_000_000_000

    def download(meme, stage):
        _download(data)(meme, stage)
        os.utime(stage, ns=(normal, normal))
        return True

    def write_manifest(_projection):
        assert target.stat().st_mtime_ns == normal

    service._write_manifest.side_effect = write_manifest
    assert service.commit(_projection(data), download)["ok"]
    assert target.read_bytes() == data
    assert not service.journal_path.exists()
    assert not list(target.parent.glob(".pull-stage-*"))


def test_exclusive_rename_refuses_new_target_at_publish_boundary(tmp_path, monkeypatch):
    _without_hardlinks(monkeypatch)
    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    target = assets.cache_dir / "asset.png"
    service = PullCommitService(assets, Mock(), Mock(), Mock())
    data = _png((255, 0, 0, 255))
    with pytest.raises(PullCommitError, match="重新预览"):
        service.commit(_projection(data), _download(data), before_write=lambda: target.write_bytes(b"foreign"))
    assert target.read_bytes() == b"foreign"
    assert not service.journal_path.exists()


@pytest.mark.parametrize("foreign_replaced_target", [False, True])
def test_rename_crash_before_completion_record_uses_identity_and_digest(tmp_path, monkeypatch, foreign_replaced_target):
    class Crash(BaseException):
        pass

    _without_hardlinks(monkeypatch)
    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    assets.cache_dir.mkdir()
    target = assets.cache_dir / "asset.png"
    target.write_bytes(b"original")
    service = PullCommitService(assets, Mock(), Mock(), Mock())
    data = _png((255, 0, 0, 255))
    write = service._write_journal
    real_rename, real_lstat, real_utime = pull_commit_module._rename_noreplace, Path.lstat, os.utime
    changed_inodes = {}
    rename_destinations = []
    normal = 1_700_000_000_000_000_000

    class FileStat:
        def __init__(self, actual, inode):
            self.actual = actual
            self.st_ino = inode

        def __getattr__(self, name):
            return getattr(self.actual, name)

    def lstat(path, *args, **kwargs):
        actual = real_lstat(path, *args, **kwargs)
        return FileStat(actual, changed_inodes.get(path, actual.st_ino))

    def moving_rename(source, destination):
        source, destination = Path(source), Path(destination)
        previous_inode = source.lstat().st_ino
        real_rename(source, destination)
        changed_inodes.pop(source, None)
        changed_inodes[destination] = previous_inode + 1
        assert destination.lstat().st_ino != previous_inode
        rename_destinations.append(destination)

    def quantized_utime(path, times=None, *, ns=None):
        if ns is None:
            return real_utime(path, times)
        atime, mtime = ns
        return real_utime(path, ns=(atime, mtime // 2_000_000_000 * 2_000_000_000))

    def download(meme, stage):
        _download(data)(meme, stage)
        os.utime(stage, ns=(normal, normal))
        return True

    monkeypatch.setattr(Path, "lstat", lstat)
    monkeypatch.setattr(pull_commit_module, "_rename_noreplace", moving_rename)
    monkeypatch.setattr(os, "utime", quantized_utime)
    monkeypatch.setattr(pull_commit_module.secrets, "randbelow", lambda _: 12345)

    def interrupt(record):
        if record["entries"][0]["state"] == "replaced":
            raise Crash()
        write(record)

    monkeypatch.setattr(service, "_write_journal", interrupt)
    with pytest.raises(Crash):
        service.commit(_projection(data), download)
    journal = json.loads(service.journal_path.read_text(encoding="utf-8"))
    assert journal["publication"] == "rename"
    assert journal["entries"][0]["state"] == "backed_up"
    assert journal["entries"][0]["stage_mtime"] == normal
    assert journal["entries"][0]["rename_marker"] == target.stat().st_mtime_ns
    assert target.stat().st_mtime_ns == (473385600 + 12344) * 1_000_000_000
    assert not (assets.cache_dir / journal["entries"][0]["stage"]).exists()

    if foreign_replaced_target:
        foreign = assets.cache_dir / "foreign.png"
        foreign.write_bytes(data)
        os.utime(foreign, ns=(normal, normal))
        os.replace(foreign, target)
        changed_inodes.pop(target, None)
        with pytest.raises(PullCommitError, match="保留现场"):
            service.recover()
        assert target.read_bytes() == data
        assert target.stat().st_mtime_ns == normal
        assert service.journal_path.exists()
        target.rename(foreign)

    assert service.recover()
    assert target.read_bytes() == b"original"
    assert target in rename_destinations[:-1]
    assert rename_destinations[-1] == target
    assert any(path.suffix == ".rollback" for path in rename_destinations) is not foreign_replaced_target
    assert not service.journal_path.exists()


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


@pytest.mark.parametrize("hardlinks_available", [True, False])
def test_recover_restores_directory_entry_recorded_in_journal(tmp_path, monkeypatch, hardlinks_available):
    if not hardlinks_available:
        _without_hardlinks(monkeypatch)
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
                            "sha256": hashlib.sha256(b"new").hexdigest(),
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
