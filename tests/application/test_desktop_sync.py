from unittest.mock import Mock

from ohmymeme.application.sync.desktop import DesktopSync
from ohmymeme.presentation.desktop.api.controllers.sync import SyncController


def test_transfer_refresh_and_failure():
    # 设置窗口拉取成功刷新；异常保留失败项，不触发刷新。
    sync, refresh = Mock(), Mock()
    sync.pull.return_value = {"downloaded": 1}
    sync.get_sync_progress.return_value = {"failed_items": ["a"]}
    controller = SyncController(DesktopSync(sync, {}, Mock(), refresh), True)
    assert controller.sync_pull(True) == {"downloaded": 1, "ok": True}
    sync.pull.assert_called_once_with(remove_local=True)
    refresh.assert_called_once_with()
    sync.push.side_effect = RuntimeError("offline")
    assert controller.sync_push(False) == {
        "ok": False,
        "error": "offline",
        "failed_files": ["a"],
    }
    refresh.assert_called_once_with()


def test_automatic_and_status():
    # 连接已选中时先取清单再拉取；状态只比较本地远端集合。
    sync, library = Mock(), Mock()
    sync.download_index.return_value = {"memes": [{"filename": "a"}]}
    sync.pull.return_value = {"downloaded": 1}
    library.get_all_meme_filenames.return_value = ["a", "b"]
    actions = DesktopSync(
        sync,
        {
            "sync_connection": {"id": "x"},
            "sync_auto_fetch_index": True,
            "sync_auto_sync": True,
        },
        library,
        Mock(),
    )
    assert actions.automatic() == {"fetched": True, "synced": True, "error": ""}
    assert actions.status() == {
        "ok": True,
        "synced": False,
        "local_count": 2,
        "remote_count": 1,
        "local_extra": 1,
        "local_missing": 0,
    }
