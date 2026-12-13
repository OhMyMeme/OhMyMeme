from unittest.mock import Mock

import pytest

from ohmymeme.application.sync.desktop import DesktopSync
from ohmymeme.presentation.desktop.api.controllers.sync import SyncController

TARGET = '["another.plugin","arbitrary.store"]'


def test_transfer_refresh_and_failure():
    # 设置窗口拉取成功刷新；异常保留失败项，不触发刷新。
    sync, refresh = Mock(), Mock()
    sync.pull.return_value = {"downloaded": 1, "committed": True}
    controller = SyncController(DesktopSync(sync, {}, Mock(), refresh), True)
    assert controller.sync_pull(True, "approved", TARGET) == {
        "downloaded": 1,
        "committed": True,
        "outcome": "completed",
    }
    sync.pull.assert_called_once_with(
        remove_local=True, approval="approved", target=TARGET
    )
    refresh.assert_called_once_with()
    sync.push.side_effect = RuntimeError("offline")
    assert controller.sync_push(False, "approved", TARGET) == {
        "outcome": "failed",
        "error": "offline",
    }
    refresh.assert_called_once_with()


@pytest.mark.parametrize("approval", [None, "", "  "])
def test_desktop_refuses_unapproved_transfer_and_orphan_delete(approval):
    sync = Mock()
    actions = DesktopSync(sync, {}, Mock(), Mock())
    for direction in ("push", "pull"):
        assert (
            actions.transfer(direction, True, approval=approval)["outcome"] == "failed"
        )
    assert actions.orphans(True, approval)["outcome"] == "failed"
    assert not sync.mock_calls


def test_desktop_maintenance_requires_target_and_passes_it_to_service():
    sync = Mock()
    sync.cleanup_remote_orphans.return_value = {
        "ok": True,
        "approval": "scanned",
        "orphans": [],
    }
    sync.sync_test.return_value = "ok"
    sync.delete_all_remote.return_value = {"ok": True}
    actions = DesktopSync(sync, {}, Mock(), Mock())
    assert actions.preview("push")["error"] == "请选择同步目标"
    assert actions.transfer("pull", approval="approved")["outcome"] == "failed"
    assert actions.orphans()["outcome"] == "failed"
    assert actions.orphans(True, "scanned")["outcome"] == "failed"
    assert not actions.status()["ok"]
    assert not actions.delete_remote()["ok"]
    assert actions.test() == "请选择同步目标"
    assert not sync.mock_calls
    assert actions.orphans(target=TARGET)["approval"] == "scanned"
    sync.cleanup_remote_orphans.assert_called_once_with(
        delete=False, approval=None, target=TARGET
    )
    assert actions.delete_remote(TARGET)["ok"]
    sync.delete_all_remote.assert_called_once_with(target=TARGET)
    assert actions.test(TARGET) == "ok"
    sync.sync_test.assert_called_once_with(target=TARGET)


def test_automatic_and_status():
    # 自动同步的选项一次交给服务；状态只比较本地远端集合。
    sync, library = Mock(), Mock()
    sync.download_index.return_value = {"memes": [{"filename": "a"}]}
    sync.automatic.return_value = {
        "fetched": True,
        "synced": True,
        "error": "",
        "results": [],
    }
    library.get_all_meme_filenames.return_value = ["a", "b"]
    actions = DesktopSync(
        sync,
        {
            "sync_connection": {"id": "x"},
            "sync_auto_fetch_index": True,
            "sync_auto_sync": True,
            "sync_remove_local": True,
        },
        library,
        Mock(),
    )
    assert actions.automatic() == sync.automatic.return_value
    sync.automatic.assert_called_once_with()
    assert actions.status(TARGET) == {
        "ok": True,
        "synced": False,
        "local_count": 2,
        "remote_count": 1,
        "local_extra": 1,
        "local_missing": 0,
    }
    sync.download_index.assert_called_with(read_only=True, target=TARGET)


def test_controller_passes_the_selected_target_to_preview_and_transfer():
    sync = Mock()
    sync.push.return_value = {"uploaded": 1}
    sync.pull.return_value = {"downloaded": 1}
    controller = SyncController(DesktopSync(sync, {}, Mock(), Mock()))
    target = '["another.plugin","arbitrary.store"]'
    controller.sync_preview("pull", False, target)
    controller.sync_push(False, "approved", target)
    controller.sync_pull(False, "approved", target)
    sync.preview.assert_called_once_with("pull", False, target)
    sync.push.assert_called_once_with(
        delete_remote=False, approval="approved", target=target
    )
    sync.pull.assert_called_once_with(
        remove_local=False, approval="approved", target=target
    )


def test_confirmed_transfer_retains_partial_and_cancelled_results():
    sync, refresh = Mock(), Mock()
    sync.pull.return_value = {
        "downloaded": 2,
        "committed": True,
        "cancelled": True,
        "partial": True,
    }
    actions = DesktopSync(sync, {}, Mock(), refresh)
    result = actions.transfer("pull", True, True, "approved", TARGET)
    sync.pull.assert_called_once_with(
        remove_local=True, approval="approved", target=TARGET
    )
    assert result["outcome"] == "cancelled"
    assert result["downloaded"] == 2
    refresh.assert_called_once()
