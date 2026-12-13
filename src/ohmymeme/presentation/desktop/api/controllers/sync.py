class SyncController:
    """两个窗口共用的同步命令入口。"""

    def __init__(self, actions, settings_window=False):
        # 设置窗口拉取后刷新主窗口。
        self._actions = actions
        self._settings_window = settings_window

    def get_sync_progress(self):
        # 查询进度。
        return self._actions.progress()

    def sync_preview(self, direction, option=None, target=None):
        # 两个窗口使用相同范围预览。
        return self._actions.preview(direction, option, target)

    def sync_push(self, delete_remote=None, approval=None, target=None):
        # 上传选项交给同步用例。
        return self._actions.transfer(
            "push", delete_remote, approval=approval, target=target
        )

    def sync_pull(self, remove_local=None, approval=None, target=None):
        # 下载完成后的刷新由用例执行。
        return self._actions.transfer(
            "pull", remove_local, self._settings_window, approval, target
        )

    def run_auto_sync(self):
        # 启动自动同步。
        return self._actions.automatic()

    def sync_test(self, target=None):
        # 测试连接。
        if target is None:
            return self._actions.test()
        return self._actions.test(target)

    def delete_all_cloud(self, target=None):
        # 删除远端内容。
        if target is None:
            return self._actions.delete_remote()
        return self._actions.delete_remote(target)

    def get_remote_orphans(self, delete=False, approval=None, target=None):
        # 扫描或清理远端孤儿。
        if target is None:
            return self._actions.orphans(delete, approval)
        return self._actions.orphans(delete, approval, target)

    def check_sync_status(self, target=None):
        # 比较本地和远端。
        if target is None:
            return self._actions.status()
        return self._actions.status(target)
