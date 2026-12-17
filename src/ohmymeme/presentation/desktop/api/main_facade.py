"""Validated main-window bridge facade."""

import logging

from ohmymeme.presentation.contracts.bridge import MAIN_BRIDGE_CONTRACT

from .controllers.imports import ImportController
from .controllers.library import LibraryController
from .controllers.media import MediaController
from .controllers.settings import SettingsController
from .controllers.sync import SyncController
from .controllers.system import SystemController
from .controllers.window import WindowController
from .facade_base import FacadeBase
from .shared import _STARTUP_BG_COLOR

_PICKER_WRITES = frozenset(
    "copy_meme record_meme_use remove_from_recent clear_recent toggle_favorite "
    "rename_meme set_meme_tags save_meme_info delete_meme delete_memes "
    "delete_memes_confirmed "
    "delete_collection_memes delete_collection_tree confirm_collection_delete "
    "delete_all_local add_to_collection add_to_existing_collection "
    "batch_add_to_collection batch_move_to_collection "
    "remove_from_collection set_collection_members set_collection_members_new "
    "create_subcollection "
    "reorder_memes reorder_collections reorder_collection_members delete_collection "
    "rename_collection import_memes import_folder import_from_clipboard "
    "download_original_image rescan_cache sync_pull run_auto_sync "
    "apply_storage_dir".split()
)

_LIBRARY_METHODS = (
    LibraryController.search_memes,
    LibraryController.count_memes,
    LibraryController.save_gallery_sort,
    LibraryController.animation_index_status,
    LibraryController.get_tags,
    LibraryController.get_meme_tags,
    LibraryController.set_meme_tags,
    LibraryController.get_meme_info,
    LibraryController.save_meme_info,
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
    LibraryController.batch_add_to_collection,
    LibraryController.batch_move_to_collection,
    LibraryController.collection_add_progress,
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
    MediaController.delete_memes_confirmed,
    MediaController.delete_collection_memes,
    MediaController.get_meme_collection_paths,
    MediaController.delete_collection_tree,
    MediaController.preview_collection_delete,
    MediaController.confirm_collection_delete,
    MediaController.delete_all_local,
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
    SyncController.delete_all_cloud,
    SyncController.get_remote_orphans,
    SyncController.check_sync_status,
)

_SYSTEM_METHODS = (
    SystemController.log,
    SystemController.rescan_cache,
    SystemController.check_update,
    SystemController.start_download,
    SystemController.get_download_progress,
    SystemController.run_downloaded_installer,
    SystemController.download_update,
    SystemController.export_logs,
    SystemController.get_current_version,
)

_WINDOW_METHODS = (
    WindowController.open_settings,
    WindowController.move_window,
    WindowController.start_window_drag,
    WindowController.open_project_page,
    WindowController.resize_main_window,
    WindowController.start_window_resize,
    WindowController.minimize_window,
    WindowController.hide_window,
    WindowController.set_modal_open,
    WindowController.refresh_memes,
    WindowController.refresh_tags,
    WindowController.refresh_collections,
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
        self._library = LibraryController(
            catalog,
            _STARTUP_BG_COLOR,
            webui._cfg,
            getattr(webui._container, "animation_index", None),
        )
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
                method.__name__: method.__get__(
                    self._settings_controller, SettingsController
                )
                for method in (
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
            }
        )
        self._contract = MAIN_BRIDGE_CONTRACT
        self._webui = webui
        self._cfg = webui._cfg
        self._catalog = catalog
        self._settings = settings
        self._sync = webui._container.sync

    def _call(self, method, args, failure, *, preserve_failure=False):
        # 已提交的主窗口操作不受附属窗口刷新失败影响。
        result = super()._call(method, args, failure, preserve_failure=preserve_failure)
        panel = getattr(self._webui, "_floating", None)
        if (
            panel is not None
            and isinstance(result, dict)
            and (result.get("ok") or method in ("sync_pull", "run_auto_sync"))
        ):
            try:
                if method in ("save_settings", "reset_settings"):
                    panel.settings_changed()
                elif method in _PICKER_WRITES:
                    panel.refresh()
            except Exception:
                logging.getLogger(__name__).warning("悬浮窗刷新失败", exc_info=True)
        return result

    def search_memes(
        self,
        keyword="",
        tags=None,
        collection_id=None,
        offset=0,
        limit=200,
        options=None,
    ):
        return self._call(
            "search_memes", (keyword, tags, collection_id, offset, limit, options), []
        )

    def count_memes(
        self, keyword="", tags=None, collection_id=None, options=None
    ) -> int:
        return self._call("count_memes", (keyword, tags, collection_id, options), 0)

    def save_gallery_sort(self, preferences):
        # 保存本机展示顺序。
        return self._call("save_gallery_sort", (preferences,), False)

    def animation_index_status(self, start=False):
        # 查询后台动图识别进度。
        return self._call("animation_index_status", (start,), {})

    def get_tags(self) -> list:
        return self._call("get_tags", (), [])

    def get_meme_info(self, meme_id):
        # 单张图片详情只提供给主窗。
        return self._call("get_meme_info", (meme_id,), None)

    def save_meme_info(self, meme_id, file_hash, name, description, tags):
        # 带上读取时的内容哈希，避免写入替换后的原图。
        return self._call(
            "save_meme_info", (meme_id, file_hash, name, description, tags), False
        )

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

    def delete_memes_confirmed(self, meme_ids: list, paths: list) -> dict:
        # 在宿主写门内核对确认框所列分组。
        return self._call(
            "delete_memes_confirmed",
            (meme_ids, paths),
            {"ok": False, "deleted": 0},
            preserve_failure=True,
        )

    def delete_collection_memes(self, collection_id: int, meme_ids: list) -> bool:
        # 保留当前分组身份，失败时禁止改走全库删除。
        return self._call("delete_collection_memes", (collection_id, meme_ids), False)

    def get_meme_collection_paths(self, meme_ids: list) -> list:
        # 查询失败和没有受影响分组必须可区分。
        return self._call("get_meme_collection_paths", (meme_ids,), None)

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

    def batch_add_to_collection(self, meme_ids: list[int], collection_id: int) -> int:
        # 返回实际新增关系数，失败沿用标准 Bridge 回执。
        return self._call("batch_add_to_collection", (meme_ids, collection_id), 0)

    def batch_move_to_collection(
        self, meme_ids: list[int], source_id: int, collection_id: int
    ) -> int:
        # 移动当前组成员，其他分组引用继续保留。
        return self._call(
            "batch_move_to_collection", (meme_ids, source_id, collection_id), 0
        )

    def collection_add_progress(self) -> dict:
        # 只读取本窗口正在进行的加入分组操作。
        return self._call("collection_add_progress", (), {})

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

    def delete_collection_tree(self, collection_id: int, directory: str) -> bool:
        # 仅将确认的分组身份交给持久删除用例。
        return self._call("delete_collection_tree", (collection_id, directory), False)

    def preview_collection_delete(self, collection_id: int, directory: str) -> dict:
        # 保留预览用例返回的具体失败提示。
        return self._call(
            "preview_collection_delete",
            (collection_id, directory),
            None,
            preserve_failure=True,
        )

    def confirm_collection_delete(
        self, collection_id: int, directory: str, token: str, keep: bool
    ) -> dict:
        # 保留确认用例返回的具体失败提示。
        return self._call(
            "confirm_collection_delete",
            (collection_id, directory, token, keep),
            None,
            preserve_failure=True,
        )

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

    def download_original_image(self, url: str) -> dict:
        return self._call(
            "download_original_image", (url,), {"ok": False, "error": "导入失败"}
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

    def run_auto_sync(self) -> dict:
        return self._call(
            "run_auto_sync", (), {"fetched": False, "synced": False, "error": ""}
        )

    def sync_test(self, target: str | None = None) -> str:
        return self._call("sync_test", (target,), "")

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

    def export_logs(self) -> dict:
        return self._call("export_logs", (), {"ok": False})

    def get_current_version(self) -> str:
        return self._call("get_current_version", (), "")

    def get_storage_info(self):
        return self._call("get_storage_info", (), {})

    def pick_storage_dir(self):
        return self._call("pick_storage_dir", (), {"ok": False})

    def apply_storage_dir(self, path, move_files=False):
        return self._call("apply_storage_dir", (path, move_files), {"ok": False})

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
        return self._call("backup_restore_listed", (name,), {"ok": False})

    def backup_progress(self) -> dict:
        return self._call("backup_progress", (), {"ok": False})

    def refresh_memes(self):
        return self._call("refresh_memes", (), None)

    def refresh_tags(self):
        return self._call("refresh_tags", (), None)

    def refresh_collections(self):
        return self._call("refresh_collections", (), None)

    def move_window(self, dx: int, dy: int):
        return self._call("move_window", (dx, dy), None)

    def start_window_drag(self, button: int, root_x: int, root_y: int) -> bool:
        return self._call("start_window_drag", (button, root_x, root_y), False)

    def open_project_page(self) -> bool:
        return self._call("open_project_page", (), False)

    def resize_main_window(self, width: int, height: int) -> bool:
        return self._call("resize_main_window", (width, height), False)

    def start_window_resize(self, button: int, root_x: int, root_y: int) -> bool:
        return self._call("start_window_resize", (button, root_x, root_y), False)

    def set_modal_open(self, opened: bool):
        # 主页面弹窗状态。
        return self._call("set_modal_open", (opened,), None)

    def minimize_window(self):
        # 标题栏最小化按钮使用独立窗口动作。
        return self._call("minimize_window", (), False)

    def hide_window(self):
        return self._call("hide_window", (), None)
