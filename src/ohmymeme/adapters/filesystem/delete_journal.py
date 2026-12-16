import json
import os
import uuid

from ohmymeme.adapters.filesystem.collection_files import (
    fingerprint,
    purge,
    snapshot,
    stage_paths,
)
from ohmymeme.adapters.filesystem.journal import atomic_json_write
from ohmymeme.domain.collation import identity_key
from ohmymeme.domain.paths import collection_rel_path, is_delete_stage, is_safe_dir


def _file_identity(path):
    # 文件名可以变化，移动前后仍需是同一个普通文件。
    info = path.stat(follow_symlinks=False)
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def _move_original(source, destination, entry):
    # 禁止覆盖预留后才出现的同名文件；POSIX 硬链接中断由恢复流程识别。
    if "identity" in entry and _file_identity(source) != entry["identity"]:
        raise RuntimeError("delete_identity_conflict")
    if os.name == "nt":
        source.rename(destination)
    else:
        os.link(source, destination, follow_symlinks=False)
        source.unlink()


class DeleteJournal:
    """图库删除的文件换出与恢复，不共享其他 journal 的阶段机。"""

    def __init__(self, assets, database, rebuild_manifest, cleanup=None, submit=None):
        # 数据库身份与共享资源根均由组合根提供。
        self._assets = assets
        self._database = database
        self._rebuild_manifest = rebuild_manifest
        self._cleanup = cleanup or (lambda _entries: None)
        self._submit = submit or (lambda fn, *args: fn(*args))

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

    def _inventory(self, collection_id, directory, preview=False):
        # 预览与确认复用相同的目录、数据库和文件身份投影。
        groups = self._database.get_collections()
        if (
            collection_id <= 0
            or collection_rel_path(groups, collection_id) != directory
        ):
            raise RuntimeError("collection_changed")
        root = self._directory(directory)
        ids = self._database.collection_tree_ids(directory)
        rows = self._database.get_by_ids(ids)
        entries = []
        registered = set()
        for item in ids:
            row = rows[item]
            rel, name = row["rel_path"], row["filename"]
            registered.add(f"{rel}/{name}".removeprefix(directory + "/"))
            entries.append(
                {
                    "id": item,
                    "filename": name,
                    "dir": rel,
                    "file_hash": row.get("file_hash"),
                }
            )
        folders, files = snapshot(root, directory, registered, preview)
        return {
            "version": 3,
            "cache_root": str(self._assets.cache_dir.resolve()),
            "collection": {"id": collection_id, "path": directory},
            "entries": entries,
            "folders": folders,
            "files": files,
            "extra": sorted(files.keys() - registered),
            "has_children": len(folders) > 1
            or any(row[2] == collection_id for row in groups),
        }

    def preview_collection(self, collection_id, directory):
        # 文件数以磁盘为准，不暴露原图路径或数据库内容。
        record = self._inventory(collection_id, directory, preview=True)
        return {
            "ok": True,
            "total": len(record["files"]),
            "unregistered": len(record["extra"]),
            "has_children": record["has_children"],
            "token": fingerprint(record),
        }

    def prepare_collection(self, collection_id, directory, keep=False, token=None):
        # 未经实际数量确认的旧入口不能删除或搬走未登记文件。
        if self.path.exists():
            raise RuntimeError("delete_recovery_pending")
        record = self._inventory(collection_id, directory)
        if (token is None and record["extra"]) or (
            token is not None and token != fingerprint(record)
        ):
            raise RuntimeError("collection_changed")
        if keep:
            if record["has_children"]:
                raise RuntimeError("collection_has_children")
            group = record["collection"]
            group.update(keep=True, folders=[directory] if record["folders"] else [])
            return self.prepare(
                [entry["id"] for entry in record["entries"]], group, record["extra"]
            )
        record["stage"] = f".delete-{uuid.uuid4().hex}.tmp"
        atomic_json_write(self.path, record)
        return record

    def commit_collection(self, record):
        # 换出后再次核对实际文件，防止误删预览后进入目录的内容。
        group = record["collection"]
        if group.get("keep"):
            parent = self._directory(group["path"]).parent
            for entry in record["entries"] + record["moves"]:
                destination = parent / entry["destination"]
                if _file_identity(destination) != entry["identity"]:
                    raise RuntimeError("delete_identity_conflict")
            for rel in reversed(group["folders"]):
                self._directory(rel).rmdir()
            return self._database.delete_leaf_collection_and_reassign_members(
                group["id"], group["path"], record["entries"], record["moves"]
            )
        stage, _ = stage_paths(self._assets.cache_dir.resolve(), record)
        if os.path.lexists(self._directory(group["path"])) or snapshot(
            stage, group["path"]
        ) != (record["folders"], record["files"]):
            raise RuntimeError("collection_changed")
        self._database.delete_collection_tree(
            group["id"], group["path"], [entry["id"] for entry in record["entries"]]
        )

    def prepare(self, ids, collection=None, extra=()):
        # 先登记全部身份和换出目标，再允许任何文件移动。
        if self.path.exists():
            raise RuntimeError("delete_recovery_pending")
        root = self._assets.cache_dir.resolve()
        ids = list(ids)
        rows = self._database.get_by_ids(ids)
        entries = []
        reserved = (
            self._database.directory_filenames(collection["path"].rpartition("/")[0])
            if collection
            else set()
        )
        moves = []
        for meme_id, row in [(i, rows.get(i)) for i in ids] + [
            (None, {"filename": name, "rel_path": collection["path"]}) for name in extra
        ]:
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
                while identity_key(destination.name) in reserved or os.path.lexists(
                    destination
                ):
                    index += 1
                    destination = destination.with_name(
                        f"{target.stem}-{index}{target.suffix}"
                    )
                reserved.add(identity_key(destination.name))
            staging = ".delete-" + uuid.uuid4().hex + ".tmp"
            stage_path = self._assets.cache_dir / staging
            if stage_path.exists():
                raise RuntimeError("delete_stage_conflict")
            planned = entries if meme_id is not None else moves
            planned.append(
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
                planned[-1]["destination"] = destination.name
                planned[-1]["identity"] = _file_identity(target)
        if not entries and not collection:
            return None
        record = {
            "version": 1,
            "cache_root": str(root),
            "entries": entries,
        }
        if collection:
            record.update(version=2, collection=collection, moves=moves)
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
        if not is_delete_stage(stage):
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
        if record["version"] == 3:
            stage, _ = stage_paths(root, record)
            if os.path.lexists(stage):
                raise RuntimeError("delete_stage_conflict")
            if record["folders"]:
                self._directory(record["collection"]["path"]).rename(stage)
            return
        for entry in record["entries"] + record.get("moves", []):
            target, stage = self._paths(record, entry, root)
            if entry["had_file"]:
                if stage.exists() or not target.is_file():
                    raise RuntimeError("delete_stage_conflict")
                if record.get("collection", {}).get("keep"):
                    _move_original(target, stage, entry)
                else:
                    os.replace(target, stage)

    def resume_cleanup(self):
        # 只恢复已提交事务的独立清理凭据。
        root = self._assets.cache_dir.resolve()
        for marker in self.path.parent.glob(".ohmymeme-cleanup-*.json"):
            self._submit(purge, root, marker)

    def _recover_tree(self, record, root):
        # 整个目录与 SQLite 事务一一对应，新建的同名目录不能被覆盖。
        stage, name = stage_paths(root, record)
        group = record["collection"]
        target = self._directory(group["path"])
        current = collection_rel_path(self._database.get_collections(), group["id"])
        entries = record["entries"]
        ids = [entry["id"] for entry in entries]
        rows = self._database.get_by_ids(ids)
        if stage.is_symlink() or stage.is_junction():
            raise RuntimeError("delete_stage_conflict")
        if current:
            if current != group["path"] or any(
                entry["id"] not in rows
                or any(
                    rows[entry["id"]][key] != entry[field]
                    for key, field in (
                        ("filename", "filename"),
                        ("rel_path", "dir"),
                        ("file_hash", "file_hash"),
                    )
                )
                for entry in entries
            ):
                raise RuntimeError("delete_identity_conflict")
            if stage.exists():
                if os.path.lexists(target):
                    raise RuntimeError("delete_target_conflict")
                stage.rename(target)
            elif record["folders"] and not target.is_dir():
                raise RuntimeError("delete_original_missing")
            self.path.unlink()
            return False
        if rows or self._database.collection_tree_ids(group["path"]):
            raise RuntimeError("delete_metadata_ambiguous")
        self._rebuild_manifest()
        self._cleanup(entries)
        marker = self.path.with_name(name)
        self.path.rename(marker)
        self._submit(purge, root, marker)
        return True

    def recover(self, manifest_already_built=False):
        # 以精确 ID 和原身份判定事务；歧义或冲突不清现场。
        if not self.path.exists():
            return False
        with self.path.open("r", encoding="utf-8") as source:
            record = json.load(source)
        root = self._assets.cache_dir.resolve()
        group = record.get("collection")
        if record.get("version") == 3:
            return self._recover_tree(record, root)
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
            for move in record.get("moves", []):
                paths.append(self._paths(record, move, root))
            # 只在分组已删除且每条记录都指向父目录时保留移动结果。
            current = collection_rel_path(self._database.get_collections(), group["id"])
            if not current:
                for move, (_, destination) in zip(
                    record["entries"] + record.get("moves", []), paths
                ):
                    if not destination.is_file() or (
                        "identity" in move
                        and _file_identity(destination) != move["identity"]
                    ):
                        raise RuntimeError("delete_identity_conflict")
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
            for entry, (target, stage) in zip(
                record["entries"] + record.get("moves", []), paths
            ):
                if stage.exists():
                    if target.exists():
                        if (
                            "identity" in entry
                            and _file_identity(target) == entry["identity"]
                        ):
                            if os.name != "nt" and stage.samefile(target):
                                stage.unlink()
                            continue
                        raise RuntimeError("delete_target_conflict")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if group and group.get("keep"):
                        _move_original(stage, target, entry)
                    else:
                        os.replace(stage, target)
                elif entry["had_file"] and not target.is_file():
                    raise RuntimeError("delete_original_missing")
        self.path.unlink()
        return committed
