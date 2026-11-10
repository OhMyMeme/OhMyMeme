class MediaActions:
    """复制媒体和执行原生拖拽的应用用例。"""

    def __init__(self, catalog, config, locate, converters, clipboard, drag, hide):
        # 所有外部能力由装配方提供，应用层不依赖平台实现。
        self._catalog = catalog
        self._config = config
        self._locate = locate
        self._converters = converters
        self._clipboard = clipboard
        self._drag = drag
        self._hide = hide

    def _path(self, meme_id):
        # 根据图库身份定位原图。
        filename = self._catalog.get_meme_filename(meme_id)
        return self._locate(filename, meme_id) if filename else ""

    def copy(self, meme_id):
        # 只有复制成功后才记录最近使用并请求隐藏。
        path = self._path(meme_id)
        if not path:
            return {"ok": False, "status": "copy_failed"}
        mode = int(self._config.get("copy_resize_mode", 1) or 0)
        maximum = int(self._config.get("copy_resize_max", 200) or 200)
        converter = self._converters.get(mode)
        if converter:
            path = converter(path, maximum) or path
        if not self._clipboard(path):
            return {"ok": False, "status": "copy_failed"}
        if self._config.get("record_recent_use", True):
            self._catalog.record_meme_use(meme_id)
        self._hide()
        return {"ok": True, "status": "copied"}

    def start_drag(self, meme_id):
        # 取消或失败不触发隐藏。
        path = self._path(meme_id)
        if not path:
            return False
        try:
            ok = bool(self._drag(path))
            if ok:
                self._hide()
            return ok
        except Exception:
            return False
