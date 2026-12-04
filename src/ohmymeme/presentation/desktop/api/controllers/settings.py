class SettingsController:
    """设置、存储和备份 Bridge 输入适配。"""

    def __init__(self, settings, hotkey_changed, storage, backups, picker):
        # 所有有副作用的服务和原生选择器均由调用方注入。
        self._settings = settings
        self._hotkey_changed = hotkey_changed
        self._storage = storage
        self._backups = backups
        self._picker = picker

    def get_settings(self):
        # 读取设置快照。
        return self._settings.get_settings()

    def save_settings(self, settings):
        # 持久化后通知快捷键注册器。
        try:
            hotkey = self._settings.save_settings(settings)
        except ValueError:
            return False
        if hotkey:
            self._hotkey_changed(hotkey)
        return True

    def reset_settings(self):
        # 重置后重新注册快捷键。
        result = self._settings.reset_settings()
        self._hotkey_changed(result["hotkey"])
        return result

    def get_storage_info(self):
        # 文件统计属于存储用例。
        return self._storage().info()

    def apply_storage_dir(self, path, move_files=False):
        # 迁移和恢复归存储用例。
        return self._storage().apply(path, move_files)

    def _pick(self, kind, **options):
        # 区分对话框失败和用户取消。
        result = self._picker(kind, **options)
        if result is None:
            return {"ok": False, "error": "dialog failed"}
        if not result:
            return {"ok": False, "cancelled": True}
        path = result[0] if isinstance(result, (tuple, list)) else result
        return {"ok": True, "path": path}

    def pick_storage_dir(self):
        # 仅选择目录，不立即切换。
        return self._pick("folder")

    def backup_get_info(self):
        # 读取备份列表。
        return self._backups().get_info()

    def backup_pick_dir(self):
        # 选择后由备份服务验证并持久化目录。
        result = self._pick("folder")
        if not result["ok"]:
            return result
        try:
            return self._backups().set_directory(result["path"])
        except (OSError, ValueError) as error:
            return {"ok": False, "error": str(error)}

    def backup_delete(self, name):
        # 删除及文件名校验由备份服务完成。
        try:
            return self._backups().delete(name)
        except FileNotFoundError:
            return {"ok": False, "error": "备份文件不存在"}
        except OSError as error:
            return {"ok": False, "error": str(error)}

    def backup_create(self):
        # 提交备份任务。
        return self._backups().start()

    def backup_pick_zip(self):
        # 选择备份包，内容由备份服务校验。
        return self._pick("open", file_types=("备份文件 (*.zip)",))

    def backup_restore(self, path):
        # 提交外部 ZIP 恢复任务，空路径不能被解释为创建备份。
        if not path:
            return {"ok": False, "error": "请选择备份文件"}
        return self._backups().start(path)

    def backup_restore_listed(self, name):
        # 列表只提交文件名，由备份服务解析。
        return self._backups().restore_listed(name)

    def backup_progress(self):
        # 读取备份任务快照。
        return self._backups().get_progress()
