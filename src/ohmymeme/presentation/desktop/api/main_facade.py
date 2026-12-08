"""Validated main-window bridge facade."""

from ohmymeme.presentation.contracts.bridge import MAIN_BRIDGE_CONTRACT

from .controllers.imports import ImportController
from .controllers.library import LibraryController
from .controllers.media import MediaController
from .controllers.sync import SyncController
from .controllers.system import SystemController
from .controllers.window import WindowController
from .facade_base import FacadeBase
from .shared import _STARTUP_BG_COLOR

_LIBRARY_METHODS = (
    LibraryController.search_memes,
    LibraryController.count_memes,
    LibraryController.get_tags,
    LibraryController.get_meme_tags,
    LibraryController.set_meme_tags,
    LibraryController.get_init_data,
    LibraryController.toggle_favorite,
    LibraryController.is_favorite,
    LibraryController.rename_meme,
    LibraryController.get_collections,
    LibraryController.get_child_collections,
    LibraryController.search_collections,
    LibraryController.get_collection_members,
    LibraryController.add_to_collection,
    LibraryController.add_to_existing_collection,
    LibraryController.set_collection_members,
    LibraryController.set_collection_members_new,
    LibraryController.reorder_memes,
    LibraryController.reorder_collections,
    LibraryController.reorder_collection_members,
    LibraryController.delete_collection,
    LibraryController.rename_collection,
    LibraryController.create_subcollection,
    LibraryController.record_meme_use,
    LibraryController.remove_from_recent,
    LibraryController.clear_recent,
    LibraryController.remove_from_collection,
)

_MEDIA_METHODS = (
    MediaController.get_meme_path,
    MediaController.get_meme_paths,
    MediaController.copy_meme,
    MediaController.start_native_drag,
    MediaController.delete_meme,
    MediaController.delete_memes,
)

_IMPORT_METHODS = (
    ImportController.import_memes,
    ImportController.import_folder,
    ImportController.import_from_clipboard,
    ImportController.download_original_image,
)

_SYNC_METHODS = (
    SyncController.get_sync_progress,
    SyncController.sync_push,
    SyncController.sync_pull,
    SyncController.sync_preview,
    SyncController.run_auto_sync,
    SyncController.sync_test,
)

_SYSTEM_METHODS = (
    SystemController.log,
    SystemController.rescan_cache,
    SystemController.check_update,
    SystemController.start_download,
    SystemController.get_download_progress,
    SystemController.run_downloaded_installer,
    SystemController.download_update,
    SystemController.check_connectivity,
)

_WINDOW_METHODS = (
    WindowController.open_settings,
    WindowController.move_window,
    WindowController.start_window_drag,
    WindowController.hide_window,
)


class MainBridgeFacade(FacadeBase):
    """Preserve the historical main-window JsApi ABI."""

    _surface = "main"

    def __init__(self, webui, catalog, settings) -> None:
        # 直接绑定 API 实现，不经窗口模块回指。
        self._media = webui._container.create_media_controller(catalog, webui)
        self._imports = webui._container.create_import_controller(
            catalog,
            lambda *args: webui._do_import(*args),
            webui,
            "main",
        )
        self._sync_controller = webui._container.create_sync_controller(webui)
        self._system = webui._container.create_system_controller(webui)
        self._window = webui._container.create_window_controller(webui, "main")
        self._bindings = {}
        self._library = LibraryController(catalog, _STARTUP_BG_COLOR)
        self._bindings.update(
            {
                method.__name__: method.__get__(self._library, LibraryController)
                for method in _LIBRARY_METHODS
            }
        )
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
        self._bindings.update(
            {
                method.__name__: method.__get__(self._media, MediaController)
                for method in _MEDIA_METHODS
            }
        )
        self._bindings.update(
            {
                method.__name__: method.__get__(self._imports, ImportController)
                for method in _IMPORT_METHODS
            }
        )
        self._settings_controller = webui._container.create_settings_controller(
            webui, settings
        )
        self._bindings.update(
            {
                "get_settings": self._settings_controller.get_settings,
                "save_settings": self._settings_controller.save_settings,
                "reset_settings": self._settings_controller.reset_settings,
            }
        )
        self._contract = MAIN_BRIDGE_CONTRACT
        self._webui = webui
        self._cfg = webui._cfg
        self._catalog = catalog
        self._settings = settings
        self._sync = webui._container.sync

    def search_memes(
        self, keyword="", tags=None, collection_id=None, offset=0, limit=200
    ):
        return self._call(
            "search_memes", (keyword, tags, collection_id, offset, limit), []
        )

    def count_memes(self, keyword="", tags=None, collection_id=None) -> int:
        return self._call("count_memes", (keyword, tags, collection_id), 0)

    def get_tags(self) -> list:
        return self._call("get_tags", (), [])

    def get_meme_tags(self, meme_id):
        return self._call("get_meme_tags", (meme_id,), [])

    def set_meme_tags(self, meme_id, tags):
        return self._call("set_meme_tags", (meme_id, tags), False)

    def get_init_data(self) -> dict:
        return self._call("get_init_data", (), {})

    def get_meme_path(self, meme_id: int) -> str:
        return self._call("get_meme_path", (meme_id,), "")

    def get_meme_paths(self, meme_ids: list) -> dict:
        return self._call("get_meme_paths", (meme_ids,), {})

    def start_native_drag(self, meme_id: int) -> bool:
        return self._call("start_native_drag", (meme_id,), False)

    def copy_meme(self, meme_id):
        return self._call(
            "copy_meme", (meme_id,), {"ok": False, "status": "copy_failed"}
        )

    def toggle_favorite(self, meme_id: int) -> bool:
        return self._call("toggle_favorite", (meme_id,), False)

    def is_favorite(self, meme_id: int) -> bool:
        return self._call("is_favorite", (meme_id,), False)

    def rename_meme(self, meme_id: int, new_name: str) -> bool:
        return self._call("rename_meme", (meme_id, new_name), False)

    def delete_meme(self, meme_id: int) -> bool:
        return self._call("delete_meme", (meme_id,), False)

    def delete_memes(self, meme_ids: list) -> dict:
        return self._call("delete_memes", (meme_ids,), {"ok": False, "deleted": 0})

    def get_collections(self) -> list:
        return self._call("get_collections", (), [])

    def get_child_collections(self, parent_id: int) -> list:
        return self._call("get_child_collections", (parent_id,), [])

    def search_collections(self, keyword: str = "") -> list:
        return self._call("search_collections", (keyword,), [])

    def get_collection_members(self, collection_id: int) -> list:
        return self._call("get_collection_members", (collection_id,), [])

    def add_to_collection(self, meme_id: int, name: str) -> bool:
        return self._call("add_to_collection", (meme_id, name), False)

    def add_to_existing_collection(self, meme_id: int, collection_id: int) -> bool:
        return self._call("add_to_existing_collection", (meme_id, collection_id), False)

    def set_collection_members(self, collection_id: int, meme_ids: list) -> bool:
        return self._call("set_collection_members", (collection_id, meme_ids), False)

    def set_collection_members_new(self, name: str, meme_ids: list) -> dict:
        return self._call("set_collection_members_new", (name, meme_ids), {"ok": False})

    def reorder_memes(self, meme_ids: list) -> bool:
        return self._call("reorder_memes", (meme_ids,), False)

    def reorder_collections(self, collection_ids: list) -> bool:
        return self._call("reorder_collections", (collection_ids,), False)

    def reorder_collection_members(self, collection_id: int, meme_ids: list) -> bool:
        return self._call(
            "reorder_collection_members", (collection_id, meme_ids), False
        )

    def delete_collection(self, collection_id: int) -> bool:
        return self._call("delete_collection", (collection_id,), False)

    def rename_collection(self, collection_id: int, new_name: str) -> bool:
        return self._call("rename_collection", (collection_id, new_name), False)

    def create_subcollection(self, name: str, parent_id: int) -> dict:
        return self._call("create_subcollection", (name, parent_id), {"ok": False})

    def record_meme_use(self, meme_id: int) -> bool:
        return self._call("record_meme_use", (meme_id,), False)

    def remove_from_recent(self, meme_id: int) -> bool:
        return self._call("remove_from_recent", (meme_id,), False)

    def clear_recent(self) -> bool:
        return self._call("clear_recent", (), False)

    def remove_from_collection(self, meme_id: int, collection_id: int) -> bool:
        return self._call("remove_from_collection", (meme_id, collection_id), False)

    def log(self, msg, level="info"):
        return self._call("log", (msg, level), None)

    def rescan_cache(self) -> bool:
        return self._call("rescan_cache", (), False)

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

    def check_connectivity(self) -> dict:
        return self._call("check_connectivity", (), {"ok": False, "latency": ""})

    def download_original_image(self, url: str) -> dict:
        return self._call(
            "download_original_image", (url,), {"ok": False, "error": "导入失败"}
        )

    def get_sync_progress(self) -> dict:
        return self._call("get_sync_progress", (), {})

    def sync_preview(self, direction: str, option: bool | None = None) -> dict:
        return self._call("sync_preview", (direction, option), {})

    def sync_push(
        self, delete_remote: bool | None = None, approval: str | None = None
    ) -> dict:
        return self._call(
            "sync_push",
            (delete_remote, approval),
            {"ok": False, "error": "sync failed", "failed_files": []},
        )

    def sync_pull(
        self, remove_local: bool | None = None, approval: str | None = None
    ) -> dict:
        return self._call(
            "sync_pull",
            (remove_local, approval),
            {"ok": False, "error": "sync failed", "failed_files": []},
        )

    def run_auto_sync(self) -> dict:
        return self._call(
            "run_auto_sync", (), {"fetched": False, "synced": False, "error": ""}
        )

    def sync_test(self) -> str:
        return self._call("sync_test", (), "")

    def import_memes(self) -> dict:
        return self._call("import_memes", (), {"ok": False})

    def import_folder(self, make_collection=True) -> dict:
        return self._call("import_folder", (make_collection,), {"ok": False})

    def import_from_clipboard(self) -> dict:
        return self._call("import_from_clipboard", (), {"ok": False})

    def open_settings(self):
        return self._call("open_settings", (), None)

    def get_settings(self) -> dict:
        return self._call("get_settings", (), {})

    def save_settings(self, settings: dict):
        return self._call("save_settings", (settings,), None)

    def reset_settings(self) -> dict:
        return self._call("reset_settings", (), {})

    def move_window(self, dx: int, dy: int):
        return self._call("move_window", (dx, dy), None)

    def start_window_drag(self, button: int, root_x: int, root_y: int) -> bool:
        return self._call("start_window_drag", (button, root_x, root_y), False)

    def hide_window(self):
        return self._call("hide_window", (), None)
