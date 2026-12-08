class DesktopSync:
    """桌面同步命令和只读状态投影。"""

    def __init__(self, sync, config, library, refresh):
        # 网络、图库和窗口刷新由装配方提供。
        self._sync = sync
        self._config = config
        self._library = library
        self._refresh = refresh

    def progress(self):
        # 读取同步状态快照。
        return self._sync.get_sync_progress()

    def preview(self, direction, option=None):
        # 正常读取失败也传回可读原因。
        if direction not in ("push", "pull"):
            return {"error": "未知同步方向"}
        try:
            return self._sync.preview(direction, option)
        except Exception as error:
            return {"error": str(error)}

    def transfer(self, direction, option=None, refresh=False, approval=None):
        # 失败保留当前失败项，成功时设置窗口才刷新图库。
        if not isinstance(approval, str) or not approval.strip():
            return {"outcome": "failed", "error": "请先预览并确认同步范围"}
        try:
            method, key = (
                (self._sync.push, "delete_remote")
                if direction == "push"
                else (self._sync.pull, "remove_local")
            )
            result = method(**{key: option, "approval": approval})
            result.setdefault("outcome", self._outcome(result))
            if refresh and result.get("committed"):
                try:
                    self._refresh()
                except Exception:
                    result["refresh_failed"] = True
            return result
        except Exception as error:
            return {"outcome": "failed", "error": str(error)}

    @staticmethod
    def _outcome(result):
        # 已经生效的变更和取消状态分别传给界面。
        if result.get("cancelled"):
            return "cancelled"
        if result.get("partial") or result.get("errors") or result.get("ok") is False:
            return "partial" if result.get("committed") else "failed"
        return "completed"

    def automatic(self):
        # 自动同步顺序和连接为空时的结果保持不变。
        result = {"fetched": False, "synced": False, "error": ""}
        if not self._config.get("sync_connection"):
            return result
        try:
            if self._config.get("sync_auto_fetch_index", False):
                result["fetched"] = self._sync.download_index() is not None
            if self._config.get("sync_auto_sync", False):
                transfer = self._sync.pull(
                    remove_local=self._config.get("sync_auto_remove_local", False)
                    is True
                )
                result["synced"] = transfer.get("downloaded", 0) > 0
        except Exception as error:
            result["error"] = str(error)
        return result

    def test(self):
        # 保持连接测试的文本结果。
        try:
            return self._sync.sync_test()
        except Exception as error:
            return str(error)

    def delete_remote(self):
        # 删除操作由同步服务执行。
        try:
            return self._sync.delete_all_remote()
        except Exception as error:
            return {"ok": False, "error": str(error)}

    def orphans(self, delete=False, approval=None):
        # 删除与只读扫描由同步服务协调。
        if delete and (not isinstance(approval, str) or not approval.strip()):
            return {"outcome": "failed", "error": "请先扫描并确认云端孤儿文件"}
        try:
            result = self._sync.cleanup_remote_orphans(delete=delete, approval=approval)
            if not result.pop("ok"):
                result["outcome"] = "partial" if result.get("removed") else "failed"
            return result
        except Exception as error:
            return {"outcome": "failed", "error": str(error)}

    def status(self):
        # 同步状态按两个文件名集合比较，不修改远端。
        try:
            manifest = self._sync.download_index(read_only=True)
            if not manifest:
                return {"ok": False, "error": "无法获取远端索引"}
            local = set(self._library.get_all_meme_filenames())
            memes = manifest.get("memes", [])
            remote = {meme["filename"] for meme in memes}
            result = {
                "ok": True,
                "synced": local == remote,
                "local_count": len(local),
                "remote_count": len(memes),
            }
            if local != remote:
                result.update(
                    local_extra=len(local - remote), local_missing=len(remote - local)
                )
            return result
        except Exception as error:
            return {"ok": False, "error": str(error)}
