from unittest.mock import Mock

import pytest

from ohmymeme.application.sync.desktop import DesktopSync
from ohmymeme.presentation.desktop.api.controllers.sync import SyncController


def test_transfer_refresh_and_failure():
    # 设置窗口拉取成功刷新；异常保留失败项，不触发刷新。
    sync, refresh = Mock(), Mock()
    sync.pull.return_value = {"downloaded": 1, "committed": True}
    controller = SyncController(DesktopSync(sync, {}, Mock(), refresh), True)
    assert controller.sync_pull(True, "approved") == {"downloaded": 1, "committed": True, "outcome": "completed"}
    sync.pull.assert_called_once_with(remove_local=True, approval="approved")
    refresh.assert_called_once_with()
    sync.push.side_effect = RuntimeError("offline")
    assert controller.sync_push(False, "approved") == {
        "outcome": "failed",
        "error": "offline",
    }
    refresh.assert_called_once_with()


@pytest.mark.parametrize("approval", [None, "", "  "])
def test_desktop_refuses_unapproved_transfer_and_orphan_delete(approval):
    sync = Mock()
    actions = DesktopSync(sync, {}, Mock(), Mock())
    for direction in ("push", "pull"):
        assert actions.transfer(direction, True, approval=approval)["outcome"] == "failed"
    assert actions.orphans(True, approval)["outcome"] == "failed"
    assert not sync.mock_calls


def test_default_desktop_orphan_scan_is_strict():
    sync = Mock()
    sync.cleanup_remote_orphans.return_value = {"ok": True, "approval": "scanned", "orphans": []}
    actions = DesktopSync(sync, {}, Mock(), Mock())
    assert actions.orphans()["approval"] == "scanned"
    sync.cleanup_remote_orphans.assert_called_once_with(delete=False, approval=None)


def test_automatic_and_status():
    # 自动同步的选项一次交给服务；状态只比较本地远端集合。
    sync, library = Mock(), Mock()
    sync.download_index.return_value = {"memes": [{"filename": "a"}]}
    sync.automatic.return_value = {"fetched": True, "synced": True, "error": ""}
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
    assert actions.automatic() == {"fetched": True, "synced": True, "error": ""}
    sync.automatic.assert_called_once_with(fetch=True, sync=True, remove=False)
    assert actions.status() == {
        "ok": True,
        "synced": False,
        "local_count": 2,
        "remote_count": 1,
        "local_extra": 1,
        "local_missing": 0,
    }
    sync.download_index.assert_called_with(read_only=True)


def test_automatic_removes_local_only_after_explicit_opt_in():
    sync = Mock()
    actions = DesktopSync(
        sync,
        {"sync_connection": {"id": "x"}, "sync_auto_sync": True, "sync_auto_remove_local": True},
        Mock(),
        Mock(),
    )
    actions.automatic()
    sync.automatic.assert_called_once_with(fetch=False, sync=True, remove=True)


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
    sync.pull.return_value = {"downloaded": 2, "committed": True, "cancelled": True, "partial": True}
    actions = DesktopSync(sync, {}, Mock(), refresh)
    result = actions.transfer("pull", True, True, "approved")
    sync.pull.assert_called_once_with(remove_local=True, approval="approved")
    assert result["outcome"] == "cancelled"
    assert result["downloaded"] == 2
    refresh.assert_called_once()
