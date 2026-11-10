import logging
import os
from urllib.parse import urlparse, urlunparse

logger = logging.getLogger(__name__)


class ImportActions:
    """协调已选择文件和目录的图库导入。"""

    def __init__(
        self,
        import_paths,
        scan_folder,
        catalog,
        clipboard_source,
        local_path,
        download,
        config,
        connectivity,
    ):
        # 扫描与导入均通过外部能力，图库服务负责可选分组。
        self._import_paths = import_paths
        self._scan_folder = scan_folder
        self._catalog = catalog
        self._clipboard_source = clipboard_source
        self._local_path = local_path
        self._download = download
        self._config = config
        self._connectivity = connectivity

    def files(self, paths):
        # 导入结果沿用 ImageImportService 的 ID 和拒绝计数。
        result = self._import_paths(paths)
        return {
            "ok": True,
            "imported": len(result.get("ids") or []),
            "rejected": result.get("rejected", 0),
        }

    def folder(self, folder, make_collection=True):
        # 空目录不发起导入；成功后才创建可选分组。
        try:
            files, names = self._scan_folder(folder)
            if not files:
                return {"ok": False, "error": "文件夹中没有支持的图片"}
            result = self._import_paths(files, names)
            ids = result.get("ids") or []
            folder_name = os.path.basename(os.path.normpath(folder))
            collection_id = None
            if make_collection and ids:
                collection_id = self._catalog.add_imported_to_collection(
                    folder_name, ids
                )
            return {
                "ok": True,
                "imported": len(ids),
                "rejected": result.get("rejected", 0),
                "collection_id": collection_id,
                "collection_name": folder_name if make_collection and ids else None,
            }
        except Exception as error:
            logger.error("import_folder failed: %s", error)
            return {"ok": False, "error": str(error)}

    def clipboard(self):
        # 临时图像只在注入的剪贴板上下文存活期间导入。
        try:
            with self._clipboard_source() as (paths, digest):
                if digest and self._catalog.has_meme_hash(digest):
                    return {"ok": False, "error": "该图片已存在"}
                result = (
                    self._import_paths(paths, [""])
                    if digest
                    else self._import_paths(paths)
                )
                ids = result.get("ids") or []
                original = self._catalog.get_meme_display_name(ids[0]) if ids else None
                return {
                    "ok": True,
                    "id": ids[0] if ids else 0,
                    "name": original or "未命名",
                    "rejected": result.get("rejected", 0),
                }
        except Exception as error:
            return {"ok": False, "error": str(error)}

    def original_image(self, url):
        # 本地导入不依赖联网；远端在受控适配器内下载并导入。
        value = url.strip()
        local = self._local_path(value)
        if local:
            return self._original_result(self._import_paths([local]))
        parsed = urlparse(value)
        cleaned = urlunparse(parsed._replace(path=parsed.path.split("@", 1)[0]))
        if not self._config.get("try_original_image", False):
            return {"ok": False, "error": "功能未启用"}
        if not self._connectivity()["ok"]:
            return {"ok": False, "error": "无网络连接"}
        try:
            with self._download(cleaned) as path:
                return self._original_result(self._import_paths([path]))
        except Exception as error:
            return {"ok": False, "error": str(error)}

    def _original_result(self, result):
        # 将宿主导入结果映射为原图入口返回值。
        ids = result.get("ids") or []
        if ids:
            return {"ok": True, "id": ids[0]}
        if result.get("rejected"):
            return {
                "ok": False,
                "rejected": result["rejected"],
                "error": "文件超过大小/分辨率限制，已跳过",
            }
        return {"ok": False, "error": "导入失败"}
