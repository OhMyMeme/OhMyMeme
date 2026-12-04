"""表情目录的读取应用服务。"""

import os
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Sequence
from typing import Protocol, TypedDict

from ohmymeme.ports.library import (
    LibraryCollectionRow,
    LibraryMemeRow,
    LibraryPersistencePort,
)


class LibraryPreferencesPort(Protocol):
    def get(self, key: str, default: bool) -> bool: ...


class BridgeMeme(TypedDict):
    id: int
    filename: str
    name: str
    file_hash: str
    from_stego: int
    width: int
    height: int
    mime_type: str
    is_gif: bool
    is_animated: bool
    favorited: bool
    auto_play_gif: bool
    hover_to_play: bool


class BridgeCollection(TypedDict, total=False):
    id: int
    name: str
    count: int
    children: list["BridgeCollection"]


class NewCollectionResult(TypedDict, total=False):
    ok: bool
    id: int
    error: str


class LibraryInitData(TypedDict):
    memes: list[BridgeMeme]
    tags: list[str]
    collections: list[BridgeCollection]
    show_startup_animation: bool
    startup_bg_color: str


class LibraryQueries:
    """通过目录端口读取桥接所需的目录视图。"""

    def __init__(
        self,
        preferences: LibraryPreferencesPort,
        persistence: LibraryPersistencePort,
        is_animated: Callable[[LibraryMemeRow], bool] | None = None,
    ) -> None:
        self._preferences = preferences
        self._persistence = persistence
        self._is_animated = is_animated

    def search_memes(
        self,
        keyword: str = "",
        tags: Sequence[str] | None = None,
        collection_id: int | None = None,
        offset: int = 0,
        limit: int = 200,
    ) -> list[BridgeMeme]:
        if collection_id == -3:
            rows = self._persistence.get_recent(limit, offset)
        else:
            rows = self._persistence.search(
                keyword,
                tuple(tags or ()),
                self._collection_filter(collection_id),
                collection_id == -2,
                collection_id == -4,
                offset,
                limit,
            )
        auto_play = self._preferences.get("auto_play_gif", True)
        hover_play = self._preferences.get("hover_to_play", False)
        return [self._meme_dto(row, auto_play, hover_play) for row in rows]

    def count_memes(
        self,
        keyword: str = "",
        tags: Sequence[str] | None = None,
        collection_id: int | None = None,
    ) -> int:
        if collection_id == -3:
            return self._persistence.count_recent()
        return self._persistence.count(
            keyword,
            tuple(tags or ()),
            self._collection_filter(collection_id),
            collection_id == -2,
            collection_id == -4,
        )

    def get_tags(self) -> list[str]:
        return list(self._persistence.get_all_tags())

    def get_meme_tags(self, meme_id: int) -> list[str]:
        try:
            return list(self._persistence.get_meme_tags(meme_id))
        except (OSError, sqlite3.Error):
            return []

    def get_meme_filename(self, meme_id: int) -> str:
        row = self._persistence.get_by_id(meme_id)
        return row.filename if row is not None else ""

    def get_meme_display_name(self, meme_id: int) -> str:
        row = self._persistence.get_by_id(meme_id)
        if row is None:
            return ""
        return row.original_name or os.path.splitext(row.filename)[0]

    def has_meme_hash(self, file_hash: str) -> bool:
        return self._persistence.has_hash(file_hash)

    def has_meme_filename(self, filename: str, rel_path: str | None = None) -> bool:
        return self._persistence.has_filename(filename, rel_path)

    def get_all_meme_filenames(self) -> tuple[str, ...]:
        return tuple(
            row.filename
            for row in self._persistence.search("", (), (), False, False, 0, 999999)
        )

    def get_all_meme_files(self) -> tuple[tuple[str, str], ...]:
        # 清空本地前需要完整 (目录, 文件名) 对才能递归删除
        return tuple(
            (row.rel_path or "", row.filename)
            for row in self._persistence.search("", (), (), False, False, 0, 999999)
        )

    def get_collections(self) -> list[BridgeCollection]:
        system: list[BridgeCollection] = [
            {"id": -2, "name": "收藏夹", "count": self._favorite_count()},
            {"id": -3, "name": "最近使用", "count": self._persistence.count_recent()},
        ]
        if self._preferences.get("show_uncategorized", True):
            system.append(
                {"id": -4, "name": "未分类", "count": self._uncategorized_count()}
            )
        return system + self._collection_tree()

    def get_init_data(self, startup_bg_color: str) -> LibraryInitData:
        return {
            "memes": self.search_memes(limit=200),
            "tags": self.get_tags(),
            "collections": self.get_collections(),
            "show_startup_animation": self._preferences.get(
                "show_startup_animation", True
            ),
            "startup_bg_color": startup_bg_color,
        }

    def get_child_collections(self, parent_id: int) -> list[dict[str, int | str]]:
        return [
            {"id": child.id, "name": child.name}
            for child in self._persistence.get_child_collections(parent_id)
        ]

    def search_collections(self, keyword: str = "") -> list[dict[str, int | str]]:
        normalized = keyword.strip().lower()
        return [
            {"id": item["id"], "name": item["name"], "depth": item["depth"]}
            for item in self._flatten_collections()
            if not normalized or normalized in item["name"].lower()
        ][:20]

    def get_collection_members(self, collection_id: int) -> list[BridgeMeme]:
        try:
            return self.search_memes(collection_id=collection_id, limit=5000)
        except (OSError, sqlite3.Error):
            return []

    def _favorite_count(self) -> int:
        return self._persistence.count("", (), (), True, False)

    def _uncategorized_count(self) -> int:
        return self._persistence.count("", (), (), False, True)

    def _collection_filter(self, collection_id: int | None) -> tuple[int, ...]:
        if collection_id is None or collection_id < 1:
            return ()
        return self._collection_ids(
            collection_id, self._persistence.get_child_collections
        )

    def _collections_by_parent(self):
        children: dict[int | None, list[LibraryCollectionRow]] = defaultdict(list)
        for row in self._persistence.get_collections():
            children[row.parent_id].append(row)
        return children

    def _collection_ids(
        self, collection_id: int, children, visited: tuple[int, ...] = ()
    ) -> tuple[int, ...]:
        if collection_id in visited:
            return ()
        current = visited + (collection_id,)
        return (collection_id,) + tuple(
            descendant
            for child in children(collection_id)
            for descendant in self._collection_ids(child.id, children, current)
        )

    def _collection_tree(self) -> list[BridgeCollection]:
        by_parent = self._collections_by_parent()

        def children_of(parent_id):
            return by_parent.get(parent_id, ())

        def build(parent_id: int | None) -> list[BridgeCollection]:
            result: list[BridgeCollection] = []
            for row in children_of(parent_id):
                children = build(row.id)
                item: BridgeCollection = {
                    "id": row.id,
                    "name": row.name,
                    "count": self._persistence.count(
                        "", (), self._collection_ids(row.id, children_of), False, False
                    ),
                }
                if children:
                    item["children"] = children
                result.append(item)
            return result

        return build(None)

    def _flatten_collections(self) -> list[dict[str, int | str]]:
        flattened: list[dict[str, int | str]] = []

        def walk(items: Sequence[BridgeCollection], depth: int) -> None:
            for item in items:
                flattened.append(
                    {"id": item["id"], "name": item["name"], "depth": depth}
                )
                walk(item.get("children", ()), depth + 1)

        walk(self._collection_tree(), 0)
        return flattened

    def _meme_dto(self, row: LibraryMemeRow, auto_play, hover_play) -> BridgeMeme:
        lowered = row.filename.lower()
        is_gif = row.mime_type.endswith("gif") or lowered.endswith(".gif")
        animated = is_gif
        if not is_gif and lowered.endswith(".webp") and self._is_animated is not None:
            animated = self._is_animated(row)
        return {
            "id": row.id,
            "filename": row.filename,
            "name": row.original_name or os.path.splitext(row.filename)[0],
            "file_hash": row.file_hash,
            "from_stego": row.from_stego,
            "width": row.width,
            "height": row.height,
            "mime_type": row.mime_type,
            "is_gif": is_gif,
            "is_animated": animated,
            "favorited": row.favorited,
            "auto_play_gif": auto_play,
            "hover_to_play": hover_play,
        }
