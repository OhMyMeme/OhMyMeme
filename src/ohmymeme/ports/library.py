"""表情目录应用服务的持久化端口。"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol


class LibraryPersistenceError(RuntimeError):
    pass


class FolderMoverPort(Protocol):
    def delete_leaf(self, collection_id, rebuild) -> bool: ...
    def delete_members(self, collection_id, meme_ids, rebuild) -> bool: ...
    def collection_rel_path(self, collection_id) -> str: ...
    def parent_rel_path(self, collection_id) -> str: ...
    def dir_exists(self, rel) -> bool: ...
    def ensure_dir(self, rel) -> str | None: ...
    def move_meme(self, meme_id, rel, *, restore_filename=None) -> str | None: ...
    def move_memes(self, meme_ids, rel) -> dict: ...
    def move_collection_batch(
        self,
        rows: Sequence["LibraryMemeRow"],
        rel: str,
        *,
        on_failure,
        preserve_updated_at=False,
    ): ...
    def rollback_collection_batch(self, moves) -> None: ...
    def rename_dir(self, old_rel, new_rel) -> str | None: ...
    def remove_dir(self, rel) -> str | None: ...
    def other_collections(self, meme_id, keep_id) -> list: ...
    def update_rel_path_prefix(self, old_prefix, new_prefix) -> None: ...
    def rename_duplicate(self, filename, meme_id, rel_path, file_hash) -> bool: ...


class FolderPersistenceError(RuntimeError):
    pass


class FolderScanPort(Protocol):
    def is_directory(self, root) -> bool: ...
    def snapshot(self, root): ...
    def import_candidates(self, root): ...
    def relative_dir(self, root, cache_dir) -> str | None: ...


class FolderPersistencePort(Protocol):
    def meme_locations(self): ...
    def update_meme(self, meme_id, **fields): ...
    def get_collections(self): ...
    def derived_collection_ids(self): ...
    def create_collection(self, name, parent_id=None, derived=0): ...
    def mark_collection_derived(self, collection_id): ...
    def search(self, **filters): ...
    def set_collection_members(self, collection_id, meme_ids): ...
    def sync_disk_collection_members(self, collection_id, meme_ids): ...
    def get_by_filename(self, filename, rel_path=None): ...


@dataclass(frozen=True, slots=True)
class LibraryMemeRow:
    id: int
    filename: str
    original_name: str
    file_hash: str
    from_stego: int
    width: int
    height: int
    mime_type: str
    rel_path: str = ""
    favorited: bool = False
    is_animated: bool | None = None


@dataclass(frozen=True, slots=True)
class LibraryQueryOptions:
    mode: str = "custom"
    direction: str = "desc"
    priorities: tuple[tuple[str, bool], ...] = ()
    animated: bool | None = None
    favorite: bool | None = None
    tagged: bool | None = None
    formats: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class LibraryCollectionRow:
    id: int
    name: str
    parent_id: int | None
    sort_order: int


@dataclass(frozen=True, slots=True)
class LibraryChildCollection:
    id: int
    name: str


class LibraryPersistencePort(Protocol):
    def get_by_id(self, meme_id: int) -> LibraryMemeRow | None: ...

    def get_meme_info(
        self, meme_id: int
    ) -> dict[str, int | str | list[str]] | None: ...

    def save_meme_info(
        self,
        meme_id: int,
        file_hash: str,
        name: str,
        description: str,
        tags: Sequence[str],
    ) -> None: ...

    def has_hash(self, file_hash: str) -> bool: ...

    def has_filename(self, filename: str, rel_path: str | None = None) -> bool: ...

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
    ) -> Sequence[LibraryMemeRow]: ...

    def count(
        self,
        keyword: str,
        tags: Sequence[str],
        collection_ids: Sequence[int],
        favorite_only: bool,
        uncategorized_only: bool,
        *,
        options: LibraryQueryOptions | None = None,
    ) -> int: ...

    def get_recent(
        self,
        limit: int,
        offset: int,
        *,
        keyword: str = "",
        tags: Sequence[str] = (),
        options: LibraryQueryOptions | None = None,
    ) -> Sequence[LibraryMemeRow]: ...

    def count_recent(
        self,
        *,
        keyword: str = "",
        tags: Sequence[str] = (),
        options: LibraryQueryOptions | None = None,
    ) -> int: ...

    def get_all_tags(self) -> Sequence[str]: ...

    def get_meme_tags(self, meme_id: int) -> Sequence[str]: ...

    def set_meme_tags(self, meme_id: int, tags: Sequence[str]) -> None: ...

    def rename_meme(self, meme_id: int, new_name: str) -> None: ...

    def delete_meme(self, meme_id: int) -> None: ...

    def delete_memes(self, meme_ids: Sequence[int]) -> None: ...

    def delete_all(self) -> None: ...

    def toggle_favorite(self, meme_id: int) -> bool: ...

    def is_favorite(self, meme_id: int) -> bool: ...

    def create_collection(
        self, name: str, parent_id: int | None = None, *, derived: bool = False
    ) -> int: ...

    def collection_exists(self, name: str, parent_id: int | None = None) -> bool: ...

    def add_to_collection(self, meme_id: int, collection_id: int) -> None: ...

    def add_memes_to_collection(
        self,
        meme_ids: Sequence[int],
        collection_id: int,
        *,
        directory: str | None = None,
        require_all: bool = False,
    ) -> int: ...

    def collection_add_candidates(
        self, meme_ids: Sequence[int], collection_id: int
    ) -> Sequence[tuple[LibraryMemeRow, bool]]: ...

    def collection_move_candidates(
        self, meme_ids: Sequence[int], collection_id: int
    ) -> Sequence[tuple[LibraryMemeRow, dict[int, tuple[int, int]]]]: ...

    def change_collection_memberships(
        self, collection_id: int, removals, memberships
    ) -> None: ...

    def remove_from_collection(self, meme_id: int, collection_id: int) -> None: ...

    def set_collection_members(
        self, collection_id: int, meme_ids: Sequence[int]
    ) -> None: ...

    def get_collections(self) -> Sequence[LibraryCollectionRow]: ...

    def meme_collection_ids(self, meme_id: int) -> Sequence[int]: ...

    def get_child_collections(
        self, parent_id: int
    ) -> Sequence[LibraryChildCollection]: ...

    def get_collection_depth(self, collection_id: int) -> int: ...

    def delete_collection(self, collection_id: int) -> None: ...

    def rename_collection(self, collection_id: int, new_name: str) -> None: ...

    def reorder_memes(self, meme_ids: Sequence[int]) -> None: ...

    def reorder_collections(self, collection_ids: Sequence[int]) -> None: ...

    def reorder_collection_members(
        self, collection_id: int, meme_ids: Sequence[int]
    ) -> None: ...

    def record_use(self, meme_id: int) -> None: ...

    def remove_from_recent(self, meme_id: int) -> None: ...

    def clear_recent(self) -> None: ...
