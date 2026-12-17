from threading import Lock

from ohmymeme.application.library_queries import validate_gallery_options


def _validate_sort(preferences):
    # 保存完整的四项规则，拒绝把会话筛选写入偏好。
    validate_gallery_options(preferences)
    if not isinstance(preferences, dict) or preferences.keys() != {
        "mode",
        "direction",
        "priorities",
    }:
        raise ValueError("invalid_gallery_sort")
    rules = preferences["priorities"]
    if len(rules) != 4 or len({rule["field"] for rule in rules}) != 4:
        raise ValueError("invalid_gallery_priorities")


class LibraryController:
    """将图库 Bridge 调用交给已装配的图库用例。"""

    def __init__(self, catalog, startup_bg_color, config=None, animation_index=None):
        # 初始化投影所需的显示值与图库用例显式注入。
        self._catalog = catalog
        self._startup_bg_color = startup_bg_color
        self._config = config
        self._animation_index = animation_index
        self._batch_lock = Lock()
        self._batch_progress = {}

    def search_memes(
        self,
        keyword="",
        tags=None,
        collection_id=None,
        offset=0,
        limit=200,
        options=None,
    ):
        # 查询分页。
        args = (keyword, tags, collection_id, offset, limit)
        if options is None:
            return self._catalog.search_memes(*args)
        return self._catalog.search_memes(*args, options=options)

    def count_memes(self, keyword="", tags=None, collection_id=None, options=None):
        # 统计查询结果。
        if options is None:
            return self._catalog.count_memes(keyword, tags, collection_id)
        return self._catalog.count_memes(keyword, tags, collection_id, options=options)

    def save_gallery_sort(self, preferences):
        # 原子保存本机排序偏好。
        _validate_sort(preferences)
        self._config.save_patch({"gallery_sort": preferences})
        return True

    def animation_index_status(self, start=False):
        # 查询进度时不重复发起扫描。
        if start:
            return self._animation_index.start()
        return self._animation_index.status()

    def get_tags(self):
        # 查询标签。
        return self._catalog.get_tags()

    def get_meme_info(self, meme_id):
        # 读取原图属性和可编辑信息。
        return self._catalog.get_meme_info(meme_id)

    def save_meme_info(self, meme_id, file_hash, name, description, tags):
        # 交给图库在同一写入操作内保存。
        return self._catalog.save_meme_info(meme_id, file_hash, name, description, tags)

    def get_meme_tags(self, meme_id):
        # 查询表情标签。
        return self._catalog.get_meme_tags(meme_id)

    def set_meme_tags(self, meme_id, tags):
        # 替换表情标签。
        return self._catalog.set_meme_tags(meme_id, tags)

    def get_init_data(self):
        # 首屏与后续分页使用相同偏好，损坏的本地配置回到默认顺序。
        preferences = self._config.get("gallery_sort") if self._config else None
        try:
            _validate_sort(preferences)
        except ValueError:
            return self._catalog.get_init_data(self._startup_bg_color)
        data = self._catalog.get_init_data(self._startup_bg_color, options=preferences)
        return {**data, "gallery_sort": preferences}

    def toggle_favorite(self, meme_id):
        # 切换收藏。
        return self._catalog.toggle_favorite(meme_id)

    def is_favorite(self, meme_id):
        # 查询收藏。
        return self._catalog.is_favorite(meme_id)

    def rename_meme(self, meme_id, new_name):
        # 修改表情显示名。
        return self._catalog.rename_meme(meme_id, new_name)

    def get_collections(self):
        # 查询分组。
        return self._catalog.get_collections()

    def get_child_collections(self, parent_id):
        # 查询直接子分组。
        return self._catalog.get_child_collections(parent_id)

    def search_collections(self, keyword=""):
        # 查询名称匹配的分组。
        return self._catalog.search_collections(keyword)

    def get_collection_members(self, collection_id):
        # 查询分组成员。
        return self._catalog.get_collection_members(collection_id)

    def add_to_collection(self, meme_id, name):
        # 按名称加入分组。
        return self._catalog.add_to_collection(meme_id, name)

    def add_to_existing_collection(self, meme_id, collection_id):
        # 加入已有分组。
        return self._catalog.add_to_existing_collection(meme_id, collection_id)

    def batch_add_to_collection(self, meme_ids, collection_id):
        # 复制到目标组时保留全部已有归属。
        return self._transfer(meme_ids, collection_id, None)

    def batch_move_to_collection(self, meme_ids, source_id, collection_id):
        # 0 表示由图库按每张图片的实际归属选择来源。
        if source_id < 0 or collection_id <= 0:
            return False
        return self._transfer(meme_ids, collection_id, source_id)

    def _transfer(self, meme_ids, collection_id, source_id):
        # 同一主窗只发布当前批次的完整快照，进度读取不等待图库写入。
        if not self._batch_lock.acquire(blocking=False):
            return False

        def report(stage, done, total):
            # 移动阶段按需移动的原图计数，其他阶段不推算百分比。
            self._batch_progress = {
                "collection_id": collection_id,
                "stage": stage,
                "done": done,
                "total": total,
            }

        try:
            report("preparing", 0, 0)
            if source_id is not None:
                return self._catalog.batch_move_to_collection(
                    meme_ids, source_id, collection_id, progress=report
                )
            return self._catalog.batch_add_to_collection(
                meme_ids, collection_id, progress=report
            )
        finally:
            self._batch_progress = {}
            self._batch_lock.release()

    def collection_add_progress(self):
        # 返回当前批次进度，空对象表示没有活动写入。
        return self._batch_progress.copy()

    def set_collection_members(self, collection_id, meme_ids):
        # 替换分组成员。
        return self._catalog.set_collection_members(collection_id, meme_ids)

    def set_collection_members_new(self, name, meme_ids):
        # 创建分组及其成员。
        return self._catalog.create_collection_members(name, meme_ids)

    def reorder_memes(self, meme_ids):
        # 修改全局顺序。
        return self._catalog.reorder_memes(meme_ids)

    def reorder_collections(self, collection_ids):
        # 修改分组顺序。
        return self._catalog.reorder_collections(collection_ids)

    def reorder_collection_members(self, collection_id, meme_ids):
        # 修改组内顺序。
        return self._catalog.reorder_collection_members(collection_id, meme_ids)

    def delete_collection(self, collection_id):
        # 删除分组。
        return self._catalog.delete_collection(collection_id)

    def rename_collection(self, collection_id, new_name):
        # 修改分组名。
        return self._catalog.rename_collection(collection_id, new_name)

    def create_subcollection(self, name, parent_id):
        # 创建子分组。
        return self._catalog.create_subcollection(name, parent_id)

    def record_meme_use(self, meme_id):
        # 记录最近使用。
        return self._catalog.record_meme_use(meme_id)

    def remove_from_recent(self, meme_id):
        # 移除最近使用记录。
        return self._catalog.remove_from_recent(meme_id)

    def clear_recent(self):
        # 清空最近使用。
        return self._catalog.clear_recent()

    def remove_from_collection(self, meme_id, collection_id):
        # 从分组移出表情。
        return self._catalog.remove_from_collection(meme_id, collection_id)
