from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.application.sync import pull, service, transfer
from ohmymeme.application.sync.cancellation import CancellationToken


@pytest.mark.parametrize("failure", ["missing", "connect", "close"])
def test_download_index_cleans_temp_after_backend_failure(
    tmp_path, monkeypatch, failure
):
    # 后端创建、连接和关闭失败都不能泄漏临时索引。
    backend = Mock()
    backend.file_exists.return_value = False
    if failure == "missing":
        factory = Mock(side_effect=service.SyncError("missing"))
    else:
        factory = Mock(return_value=backend)
        getattr(backend, failure).side_effect = OSError(failure)
    ctx = SimpleNamespace(
        config=SimpleNamespace(data_dir=tmp_path), backend_factory=factory
    )
    with pytest.raises((service.SyncError, OSError)):
        transfer.download_index(ctx, CancellationToken())
    assert not list(tmp_path.glob(".remote-index-*"))
    if failure != "missing":
        backend.close.assert_called_once()


def test_pull_connection_failure_clears_previous_progress(monkeypatch):
    # 下载尚未取得清单时失败也必须结束本轮进度。
    monkeypatch.setattr(
        pull, "_pull_with_commit", Mock(side_effect=service.SyncError("missing"))
    )
    sync = service.SyncService(None, None, None, None, None, object(), lambda *_: None)
    with sync._bind(None):
        sync._status.update(status="done", files_done=42)
        with pytest.raises(service.SyncError, match="missing"):
            pull.pull(sync._context())
    state = sync.get_sync_progress()
    assert state["status"] == "error"
    assert state["files_done"] == 0
    assert state["error"] == "missing"


def test_sync_instances_do_not_share_progress():
    # 实例进度既不污染另一实例，也不继承旧模块入口状态。
    first = service.SyncService(None, None, None, None, None, object(), lambda *_: None)
    second = service.SyncService(None, None, None, None, None, object(), lambda *_: None)
    with first._bind(None):
        first._context().status.update(status="uploading", files_done=3)
        first._context().status.increment(files_add=2, bytes_add=100)
    assert first.get_sync_progress()["files_done"] == 5
    assert second.get_sync_progress()["status"] == "idle"
    assert second.get_sync_progress()["bytes_done"] == 0
    snapshot = first.get_sync_progress()
    snapshot["failed_items"].append({"filename": "not-persisted"})
    assert first.get_sync_progress()["failed_items"] == []


def test_sync_helpers_require_bound_runtime():
    for helper in (service._require_runtime, service._get_backend):
        with pytest.raises(service.SyncError, match="未绑定"):
            helper()


def test_sync_progress_explicitly_shared_with_workers():
    sync = service.SyncService(None, None, None, None, None, object(), lambda *_: None)
    other = service.SyncService(None, None, None, None, None, object(), lambda *_: None)
    with sync._bind(None), ThreadPoolExecutor(max_workers=2) as pool:
        context = sync._context()
        futures = [
            pool.submit(context.status.increment, 1, 10)
            for _ in range(20)
        ]
        for future in futures:
            future.result()
        with pytest.raises(service.SyncError, match="未绑定"):
            pool.submit(service._require_runtime).result()
    assert sync.get_sync_progress()["files_done"] == 20
    assert sync.get_sync_progress()["bytes_done"] == 200
    assert other.get_sync_progress()["files_done"] == 0


def test_sync_status_public_operations_and_snapshot():
    status = service.SyncStatus()
    status.reset("upload", 4, 100)
    status.update(status="uploading", failed_items=[{"filename": "a"}])
    assert status.increment(files_add=1, bytes_add=25) == 0.25
    snapshot = status.snapshot()
    assert (snapshot["direction"], snapshot["files_total"], snapshot["bytes_done"]) == (
        "upload",
        4,
        25,
    )
    snapshot["failed_items"].clear()
    assert status.snapshot()["failed_items"] == [{"filename": "a"}]
    status.reset("download", 2, 10)
    assert status.snapshot()["failed_items"] == []
    assert status.snapshot()["files_done"] == 0


def test_startup_cleanup_uses_injected_root_and_preserves_unowned_files(
    tmp_path, monkeypatch
):
    # 清理不混入全局 Config，也不通配删除用户 tmp 或恢复 journal 暂存。
    owned = tmp_path / ".remote-index-test.json"
    user = tmp_path / "user.tmp"
    recovery = tmp_path / ".pull-stage-test.tmp"
    for path in (owned, user, recovery):
        path.write_bytes(b"data")
    from ohmymeme.adapters.filesystem.sync_temp import cleanup_stale_temp_files

    assert cleanup_stale_temp_files(tmp_path) == 1
    assert not owned.exists()
    assert user.exists() and recovery.exists()
