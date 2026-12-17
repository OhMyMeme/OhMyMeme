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
from ohmymeme.domain.collation import identity_key
from ohmymeme.domain.paths import collection_rel_path, is_valid_group_name
from ohmymeme.ports.library import (
    FolderMoverPort,
    LibraryMemeRow,
    LibraryPersistenceError,
    LibraryPersistencePort,
)

logger = logging.getLogger(__name__)
_COLLECTION_MOVE_BATCH_SIZE = 32


class LibraryService(LibraryQueries):
    """协调目录变更，并保留桌面桥接的旧返回形状。"""

    def __init__(
        self,
        preferences: LibraryPreferencesPort,
        persistence: LibraryPersistencePort,
        build_manifest: Callable[[], None],
        is_animated: Callable[[LibraryMemeRow], bool] | None = None,
        mutation_coordinator: LibraryWriteGate | None = None,
        folder_mover: FolderMoverPort | None = None,
        publish_membership_manifest: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(preferences, persistence, is_animated)
        self._build_manifest = build_manifest
        self._mutation_coordinator = mutation_coordinator
        self._folder_mover = folder_mover
        self._publish_membership_manifest = (
            publish_membership_manifest or build_manifest
        )

    def get_meme_info(self, meme_id):
        # 详情按需查询，避免把描述和成员路径带进图库分页。
        info = self._persistence.get_meme_info(meme_id)
        if info is None:
            return False
        return {**info, "groups": self.get_meme_collection_paths([meme_id])}

    def save_meme_info(self, meme_id, file_hash, name, description, tags):
        # 写入同一张原图的展示信息，文件名和分组归属不变。
        name = name.strip()
        if meme_id <= 0 or not name or any(ord(char) < 32 for char in name):
            return False
        if any("\0" in s for s in (name, description, *tags)):
            return False
        labels = tuple(dict.fromkeys(tag.strip() for tag in tags if tag.strip()))
        return self._persist_and_build(
            lambda: self._persistence.save_meme_info(
                meme_id, file_hash, name, description.strip(), labels
            ),
            "library.save_meme_info",
        )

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

    def get_meme_collection_paths(self, meme_ids):
        # 保留所有实际成员的完整路径，读取失败时禁止继续全库删除。
        mover = self._folder_mover
        if mover is None:
            raise LibraryPersistenceError("folder_mover_required")
        groups = {
            group
            for mid in set(meme_ids)
            for group in mover.other_collections(mid, None)
        }
        paths = {mover.collection_rel_path(group) for group in groups}
        if "" in paths:
            raise LibraryPersistenceError("collection_changed")
        return sorted(paths, key=lambda name: (name.casefold(), name))

    def delete_collection_memes(self, collection_id, meme_ids):
        # 在同一写租约内由删除日志复核成员、保留共享文件并提交。
        mover = self._folder_mover
        ids = list(dict.fromkeys(meme_ids))
        if mover is None or collection_id <= 0 or not ids or min(ids) <= 0:
            return False
        return self._persist(
            lambda: mover.delete_members(collection_id, ids, self._build_manifest),
            "library.delete_collection_memes",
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
        # False 是已成功取消收藏，持久化失败交给 Bridge 生成错误回执。
        if self._mutation_coordinator is None:
            return self._persistence.toggle_favorite(meme_id)
        with self._mutation_coordinator.mutation("library.toggle_favorite") as lease:
            result = self._persistence.toggle_favorite(meme_id)
            lease.commit()
            return result

    def is_favorite(self, meme_id: int) -> bool:
        return self._persistence.is_favorite(meme_id)

    def add_to_collection(self, meme_id: int, name: str) -> bool:
        # 首次归组移动原图，其他组只增加成员关系。
        if not is_valid_group_name(name):
            return False

        def operation() -> bool:
            collection_id = self._persistence.create_collection(name)
            if collection_id < 0:
                return False
            return self._assign_member(meme_id, collection_id)

        return self._persist_and_build(operation, "library.add_to_collection")

    def add_to_existing_collection(self, meme_id: int, collection_id: int) -> bool:
        # 新成员不得覆盖已有分组的手排。
        return self._persist_and_build(
            lambda: self._assign_member(meme_id, collection_id),
            "library.add_to_existing_collection",
        )

    def batch_add_to_collection(self, meme_ids, collection_id, *, progress=None):
        # 复制现有关系，首次分组时移动原图。
        return self._run_collection_batch(
            collection_id,
            "library.batch_add_to_collection",
            lambda: self._batch_add_to_collection(meme_ids, collection_id, progress),
        )

    def batch_move_to_collection(
        self, meme_ids, source_id, collection_id, *, progress=None
    ):
        # 从指定组或图片各自的来源移动到同一个目标。
        if source_id < 0:
            return False
        return self._run_collection_batch(
            collection_id,
            "library.batch_move_to_collection",
            lambda: self._batch_move_to_collection(
                meme_ids, source_id, collection_id, progress
            ),
        )

    def _run_collection_batch(self, collection_id, entrypoint, operation):
        # 一个租约涵盖暂时移动、成员写入、清单发布和失败补偿。
        if collection_id <= 0:
            return False
        try:
            if self._mutation_coordinator is None:
                return operation()
            with self._mutation_coordinator.mutation(entrypoint) as lease:
                changed = operation()
                if changed:
                    lease.commit()
                return changed
        except (
            RemoteMutationBusyError,
            RemoteMutationConflictError,
            OSError,
            LibraryPersistenceError,
        ):
            return False

    def _batch_add_to_collection(self, meme_ids, collection_id, progress):
        # 缺失图片和既有成员跳过。只有没有分组的图片需要搬动原图。
        mover = self._folder_mover
        rel = None
        if mover is not None:
            rel = mover.collection_rel_path(collection_id)
            if not rel:
                return False
        elif not any(
            row.id == collection_id for row in self._persistence.get_collections()
        ):
            return False

        candidates = self._persistence.collection_add_candidates(
            list(dict.fromkeys(meme_ids)), collection_id
        )
        if not candidates:
            return 0

        pending = [row.id for row, _ in candidates]

        def save():
            # 已有复制路径的严格写入校验。
            return self._persistence.add_memes_to_collection(
                pending, collection_id, directory=rel, require_all=True
            )

        def restore():
            # 候选图片均无既有目标关系，补偿只需删除本次追加。
            self._persistence.change_collection_memberships(
                collection_id, [(meme_id, collection_id) for meme_id in pending], []
            )

        rows = [row for row, has_group in candidates if not has_group]
        return self._save_collection_batch(rows, rel, progress, save, restore)

    def _batch_move_to_collection(self, meme_ids, source_id, collection_id, progress):
        # 用目录路径核对物理归属，直接成员关系只来自本次候选快照。
        collections = self._persistence.get_collections()
        rel = collection_rel_path(
            [(row.id, row.name, row.parent_id, row.sort_order) for row in collections],
            collection_id,
        )
        if not rel:
            return False
        children = {
            (row.parent_id, identity_key(row.name)): row.id for row in collections
        }
        subtree = set()
        if source_id:
            by_parent = {}
            for row in collections:
                by_parent.setdefault(row.parent_id, []).append(row.id)
            pending = [source_id]
            while pending:
                group = pending.pop()
                if group not in subtree:
                    subtree.add(group)
                    pending.extend(by_parent.get(group, ()))
        owners = {"": None}
        candidates = self._persistence.collection_move_candidates(
            list(dict.fromkeys(meme_ids)), collection_id
        )
        moving = []
        removals = []
        updates = []
        undo_removals = []
        undo_updates = []
        changed = 0
        for row, memberships in candidates:
            within_source = subtree.intersection(memberships)
            if source_id and not within_source:
                continue
            if row.rel_path not in owners:
                owner = None
                for segment in row.rel_path.split("/"):
                    owner = children.get((owner, identity_key(segment)))
                    if owner is None:
                        break
                owners[row.rel_path] = owner
            owner = owners[row.rel_path]
            if source_id in within_source:
                source = source_id
            elif source_id:
                source = owner if owner in subtree else None
                if source is None and len(within_source) == 1:
                    source = next(iter(within_source))
            else:
                source = owner
            if (
                not source_id
                and source is None
                and not row.rel_path
                and len(memberships) == 1
            ):
                group, (_, mask) = next(iter(memberships.items()))
                if mask & 2:
                    source = group
            if source == collection_id:
                continue

            old_target = memberships.get(collection_id)
            old_source = memberships.get(source)
            owns_source = owner is not None and owner == source
            move_file = owns_source or not memberships
            if move_file and self._folder_mover is None:
                if owns_source:
                    return False
                move_file = False
            if old_source is None and old_target is not None and not move_file:
                continue

            if move_file and row.rel_path != rel:
                moving.append(row)
            if old_source is not None:
                removals.append((row.id, source))
                undo_updates.append((row.id, source, *old_source))
            if old_target is None:
                updates.append(
                    (
                        row.id,
                        collection_id,
                        None,
                        1 if move_file or owner == collection_id else 2,
                    )
                )
                undo_removals.append((row.id, collection_id))
            elif move_file and not old_target[1] & 1:
                updates.append(
                    (row.id, collection_id, old_target[0], old_target[1] | 1)
                )
                undo_updates.append((row.id, collection_id, *old_target))
            changed += 1
        if not changed:
            return 0

        def save():
            # 一次提交目标关系和原组的直接成员移除。
            self._persistence.change_collection_memberships(
                collection_id, removals, updates
            )
            return changed

        def restore():
            # 恢复原关联的顺序与来源位，并删除本次新增关系。
            self._persistence.change_collection_memberships(
                collection_id, undo_removals, undo_updates
            )

        return self._save_collection_batch(
            moving, rel, progress, save, restore, preserve_updated_at=True
        )

    def _save_collection_batch(
        self, rows, rel, progress, save, restore, *, preserve_updated_at=False
    ):
        # 共用分批文件搬动、发布和失败补偿。
        mover = self._folder_mover
        move_batches = []
        new_dirs = []
        changed = 0
        rolling_back = False

        def report_rollback():
            # 当前批次和前序批次共享一次补偿通知。
            nonlocal rolling_back
            if not rolling_back:
                rolling_back = True
                self._report_collection_progress(progress, "rollback")

        try:
            if mover is not None and rel is not None:
                total = sum(row.rel_path != rel for row in rows)
                self._report_collection_progress(progress, "moving", 0, total)
                directory = rel
                while directory and not mover.dir_exists(directory):
                    new_dirs.append(directory)
                    directory = directory.rpartition("/")[0]
                if mover.ensure_dir(rel) is not None:
                    raise LibraryPersistenceError("collection_directory_unavailable")
                done = 0
                for start in range(0, len(rows), _COLLECTION_MOVE_BATCH_SIZE):
                    batch = rows[start : start + _COLLECTION_MOVE_BATCH_SIZE]
                    move_batches.append(
                        mover.move_collection_batch(
                            batch,
                            rel,
                            on_failure=report_rollback,
                            preserve_updated_at=preserve_updated_at,
                        )
                    )
                    completed = sum(row.rel_path != rel for row in batch)
                    if completed:
                        done += completed
                        self._report_collection_progress(
                            progress, "moving", done, total
                        )
            self._report_collection_progress(progress, "saving")
            changed = save()
            self._report_collection_progress(progress, "manifest")
            self._publish_membership_manifest()
            return changed
        except Exception:
            report_rollback()
            if changed:
                try:
                    restore()
                except (OSError, LibraryPersistenceError):
                    logger.exception("批量分组关系回滚失败")
            if mover is not None:
                for batch in reversed(move_batches):
                    mover.rollback_collection_batch(batch)
                for directory in new_dirs:
                    mover.remove_dir(directory)
            raise

    @staticmethod
    def _report_collection_progress(progress, stage, done=0, total=0):
        # 进度订阅方的异常不影响图库提交及补偿。
        if progress is not None:
            try:
                progress(stage, done, total)
            except Exception:
                logger.exception("批量分组进度通知失败: %s", stage)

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
                return {"ok": False, "error": "同名分组已存在，请换个名称"}
            target_ids = [int(x) for x in dict.fromkeys(meme_ids)]
            collection_id = self._persistence.create_collection(
                name, derived=not target_ids and self._folder_mover is not None
            )
            if collection_id < 0:
                return {"ok": False}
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
        return self._persist(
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
        if self._persistence.collection_exists(name, parent_id):
            return {"ok": False, "error": "同名分组已存在，请换个名称"}
        collection_id = self._persistence.create_collection(
            name, parent_id, derived=self._folder_mover is not None
        )
        if collection_id < 0:
            return {"ok": False}
        try:
            ready = self._ensure_collection_dir(collection_id)
        except (OSError, LibraryPersistenceError):
            ready = False
        if not ready:
            self._persistence.delete_collection(collection_id)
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
        # 仅移出当前组。原图位于该组时才需要重新定位。
        def operation() -> bool:
            moves = []
            mover = self._folder_mover
            if mover is not None:
                if collection_id not in mover.other_collections(meme_id, None):
                    return False
                rel = mover.collection_rel_path(collection_id)
                row = self._persistence.get_by_id(meme_id)
                if row is None or not rel:
                    return False
                if row.rel_path == rel:
                    if not self._relocate_member(meme_id, collection_id):
                        return False
                    moves.append((meme_id, rel))
            try:
                self._persistence.remove_from_collection(meme_id, collection_id)
            except (OSError, LibraryPersistenceError):
                self._rollback_moves(moves)
                raise
            return True

        return self._persist_and_build(operation, "library.remove_from_collection")

    def _add_imported_to_collection(self, name: str, meme_ids: Sequence[int]) -> int:
        # 自动分组同样保留其他已有成员关系。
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

    def _relocate_member(self, meme_id, collection_id):
        # 优先保留在仍引用该图片的分组，最后一次移出才放回根目录。
        if self._folder_mover is None:
            return True
        others = self._folder_mover.other_collections(meme_id, collection_id)
        if others:
            return self._move_into(meme_id, min(others))
        return self._folder_mover.move_meme(meme_id, "") is None

    def _assign_member(self, meme_id: int, collection_id: int) -> bool:
        # 对已归组的图片只添加引用，避免跨组移动原图。
        mover = self._folder_mover
        moves = []
        if mover is not None:
            if not mover.collection_rel_path(collection_id):
                return False
            groups = mover.other_collections(meme_id, None)
            if collection_id in groups:
                return True
            if groups:
                if not self._ensure_collection_dir(collection_id):
                    return False
            else:
                row = self._persistence.get_by_id(meme_id)
                if row is None or not self._move_into(meme_id, collection_id):
                    return False
                moves.append((meme_id, row.rel_path or ""))
        try:
            self._persistence.add_to_collection(meme_id, collection_id)
        except (OSError, LibraryPersistenceError):
            self._rollback_moves(moves)
            raise
        return True

    def _rollback_moves(self, moves) -> None:
        # 逆序把本次已移动的文件移回原目录，二次失败仅记录
        if self._folder_mover is None:
            return
        for meme_id, original_rel in reversed(list(moves)):
            if self._folder_mover.move_meme(meme_id, original_rel) is not None:
                logger.warning("成员变更回滚失败: id=%s -> %s", meme_id, original_rel)

    def _sync_members(self, collection_id: int, meme_ids: Sequence[int]) -> bool:
        # 仅搬动首次归组和物理位置被移出的文件。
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
            if original != rel and not self._folder_mover.other_collections(
                meme_id, None
            ):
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
            for meme_id in outgoing:
                if not self._relocate_member(meme_id, collection_id):
                    self._rollback_moves(moves)
                    return False
                moves.append((meme_id, rel))
            self._persistence.set_collection_members(collection_id, target_ids)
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
            if original != rel and not self._folder_mover.other_collections(
                meme_id, None
            ):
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
        # 只允许移出叶组，文件与元数据的提交由同一份日志保护。
        if self._persistence.get_child_collections(collection_id):
            return False
        return self._folder_mover.delete_leaf(collection_id, self._build_manifest)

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
