import logging
import os
import platform
import tempfile
from pathlib import Path

from ohmymeme.app.remote_mutation_coordinator import (
    RemoteMutationBusyError,
    RemoteMutationConflictError,
)
from ohmymeme.application.sync import service as sync_module
from ohmymeme.core.adapters.fetch_policy import FetchError, validate_image_bytes
from ohmymeme.core.assets import resolve_in
from ohmymeme.integrations.platform.clipboard import (
    convert_image_mode_1,
    convert_image_mode_2,
    convert_image_mode_3,
    copy_image_to_clipboard,
)
from ohmymeme.services import updates as updater

from ..media import find_meme_file, forget_meme_file
from .shared import (
    _FETCH_POLICY,
    _LOG_BUFFER,
    _LOG_LOCK,
    _STARTUP_BG_COLOR,
    _check_connectivity,
    _storage_dir_validation,
    _strip_url_modifiers,
    _webview_adapter,
)

logger = logging.getLogger(__name__)


class _LegacyJsApi:
    """暴露给前端的 JS API"""

    def __init__(self, webui, catalog, settings):
        # 绑定当前窗口所属应用服务。
        self._webui = webui
        self._cfg = webui._cfg
        self._catalog = catalog
        self._settings = settings
        self._sync = getattr(getattr(webui, "_container", None), "sync", sync_module)

    def search_memes(
        self, keyword="", tags=None, collection_id=None, offset=0, limit=200
    ):
        """搜索表情，支持 offset/limit 分页"""
        return self._catalog.search_memes(keyword, tags, collection_id, offset, limit)

    def count_memes(self, keyword="", tags=None, collection_id=None) -> int:
        """统计当前筛选的表情总数"""
        return self._catalog.count_memes(keyword, tags, collection_id)

    def get_tags(self) -> list:
        # 读取标签目录。
        return self._catalog.get_tags()

    def get_meme_tags(self, meme_id):
        """返回某表情的标签列表"""
        return self._catalog.get_meme_tags(meme_id)

    def set_meme_tags(self, meme_id, tags):
        """覆盖式设置某表情的标签"""
        return self._catalog.set_meme_tags(meme_id, tags)

    def get_init_data(self) -> dict:
        """批返回初始化所需数据"""
        return self._catalog.get_init_data(_STARTUP_BG_COLOR)

    def get_meme_path(self, meme_id: int) -> str:
        """返回表情本地文件路径，不存在返回空串"""
        filename = self._catalog.get_meme_filename(meme_id)
        if not filename:
            return ""
        return self._find_meme_file(filename, meme_id)

    def get_meme_paths(self, meme_ids: list) -> dict:
        """批量返回表情本地文件路径"""
        out = {}
        for mid in meme_ids:
            try:
                meme_id = int(mid)
                filename = self._catalog.get_meme_filename(meme_id)
                if filename:
                    p = self._find_meme_file(filename, meme_id)
                    if p:
                        out[meme_id] = p
            except Exception:
                continue
        return out

    def start_native_drag(self, meme_id: int) -> bool:
        """启动原生文件拖拽"""
        filename = self._catalog.get_meme_filename(meme_id)
        if not filename:
            return False
        p = self._find_meme_file(filename, meme_id)
        if not p:
            return False
        try:
            from ohmymeme.integrations.platform.native_drag import (
                start_native_drag as _start,
            )

            ok = bool(_start(p))
            if ok:
                self._webui.schedule_hide()
            return ok
        except Exception:
            return False

    def copy_meme(self, meme_id):
        # 按配置转换并复制，成功后记录最近使用和隐藏会话。
        filename = self._catalog.get_meme_filename(meme_id)
        if not filename:
            return {"ok": False, "status": "copy_failed"}
        path = self._find_meme_file(filename, meme_id)
        if not path:
            return {"ok": False, "status": "copy_failed"}
        resize_mode = int(self._cfg.get("copy_resize_mode", 1) or 0)
        resize_max = int(self._cfg.get("copy_resize_max", 200) or 200)
        match resize_mode:
            case 1:
                path = convert_image_mode_1(path, resize_max) or path
            case 2:
                path = convert_image_mode_2(path, resize_max) or path
            case 3:
                path = convert_image_mode_3(path, resize_max) or path
        ok = copy_image_to_clipboard(path)
        if not ok:
            return {"ok": False, "status": "copy_failed"}
        if self._cfg.get("record_recent_use", True):
            self._catalog.record_meme_use(meme_id)
        self._webui.schedule_hide()
        return {"ok": True, "status": "copied"}

    def toggle_favorite(self, meme_id: int) -> bool:
        # 切换收藏状态。
        return self._catalog.toggle_favorite(meme_id)

    def is_favorite(self, meme_id: int) -> bool:
        # 查询收藏状态。
        return self._catalog.is_favorite(meme_id)

    def rename_meme(self, meme_id: int, new_name: str) -> bool:
        # 修改表情显示名称。
        return self._catalog.rename_meme(meme_id, new_name)

    def _delete_meme_files(self, meme_id, filename) -> bool:
        """删除磁盘原图、缩略图和文件缓存条目"""
        import os

        if not filename:
            return False
        file_path = self._find_meme_file(filename, meme_id)
        if file_path:
            try:
                os.remove(file_path)
            except OSError as error:
                logger.warning(f"删除表情文件失败: {error}")
                return False
        thumb_dir = self._cfg.thumbnail_dir
        for f in thumb_dir.glob(f"{meme_id}_*.png"):
            try:
                f.unlink()
            except Exception:
                pass
        forget_meme_file(self._webui, filename, meme_id)
        return True

    def delete_meme(self, meme_id: int) -> bool:
        # 删除文件后提交表情元数据删除。
        filename = self._catalog.get_meme_filename(meme_id)
        if not self._delete_meme_files(meme_id, filename):
            return False
        return self._catalog.delete_meme(meme_id)

    def delete_memes(self, meme_ids: list) -> dict:
        """批量删除，返回删除数"""
        ids = list(dict.fromkeys(int(x) for x in (meme_ids or [])))
        deleted = 0
        persisted = []
        for mid in ids:
            filename = self._catalog.get_meme_filename(mid)
            if self._delete_meme_files(mid, filename):
                deleted += 1
                persisted.append(mid)
        if deleted:
            self._catalog.delete_memes(persisted)
        return {"ok": True, "deleted": deleted}

    def get_collections(self) -> list:
        # 读取分组目录。
        return self._catalog.get_collections()

    def get_child_collections(self, parent_id: int) -> list:
        # 读取直接子分组。
        return self._catalog.get_child_collections(parent_id)

    def search_collections(self, keyword: str = "") -> list:
        """按名称搜索已有分组"""
        return self._catalog.search_collections(keyword)

    def get_collection_members(self, collection_id: int) -> list:
        """返回分组内表情成员"""
        return self._catalog.get_collection_members(collection_id)

    def add_to_collection(self, meme_id: int, name: str) -> bool:
        # 按名称加入分组。
        return self._catalog.add_to_collection(meme_id, name)

    def add_to_existing_collection(self, meme_id: int, collection_id: int) -> bool:
        # 加入既有分组。
        return self._catalog.add_to_existing_collection(meme_id, collection_id)

    def set_collection_members(self, collection_id: int, meme_ids: list) -> bool:
        """覆盖分组成员"""
        return self._catalog.set_collection_members(collection_id, meme_ids)

    def set_collection_members_new(self, name: str, meme_ids: list) -> dict:
        """创建分组并设置成员"""
        return self._catalog.create_collection_members(name, meme_ids)

    def reorder_memes(self, meme_ids: list) -> bool:
        # 持久化全局排序。
        return self._catalog.reorder_memes(meme_ids)

    def reorder_collections(self, collection_ids: list) -> bool:
        # 持久化分组排序。
        return self._catalog.reorder_collections(collection_ids)

    def reorder_collection_members(self, collection_id: int, meme_ids: list) -> bool:
        # 持久化分组内成员排序。
        return self._catalog.reorder_collection_members(collection_id, meme_ids)

    def delete_collection(self, collection_id: int) -> bool:
        # 删除分组。
        return self._catalog.delete_collection(collection_id)

    def rename_collection(self, collection_id: int, new_name: str) -> bool:
        # 重命名分组。
        return self._catalog.rename_collection(collection_id, new_name)

    def create_subcollection(self, name: str, parent_id: int) -> dict:
        # 创建直接子分组。
        return self._catalog.create_subcollection(name, parent_id)

    def record_meme_use(self, meme_id: int) -> bool:
        # 记录最近使用。
        return self._catalog.record_meme_use(meme_id)

    def remove_from_recent(self, meme_id: int) -> bool:
        # 移除单条最近使用记录。
        return self._catalog.remove_from_recent(meme_id)

    def clear_recent(self) -> bool:
        # 清空最近使用。
        return self._catalog.clear_recent()

    def remove_from_collection(self, meme_id: int, collection_id: int) -> bool:
        # 从指定分组移出表情。
        return self._catalog.remove_from_collection(meme_id, collection_id)

    def log(self, msg, level="info"):
        """记录前端日志"""
        getattr(logger, level, logger.info)(msg)

    def rescan_cache(self) -> bool:
        # 请求窗口所属扫描服务重扫。
        return self._webui.rescan_cache()

    def check_update(self, debug=False, force=False) -> dict:
        # 非阻塞查询更新缓存，保留强制刷新参数。
        from ohmymeme import __version__ as cur_ver

        info = updater.check_latest_cached(force=bool(debug) or bool(force))
        info["current"] = cur_ver
        if debug or self._webui._update_debug:
            info["has_update"] = True
        return info

    def start_download(self, url: str) -> bool:
        # 启动更新下载。
        return updater.start_download(url)

    def get_download_progress(self) -> dict:
        # 读取更新下载进度。
        return updater.get_download_progress()

    def run_downloaded_installer(self) -> bool:
        # 成功启动安装器后退出应用。
        ok = updater.run_downloaded_installer()
        if ok:
            self._webui._schedule_quit()
        return ok

    def download_update(self, url: str) -> dict:
        """保留旧同步下载接口"""
        path = updater.download_release(url)
        if not path:
            return {"ok": False, "error": "download failed"}
        ok = updater.run_installer(path, updater._ASSET_HASHES.get(path))
        return {"ok": ok, "error": "" if ok else "run installer failed"}

    def check_connectivity(self) -> dict:
        # 返回固定网络探测结果。
        return _check_connectivity()

    def download_original_image(self, url: str) -> dict:
        """下载浏览器原图或导入本地文件"""
        s = url.strip()
        local_path = None
        if s.startswith("file://"):
            from urllib.parse import unquote, urlparse

            local_path = unquote(urlparse(s).path)
            if len(local_path) > 3 and local_path[2] == ":":
                local_path = local_path.lstrip("/")
        elif s.startswith("/") and os.path.isfile(s):
            local_path = s
        elif len(s) > 2 and s[1] == ":" and os.path.isfile(s):
            local_path = s
        if local_path:
            r = self._webui._do_import([local_path])
            ids = r.get("ids") or []
            if ids:
                return {"ok": True, "id": ids[0]}
            if r.get("rejected"):
                return {
                    "ok": False,
                    "rejected": r["rejected"],
                    "error": "文件超过大小/分辨率限制，已跳过",
                }
            return {"ok": False, "error": "导入失败"}

        clean_url = _strip_url_modifiers(s)
        if not self._cfg.get("try_original_image", False):
            return {"ok": False, "error": "功能未启用"}
        conn = _check_connectivity()
        if not conn["ok"]:
            return {"ok": False, "error": "无网络连接"}
        from urllib.parse import urlparse

        parsed_path = urlparse(clean_url).path
        _, ext = os.path.splitext(parsed_path)
        ext = ext.lower() if ext else ""
        allowed_img_ext = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
        need_type = not ext or ext not in allowed_img_ext
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".download")
        tmp_path = tmp.name
        tmp.close()
        try:
            data = _FETCH_POLICY.fetch_bytes(clean_url, image=True)
            if need_type:
                ext = validate_image_bytes(data)
            with open(tmp_path, "wb") as f:
                f.write(data)
            final_path = tmp_path + ext
            os.rename(tmp_path, final_path)
            r = self._webui._do_import([final_path])
            ids = r.get("ids") or []
            if ids:
                return {"ok": True, "id": ids[0]}
            if r.get("rejected"):
                return {
                    "ok": False,
                    "rejected": r["rejected"],
                    "error": "文件超过大小/分辨率限制，已跳过",
                }
            return {"ok": False, "error": "导入失败"}
        except FetchError as e:
            return {"ok": False, "error": f"下载失败: {e}"}
        except Exception as e:
            return {"ok": False, "error": str(e)}
        finally:
            try:
                os.unlink(tmp_path)
            except Exception:
                pass
            try:
                os.unlink(tmp_path + ext)
            except Exception:
                pass

    def get_sync_progress(self) -> dict:
        # 读取当前实例同步进度。
        return self._sync.get_sync_progress()

    def sync_push(self) -> dict:
        # 上传并保留失败文件形状。
        try:
            r = self._sync.push()
            r["ok"] = True
            return r
        except Exception as e:
            return {
                "ok": False,
                "error": str(e),
                "failed_files": (
                    self._sync.get_sync_progress().get("failed_items", [])
                    if hasattr(self._sync, "get_sync_progress")
                    else sync_module.get_sync_progress().get("failed_items", [])
                ),
            }

    def sync_pull(self) -> dict:
        # 下载并保留失败文件形状。
        try:
            r = self._sync.pull()
            r["ok"] = True
            return r
        except Exception as e:
            return {
                "ok": False,
                "error": str(e),
                "failed_files": (
                    self._sync.get_sync_progress().get("failed_items", [])
                    if hasattr(self._sync, "get_sync_progress")
                    else sync_module.get_sync_progress().get("failed_items", [])
                ),
            }

    def run_auto_sync(self) -> dict:
        """按配置拉取远端索引和表情"""
        result = {"fetched": False, "synced": False, "error": ""}
        if not self._cfg.get("sync_connection"):
            return result
        try:
            if self._cfg.get("sync_auto_fetch_index", False):
                data = self._sync.download_index()
                result["fetched"] = data is not None
            if self._cfg.get("sync_auto_sync", False):
                r = self._sync.pull()
                result["synced"] = r.get("downloaded", 0) > 0
        except Exception as e:
            result["error"] = str(e)
        return result

    def sync_test(self) -> str:
        # 保留连接测试文本结果。
        try:
            return self._sync.sync_test()
        except Exception as e:
            return str(e)

    def import_memes(self) -> bool:
        # 选择文件并交给宿主导入服务。
        result = _webview_adapter(self._webui).file_dialog(
            "main",
            "open",
            allow_multiple=True,
            file_types=("图片文件 (*.png;*.jpg;*.jpeg;*.gif;*.webp;*.bmp)",),
        )
        if result is None:
            return {"ok": False}
        if not result:
            return {"ok": False, "cancelled": True}
        r = self._webui._do_import(result)
        return {
            "ok": True,
            "imported": len(r.get("ids") or []),
            "rejected": r.get("rejected", 0),
        }

    def import_folder(self, make_collection=True) -> dict:
        """选择目录并导入，可选按目录名创建分组"""
        result = _webview_adapter(self._webui).file_dialog("main", "folder")
        if result is None:
            return {"ok": False, "error": "无法打开目录选择对话框"}
        if not result:
            return {"ok": False, "cancelled": True}
        folder = result[0] if isinstance(result, (tuple, list)) else result
        try:
            allowed = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
            files = []
            names = []
            for root, _, fnames in os.walk(folder):
                for fn in sorted(fnames):
                    ext = os.path.splitext(fn)[1].lower()
                    if ext not in allowed:
                        continue
                    files.append(os.path.join(root, fn))
                    names.append(os.path.splitext(fn)[0])
            if not files:
                return {"ok": False, "error": "文件夹中没有支持的图片"}
            r = self._webui._do_import(files, names)
            ids = r.get("ids") or []
            rejected = r.get("rejected", 0)
            collection_id = None
            folder_name = os.path.basename(os.path.normpath(folder))
            if make_collection and ids:
                collection_id = self._catalog.add_imported_to_collection(
                    folder_name, ids
                )
            return {
                "ok": True,
                "imported": len(ids),
                "rejected": rejected,
                "collection_id": collection_id,
                "collection_name": folder_name if make_collection and ids else None,
            }
        except Exception as e:
            logger.error(f"import_folder failed: {e}")
            return {"ok": False, "error": str(e)}

    def import_from_clipboard(self) -> dict:
        # 接收文件列表或图片并交给宿主去重导入。
        import hashlib

        from PIL import ImageGrab

        try:
            clip = ImageGrab.grabclipboard()
        except Exception:
            return {"ok": False, "error": "读取剪贴板失败"}
        if clip is None:
            return {"ok": False, "error": "剪贴板中没有图片"}
        try:
            if isinstance(clip, list):
                paths = [p for p in clip if os.path.isfile(p)]
                if not paths:
                    return {"ok": False, "error": "剪贴板中没有图片文件"}
                r = self._webui._do_import(paths)
                ids = r.get("ids") or []
                rejected = r.get("rejected", 0)
                if ids:
                    orig = self._catalog.get_meme_display_name(ids[0])
                    return {
                        "ok": True,
                        "id": ids[0],
                        "name": orig or "未命名",
                        "rejected": rejected,
                    }
                return {"ok": True, "id": 0, "name": "未命名", "rejected": rejected}
            img = clip
            tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
            tmp_path = tmp.name
            tmp.close()
            try:
                img.save(tmp_path, "PNG")
                sha256 = hashlib.sha256()
                with open(tmp_path, "rb") as f:
                    for chunk in iter(lambda: f.read(65536), b""):
                        sha256.update(chunk)
                if self._catalog.has_meme_hash(sha256.hexdigest()):
                    return {"ok": False, "error": "该图片已存在"}
                r = self._webui._do_import([tmp_path], [""])
                ids = r.get("ids") or []
                rejected = r.get("rejected", 0)
                if ids:
                    orig = self._catalog.get_meme_display_name(ids[0])
                    return {
                        "ok": True,
                        "id": ids[0],
                        "name": orig or "未命名",
                        "rejected": rejected,
                    }
                return {"ok": True, "id": 0, "name": "未命名", "rejected": rejected}
            finally:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def open_settings(self):
        # 打开设置窗口。
        return self._webui.open_settings()

    def get_settings(self) -> dict:
        # 读取设置服务快照。
        return self._settings.get_settings()

    def save_settings(self, settings: dict):
        # 保存后通知快捷键更新。
        try:
            hotkey = self._settings.save_settings(settings)
        except ValueError:
            return False
        if hotkey:
            self._webui._on_hotkey_change(hotkey)
        return True

    def reset_settings(self) -> dict:
        # 重置后重新注册快捷键。
        result = self._settings.reset_settings()
        self._webui._on_hotkey_change(result["hotkey"])
        return result

    def move_window(self, dx: int, dy: int):
        # 通过平台边界移动主窗口。
        _webview_adapter(self._webui).move("main", dx, dy)

    def start_window_drag(self, button: int, root_x: int, root_y: int) -> bool:
        """Linux 交给合成器拖动，其余平台保留增量回退"""
        if platform.system() != "Linux":
            return False
        w = self._webui._window
        if not w:
            return False
        try:
            from gi.repository import Gdk, GLib

            native = getattr(w, "native", None)
            if native is None:
                return False
            GLib.idle_add(
                native.begin_move_drag, button, root_x, root_y, Gdk.CURRENT_TIME
            )
            return True
        except Exception:
            return False

    def hide_window(self):
        # 隐藏主窗口。
        self._webui.hide()

    def _find_meme_file(self, filename: str, meme_id: int | None = None) -> str:
        # 使用宿主媒体路径解析器，按 id 优先取目录
        return find_meme_file(self._webui, filename, meme_id)


class _LegacySettingsApi:
    """暴露给设置窗口的 JS API"""

    def __init__(self, webui, settings):
        # 绑定设置窗口所属服务。
        self._webui = webui
        self._cfg = webui._cfg
        self._library = webui._library
        self._settings = settings
        self._sync = getattr(getattr(webui, "_container", None), "sync", sync_module)

    def check_connectivity(self) -> dict:
        # 返回共享网络探测结果。
        return _check_connectivity()

    def get_settings(self) -> dict:
        # 唯一设置真源为已注入的 SettingsService。
        return self._settings.get_settings()

    def _safe_refresh(self, js_function: str) -> dict:
        """执行主窗口刷新函数"""
        _webview_adapter(self._webui).evaluate_main(f"{js_function}();")
        return {"ok": True}

    def refresh_memes(self):
        """刷新主窗口表情列表"""
        return self._safe_refresh("refreshMemes")

    def refresh_tags(self):
        """刷新主窗口标签栏"""
        return self._safe_refresh("refreshTags")

    def refresh_collections(self):
        """刷新主窗口分组树"""
        return self._safe_refresh("refreshCollections")

    def save_settings(self, settings: dict):
        # 保存配置并通知快捷键更新。
        try:
            hotkey = self._settings.save_settings(settings)
        except ValueError:
            return False
        if hotkey:
            self._webui._on_hotkey_change(hotkey)
        return True

    def reset_settings(self) -> dict:
        # 重置配置并重新注册快捷键。
        result = self._settings.reset_settings()
        self._webui._on_hotkey_change(result["hotkey"])
        return result

    def move_window(self, dx: int, dy: int):
        # 通过平台边界移动设置窗口。
        _webview_adapter(self._webui).move("settings", dx, dy)

    def start_window_drag(self, button: int, root_x: int, root_y: int) -> bool:
        """Linux 交给合成器拖动，其余平台保留增量回退"""
        if platform.system() != "Linux":
            return False
        w = self._webui._settings_window
        if not w:
            return False
        try:
            from gi.repository import Gdk, GLib

            native = getattr(w, "native", None)
            if native is None:
                return False
            GLib.idle_add(
                native.begin_move_drag, button, root_x, root_y, Gdk.CURRENT_TIME
            )
            return True
        except Exception:
            return False

    def export_logs(self) -> dict:
        """导出本次运行的唯一内存日志缓冲"""
        result = _webview_adapter(self._webui).file_dialog(
            "settings",
            "save",
            file_types=("文本文件 (*.txt)",),
            save_filename="OhMyMeme-logs.txt",
        )
        if result is None:
            return {"ok": False, "error": "dialog failed"}
        if not result:
            return {"ok": False, "error": "cancelled"}
        dst = result[0] if isinstance(result, (tuple, list)) else result
        if not dst.lower().endswith(".txt"):
            dst += ".txt"
        with _LOG_LOCK:
            lines = list(_LOG_BUFFER)
        if not lines:
            return {"ok": False, "error": "no logs"}
        try:
            with open(dst, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        except OSError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "path": dst, "count": len(lines)}

    def get_storage_info(self):
        """返回存储目录及文件统计"""
        cfg = self._cfg
        cache = cfg.cache_dir
        count = 0
        total = 0
        try:
            if cache.exists():
                for root, dirs, files in os.walk(str(cache)):
                    for d in list(dirs):
                        if d == "thumbnails":
                            dirs.remove(d)
                    for name in files:
                        count += 1
                        try:
                            total += (Path(root) / name).stat().st_size
                        except OSError:
                            pass
        except OSError:
            pass
        return {
            "cache_dir": str(cache),
            "data_dir": str(cfg.data_dir),
            "custom": bool(cfg.get("cache_dir", "")),
            "file_count": count,
            "total_size": total,
        }

    def pick_storage_dir(self):
        """选择存储目录但不立即切换"""
        result = _webview_adapter(self._webui).file_dialog("settings", "folder")
        if result is None:
            return {"ok": False, "error": "dialog failed"}
        if not result:
            return {"ok": False, "cancelled": True}
        path = result[0] if isinstance(result, (tuple, list)) else result
        return {"ok": True, "path": path}

    def apply_storage_dir(self, path, move_files=False):
        """切换存储根，可选迁移既有文件"""
        container = self._webui._container
        switch_lock = container.assets.storage_switch_lock
        if not switch_lock.acquire(blocking=False):
            return {"ok": False, "error": "存储目录正在切换"}
        watch = getattr(self._webui, "_folder_watch", None)
        drained = False
        coordinator = getattr(container, "remote_mutations", None)
        try:
            if watch is not None:
                drained = watch.stop()
                if not drained:
                    return {"ok": False, "error": "目录监控任务尚未排空，请稍后重试"}
            if coordinator is None:
                return self._apply_storage_dir(path, move_files)
            with coordinator.mutation("storage.apply") as lease:
                before = container.assets.cache_dir
                try:
                    result = self._apply_storage_dir(path, move_files, lease)
                finally:
                    if container.assets.cache_dir != before:
                        lease.commit()
                return result
        except (RemoteMutationBusyError, RemoteMutationConflictError) as error:
            return {"ok": False, "error": str(error)}
        finally:
            try:
                if watch is not None and drained:
                    try:
                        watch.rebind(container.assets.cache_dir)
                        watch.start()
                    except Exception as error:
                        logger.warning(f"存储切换后目录监控恢复失败: {error}")
            finally:
                switch_lock.release()

    def _apply_storage_dir(self, path, move_files=False, lease=None):
        """执行不含协调器 admission 的存储目录迁移"""
        from ohmymeme.core.imports import _IMPORT_LOCK
        from ohmymeme.core.recovery import StorageRecovery

        old = self._cfg.cache_dir
        protected = (self._cfg.data_dir, self._cfg.thumbnail_dir)
        ok, err = _storage_dir_validation(path, str(old), protected)
        if not ok:
            return {"ok": False, "error": err}
        new = Path(path).resolve()
        previous_cache_dir = self._cfg.get("cache_dir", "")
        previous_dirty = self._cfg._dirty
        committed = False

        def commit_database():
            # Config 持久化后只允许前滚，不把 assets 留在旧根。
            nonlocal committed
            self._cfg.set("cache_dir", str(new))
            try:
                self._cfg.save()
            except OSError:
                self._cfg._data["cache_dir"] = previous_cache_dir
                self._cfg._dirty = previous_dirty
                raise
            committed = True

        def rebind():
            # 已有 sink、mover 和仓储继续引用同一 assets。
            if lease is not None:
                container.rebind_storage(lease)
            else:
                container.assets.rebind_cache(self._cfg.cache_dir)

        def publish():
            # manifest 发布前使既有媒体消费者看到已提交根。
            rebind()
            container.build_manifest()

        try:
            container = self._webui._container
            with _IMPORT_LOCK:
                recovery = StorageRecovery(self._cfg.data_dir, old)
                if (
                    recovery.marker_path.exists()
                    or container.assets.recovery_marker_path.exists()
                ):
                    return {
                        "ok": False,
                        "error": "存在未完成的存储恢复，请重启恢复后重试",
                    }
                try:
                    moved = recovery.migrate(new, move_files, commit_database, publish)
                finally:
                    if committed:
                        rebind()
                        fc = getattr(self._webui, "_file_cache", None)
                        if fc is not None:
                            fc.clear()
        except OSError as error:
            return {"ok": False, "error": f"迁移失败: {error}", "failed": []}
        fc = getattr(self._webui, "_file_cache", None)
        if fc is not None:
            fc.clear()
        _webview_adapter(self._webui).evaluate_main("refreshMemes();")
        return {"ok": True, "cache_dir": str(new), "moved": moved, "failed": []}

    def import_memes(self) -> dict:
        # 在设置窗口选择文件并提交宿主导入服务。
        result = _webview_adapter(self._webui).file_dialog(
            "settings",
            "open",
            allow_multiple=True,
            file_types=("图片文件 (*.png;*.jpg;*.jpeg;*.gif;*.webp;*.bmp)",),
        )
        if result is None:
            return {"ok": False}
        if not result:
            return {"ok": False, "cancelled": True}
        r = self._webui._do_import(result)
        return {
            "ok": True,
            "imported": len(r.get("ids") or []),
            "rejected": r.get("rejected", 0),
        }

    def close_settings(self):
        # 关闭设置窗口。
        self._webui.close_settings()

    def get_current_version(self) -> str:
        # 返回应用版本。
        from ohmymeme import __version__

        return __version__

    def check_update(self, debug=False, force=False) -> dict:
        # 非阻塞查询更新缓存，保留强制刷新参数。
        from ohmymeme import __version__ as cur_ver

        info = updater.check_latest_cached(force=bool(debug) or bool(force))
        info["current"] = cur_ver
        if debug or self._webui._update_debug:
            info["has_update"] = True
        return info

    def start_download(self, url: str) -> bool:
        # 启动更新下载。
        return updater.start_download(url)

    def get_download_progress(self) -> dict:
        # 读取更新下载进度。
        return updater.get_download_progress()

    def run_downloaded_installer(self) -> bool:
        # 成功启动安装器后退出应用。
        ok = updater.run_downloaded_installer()
        if ok:
            self._webui._schedule_quit()
        return ok

    def download_update(self, url: str) -> dict:
        # 保留旧同步下载接口。
        path = updater.download_release(url)
        if not path:
            return {"ok": False, "error": "download failed"}
        ok = updater.run_installer(path)
        return {"ok": ok, "error": "" if ok else "run installer failed"}

    def get_sync_progress(self) -> dict:
        # 读取本实例同步进度。
        return self._sync.get_sync_progress()

    def sync_push(self, delete_remote: bool = None) -> dict:
        # 上传并保留失败项返回形状。
        try:
            r = self._sync.push(delete_remote=delete_remote)
            r["ok"] = True
            return r
        except Exception as e:
            return {
                "ok": False,
                "error": str(e),
                "failed_files": self._sync.get_sync_progress().get("failed_items", []),
            }

    def sync_pull(self, remove_local: bool = None) -> dict:
        # 下载完成后刷新主窗口。
        try:
            r = self._sync.pull(remove_local=remove_local)
            r["ok"] = True
            _webview_adapter(self._webui).evaluate_main(
                "refreshMemes();refreshTags();refreshCollections();"
            )
            return r
        except Exception as e:
            return {
                "ok": False,
                "error": str(e),
                "failed_files": self._sync.get_sync_progress().get("failed_items", []),
            }

    def sync_test(self) -> str:
        # 保留同步连接测试文本结果。
        try:
            return self._sync.sync_test()
        except Exception as e:
            return str(e)

    def delete_all_local(self) -> dict:
        """通过单次 mutation lease 删除本地表情"""
        coordinator = getattr(
            getattr(self._webui, "_container", None), "remote_mutations", None
        )
        if coordinator is None:
            return self._delete_all_local()
        try:
            with coordinator.mutation("library.delete_all_local") as lease:
                result = self._delete_all_local(lease)
                if result.get("ok"):
                    lease.commit()
                return result
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _delete_all_local(self, lease=None) -> dict:
        """执行不含协调器 admission 的本地清空"""
        try:
            cache = self._cfg.cache_dir
            for rel_path, filename in self._library.get_all_meme_files():
                if rel_path == "thumbnails" or rel_path.startswith("thumbnails/"):
                    continue
                path = resolve_in(cache, filename, rel_path)
                if path is None:
                    return {
                        "ok": False,
                        "error": f"非法本地路径: {rel_path}/{filename}",
                    }
                if path.is_file():
                    path.unlink()
            thumbs = self._cfg.thumbnail_dir
            if thumbs.exists():
                for f in thumbs.iterdir():
                    if f.is_file():
                        f.unlink()
            if lease is None:
                self._library.delete_all_metadata()
            else:
                self._library.delete_all_metadata(lease)
            if lease is None:
                self._library.rebuild_manifest()
            else:
                container = self._webui._container
                container.build_manifest()
            _webview_adapter(self._webui).evaluate_main(
                "refreshMemes();refreshTags();refreshCollections();"
            )
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def delete_all_cloud(self) -> dict:
        """删除云端所有表情"""
        try:
            return self._sync.delete_all_remote()
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_remote_orphans(self, delete: bool = False) -> dict:
        """扫描或删除云端孤儿文件"""
        try:
            return self._sync.cleanup_remote_orphans(delete=delete)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def check_sync_status(self) -> dict:
        """比较本地与云端文件集合"""
        try:
            manifest = self._sync.download_index()
            if not manifest:
                return {"ok": False, "error": "无法获取远端索引"}
            local_filenames = set(self._library.get_all_meme_filenames())
            local_count = len(local_filenames)
            remote_memes = manifest.get("memes", [])
            remote_count = len(remote_memes)
            remote_filenames = {m["filename"] for m in remote_memes}
            local_extra = local_filenames - remote_filenames
            local_missing = remote_filenames - local_filenames
            if not local_extra and not local_missing:
                return {
                    "ok": True,
                    "synced": True,
                    "local_count": local_count,
                    "remote_count": remote_count,
                }
            return {
                "ok": True,
                "synced": False,
                "local_count": local_count,
                "remote_count": remote_count,
                "local_extra": len(local_extra),
                "local_missing": len(local_missing),
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def backup_get_info(self) -> dict:
        # 备份目录与列表只读，不触发备份任务
        return self._webui._container.backups.get_info()

    def backup_pick_dir(self) -> dict:
        # 目录选择取消与失败分开返回，前端只在失败时提示
        result = _webview_adapter(self._webui).file_dialog("settings", "folder")
        if result is None:
            return {"ok": False, "error": "dialog failed"}
        if not result:
            return {"ok": False, "cancelled": True}
        path = result[0] if isinstance(result, (tuple, list)) else result
        try:
            return self._webui._container.backups.set_directory(path)
        except (OSError, ValueError) as error:
            return {"ok": False, "error": str(error)}

    def backup_delete(self, name) -> dict:
        # 宿主服务复核文件名与所在目录，前端只传 basename
        try:
            return self._webui._container.backups.delete(name)
        except FileNotFoundError:
            return {"ok": False, "error": "备份文件不存在"}
        except OSError as error:
            return {"ok": False, "error": str(error)}

    def backup_create(self) -> dict:
        # 只登记后台任务，进度由 backup_progress 轮询
        return self._webui._container.backups.start()

    def backup_pick_zip(self) -> dict:
        # 路径来自原生对话框；归档内容仍由宿主按 ZIP 成员校验
        result = _webview_adapter(self._webui).file_dialog(
            "settings", "open", file_types=("备份文件 (*.zip)",)
        )
        if result is None:
            return {"ok": False, "error": "dialog failed"}
        if not result:
            return {"ok": False, "cancelled": True}
        path = result[0] if isinstance(result, (tuple, list)) else result
        return {"ok": True, "path": path}

    def backup_restore(self, path) -> dict:
        # 空库校验与失败原因由宿主服务在任务状态中给出
        return self._webui._container.backups.start(path)

    def backup_progress(self) -> dict:
        # 只返回状态快照，不修改后台进度
        return self._webui._container.backups.get_progress()
