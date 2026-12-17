import sqlite3

from ohmymeme.ports.library import FolderPersistenceError


class FolderPersistence:
    # 只转换 SQLite 错误，其他异常保持原样。
    def __init__(self, database):
        self._database = database

    def _call(self, method, *args, **kwargs):
        try:
            return method(*args, **kwargs)
        except sqlite3.Error as error:
            raise FolderPersistenceError(str(error)) from error

    def meme_locations(self):
        return self._call(self._database.meme_locations)

    def update_meme(self, meme_id, **fields):
        return self._call(self._database.update_meme, meme_id, **fields)

    def get_collections(self):
        return self._call(self._database.get_collections)

    def derived_collection_ids(self):
        return self._call(self._database.derived_collection_ids)

    def create_collection(self, name, parent_id=None, **kwargs):
        return self._call(self._database.create_collection, name, parent_id, **kwargs)

    def mark_collection_derived(self, collection_id):
        return self._call(self._database.mark_collection_derived, collection_id)

    def search(self, **filters):
        return self._call(self._database.search, **filters)

    def set_collection_members(self, collection_id, meme_ids):
        return self._call(
            self._database.set_collection_members, collection_id, meme_ids
        )

    def sync_disk_collection_members(self, collection_id, meme_ids):
        return self._call(
            self._database.sync_disk_collection_members, collection_id, meme_ids
        )

    def get_by_filename(self, filename, rel_path=None):
        return self._call(self._database.get_by_filename, filename, rel_path)
