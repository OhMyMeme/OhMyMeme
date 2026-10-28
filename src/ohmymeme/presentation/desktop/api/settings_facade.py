"""Validated settings-window bridge facade."""

from ohmymeme.core.schemas.bridge import SETTINGS_BRIDGE_CONTRACT

from .facade_base import FacadeBase
from .legacy import _LegacySettingsApi


class SettingsBridgeFacade(FacadeBase):
    """Preserve the historical settings-window SettingsApi ABI."""

    _surface = "settings"

    def __init__(self, webui, settings) -> None:
        # 直接绑定 API 实现，不经窗口模块回指。
        self._legacy = _LegacySettingsApi(webui, settings)
        self._contract = SETTINGS_BRIDGE_CONTRACT
        self._webui = webui
        self._cfg = webui._cfg
        self._library = webui._library
        self._settings = settings
        self._sync = self._legacy._sync

    def _ensure_legacy(self):
        # 兼容测试及旧调用方绕过构造函数的实例。
        if hasattr(self, "_legacy"):
            return
        legacy = _LegacySettingsApi.__new__(_LegacySettingsApi)
        legacy.__dict__.update(self.__dict__)
        self._legacy = legacy

    def check_connectivity(self) -> dict:
        return self._call("check_connectivity", (), {"ok": False, "latency": ""})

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

    def sync_push(self, delete_remote: bool = None) -> dict:
        return self._call(
            "sync_push",
            (delete_remote,),
            {"ok": False, "error": "sync failed", "failed_files": []},
        )

    def sync_pull(self, remove_local: bool = None) -> dict:
        return self._call(
            "sync_pull",
            (remove_local,),
            {"ok": False, "error": "sync failed", "failed_files": []},
        )

    def sync_test(self) -> str:
        return self._call("sync_test", (), "")

    def delete_all_local(self) -> dict:
        return self._call("delete_all_local", (), {"ok": False})

    def delete_all_cloud(self) -> dict:
        return self._call("delete_all_cloud", (), {"ok": False})

    def get_remote_orphans(self, delete: bool = False) -> dict:
        return self._call("get_remote_orphans", (delete,), {"ok": False})

    def check_sync_status(self) -> dict:
        return self._call("check_sync_status", (), {"ok": False})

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

    def backup_progress(self) -> dict:
        return self._call("backup_progress", (), {"ok": False})
