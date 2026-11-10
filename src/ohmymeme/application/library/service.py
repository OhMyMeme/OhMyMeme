"""表情目录的变更应用服务。"""

import logging
from collections.abc import Callable, Sequence

from ohmymeme.application.library.transactions import (
    LibraryWriteGate,
    RemoteMutationBusyError,
    RemoteMutationConflictError,
    RemoteMutationLease,
    RemoteMutationReentrantError,
)
from ohmymeme.application.library_queries import (
    LibraryPreferencesPort,
    LibraryQueries,
    NewCollectionResult,
)
from ohmymeme.domain.paths import is_valid_group_name
from ohmymeme.ports.library import (
    FolderMoverPort,
    LibraryPersistenceError,
    LibraryPersistencePort,
)

logger = logging.getLogger(__name__)


class LibraryService(LibraryQueries):
    """协调目录变更，并保留桌面桥接的旧返回形状。"""

    def __init__(
        self,
        preferences: LibraryPreferencesPort,
        persistence: LibraryPersistencePort,
        build_manifest: Callable[[], None],
        find_file: Callable[[str], str | None] | None = None,
        is_animated: Callable[[str], bool] | None = None,
        mutation_coordinator: LibraryWriteGate | None = None,
        folder_mover: FolderMoverPort | None = None,
    ) -> None:
        super().__init__(preferences, persistence, find_file, is_animated)
        self._build_manifest = build_manifest
        self._mutation_coordinator = mutation_coordinator
        self._folder_mover = folder_mover

    def set_meme_tags(self, meme_id: int, tags: Sequence[str] | None) -> bool:
        return self._persist(
            lambda: self._persistence.set_meme_tags(meme_id, tuple(tags or ())),
            "library.set_meme_tags",
        )

    def rename_meme(self, meme_id: int, new_name: str) -> bool:
        if not new_name:
            return False
        return self._persist_and_build(
            lambda: self._persistence.rename_meme(meme_id, new_name),
            "library.rename_meme",
        )

    def delete_meme(self, meme_id: int, lease=None) -> bool:
        return self._persist_and_build(
            lambda: self._persistence.delete_meme(meme_id), "library.delete_meme", lease
        )

    def delete_memes(self, meme_ids: Sequence[int], lease=None) -> bool:
        return self._persist_and_build(
            lambda: self._persistence.delete_memes(meme_ids),
            "library.delete_memes",
            lease,
        )

    def delete_all_metadata(self, lease: RemoteMutationLease | None = None) -> bool:
        if lease is not None:
            if self._mutation_coordinator is None:
                raise RemoteMutationReentrantError()
            self._mutation_coordinator.validate_lease(lease)
            self._persistence.delete_all()
            return True
        return self._persist(self._persistence.delete_all, "library.delete_all")

    def add_imported_to_collection(self, name: str, meme_ids: Sequence[int]) -> int:
        try:
            if self._mutation_coordinator is None:
                return self._add_imported_to_collection(name, meme_ids)
            with self._mutation_coordinator.mutation(
                "library.add_imported_to_collection"
            ) as lease:
                collection_id = self._add_imported_to_collection(name, meme_ids)
                if collection_id >= 0:
                    lease.commit()
                return collection_id
        except (
            RemoteMutationBusyError,
            RemoteMutationConflictError,
            OSError,
            LibraryPersistenceError,
        ):
            return -1

    def rebuild_manifest(self, lease: RemoteMutationLease | None = None) -> bool:
        if lease is not None:
            if self._mutation_coordinator is None:
                raise RemoteMutationReentrantError()
            self._mutation_coordinator.validate_lease(lease)
            self._build_manifest()
            return True
        return self._persist(self._build_manifest, "library.rebuild_manifest")

    def toggle_favorite(self, meme_id: int) -> bool:
        try:
            if self._mutation_coordinator is None:
                return self._persistence.toggle_favorite(meme_id)
            with self._mutation_coordinator.mutation(
                "library.toggle_favorite"
            ) as lease:
                result = self._persistence.toggle_favorite(meme_id)
                lease.commit()
                return result
        except (
            RemoteMutationBusyError,
            RemoteMutationConflictError,
            OSError,
            LibraryPersistenceError,
        ):
            return False

    def is_favorite(self, meme_id: int) -> bool:
        return self._persistence.is_favorite(meme_id)

    def add_to_collection(self, meme_id: int, name: str) -> bool:
        # 加入分组：get-or-create 分组（含建目录）、移动文件、写入唯一成员关系
        if not is_valid_group_name(name):
            return False

        def operation() -> bool:
            collection_id = self._persistence.create_collection(name)
            if collection_id < 0:
                return False
            return self._assign_member(meme_id, collection_id)

        return self._persist(operation, "library.add_to_collection")

    def add_to_existing_collection(self, meme_id: int, collection_id: int) -> bool:
        # 加入已有分组：移动文件并写入唯一成员关系
        return self._persist(
            lambda: self._assign_member(meme_id, collection_id),
            "library.add_to_existing_collection",
        )

    def set_collection_members(
        self, collection_id: int, meme_ids: Sequence[int]
    ) -> bool:
        # 编辑成员：名单内文件移入分组目录、名单外原成员移回根目录，失败回滚
        return self._persist_and_build(
            lambda: self._sync_members(collection_id, meme_ids),
            "library.set_collection_members",
        )

    def create_collection_members(
        self, name: str, meme_ids: Sequence[int]
    ) -> NewCollectionResult:
        try:
            if self._mutation_coordinator is None:
                return self._create_collection_members(name, meme_ids)
            with self._mutation_coordinator.mutation(
                "library.create_collection_members"
            ) as lease:
                result = self._create_collection_members(name, meme_ids)
                if result.get("ok"):
                    lease.commit()
                return result
        except (
            RemoteMutationBusyError,
            RemoteMutationConflictError,
            OSError,
            LibraryPersistenceError,
        ):
            return {"ok": False}

    def _create_collection_members(
        self, name: str, meme_ids: Sequence[int]
    ) -> NewCollectionResult:
        # 创建分组并移入成员，任一失败回滚已移动文件与新建分组
        if not is_valid_group_name(name):
            return {"ok": False, "error": "名称包含非法字符"}
        try:
            if self._persistence.collection_exists(name):
                return {"ok": False, "error": "同名分组已存在，请从下拉框选择已有分组"}
            collection_id = self._persistence.create_collection(name)
            if collection_id < 0:
                return {"ok": False}
            target_ids = [int(x) for x in dict.fromkeys(meme_ids)]
            if not self._fill_collection_members(collection_id, target_ids):
                self._persistence.delete_collection(collection_id)
                return {"ok": False, "error": "文件移动失败"}
            self._build_manifest()
            return {"ok": True, "id": collection_id}
        except (OSError, LibraryPersistenceError):
            return {"ok": False}

    def reorder_memes(self, meme_ids: Sequence[int]) -> bool:
        return self._persist_and_build(
            lambda: self._persistence.reorder_memes(meme_ids), "library.reorder_memes"
        )

    def reorder_collections(self, collection_ids: Sequence[int]) -> bool:
        return self._persist_and_build(
            lambda: self._persistence.reorder_collections(collection_ids),
            "library.reorder_collections",
        )

    def reorder_collection_members(
        self, collection_id: int, meme_ids: Sequence[int]
    ) -> bool:
        return self._persist_and_build(
            lambda: self._persistence.reorder_collection_members(
                collection_id, meme_ids
            ),
            "library.reorder_collection_members",
        )

    def delete_collection(self, collection_id: int) -> bool:
        # 删除分组：直接成员移回父目录、空目录回收，失败回滚
        if self._folder_mover is None:
            return self._persist(
                lambda: self._persistence.delete_collection(collection_id),
                "library.delete_collection",
            )
        return self._persist_and_build(
            lambda: self._delete_collection_dir(collection_id),
            "library.delete_collection",
        )

    def rename_collection(self, collection_id: int, new_name: str) -> bool:
        # 改名分组：目录与数据库同步改名，目标目录已存在则拒绝，失败回滚
        if not new_name or not is_valid_group_name(new_name):
            return False
        if self._folder_mover is None:
            return self._persist_and_build(
                lambda: self._persistence.rename_collection(collection_id, new_name),
                "library.rename_collection",
            )
        return self._persist_and_build(
            lambda: self._rename_collection_dir(collection_id, new_name),
            "library.rename_collection",
        )

    def create_subcollection(self, name: str, parent_id: int) -> NewCollectionResult:
        # 新建子分组：保持 1 层深度上限，同时创建对应目录
        if not is_valid_group_name(name):
            return {"ok": False, "error": "名称包含非法字符"}
        if self._persistence.get_collection_depth(parent_id) >= 1:
            return {"ok": False, "error": "最大支持1层小分组"}
        try:
            if self._mutation_coordinator is None:
                return self._apply_subcollection(name, parent_id)
            with self._mutation_coordinator.mutation(
                "library.create_subcollection"
            ) as lease:
                result = self._apply_subcollection(name, parent_id)
                if result.get("ok"):
                    lease.commit()
                return result
        except (
            RemoteMutationBusyError,
            RemoteMutationConflictError,
            OSError,
            LibraryPersistenceError,
        ):
            return {"ok": False, "error": "同步正在进行中"}

    def _apply_subcollection(self, name: str, parent_id: int) -> NewCollectionResult:
        # 创建子分组行并确保目录存在
        collection_id = self._persistence.create_collection(name, parent_id)
        if collection_id < 0:
            return {"ok": False}
        if not self._ensure_collection_dir(collection_id):
            return {"ok": False, "error": "无法创建分组目录"}
        return {"ok": True, "id": collection_id}

    def record_meme_use(self, meme_id: int) -> bool:
        return self._persist(
            lambda: self._persistence.record_use(meme_id), "library.record_meme_use"
        )

    def remove_from_recent(self, meme_id: int) -> bool:
        return self._persist(
            lambda: self._persistence.remove_from_recent(meme_id),
            "library.remove_from_recent",
        )

    def clear_recent(self) -> bool:
        return self._persist(self._persistence.clear_recent, "library.clear_recent")

    def remove_from_collection(self, meme_id: int, collection_id: int) -> bool:
        # 移出成员：文件回到根目录（未分类）并删除成员关系
        def operation() -> bool:
            if not self._move_to_root(meme_id):
                return False
            self._persistence.remove_from_collection(meme_id, collection_id)
            return True

        return self._persist(operation, "library.remove_from_collection")

    def _add_imported_to_collection(self, name: str, meme_ids: Sequence[int]) -> int:
        # 渠道自动分组：建分组（含目录）后逐文件移入并写入唯一成员关系
        if not is_valid_group_name(name):
            return -1
        collection_id = self._persistence.create_collection(name)
        if collection_id < 0:
            return collection_id
        if not self._ensure_collection_dir(collection_id):
            return -1
        for meme_id in meme_ids:
            self._assign_member(meme_id, collection_id)
        self._build_manifest()
        return collection_id

    def _ensure_collection_dir(self, collection_id: int) -> bool:
        # 确保分组目录存在（含父路径）
        if self._folder_mover is None:
            return True
        rel = self._folder_mover.collection_rel_path(collection_id)
        return self._folder_mover.ensure_dir(rel) is None

    def _move_into(self, meme_id: int, collection_id: int) -> bool:
        # 把表情文件移动到分组目录
        if self._folder_mover is None:
            return True
        if not self._ensure_collection_dir(collection_id):
            return False
        rel = self._folder_mover.collection_rel_path(collection_id)
        return self._folder_mover.move_meme(meme_id, rel) is None

    def _move_to_root(self, meme_id: int) -> bool:
        # 把表情文件移回根目录（未分类）
        if self._folder_mover is None:
            return True
        return self._folder_mover.move_meme(meme_id, "") is None

    def _strip_other_memberships(self, meme_id: int, keep_id: int) -> None:
        # 唯一归属：删除该表情在其它分组的关系（无移动语义时保留旧多对多）
        if self._folder_mover is None:
            return
        for other_id in self._folder_mover.other_collections(meme_id, keep_id):
            self._persistence.remove_from_collection(meme_id, other_id)

    def _assign_member(self, meme_id: int, collection_id: int) -> bool:
        # 移动文件到分组目录后写入唯一成员关系
        if not self._move_into(meme_id, collection_id):
            return False
        self._persistence.add_to_collection(meme_id, collection_id)
        self._strip_other_memberships(meme_id, collection_id)
        return True

    def _rollback_moves(self, moves) -> None:
        # 逆序把本次已移动的文件移回原目录，二次失败仅记录
        if self._folder_mover is None:
            return
        for meme_id, original_rel in reversed(list(moves)):
            if self._folder_mover.move_meme(meme_id, original_rel) is not None:
                logger.warning("成员变更回滚失败: id=%s -> %s", meme_id, original_rel)

    def _sync_members(self, collection_id: int, meme_ids: Sequence[int]) -> bool:
        # 名单内文件移入、名单外原成员移回根目录，任一失败回滚本次全部移动
        target_ids = [int(x) for x in dict.fromkeys(meme_ids)]
        if self._folder_mover is None:
            self._persistence.set_collection_members(collection_id, target_ids)
            return True
        rel = self._folder_mover.collection_rel_path(collection_id)
        if self._folder_mover.ensure_dir(rel) is not None:
            return False
        rows = self._persistence.search(
            "", (), (collection_id,), False, False, 0, 999999
        )
        current = {row.id: (row.rel_path or "") for row in rows}
        target_set = set(target_ids)
        originals = {}
        pending = []
        for meme_id in target_ids:
            row = self._persistence.get_by_id(meme_id)
            if row is None:
                continue
            original = row.rel_path or ""
            if original != rel:
                originals[meme_id] = original
                pending.append(meme_id)
        outgoing = [
            meme_id
            for meme_id, original in current.items()
            if meme_id not in target_set and original == rel
        ]
        moves = []
        try:
            if pending:
                result = self._folder_mover.move_memes(pending, rel)
                failed = set(result["failed"])
                moves.extend(
                    (meme_id, originals[meme_id])
                    for meme_id in pending
                    if meme_id not in failed
                )
                if failed:
                    self._rollback_moves(moves)
                    return False
            if outgoing:
                result = self._folder_mover.move_memes(outgoing, "")
                failed = set(result["failed"])
                moves.extend(
                    (meme_id, rel) for meme_id in outgoing if meme_id not in failed
                )
                if failed:
                    self._rollback_moves(moves)
                    return False
            self._persistence.set_collection_members(collection_id, target_ids)
            for meme_id in target_ids:
                self._strip_other_memberships(meme_id, collection_id)
            return True
        except (OSError, LibraryPersistenceError):
            self._rollback_moves(moves)
            return False

    def _fill_collection_members(
        self, collection_id: int, meme_ids: Sequence[int]
    ) -> bool:
        # 新建分组场景：逐文件移入并写入成员关系，失败回滚并清空新建目录
        if self._folder_mover is None:
            self._persistence.set_collection_members(collection_id, meme_ids)
            return True
        rel = self._folder_mover.collection_rel_path(collection_id)
        existed = self._folder_mover.dir_exists(rel)
        if self._folder_mover.ensure_dir(rel) is not None:
            return False
        originals = {}
        pending = []
        for meme_id in meme_ids:
            row = self._persistence.get_by_id(meme_id)
            if row is None:
                continue
            original = row.rel_path or ""
            if original != rel:
                originals[meme_id] = original
                pending.append(meme_id)
        moves = []
        try:
            if pending:
                result = self._folder_mover.move_memes(pending, rel)
                failed = set(result["failed"])
                moves.extend(
                    (meme_id, originals[meme_id])
                    for meme_id in pending
                    if meme_id not in failed
                )
                if failed:
                    self._rollback_moves(moves)
                    self._drop_created_dir(rel, existed)
                    return False
            self._persistence.set_collection_members(collection_id, meme_ids)
            for meme_id in meme_ids:
                self._strip_other_memberships(meme_id, collection_id)
            return True
        except (OSError, LibraryPersistenceError):
            self._rollback_moves(moves)
            self._drop_created_dir(rel, existed)
            return False

    def _drop_created_dir(self, rel, existed: bool) -> None:
        # 回滚时若本次新建的分组目录已空则删除，既有目录不动
        if existed or self._folder_mover is None:
            return
        self._folder_mover.remove_dir(rel)

    def _delete_collection_dir(self, collection_id: int) -> bool:
        # 直接成员移回父目录后删除空目录；目录非空（含子目录）则回滚
        rel = self._folder_mover.collection_rel_path(collection_id)
        if not rel:
            return False
        parent_rel = self._folder_mover.parent_rel_path(collection_id)
        rows = self._persistence.search(
            "", (), (collection_id,), False, False, 0, 999999
        )
        members = [row.id for row in rows if (row.rel_path or "") == rel]
        moves = []
        try:
            if members:
                if self._folder_mover.ensure_dir(parent_rel) is not None:
                    return False
                result = self._folder_mover.move_memes(members, parent_rel)
                failed = set(result["failed"])
                moves.extend(
                    (meme_id, rel) for meme_id in members if meme_id not in failed
                )
                if failed:
                    self._rollback_moves(moves)
                    return False
            if self._folder_mover.remove_dir(rel) is not None:
                self._rollback_moves(moves)
                return False
            self._persistence.delete_collection(collection_id)
            return True
        except (OSError, LibraryPersistenceError):
            self._rollback_moves(moves)
            return False

    def _rename_collection_dir(self, collection_id: int, new_name: str) -> bool:
        # 目录原子改名后改分组名并更新子树 rel_path 前缀，任一步失败回滚
        old_rel = self._folder_mover.collection_rel_path(collection_id)
        if not old_rel:
            return False
        old_name = old_rel.rsplit("/", 1)[-1]
        if old_name == new_name:
            return True
        parent_rel = self._folder_mover.parent_rel_path(collection_id)
        new_rel = f"{parent_rel}/{new_name}" if parent_rel else new_name
        if self._folder_mover.dir_exists(new_rel):
            return False
        dir_existed = self._folder_mover.dir_exists(old_rel)
        if dir_existed and self._folder_mover.rename_dir(old_rel, new_rel) is not None:
            return False
        try:
            self._persistence.rename_collection(collection_id, new_name)
            self._folder_mover.update_rel_path_prefix(old_rel, new_rel)
            return True
        except (OSError, LibraryPersistenceError):
            if dir_existed:
                self._folder_mover.rename_dir(new_rel, old_rel)
            try:
                self._persistence.rename_collection(collection_id, old_name)
            except (OSError, LibraryPersistenceError):
                pass
            return False

    def _persist_and_build(
        self, operation: Callable[[], object], entrypoint: str, lease=None
    ) -> bool:
        # 在变更租约内执行操作并重建 manifest；operation 返回 False 表示未落变更
        if lease is not None:
            if self._mutation_coordinator is None:
                raise RemoteMutationReentrantError()
            self._mutation_coordinator.validate_lease(lease)
            try:
                if operation() is False:
                    return False
                self._build_manifest()
                return True
            except (OSError, LibraryPersistenceError):
                return False
        if self._mutation_coordinator is not None:
            try:
                with self._mutation_coordinator.mutation(entrypoint) as lease:
                    if operation() is False:
                        return False
                    self._build_manifest()
                    lease.commit()
                    return True
            except (
                RemoteMutationBusyError,
                RemoteMutationConflictError,
                OSError,
                LibraryPersistenceError,
            ):
                return False
        try:
            if operation() is False:
                return False
            self._build_manifest()
            return True
        except (OSError, LibraryPersistenceError):
            return False

    def _persist(self, operation: Callable[[], object], entrypoint: str) -> bool:
        # 在变更租约内执行操作；operation 返回 False 表示未落变更
        if self._mutation_coordinator is not None:
            try:
                with self._mutation_coordinator.mutation(entrypoint) as lease:
                    if operation() is False:
                        return False
                    lease.commit()
                    return True
            except (
                RemoteMutationBusyError,
                RemoteMutationConflictError,
                OSError,
                LibraryPersistenceError,
            ):
                return False
        try:
            return operation() is not False
        except (OSError, LibraryPersistenceError):
            return False
