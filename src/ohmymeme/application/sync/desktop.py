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

    def transfer(self, direction, option=None, refresh=False):
        # 失败保留当前失败项，成功时设置窗口才刷新图库。
        try:
            if direction == "push":
                result = self._sync.push(
                    **({} if option is None else {"delete_remote": option})
                )
            else:
                result = self._sync.pull(
                    **({} if option is None else {"remove_local": option})
                )
            result["ok"] = True
            if refresh:
                self._refresh()
            return result
        except Exception as error:
            return {
                "ok": False,
                "error": str(error),
                "failed_files": self._sync.get_sync_progress().get("failed_items", []),
            }

    def automatic(self):
        # 自动同步顺序和连接为空时的结果保持不变。
        result = {"fetched": False, "synced": False, "error": ""}
        if not self._config.get("sync_connection"):
            return result
        try:
            if self._config.get("sync_auto_fetch_index", False):
                result["fetched"] = self._sync.download_index() is not None
            if self._config.get("sync_auto_sync", False):
                result["synced"] = self._sync.pull().get("downloaded", 0) > 0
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

    def orphans(self, delete=False):
        # 删除与只读扫描由同步服务协调。
        try:
            return self._sync.cleanup_remote_orphans(delete=delete)
        except Exception as error:
            return {"ok": False, "error": str(error)}

    def status(self):
        # 同步状态按两个文件名集合比较，不修改远端。
        try:
            manifest = self._sync.download_index()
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
