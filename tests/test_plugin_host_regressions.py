from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.presentation.desktop.window_manager import _LegacyJsApi
from ohmymeme.services.sync import service


@pytest.mark.parametrize("approved", [True, False])
def test_device_confirmation_targets_container_service(approved):
    # 允许和拒绝均提交到持有确认记录的服务实例。
    lan = Mock()
    lan.confirm_device.return_value = True
    api = _LegacyJsApi.__new__(_LegacyJsApi)
    api._webui = SimpleNamespace(_container=SimpleNamespace(lan=lan))
    assert api.lan_confirm_device(approved, "device-one") == {"ok": True}
    lan.confirm_device.assert_called_once_with(approved, "device-one")


@pytest.mark.parametrize("failure", ["missing", "connect", "close"])
def test_download_index_cleans_temp_after_backend_failure(
    tmp_path, monkeypatch, failure
):
    # 后端创建、连接和关闭失败都不能泄漏临时索引。
    monkeypatch.setattr(
        service, "_runtime_config", lambda: SimpleNamespace(data_dir=tmp_path)
    )
    monkeypatch.setattr(service, "_remote_root", lambda cfg: "/memes")
    backend = Mock()
    backend.file_exists.return_value = False
    if failure == "missing":
        monkeypatch.setattr(
            service, "_get_backend", Mock(side_effect=service.SyncError("missing"))
        )
    else:
        monkeypatch.setattr(service, "_get_backend", lambda: backend)
        getattr(backend, failure).side_effect = OSError(failure)
    with pytest.raises((service.SyncError, OSError)):
        service.download_index()
    assert not list(tmp_path.glob(".remote-index-*"))
    if failure != "missing":
        backend.close.assert_called_once()


def test_pull_connection_failure_clears_previous_progress(monkeypatch):
    # 下载尚未取得清单时失败也必须结束本轮进度。
    monkeypatch.setattr(
        service, "_runtime_config", lambda: {"sync_remove_local": False}
    )
    monkeypatch.setattr(
        service, "_pull_with_commit", Mock(side_effect=service.SyncError("missing"))
    )
    service._update_sync_state(status="done", files_done=42)
    with pytest.raises(service.SyncError, match="missing"):
        service._pull_impl()
    state = service.get_sync_progress()
    assert state["status"] == "error"
    assert state["files_done"] == 0
    assert state["error"] == "missing"


def test_sync_instances_do_not_share_progress():
    # 实例进度既不污染另一实例，也不继承旧模块入口状态。
    first = service.SyncService(None, None, None, None, None)
    second = service.SyncService(None, None, None, None, None)
    with first._bind(None):
        service._update_sync_state(status="uploading", files_done=3)
        service._increment_sync_progress(files_add=2, bytes_add=100)
    assert first.get_sync_progress()["files_done"] == 5
    assert second.get_sync_progress()["status"] == "idle"
    assert second.get_sync_progress()["bytes_done"] == 0
    snapshot = first.get_sync_progress()
    snapshot["failed_items"].append({"filename": "not-persisted"})
    assert first.get_sync_progress()["failed_items"] == []


def test_startup_cleanup_uses_injected_root_and_preserves_unowned_files(
    tmp_path, monkeypatch
):
    # 清理不混入全局 Config，也不通配删除用户 tmp 或恢复 journal 暂存。
    monkeypatch.setattr(
        service, "get_config", Mock(side_effect=AssertionError("global config"))
    )
    owned = tmp_path / ".remote-index-test.json"
    user = tmp_path / "user.tmp"
    recovery = tmp_path / ".pull-stage-test.tmp"
    for path in (owned, user, recovery):
        path.write_bytes(b"data")
    assert service.cleanup_stale_temp_files(SimpleNamespace(data_dir=tmp_path)) == 1
    assert not owned.exists()
    assert user.exists() and recovery.exists()
