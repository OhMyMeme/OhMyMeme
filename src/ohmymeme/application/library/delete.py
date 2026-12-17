import logging
import sqlite3

from ohmymeme.application.library.errors import RemoteMutationBusyError


def _failure(error):
    # 只返回可操作的提示，完整异常留在本机。
    logging.getLogger(__name__).exception("处理分组删除失败")
    message = {
        "collection_changed": "分组内容已变化，请重新打开删除确认框。",
        "collection_has_children": "请先处理子分组，再仅删除分组。",
        "delete_foreign_file": "目录中有非图片或无法识别的文件，请先将它们移出。",
        "delete_unsafe_path": "目录中存在链接、联接点或不安全路径，请先检查目录。",
        "delete_original_missing": "有原图缺失，请检查目录并重新扫描。",
        "delete_recovery_pending": "上次删除尚未恢复，请重启后再试。",
    }.get(str(error), "无法完成分组操作，请检查图库目录和日志。")
    if isinstance(error, RemoteMutationBusyError):
        message = "图库正在写入，请稍后重试。"
    elif getattr(error, "sqlite_errorcode", None) in (
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
    ):
        message = "图库数据库正忙，请稍后重试。"
    elif getattr(error, "winerror", None) in (32, 33):
        message = "文件正在被占用，请关闭使用它的程序后重试。"
    elif isinstance(error, PermissionError):
        message = "无法访问分组，请检查目录权限。"
    elif (
        isinstance(error, FileNotFoundError) or getattr(error, "winerror", None) == 145
    ):
        message = "目录内容已变化，请重新检查分组。"
    return {"ok": False, "error": message}


class DeleteMedia:
    """在共享写门内可恢复地删除媒体与元数据。"""

    def __init__(
        self,
        catalog,
        gate,
        journal,
        all_ids=None,
        rebuild=None,
        refresh=None,
        clear_thumbnails=None,
    ):
        # 日志适配器持有精确身份、文件暂存及恢复能力。
        self._catalog = catalog
        self._gate = gate
        self._journal = journal
        self._all_ids = all_ids
        self._rebuild = rebuild
        self._refresh = refresh
        self._clear_thumbnails = clear_thumbnails

    def delete(self, meme_id):
        # 单项与批量共用同一持久删除事务。
        result = self._delete([meme_id])
        return result["ok"] and result["deleted"] == 1

    def delete_many(self, meme_ids, expected_paths=None):
        # 去重保序，整批元数据由单个数据库事务提交。
        return self._delete(
            list(dict.fromkeys(int(value) for value in (meme_ids or []))),
            expected_paths=expected_paths,
        )

    def delete_all(self):
        # 包括空分组和标签的清理仍由图库服务在同一租约内完成。
        try:
            result = self._delete(None)
            if result["ok"]:
                self._refresh()
                return {"ok": True}
            return {"ok": False, "error": "删除失败"}
        except Exception as error:
            return {"ok": False, "error": str(error)}

    def delete_collection_tree(self, collection_id, directory):
        # 永久删除必须显式指定正 ID 和用户确认的完整目录。
        return self._delete([], (collection_id, directory))["ok"]

    def preview_collection_delete(self, collection_id, directory):
        # 预览只读，不在用户确认期间占用写租约。
        try:
            return self._journal.preview_collection(collection_id, directory)
        except Exception as error:
            return _failure(error)

    def confirm_collection_delete(self, collection_id, directory, token, keep):
        # 两种模式都在写门内重新核对预览范围。
        try:
            if not token or type(keep) is not bool:
                raise RuntimeError("collection_changed")
            result = self._delete([], (collection_id, directory, keep, token))
            if not result["ok"]:
                raise RuntimeError("collection_changed")
            return {"ok": True}
        except Exception as error:
            return _failure(error)

    def _delete(self, ids, collection=None, expected_paths=None):
        # marker 的数据库精确身份决定恢复方向，不以异常猜提交。
        with self._gate.mutation("library.delete_memes") as lease:
            self._journal.recover()
            # 确认后到获得写门期间可能新增引用，暂存前再次核对影响范围。
            if expected_paths is not None:
                if self._catalog.get_meme_collection_paths(ids) != expected_paths:
                    return {"ok": False, "deleted": 0, "changed": True}
            all_records = ids is None
            if all_records:
                ids = self._all_ids()
            record = (
                self._journal.prepare_collection(*collection)
                if collection
                else self._journal.prepare(ids)
            )
            if record is None:
                if all_records:
                    self._catalog.delete_all_metadata(lease)
                    lease.commit()
                    self._rebuild()
                    self._clear_thumbnails()
                return {"ok": True, "deleted": 0}
            selected = [entry["id"] for entry in record["entries"]]
            manifest_built = False
            try:
                self._journal.stage(record)
                if collection:
                    self._journal.commit_collection(record)
                elif all_records:
                    self._catalog.delete_all_metadata(lease)
                else:
                    manifest_built = (
                        self._catalog.delete_memes(selected, lease=lease) is True
                    )
            except Exception:
                lease.commit()
                if self._journal.recover():
                    if all_records:
                        self._clear_thumbnails()
                    return {"ok": True, "deleted": len(selected)}
                raise
            lease.commit()
            committed = self._journal.recover(manifest_already_built=manifest_built)
            if not committed:
                return {"ok": False, "deleted": 0}
            if all_records:
                self._clear_thumbnails()
            return {"ok": True, "deleted": len(selected)}
