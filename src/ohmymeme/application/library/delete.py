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

    def delete_many(self, meme_ids):
        # 去重保序，整批元数据由单个数据库事务提交。
        return self._delete(
            list(dict.fromkeys(int(value) for value in (meme_ids or [])))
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

    def _delete(self, ids, collection=None):
        # marker 的数据库精确身份决定恢复方向，不以异常猜提交。
        with self._gate.mutation("library.delete_memes") as lease:
            self._journal.recover()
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
