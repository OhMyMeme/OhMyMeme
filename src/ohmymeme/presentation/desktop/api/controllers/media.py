class MediaController:
    """媒体定位、复制、拖拽与删除的 Bridge 入口。"""

    def __init__(self, catalog, locate, actions, deletion):
        # 媒体操作和持久删除用例由组合根注入。
        self._catalog = catalog
        self._locate = locate
        self._actions = actions
        self._deletion = deletion

    def get_meme_path(self, meme_id):
        # 身份先由图库解析，再交给媒体定位能力。
        filename = self._catalog.get_meme_filename(meme_id)
        return self._locate(filename, meme_id) if filename else ""

    def get_meme_paths(self, meme_ids):
        # 单个无效身份不影响其他结果。
        result = {}
        for value in meme_ids:
            try:
                meme_id = int(value)
                path = self.get_meme_path(meme_id)
                if path:
                    result[meme_id] = path
            except Exception:
                continue
        return result

    def copy_meme(self, meme_id):
        # 复制和成功后的操作由应用用例完成。
        return self._actions.copy(meme_id)

    def start_native_drag(self, meme_id):
        # 平台拖拽能力已注入应用用例。
        return self._actions.start_drag(meme_id)

    def delete_meme(self, meme_id):
        # 文件及元数据删除由同一用例协调。
        return self._deletion.delete(meme_id)

    def delete_memes(self, meme_ids):
        # 批量删除保留输入去重及实际删除计数。
        return self._deletion.delete_many(meme_ids)

    def delete_memes_confirmed(self, meme_ids, paths):
        # 全库删除只允许影响已确认的路径。
        return self._deletion.delete_many(meme_ids, expected_paths=paths)

    def delete_collection_memes(self, collection_id, meme_ids):
        # 分组删除只能交给核对成员归属的图库用例。
        if collection_id <= 0 or not meme_ids or any(mid <= 0 for mid in meme_ids):
            return False
        return self._catalog.delete_collection_memes(collection_id, meme_ids)

    def get_meme_collection_paths(self, meme_ids):
        # 全库删除前展示所有受影响的分组路径。
        return self._catalog.get_meme_collection_paths(meme_ids)

    def delete_collection_tree(self, collection_id, directory):
        # 永久删除与普通移出分组分开，防止旧调用误删媒体。
        return self._deletion.delete_collection_tree(collection_id, directory)

    def preview_collection_delete(self, collection_id, directory):
        # 返回磁盘预览及其确认令牌。
        return self._deletion.preview_collection_delete(collection_id, directory)

    def confirm_collection_delete(self, collection_id, directory, token, keep):
        # 按预览身份确认删除或保留原图。
        return self._deletion.confirm_collection_delete(
            collection_id, directory, token, keep
        )

    def delete_all_local(self):
        # 清空图库及派生元数据由持久删除用例协调。
        return self._deletion.delete_all()
