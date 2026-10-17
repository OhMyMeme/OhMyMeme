from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.presentation.desktop.window_manager import _LegacyJsApi
from ohmymeme.services.sync import service


@pytest.mark.parametrize("approved", [True, False])
def test_device_confirmation_targets_container_service(approved):
    # 允许和拒绝均提交到持有确认记录的服务实例。
    lan = Mock()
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
