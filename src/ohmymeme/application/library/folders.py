"""目录即分组：把 cache_dir 目录树对齐为 derived 分组与 rel_path 的重建器。"""

import logging
from collections.abc import Callable
from pathlib import Path

from ohmymeme.domain.collation import identity_key
from ohmymeme.domain.paths import collection_rel_path
from ohmymeme.ports.imports import ImportPath
from ohmymeme.ports.library import (
    FolderPersistenceError,
    FolderPersistencePort,
    FolderScanPort,
)

logger = logging.getLogger(__name__)


class FolderRebuilder:
    """按磁盘目录树覆盖式对齐派生分组与 rel_path，只读磁盘、只写数据库。

    run() 返回的变更汇总键：
    - created：本次新建的派生分组数
    - updated：既有分组（含同名手工分组）被标记为派生分组的数量
    - aligned：rel_path 按磁盘实际位置被修正的表情数量
    - renamed：目录改名语义预留键，本阶段恒为 0
    - members：本次新增的分组成员关联数
    - removed：本次移除的分组成员关联数
    - stale_skipped：跳过并记账的条目数（非法目录、符号链接、读写失败、同名多行歧义）
    """

    def __init__(
        self,
        cache_dir: Path | str,
        db: FolderPersistencePort,
        scanner: FolderScanPort,
        rebuild_manifest: Callable[[], object] | None = None,
    ) -> None:
        self._cache_dir = Path(cache_dir)
        self._db = db
        self._scanner = scanner
        self._rebuild_manifest = rebuild_manifest

    def run(self) -> dict[str, int]:
        """执行一次重建，幂等；从不移动或删除用户文件"""
        summary = {
            "created": 0,
            "updated": 0,
            "aligned": 0,
            "renamed": 0,
            "members": 0,
            "removed": 0,
            "stale_skipped": 0,
        }
        snapshot = self._scanner.snapshot(self._cache_dir)
        if snapshot is None:
            return summary
        directories, disk_files, skipped = snapshot
        summary["stale_skipped"] += skipped
        locations = self._locations()
        members_by_dir, aligned, align_skipped = self._align_rel_paths(
            disk_files, locations
        )
        summary["aligned"] += aligned
        summary["stale_skipped"] += align_skipped
        counts = self._sync_collections(directories, members_by_dir)
        for key, value in counts.items():
            summary[key] += value
        changed = ("created", "updated", "aligned", "members", "removed")
        if any(summary[key] for key in changed):
            self._rebuild(summary)
        logger.debug("目录重建完成: %s", summary)
        return summary

    def _locations(self):
        # 建立 (filename, rel_path) -> id 精确表，另按文件名归集各行供搬家自愈判定
        exact: dict[tuple[str, str], tuple[int, str, str]] = {}
        rows: dict[str, list[tuple[int, str, str]]] = {}
        for meme_id, filename, rel_path in self._db.meme_locations():
            entry = (meme_id, filename, rel_path)
            exact[(identity_key(filename), identity_key(rel_path))] = entry
            rows.setdefault(identity_key(filename), []).append(entry)
        return exact, rows

    def _align_rel_paths(self, disk_files, locations):
        # 先按 (filename, rel_path) 精确匹配，再回退「该文件名只有一行」的搬家自愈
        exact, rows = locations
        members: dict[str, set[int]] = {}
        assigned: set[int] = set()
        aligned = 0
        skipped = 0
        for rel_dir, filename in disk_files:
            entry = exact.get((identity_key(filename), identity_key(rel_dir)))
            if entry is None:
                entries = rows.get(identity_key(filename))
                if not entries:
                    continue
                if len(entries) != 1:
                    # 同一文件名多行时绝不猜测，交给重名收敛处理
                    skipped += 1
                    continue
                entry = entries[0]
            meme_id, stored_name, stored = entry
            if meme_id in assigned:
                skipped += 1
                continue
            if stored != rel_dir or stored_name != filename:
                try:
                    self._db.update_meme(meme_id, filename=filename, rel_path=rel_dir)
                except (OSError, FolderPersistenceError):
                    skipped += 1
                    continue
                aligned += 1
            assigned.add(meme_id)
            members.setdefault(identity_key(rel_dir), set()).add(meme_id)
        return members, aligned, skipped

    def _sync_collections(self, directories, members_by_dir):
        # 按目录深度镜像派生分组并覆盖式同步成员，返回各类变更计数
        counts = {
            "created": 0,
            "updated": 0,
            "members": 0,
            "removed": 0,
            "stale_skipped": 0,
        }
        group_ids: dict[str, int] = {}
        existing: dict[tuple[str, int | None], int] = {}
        for collection_id, name, parent_id, _ in self._db.get_collections():
            existing.setdefault((identity_key(name), parent_id), collection_id)
        try:
            derived_ids = set(self._db.derived_collection_ids())
        except (OSError, FolderPersistenceError):
            counts["stale_skipped"] += 1
            return counts
        failed: set[str] = set()
        ordered = sorted(
            (rel_dir for rel_dir in directories if rel_dir),
            key=lambda rel_dir: (rel_dir.count("/"), rel_dir),
        )
        keys = [identity_key(path) for path in ordered]
        if len(set(keys)) != len(keys):
            counts["stale_skipped"] += len(keys) - len(set(keys))
            return counts
        for rel_dir in ordered:
            parent_dir = rel_dir.rsplit("/", 1)[0] if "/" in rel_dir else ""
            key = identity_key(rel_dir)
            parent_key = identity_key(parent_dir)
            if parent_key in failed:
                # 父分组未建立时跳过整棵子树，避免挂成顶层分组
                failed.add(key)
                counts["stale_skipped"] += 1
                continue
            name = rel_dir.rsplit("/", 1)[-1]
            parent_id = group_ids.get(parent_key)
            try:
                collection_id = existing.get((identity_key(name), parent_id))
                if collection_id is None:
                    collection_id = self._db.create_collection(
                        name, parent_id, derived=1
                    )
                    counts["created"] += 1
                elif collection_id not in derived_ids:
                    self._db.mark_collection_derived(collection_id)
                    derived_ids.add(collection_id)
                    counts["updated"] += 1
                desired = members_by_dir.get(key, set())
                current = {
                    row["id"]
                    for row in self._db.search(
                        collection_id=collection_id, limit=999999
                    )
                }
                if desired == current:
                    group_ids[key] = collection_id
                    continue
                self._db.set_collection_members(collection_id, sorted(desired))
            except (OSError, FolderPersistenceError):
                failed.add(key)
                counts["stale_skipped"] += 1
                continue
            group_ids[key] = collection_id
            counts["members"] += len(desired - current)
            counts["removed"] += len(current - desired)
        for collection_id in self._derived_orphans(directories):
            # 目录已消失的派生分组：保留分组但按磁盘清空幽灵成员
            try:
                current = {
                    row["id"]
                    for row in self._db.search(
                        collection_id=collection_id, limit=999999
                    )
                }
                if current:
                    self._db.set_collection_members(collection_id, [])
                    counts["removed"] += len(current)
            except (OSError, FolderPersistenceError):
                counts["stale_skipped"] += 1
        return counts

    def _derived_orphans(self, directories):
        # 计算目录已不存在的派生分组 id：按 name+parent 拼出各自目录路径
        orphans = []
        directory_keys = {identity_key(d) for d in directories}
        for collection_id in self._db.derived_collection_ids():
            path = collection_rel_path(self._db.get_collections(), collection_id)
            if path and identity_key(path) not in directory_keys:
                orphans.append(collection_id)
        return orphans

    def _rebuild(self, summary: dict[str, int]) -> None:
        # 发生变更后按需重建 manifest，失败只记账不中断
        if self._rebuild_manifest is None:
            return
        try:
            self._rebuild_manifest()
        except (OSError, FolderPersistenceError):
            summary["stale_skipped"] += 1


class FolderSyncService:
    """把重名/多对多收敛与目录重建组合成一条可复用的目录同步管线。

    rebuild() 返回的键与 FolderRebuilder.run() 一致，另含收敛函数计数：
    - renamed：重名文件在磁盘原位改名并同步 DB 的数量
    - stale_skipped：收敛跳过的条目数（并入重建器的同名键）
    """

    def __init__(
        self,
        config,
        db: FolderPersistencePort,
        scanner: FolderScanPort,
        rebuild_manifest: Callable[[], object] | None = None,
        assets=None,
        mutation_coordinator=None,
        import_service_factory=None,
        decode_stego=None,
        converge_names=None,
        converge_members=None,
        invalidate_animation=None,
    ) -> None:
        self._config = config
        self._db = db
        self._scanner = scanner
        self._rebuild_manifest = rebuild_manifest
        self._assets = assets
        self._mutation_coordinator = mutation_coordinator
        self._import_service_factory = import_service_factory
        self._stego_decoder = decode_stego
        self._converge_names = converge_names
        self._converge_members = converge_members
        self._invalidate_animation = invalidate_animation
        self._manifest_pending = False

    def rebuild(self) -> dict:
        """执行一次目录同步管线，返回只含非零项的变更汇总"""
        return self._run_pipeline(None)[1]

    def scan_and_rebuild(self, scan=None):
        # 兼容显式扫描回调；生产路径由本服务持有扫描实现。
        return self._run_pipeline(scan if scan is not None else self.scan_root)

    def _run_pipeline(self, scan):
        # admission 后固定根，扫描与收敛共用一次非重入 mutation。
        if self._mutation_coordinator is None:
            raise RuntimeError("folder_mutation_coordinator_required")
        admission = self._mutation_coordinator.mutation("library.folder.scan")
        with admission as lease:
            cache_dir = (
                self._assets.cache_dir
                if self._assets is not None
                else self._config.cache_dir
            )
            changed = False
            isolated = {}
            try:
                added = (
                    scan(cache_dir, lease, isolated)
                    if scan == self.scan_root
                    else scan(cache_dir) if scan is not None else 0
                )
                self._manifest_pending |= bool(added)
                try:
                    summary = self._rebuild(cache_dir)
                except Exception:
                    self._manifest_pending = True
                    raise
                self._manifest_pending |= self._has_changes(summary)
                changed = self._manifest_pending
                if self._manifest_pending and self._rebuild_manifest is not None:
                    self._rebuild_manifest()
                    self._manifest_pending = False
                    if not added and not summary:
                        summary = {"manifest_published": 1}
                if self._invalidate_animation is not None:
                    invalidated = self._invalidate_animation()
                    if invalidated:
                        summary["animation_invalidated"] = invalidated
                summary.update(isolated)
                return added, summary
            finally:
                if lease is not None and (
                    changed or isolated or self._manifest_pending
                ):
                    lease.commit()

    def _has_changes(self, summary):
        # 跳过/失败计数不是持久变更，不因此反复发布。
        return any(
            summary.get(key, 0)
            for key in (
                "renamed",
                "moved",
                "removed",
                "created",
                "updated",
                "aligned",
                "members",
            )
        )

    def relative_cache_dir(self, root, cache_dir):
        # 缓存根内返回 POSIX 相对目录；根外或不可访问目录返回 None。
        return self._scanner.relative_dir(root, cache_dir)

    def _decode_stego(self, data):
        # 保持旧扫描入口的容错解码；仅把还原后的字节交给导入服务。
        try:
            return self._stego_decoder(data)
        except Exception as error:
            logger.warning("缓存扫描隐写解码失败: %s", error)
            return None

    def scan_root(self, cache_dir, lease=None, isolated=None):
        # 调用方已准入；整个扫描固定一个根与一个 raw import service。
        if not self._scanner.is_directory(cache_dir):
            return 0
        if self._import_service_factory is None:
            raise RuntimeError("import_service_factory_required")
        decoder = self._decode_stego if self._stego_decoder is not None else None
        service = self._import_service_factory(decoder)
        added = 0
        failures = []
        for path, filename, rel_path in self._scanner.import_candidates(cache_dir):
            if self._db.get_by_filename(filename, rel_path) is not None:
                continue
            try:
                result = service.register_existing_path(
                    ImportPath(path, filename), lease
                )
                added += len(result.imported_ids)
                reason = getattr(result, "quarantined", "")
                if isolated is not None and reason:
                    isolated[reason] = isolated.get(reason, 0) + 1
                self._manifest_pending |= bool(result.imported_ids)
            except Exception as error:
                failures.append(error)
                logger.debug("缓存扫描跳过 %s: %s", filename, error)
        if failures:
            raise OSError(f"缓存扫描未完成（{len(failures)} 项）: {failures[0]}")
        if added:
            logger.info("缓存扫描完成: 新增 %d 个文件", added)
        return added

    def _rebuild(self, cache_dir):
        # 仅使用 admission 后取得的固定根，不重新获取 mutation。
        if self._converge_names is None or self._converge_members is None:
            raise RuntimeError("folder_convergence_required")
        names = self._converge_names(cache_dir)
        self._manifest_pending |= bool(names["renamed"])
        converge = self._converge_members(cache_dir)
        self._manifest_pending |= self._has_changes(converge)
        rebuild = FolderRebuilder(
            cache_dir,
            self._db,
            self._scanner,
        ).run()
        summary = dict(converge)
        for key, value in rebuild.items():
            summary[key] = summary.get(key, 0) + value
        summary["renamed"] = summary.get("renamed", 0) + names["renamed"]
        summary["stale_skipped"] = summary.get("stale_skipped", 0) + names["skipped"]
        return {key: value for key, value in summary.items() if value}
