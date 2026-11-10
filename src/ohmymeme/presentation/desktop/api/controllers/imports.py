class ImportController:
    """文件和目录导入 Bridge。"""

    def __init__(self, actions, picker):
        # 对话框与导入用例均由组合根注入。
        self._actions = actions
        self._picker = picker

    def import_memes(self):
        # 选择文件后调用导入用例。
        result = self._picker(
            "open",
            allow_multiple=True,
            file_types=("图片文件 (*.png;*.jpg;*.jpeg;*.gif;*.webp;*.bmp)",),
        )
        if result is None:
            return {"ok": False}
        if not result:
            return {"ok": False, "cancelled": True}
        return self._actions.files(result)

    def import_folder(self, make_collection=True):
        # 选择目录后调用目录导入用例。
        result = self._picker("folder")
        if result is None:
            return {"ok": False, "error": "无法打开目录选择对话框"}
        if not result:
            return {"ok": False, "cancelled": True}
        folder = result[0] if isinstance(result, (tuple, list)) else result
        return self._actions.folder(folder, make_collection)

    def import_from_clipboard(self):
        # 剪贴板读取和媒体转换由注入的应用用例处理。
        return self._actions.clipboard()

    def download_original_image(self, url):
        # 原图选取和下载均由导入用例及注入适配器处理。
        return self._actions.original_image(url)
