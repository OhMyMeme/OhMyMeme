"""将兼容 MemeDB 门面适配为目录持久化端口。"""

import sqlite3
from collections.abc import Callable, Sequence
from functools import wraps

from ohmymeme.ports.library import (
    LibraryChildCollection,
    LibraryCollectionRow,
    LibraryMemeRow,
    LibraryPersistenceError,
    LibraryQueryOptions,
)

from .store import MemeDB


def _translate[**P, R](callback: Callable[P, R]) -> Callable[P, R]:
    # 仅翻译数据库异常，数据规则与文件错误仍保持各自语义。
    @wraps(callback)
    def call(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return callback(*args, **kwargs)
        except sqlite3.Error as error:
            raise LibraryPersistenceError(str(error)) from error

    return call


class MemeDbLibraryPort:
    """仅通过 MemeDB 的公开兼容方法提供目录持久化。"""

    def __init__(self, database: MemeDB) -> None:
        self._database = database

    @_translate
    def get_by_id(self, meme_id: int) -> LibraryMemeRow | None:
        row = self._database.get_by_id(meme_id)
        return self._meme(row) if row is not None else None

    @_translate
    def get_meme_info(self, meme_id: int) -> dict[str, int | str | list[str]] | None:
        # 转发完整图片信息的单次快照。
        return self._database.get_meme_info(meme_id)

    @_translate
    def save_meme_info(
        self,
        meme_id: int,
        file_hash: str,
        name: str,
        description: str,
        tags: Sequence[str],
    ) -> None:
        # 用图片身份约束整次元数据写入。
        self._database.save_meme_info(meme_id, file_hash, name, description, list(tags))

    @_translate
    def has_hash(self, file_hash: str) -> bool:
        return self._database.get_by_hash(file_hash) is not None

    @_translate
    def has_filename(self, filename: str, rel_path: str | None = None) -> bool:
        return self._database.get_by_filename(filename, rel_path) is not None

    @_translate
    def search(
        self,
        keyword: str,
        tags: Sequence[str],
        collection_ids: Sequence[int],
        favorite_only: bool,
        uncategorized_only: bool,
        offset: int,
        limit: int,
        *,
        options: LibraryQueryOptions | None = None,
    ) -> tuple[LibraryMemeRow, ...]:
        collection_id = list(collection_ids) if collection_ids else None
        rows = self._database.search(
            keyword=keyword,
            tags=list(tags),
            collection_id=collection_id,
            favorite_only=favorite_only,
            uncategorized_only=uncategorized_only,
            offset=offset,
            limit=limit,
            include_favorite=True,
            options=options,
        )
        return tuple(self._meme(row) for row in rows)

    @_translate
    def count(
        self,
        keyword: str,
        tags: Sequence[str],
        collection_ids: Sequence[int],
        favorite_only: bool,
        uncategorized_only: bool,
        *,
        options: LibraryQueryOptions | None = None,
    ) -> int:
        collection_id = list(collection_ids) if collection_ids else None
        return self._database.count(
            keyword=keyword,
            tags=list(tags),
            collection_id=collection_id,
            favorite_only=favorite_only,
            uncategorized_only=uncategorized_only,
            options=options,
        )

    @_translate
    def get_recent(
        self,
        limit: int,
        offset: int,
        *,
        keyword: str = "",
        tags: Sequence[str] = (),
        options: LibraryQueryOptions | None = None,
    ) -> tuple[LibraryMemeRow, ...]:
        rows = self._database.get_recent(
            limit,
            offset,
            include_favorite=True,
            keyword=keyword,
            tags=tags,
            options=options,
        )
        return tuple(self._meme(row) for row in rows)

    @_translate
    def count_recent(
        self,
        *,
        keyword: str = "",
        tags: Sequence[str] = (),
        options: LibraryQueryOptions | None = None,
    ) -> int:
        return self._database.count_recent(keyword=keyword, tags=tags, options=options)

    @_translate
    def get_all_tags(self) -> tuple[str, ...]:
        return tuple(self._database.get_all_tags())

    @_translate
    def get_meme_tags(self, meme_id: int) -> tuple[str, ...]:
        return tuple(self._database.get_meme_tags(meme_id))

    @_translate
    def set_meme_tags(self, meme_id: int, tags: Sequence[str]) -> None:
        self._database.set_meme_tags(meme_id, list(tags))

    @_translate
    def rename_meme(self, meme_id: int, new_name: str) -> None:
        self._database.update_meme(meme_id, original_name=new_name)

    @_translate
    def delete_meme(self, meme_id: int) -> None:
        self._database.delete_meme(meme_id)

    @_translate
    def delete_memes(self, meme_ids: Sequence[int]) -> None:
        self._database.delete_memes(list(meme_ids))

    @_translate
    def delete_all(self) -> None:
        self._database.delete_all()

    @_translate
    def toggle_favorite(self, meme_id: int) -> bool:
        return self._database.toggle_favorite(meme_id)

    @_translate
    def is_favorite(self, meme_id: int) -> bool:
        return self._database.is_favorite(meme_id)

    @_translate
    def create_collection(
        self, name: str, parent_id: int | None = None, *, derived: bool = False
    ) -> int:
        return self._database.create_collection(name, parent_id, derived=derived)

    @_translate
    def collection_exists(self, name: str, parent_id: int | None = None) -> bool:
        return self._database.collection_exists(name, parent_id)

    @_translate
    def add_to_collection(self, meme_id: int, collection_id: int) -> None:
        self._database.add_to_collection(meme_id, collection_id)

    @_translate
    def add_memes_to_collection(
        self,
        meme_ids: Sequence[int],
        collection_id: int,
        *,
        directory: str | None = None,
        require_all: bool = False,
    ) -> int:
        # 在单个事务中追加目标分组关系。
        return self._database.add_memes_to_collection(
            list(meme_ids), collection_id, directory=directory, require_all=require_all
        )

    @_translate
    def collection_add_candidates(self, meme_ids: Sequence[int], collection_id: int):
        # 在端口内完成查询及错误翻译。
        return tuple(
            (self._meme(row), bool(row["has_collection"]))
            for row in self._database.collection_add_candidates(meme_ids, collection_id)
        )

    @_translate
    def collection_move_candidates(self, meme_ids, collection_id):
        # 移动需要保留直接成员的手排和来源位作为补偿快照。
        return tuple(
            (self._meme(row), memberships)
            for row, memberships in self._database.collection_candidates(
                meme_ids, collection_id, include_memberships=True
            )
        )

    @_translate
    def change_collection_memberships(self, collection_id, removals, memberships):
        # 提交或恢复整批成员关系。
        self._database.change_collection_memberships(
            collection_id, removals, memberships
        )

    @_translate
    def remove_from_collection(self, meme_id: int, collection_id: int) -> None:
        self._database.remove_from_collection(meme_id, collection_id)

    @_translate
    def set_collection_members(
        self, collection_id: int, meme_ids: Sequence[int]
    ) -> None:
        self._database.set_collection_members(collection_id, list(meme_ids))

    @_translate
    def meme_collection_ids(self, meme_id):
        # 只查询选中图片的直接分组。
        return self._database.meme_collection_ids(meme_id)

    @_translate
    def get_collections(self) -> tuple[LibraryCollectionRow, ...]:
        collections = self._database.get_collections()
        return tuple(
            LibraryCollectionRow(collection_id, name, parent_id, sort_order)
            for collection_id, name, parent_id, sort_order in collections
        )

    @_translate
    def get_child_collections(
        self, parent_id: int
    ) -> tuple[LibraryChildCollection, ...]:
        return tuple(
            LibraryChildCollection(row["id"], row["name"])
            for row in self._database.get_child_collections(parent_id)
        )

    @_translate
    def get_collection_depth(self, collection_id: int) -> int:
        return self._database.get_collection_depth(collection_id)

    @_translate
    def delete_collection(self, collection_id: int) -> None:
        self._database.delete_collection(collection_id)

    @_translate
    def rename_collection(self, collection_id: int, new_name: str) -> None:
        self._database.rename_collection(collection_id, new_name)

    @_translate
    def reorder_memes(self, meme_ids: Sequence[int]) -> None:
        self._database.reorder_memes(list(meme_ids))

    @_translate
    def reorder_collections(self, collection_ids: Sequence[int]) -> None:
        self._database.reorder_collections(list(collection_ids))

    @_translate
    def reorder_collection_members(
        self, collection_id: int, meme_ids: Sequence[int]
    ) -> None:
        self._database.reorder_collection_members(collection_id, list(meme_ids))

    @_translate
    def record_use(self, meme_id: int) -> None:
        self._database.record_use(meme_id)

    @_translate
    def remove_from_recent(self, meme_id: int) -> None:
        self._database.remove_from_recent(meme_id)

    @_translate
    def clear_recent(self) -> None:
        self._database.clear_recent()

    @staticmethod
    def _meme(row: dict[str, int | str | None]) -> LibraryMemeRow:
        return LibraryMemeRow(
            id=row["id"],
            filename=row["filename"],
            original_name=row.get("original_name") or "",
            file_hash=row.get("file_hash") or "",
            from_stego=row.get("from_stego") or 0,
            width=row.get("width") or 0,
            height=row.get("height") or 0,
            mime_type=row.get("mime_type") or "",
            rel_path=row.get("rel_path") or "",
            favorited=bool(row.get("favorited")),
            is_animated=(
                None if row.get("is_animated") is None else bool(row["is_animated"])
            ),
        )
