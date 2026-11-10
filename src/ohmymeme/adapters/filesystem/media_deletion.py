class MediaDeletion:
    """清理已删除媒体的派生缓存。"""

    def __init__(self, thumbnail_dir, forget):
        # 缓存根动态获取，避免存储切根后仍使用旧路径。
        self._thumbnail_dir = thumbnail_dir
        self._forget = forget

    def cleanup(self, entry):
        # 仅在元数据已提交后清理可再生成的派生物。
        meme_id, filename = entry["id"], entry["filename"]
        for thumbnail in self._thumbnail_dir().glob(f"{meme_id}_*.png"):
            try:
                thumbnail.unlink()
            except Exception:
                pass
        self._forget(filename, meme_id)

    def clear(self):
        # 清空图库后移除孤立缩略图。
        directory = self._thumbnail_dir()
        if directory.exists():
            for path in directory.iterdir():
                if path.is_file():
                    path.unlink()
