import os


class MediaDeletion:
    """清理已删除媒体的派生缓存。"""

    def __init__(self, thumbnail_dir, forget):
        # 缓存根动态获取，避免存储切根后仍使用旧路径。
        self._thumbnail_dir = thumbnail_dir
        self._forget = forget

    def cleanup(self, entries):
        # 仅在元数据已提交后清理可再生成的派生物。
        ids = {str(entry["id"]) for entry in entries}
        try:
            with os.scandir(self._thumbnail_dir()) as thumbnails:
                for thumbnail in thumbnails:
                    prefix, separator, _ = thumbnail.name.partition("_")
                    if (
                        separator
                        and prefix in ids
                        and os.path.normcase(thumbnail.name).endswith(".png")
                    ):
                        try:
                            os.unlink(thumbnail.path)
                        except OSError:
                            pass
        except OSError:
            pass
        for entry in entries:
            self._forget(entry["filename"], entry["dir"])

    def clear(self):
        # 清空图库后移除孤立缩略图。
        directory = self._thumbnail_dir()
        if directory.exists():
            for path in directory.iterdir():
                if path.is_file():
                    path.unlink()
