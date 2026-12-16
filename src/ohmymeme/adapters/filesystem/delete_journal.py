import json
import os
import uuid

from ohmymeme.adapters.filesystem.journal import atomic_json_write
from ohmymeme.domain.paths import collection_rel_path, is_safe_dir


class DeleteJournal:
    """图库删除的文件换出与恢复，不共享其他 journal 的阶段机。"""

    def __init__(self, assets, database, rebuild_manifest, cleanup=None):
        # 数据库身份与共享资源根均由组合根提供。
        self._assets = assets
        self._database = database
        self._rebuild_manifest = rebuild_manifest
        self._cleanup = cleanup or (lambda _entries: None)

    @property
    def path(self):
        # marker 独立于缓存根，切根后仍可发现。
        return self._assets.data_dir / ".ohmymeme-delete-recovery.json"

    def _directory(self, rel):
        # 禁止通过目录链接、联接点或保留目录删除其他位置的内容。
        if not rel or not is_safe_dir(rel):
            raise RuntimeError("delete_unsafe_path")
        path = self._assets.cache_dir.resolve()
        for part in rel.split("/"):
            path /= part
            if (
                part.casefold() == "thumbnails"
                or path.is_symlink()
                or path.is_junction()
            ):
                raise RuntimeError("delete_unsafe_path")
        return path

    def prepare_collection(self, collection_id, directory, keep=False):
        # 在写租约内核对用户确认的目录，记录空目录供未提交时恢复。
        groups = self._database.get_collections()
        if (
            collection_id <= 0
            or collection_rel_path(groups, collection_id) != directory
        ):
            raise RuntimeError("collection_changed")
        root = self._directory(directory)
        folders = []
        if root.exists():
            pending = [directory]
            while pending:
                rel = pending.pop()
                folders.append(rel)
                for child in self._directory(rel).iterdir():
                    if child.is_symlink() or child.is_junction():
                        raise RuntimeError("delete_unsafe_path")
                    if child.is_dir():
                        if keep:
                            raise RuntimeError("collection_has_children")
                        pending.append(f"{rel}/{child.name}")
        return self.prepare(
            self._database.collection_tree_ids(directory),
            {"id": collection_id, "path": directory, "folders": folders, "keep": keep},
        )

    def commit_collection(self, record):
        # 只回收已空的目录，其他文件或中途新增的内容会阻止提交。
        group = record["collection"]
        for rel in reversed(group["folders"]):
            self._directory(rel).rmdir()
        if group.get("keep"):
            return self._database.delete_leaf_collection_and_reassign_members(
                group["id"], group["path"], record["entries"]
            )
        self._database.delete_collection_tree(
            group["id"], group["path"], [entry["id"] for entry in record["entries"]]
        )

    def prepare(self, ids, collection=None):
        # 先登记全部身份和换出目标，再允许任何文件移动。
        if self.path.exists():
            raise RuntimeError("delete_recovery_pending")
        root = self._assets.cache_dir.resolve()
        ids = list(ids)
        rows = self._database.get_by_ids(ids)
        entries = []
        reserved = set()
        for meme_id in ids:
            row = rows.get(meme_id)
            if row is None:
                continue
            filename, directory = row["filename"], row.get("rel_path") or ""
            if collection:
                self._directory(directory)
            target = self._assets.resolve(filename, directory)
            if target is None:
                raise RuntimeError("delete_unsafe_path")
            self._check_target(target, root)
            destination = None
            if collection and collection.get("keep"):
                # 父目录就是暂存位置，完整记录重名避让后的文件名以便回滚。
                if directory != collection["path"] or not target.is_file():
                    raise RuntimeError("delete_original_missing")
                destination = target.parent.parent / filename
                index = 0
                while destination in reserved or os.path.lexists(destination):
                    index += 1
                    destination = destination.with_name(
                        f"{target.stem}-{index}{target.suffix}"
                    )
                reserved.add(destination)
            staging = ".delete-" + uuid.uuid4().hex + ".tmp"
            stage_path = self._assets.cache_dir / staging
            if stage_path.exists():
                raise RuntimeError("delete_stage_conflict")
            entries.append(
                {
                    "id": meme_id,
                    "filename": filename,
                    "dir": directory,
                    "file_hash": row.get("file_hash"),
                    "stage": staging,
                    "had_file": target.is_file(),
                }
            )
            if destination is not None:
                entries[-1]["destination"] = destination.name
        if not entries and not collection:
            return None
        record = {
            "version": 1,
            "cache_root": str(root),
            "entries": entries,
        }
        if collection:
            record.update(version=2, collection=collection)
        atomic_json_write(self.path, record)
        return record

    def _paths(self, record, entry, root=None):
        # 只接受本事务可预测命名的根目录 staging 和 Assets 安全路径。
        if group := record.get("collection"):
            directory = entry["dir"]
            if directory != group["path"] and not directory.startswith(
                group["path"] + "/"
            ):
                raise RuntimeError("delete_journal_invalid")
            self._directory(directory)
        stage = entry.get("stage")
        if (
            not isinstance(stage, str)
            or len(stage) != 44
            or not stage.startswith(".delete-")
            or not stage.endswith(".tmp")
        ):
            raise RuntimeError("delete_journal_invalid")
        if any(c not in "0123456789abcdef" for c in stage[8:-4]):
            raise RuntimeError("delete_journal_invalid")
        target = self._assets.resolve(entry.get("filename"), entry.get("dir"))
        if target is None:
            raise RuntimeError("delete_journal_invalid")
        self._check_target(
            target, self._assets.cache_dir.resolve() if root is None else root
        )
        stage_path = self._assets.cache_dir / stage
        if group and group.get("keep"):
            if entry["dir"] != group["path"]:
                raise RuntimeError("delete_journal_invalid")
            stage_path = self._assets.resolve(
                entry["destination"], group["path"].rpartition("/")[0]
            )
            if stage_path is None:
                raise RuntimeError("delete_journal_invalid")
        if stage_path.is_symlink():
            raise RuntimeError("delete_stage_conflict")
        return target, stage_path

    def _check_target(self, target, root):
        # Assets 校验路径段；再拒绝经符号链接离开缓存根。
        try:
            target.resolve().relative_to(root)
        except (OSError, ValueError, RuntimeError) as error:
            raise RuntimeError("delete_unsafe_path") from error

    def stage(self, record):
        # 中断前后均可通过 marker 区分原位置与 staging。
        root = self._assets.cache_dir.resolve()
        for entry in record["entries"]:
            target, stage = self._paths(record, entry, root)
            if entry["had_file"]:
                if stage.exists() or not target.is_file():
                    raise RuntimeError("delete_stage_conflict")
                os.replace(target, stage)

    def recover(self, manifest_already_built=False):
        # 以精确 ID 和原身份判定事务；歧义或冲突不清现场。
        if not self.path.exists():
            return False
        with self.path.open("r", encoding="utf-8") as source:
            record = json.load(source)
        root = self._assets.cache_dir.resolve()
        group = record.get("collection")
        if (
            record.get("version") != (2 if group else 1)
            or record.get("cache_root") != str(root)
            or not isinstance(record.get("entries"), list)
            or not (record["entries"] or group)
        ):
            raise RuntimeError("delete_journal_invalid")
        deleted_paths = []
        paths = []
        seen = set()
        seen_stages = set()
        for entry in record["entries"]:
            identity = entry.get("id")
            if (
                type(identity) is not int
                or identity <= 0
                or identity in seen
                or type(entry.get("had_file")) is not bool
            ):
                raise RuntimeError("delete_journal_invalid")
            seen.add(identity)
            if entry.get("stage") in seen_stages:
                raise RuntimeError("delete_journal_invalid")
            seen_stages.add(entry.get("stage"))
            paths.append(self._paths(record, entry, root))
        rows = self._database.get_by_ids(list(seen))
        if group and group.get("keep"):
            # 只在分组已删除且每条记录都指向父目录时保留移动结果。
            current = collection_rel_path(self._database.get_collections(), group["id"])
            if not current:
                parent = group["path"].rpartition("/")[0]
                for entry, (_, destination) in zip(record["entries"], paths):
                    row = rows.get(entry["id"])
                    if (
                        not row
                        or row["rel_path"] != parent
                        or row["filename"] != entry["destination"]
                        or row.get("file_hash") != entry["file_hash"]
                        or not destination.is_file()
                    ):
                        raise RuntimeError("delete_identity_conflict")
                if not manifest_already_built:
                    self._rebuild_manifest()
                self.path.unlink()
                return True
            if len(rows) != len(seen):
                raise RuntimeError("delete_identity_conflict")
        for entry in record["entries"]:
            row = rows.get(entry["id"])
            if row is None:
                deleted_paths.append((entry["filename"], entry["dir"]))
            elif (
                row.get("filename") != entry["filename"]
                or (row.get("rel_path") or "") != entry["dir"]
                or row.get("file_hash") != entry.get("file_hash")
            ):
                raise RuntimeError("delete_identity_conflict")
        if self._database.any_meme_path_occupied(deleted_paths):
            raise RuntimeError("delete_identity_conflict")
        if deleted_paths and rows:
            raise RuntimeError("delete_metadata_ambiguous")
        committed = bool(deleted_paths)
        if group:
            # 空分组没有媒体身份，以分组记录是否已删除判断提交方向。
            directory = group["path"]
            self._directory(directory)
            current = collection_rel_path(self._database.get_collections(), group["id"])
            if (current and current != directory) or (
                record["entries"] and committed != (not current)
            ):
                raise RuntimeError("delete_metadata_ambiguous")
            committed = not current
            if not committed:
                for rel in group["folders"]:
                    if rel != directory and not rel.startswith(directory + "/"):
                        raise RuntimeError("delete_journal_invalid")
                    self._directory(rel).mkdir(parents=True, exist_ok=True)
        if committed:
            if not manifest_already_built:
                self._rebuild_manifest()
            for target, stage in paths:
                if target.exists():
                    raise RuntimeError("delete_target_conflict")
                stage.unlink(missing_ok=True)
            self._cleanup(record["entries"])
        else:
            for entry, (target, stage) in zip(record["entries"], paths):
                if stage.exists():
                    if target.exists():
                        raise RuntimeError("delete_target_conflict")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(stage, target)
                elif entry["had_file"] and not target.is_file():
                    raise RuntimeError("delete_original_missing")
        self.path.unlink()
        return committed
