"""Validated settings-window bridge facade."""

from ohmymeme.presentation.contracts.bridge import SETTINGS_BRIDGE_CONTRACT

from .controllers.imports import ImportController
from .controllers.media import MediaController
from .controllers.settings import SettingsController
from .controllers.sync import SyncController
from .controllers.system import SystemController
from .controllers.window import WindowController
from .facade_base import FacadeBase

_SETTINGS_CONTROLLER_METHODS = (
    SettingsController.get_settings,
    SettingsController.save_settings,
    SettingsController.reset_settings,
    SettingsController.get_storage_info,
    SettingsController.pick_storage_dir,
    SettingsController.apply_storage_dir,
    SettingsController.backup_get_info,
    SettingsController.backup_pick_dir,
    SettingsController.backup_delete,
    SettingsController.backup_create,
    SettingsController.backup_pick_zip,
    SettingsController.backup_restore,
    SettingsController.backup_restore_listed,
    SettingsController.backup_progress,
)

_SYNC_METHODS = (
    SyncController.get_sync_progress,
    SyncController.sync_push,
    SyncController.sync_pull,
    SyncController.sync_preview,
    SyncController.sync_test,
    SyncController.delete_all_cloud,
    SyncController.get_remote_orphans,
    SyncController.check_sync_status,
)

_SYSTEM_METHODS = (
    SystemController.export_logs,
    SystemController.get_current_version,
    SystemController.check_update,
    SystemController.start_download,
    SystemController.get_download_progress,
    SystemController.run_downloaded_installer,
    SystemController.download_update,
)

_WINDOW_METHODS = (
    WindowController.refresh_memes,
    WindowController.refresh_tags,
    WindowController.refresh_collections,
    WindowController.move_window,
    WindowController.start_window_drag,
    WindowController.close_settings,
)


class SettingsBridgeFacade(FacadeBase):
    """Preserve the historical settings-window SettingsApi ABI."""

    _surface = "settings"

    def __init__(self, webui, settings) -> None:
        # 直接绑定 API 实现，不经窗口模块回指。
        self._bindings = {}
        self._media = webui._container.create_media_controller(webui._library, webui)
        self._bindings["delete_all_local"] = MediaController.delete_all_local.__get__(
            self._media, MediaController
        )
        self._settings_controller = webui._container.create_settings_controller(
            webui, settings
        )
        self._imports = webui._container.create_import_controller(
            webui._library,
            lambda *args: webui._do_import(*args),
            webui,
            "settings",
        )
        self._sync_controller = webui._container.create_sync_controller(webui, True)
        self._system = webui._container.create_system_controller(webui, True)
        self._window = webui._container.create_window_controller(webui, "settings")
        self._bindings.update(
            {
                method.__name__: method.__get__(self._window, WindowController)
                for method in _WINDOW_METHODS
            }
        )
        self._bindings.update(
            {
                method.__name__: method.__get__(self._system, SystemController)
                for method in _SYSTEM_METHODS
            }
        )
        self._bindings.update(
            {
                method.__name__: method.__get__(self._sync_controller, SyncController)
                for method in _SYNC_METHODS
            }
        )
        self._bindings["import_memes"] = ImportController.import_memes.__get__(
            self._imports, ImportController
        )
        self._bindings.update(
            {
                method.__name__: method.__get__(
                    self._settings_controller, SettingsController
                )
                for method in _SETTINGS_CONTROLLER_METHODS
            }
        )
        self._contract = SETTINGS_BRIDGE_CONTRACT
        self._webui = webui
        self._cfg = webui._cfg
        self._library = webui._library
        self._settings = settings
        self._sync = webui._container.sync

    def get_settings(self) -> dict:
        return self._call("get_settings", (), {})

    def refresh_memes(self):
        return self._call("refresh_memes", (), None)

    def refresh_tags(self):
        return self._call("refresh_tags", (), None)

    def refresh_collections(self):
        return self._call("refresh_collections", (), None)

    def save_settings(self, settings: dict):
        return self._call("save_settings", (settings,), None)

    def reset_settings(self) -> dict:
        return self._call("reset_settings", (), {})

    def move_window(self, dx: int, dy: int):
        return self._call("move_window", (dx, dy), None)

    def start_window_drag(self, button: int, root_x: int, root_y: int) -> bool:
        return self._call("start_window_drag", (button, root_x, root_y), False)

    def export_logs(self) -> dict:
        return self._call("export_logs", (), {"ok": False})

    def get_storage_info(self):
        return self._call("get_storage_info", (), {})

    def pick_storage_dir(self):
        return self._call("pick_storage_dir", (), {"ok": False})

    def apply_storage_dir(self, path, move_files=False):
        return self._call("apply_storage_dir", (path, move_files), {"ok": False})

    def import_memes(self) -> dict:
        return self._call("import_memes", (), {"ok": False})

    def close_settings(self):
        return self._call("close_settings", (), None)

    def get_current_version(self) -> str:
        return self._call("get_current_version", (), "")

    def check_update(self, debug=False, force=False) -> dict:
        return self._call("check_update", (debug, force), {"pending": False})

    def start_download(self, url: str) -> bool:
        return self._call("start_download", (url,), False)

    def get_download_progress(self) -> dict:
        return self._call("get_download_progress", (), {})

    def run_downloaded_installer(self) -> bool:
        return self._call("run_downloaded_installer", (), False)

    def download_update(self, url: str) -> dict:
        return self._call(
            "download_update", (url,), {"ok": False, "error": "download failed"}
        )

    def get_sync_progress(self) -> dict:
        return self._call("get_sync_progress", (), {})

    def sync_preview(
        self, direction: str, option: bool | None = None, target: str | None = None
    ) -> dict:
        return self._call("sync_preview", (direction, option, target), {})

    def sync_push(
        self,
        delete_remote: bool | None = None,
        approval: str | None = None,
        target: str | None = None,
    ) -> dict:
        return self._call(
            "sync_push",
            (delete_remote, approval, target),
            {"ok": False, "error": "sync failed", "failed_files": []},
        )

    def sync_pull(
        self,
        remove_local: bool | None = None,
        approval: str | None = None,
        target: str | None = None,
    ) -> dict:
        return self._call(
            "sync_pull",
            (remove_local, approval, target),
            {"ok": False, "error": "sync failed", "failed_files": []},
        )

    def sync_test(self, target: str | None = None) -> str:
        return self._call("sync_test", (target,), "")

    def delete_all_local(self) -> dict:
        return self._call("delete_all_local", (), {"ok": False})

    def delete_all_cloud(self, target: str | None = None) -> dict:
        return self._call("delete_all_cloud", (target,), {"ok": False})

    def get_remote_orphans(
        self,
        delete: bool = False,
        approval: str | None = None,
        target: str | None = None,
    ) -> dict:
        return self._call(
            "get_remote_orphans", (delete, approval, target), {"ok": False}
        )

    def check_sync_status(self, target: str | None = None) -> dict:
        return self._call("check_sync_status", (target,), {"ok": False})

    def backup_get_info(self) -> dict:
        return self._call("backup_get_info", (), {"ok": False})

    def backup_pick_dir(self) -> dict:
        return self._call("backup_pick_dir", (), {"ok": False})

    def backup_delete(self, name) -> dict:
        return self._call("backup_delete", (name,), {"ok": False})

    def backup_create(self) -> dict:
        return self._call("backup_create", (), {"ok": False})

    def backup_pick_zip(self) -> dict:
        return self._call("backup_pick_zip", (), {"ok": False})

    def backup_restore(self, path) -> dict:
        return self._call("backup_restore", (path,), {"ok": False})

    def backup_restore_listed(self, name) -> dict:
        # 转发设置窗口列表恢复请求。
        return self._call("backup_restore_listed", (name,), {"ok": False})

    def backup_progress(self) -> dict:
        return self._call("backup_progress", (), {"ok": False})
