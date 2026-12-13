from unittest.mock import Mock

from ohmymeme.presentation.desktop.api.controllers.settings import SettingsController


def test_settings_and_storage_delegate_without_io():
    # 保存及重置把热键提交能力交给设置用例，存储调用单独转发。
    settings, hotkey, storage = Mock(), Mock(), Mock()
    settings.save_settings.return_value = "Ctrl+K"
    settings.reset_settings.return_value = {"hotkey": "Ctrl+N"}
    storage.apply.return_value = {"ok": True}
    controller = SettingsController(settings, hotkey, lambda: storage, Mock(), Mock())
    assert controller.save_settings({"x": 1})
    assert controller.reset_settings() == {"hotkey": "Ctrl+N"}
    settings.save_settings.assert_called_once_with({"x": 1}, hotkey)
    settings.reset_settings.assert_called_once_with(hotkey)
    assert controller.apply_storage_dir("somewhere", True) == {"ok": True}
    storage.apply.assert_called_once_with("somewhere", True)
    settings.save_settings.side_effect = ValueError("invalid")
    assert controller.save_settings({}) is False
    settings.reset_settings.side_effect = ValueError("hotkey_change_failed")
    assert controller.reset_settings() == {"ok": False}


def test_backup_picker_and_service_paths():
    # 取消和失败不调用备份服务；确认后使用服务完成实际操作。
    backup = Mock()
    picker = Mock(side_effect=[None, [], ["folder"], [], ["backup.zip"]])
    backup.set_directory.return_value = {"ok": True}
    backup.start.return_value = {"ok": True}
    backup.restore_listed.return_value = {"ok": True}
    controller = SettingsController(Mock(), Mock(), Mock(), lambda: backup, picker)
    assert controller.backup_pick_dir() == {"ok": False, "error": "dialog failed"}
    assert controller.backup_pick_dir() == {"ok": False, "cancelled": True}
    assert controller.backup_pick_dir() == {"ok": True}
    backup.set_directory.assert_called_once_with("folder")
    assert controller.backup_pick_zip() == {"ok": False, "cancelled": True}
    assert controller.backup_restore("")["ok"] is False
    backup.start.assert_not_called()
    assert controller.backup_pick_zip() == {"ok": True, "path": "backup.zip"}
    assert controller.backup_restore("backup.zip") == {"ok": True}
    backup.start.assert_called_once_with("backup.zip")
    assert controller.backup_restore_listed("OhMyMeme-backup-example.zip") == {"ok": True}
    backup.restore_listed.assert_called_once_with("OhMyMeme-backup-example.zip")
    assert picker.call_count == 5


def test_backup_delete_reports_missing():
    # 文件不存在的兼容错误映射不泄漏到控制器外。
    backup = Mock()
    backup.delete.side_effect = FileNotFoundError()
    controller = SettingsController(Mock(), Mock(), Mock(), lambda: backup, Mock())
    assert controller.backup_delete("missing.zip") == {
        "ok": False,
        "error": "备份文件不存在",
    }
