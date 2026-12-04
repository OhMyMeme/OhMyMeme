import json
import os
import uuid

from ohmymeme.adapters.filesystem.journal import atomic_json_write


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

    def prepare(self, ids):
        # 先登记全部身份和换出目标，再允许任何文件移动。
        if self.path.exists():
            raise RuntimeError("delete_recovery_pending")
        root = self._assets.cache_dir.resolve()
        ids = list(ids)
        rows = self._database.get_by_ids(ids)
        entries = []
        for meme_id in ids:
            row = rows.get(meme_id)
            if row is None:
                continue
            filename, directory = row["filename"], row.get("rel_path") or ""
            target = self._assets.resolve(filename, directory)
            if target is None:
                raise RuntimeError("delete_unsafe_path")
            self._check_target(target, root)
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
        if not entries:
            return None
        record = {
            "version": 1,
            "cache_root": str(root),
            "entries": entries,
        }
        atomic_json_write(self.path, record)
        return record

    def _paths(self, record, entry, root=None):
        # 只接受本事务可预测命名的根目录 staging 和 Assets 安全路径。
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
        if (
            record.get("version") != 1
            or record.get("cache_root") != str(root)
            or not isinstance(record.get("entries"), list)
            or not record["entries"]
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
