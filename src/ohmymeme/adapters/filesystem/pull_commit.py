"""Durable local pull commit coordination."""

import hashlib
import json
import logging
import os
import sqlite3
import tempfile
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from ohmymeme.adapters.filesystem.journal import atomic_json_write
from ohmymeme.adapters.filesystem.storage_recovery import StorageRecovery
from ohmymeme.domain import MAX_IMAGE_BYTES, check_dimensions
from ohmymeme.domain.paths import is_safe_dir, is_safe_filename
from ohmymeme.ports.pull_commit import PullCommitError

_JOURNAL_NAME = ".ohmymeme-pull-recovery.json"
logger = logging.getLogger(__name__)


class PullCommitService:
    """Stage media before explicitly committing metadata and manifest state."""

    def __init__(
        self,
        assets,
        apply_metadata,
        write_manifest,
        rebuild_manifest,
        metadata_committed=None,
        previous_location=None,
    ):
        # 注入元数据能力，旧位置只用于迁移既有文件的可恢复备份
        self._assets = assets
        self._apply_metadata = apply_metadata
        self._write_manifest = write_manifest
        self._rebuild_manifest = rebuild_manifest
        self._metadata_committed = metadata_committed or (lambda _record: False)
        self._previous_location = previous_location or (lambda _filename: None)
        self._storage_recovery = StorageRecovery(assets.data_dir, assets.cache_dir)

    @property
    def journal_path(self):
        return self._assets.data_dir / _JOURNAL_NAME

    def commit(self, projection, download, cancelled=None):
        # 先持久化提交期望，再替换文件并提交元数据
        if self.journal_path.exists():
            self.recover()
        with self._storage_recovery.locked(self._assets.cache_dir):
            entries, skipped = self._stage(projection, download)
            if cancelled is not None and cancelled():
                self._cleanup({"entries": entries})
                raise PullCommitError("cancelled")
            if skipped:
                filenames = {entry["filename"] for entry in entries}
                projection = type(projection)(
                    tuple(
                        meme for meme in projection.memes if meme.filename in filenames
                    ),
                    projection.collections,
                )
            record = {
                "version": 2,
                "cache_root": str(self._assets.cache_dir.resolve()),
                "phase": "staged",
                "entries": entries,
                "metadata": projection.to_data(),
            }
            self._write_journal(record)
            try:
                self._replace_staged(record)
            except (OSError, sqlite3.Error) as error:
                self._restore_files(record)
                self._cleanup(record)
                self._clear_journal()
                raise PullCommitError("file_replace_failed") from error
            record["phase"] = "files_replaced"
            self._write_journal(record)
            record["phase"] = "metadata_committing"
            self._write_journal(record)
            try:
                self._apply_metadata(projection)
            except (OSError, sqlite3.Error) as error:
                self._restore_files(record)
                record["phase"] = "needs_recovery"
                self._write_journal(record)
                raise PullCommitError("metadata_failed") from error
            except RuntimeError:
                self._restore_files(record)
                record["phase"] = "needs_recovery"
                self._write_journal(record)
                raise
            record["phase"] = "db_committed"
            self._write_journal(record)
            try:
                self._write_manifest(projection)
            except OSError as error:
                raise PullCommitError("manifest_failed") from error
            record["phase"] = "manifest_committed"
            self._write_journal(record)
            try:
                self._cleanup(record)
            except OSError:
                record["phase"] = "cleanup_pending"
                self._write_journal(record)
                return {"ok": True, "cleanup_pending": True, "skipped": skipped}
            self._clear_journal()
            return {"ok": True, "cleanup_pending": False, "skipped": skipped}

    def recover(self):
        # 根据明确提交阶段或完整状态证据恢复；旧版模糊窗口保留现场
        if not self.journal_path.exists():
            return False
        with self._storage_recovery.locked(self._assets.cache_dir):
            record = self._read_journal()
            if record.get("operation") == "remove":
                self._recover_removal(record)
                return True
            phase = record["phase"]
            if phase == "staged":
                self._restore_files(record)
                self._cleanup(record)
                self._clear_journal()
                return True
            if phase in ("files_replaced", "needs_recovery"):
                self._restore_files(record)
                self._cleanup(record)
                self._clear_journal()
                return True
            if phase == "metadata_committing":
                if self._metadata_committed(record):
                    self._rebuild_manifest()
                else:
                    self._restore_files(record)
                self._cleanup(record)
                self._clear_journal()
                return True
            if phase in ("db_committed", "manifest_committed", "cleanup_pending"):
                self._rebuild_manifest()
                self._cleanup(record)
                self._clear_journal()
                return True
            raise PullCommitError("invalid_journal")

    def remove_local(self, database, filename):
        # 清理缩略图的时机与旧同步调用一致。
        removed = self._remove_local(database, filename)
        (self._assets.thumbnail_dir / filename).unlink(missing_ok=True)
        return removed

    def _remove_local(self, database, filename):
        # 删除前登记原文件和记录身份；数据库结果不明时保留日志。
        if self.journal_path.exists():
            self.recover()
        with self._storage_recovery.locked(self._assets.cache_dir):
            row = database.get_by_filename(filename)
            if not row:
                return False
            path = self._assets.locate(filename, row.get("rel_path") or "")
            if path is None or not path.is_file():
                raise PullCommitError("remove_original_missing")
            directory = path.parent.relative_to(self._assets.cache_dir).as_posix()
            if directory == ".":
                directory = ""
            target = self._target_path(filename, directory)
            backup = self._new_backup(filename)
            record = {
                "version": 2,
                "operation": "remove",
                "cache_root": str(self._assets.cache_dir.resolve()),
                "phase": "remove_pending",
                "filename": filename,
                "dir": directory,
                "id": row["id"],
                "backup": backup.name,
            }
            self._write_journal(record)
            try:
                os.replace(target, backup)
                database.delete_meme(row["id"])
            except BaseException:
                try:
                    committed = self._recover_removal(record)
                except Exception:
                    logger.warning("pull removal recovery failed", exc_info=True)
                else:
                    if committed:
                        logger.warning("pull removal committed despite delete error")
                        return True
                raise
            if not self._recover_removal(record):
                raise PullCommitError("remove_metadata_not_committed")
            return True

    def _recover_removal(self, record):
        # 数据库状态决定前滚或回滚，而非根据 replace 后的时间窗口猜测。
        target = self._target_path(record["filename"], record["dir"])
        backup = self._owned_path(record["backup"], ".")
        committed = self._metadata_committed(record)
        if committed:
            self._rebuild_manifest()
            backup.unlink(missing_ok=True)
        elif backup.exists():
            if target.exists():
                raise PullCommitError("remove_target_conflict")
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(backup, target)
        elif not target.exists():
            raise PullCommitError("remove_original_missing")
        self._clear_journal()
        return committed

    def _stage(self, projection, download):
        # 暂存图片并记录既有目录，不在下载阶段改动活动文件
        self._assets.cache_dir.mkdir(parents=True, exist_ok=True)
        entries = []
        skipped = []
        stages = []
        try:
            for meme in projection.memes:
                if not is_safe_dir(meme.dir):
                    skipped.append(
                        {
                            "filename": meme.filename,
                            "status": "error",
                            "error": "远端目录非法，已跳过",
                        }
                    )
                    continue
                descriptor, name = tempfile.mkstemp(
                    prefix=".pull-stage-", suffix=".tmp", dir=self._assets.cache_dir
                )
                os.close(descriptor)
                stage = Path(name)
                stages.append(stage)
                if not download(meme, stage):
                    stage.unlink(missing_ok=True)
                    raise PullCommitError(f"download_failed:{meme.filename}")
                self._validate_stage(stage, meme)
                original = self._target_path(meme.filename, meme.dir)
                source_dir = self._previous_location(meme.filename)
                if (
                    source_dir is None
                    or source_dir == meme.dir
                    or not self._target_path(meme.filename, source_dir).is_file()
                ):
                    source_dir = None
                entries.append(
                    {
                        "filename": meme.filename,
                        "dir": meme.dir,
                        "stage": stage.name,
                        "backup": "",
                        "state": "pending",
                        "had_original": original.exists(),
                        "source_dir": source_dir,
                        "source_backup": "",
                    }
                )
        except BaseException:
            for stage in stages:
                try:
                    stage.unlink(missing_ok=True)
                except OSError:
                    logger.warning(
                        "pull staging cleanup failed: %s", stage, exc_info=True
                    )
            raise
        return entries, skipped

    def _replace_staged(self, record):
        # 先备份旧目录原件及目标原件，再发布暂存文件
        for entry in record["entries"]:
            target = self._target_path(entry["filename"], entry.get("dir", ""))
            stage = self._assets.cache_dir / entry["stage"]
            source_dir = entry.get("source_dir")
            if source_dir is not None:
                source = self._target_path(entry["filename"], source_dir)
                backup = self._new_backup(entry["filename"])
                entry["source_backup"] = backup.name
                self._write_journal(record)
                os.replace(source, backup)
                self._write_journal(record)
            if entry["had_original"]:
                backup = self._new_backup(entry["filename"])
                entry["backup"] = backup.name
                self._write_journal(record)
                os.replace(target, backup)
                entry["state"] = "backed_up"
                self._write_journal(record)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(stage, target)
            entry["state"] = "replaced"
            self._write_journal(record)

    def _new_backup(self, filename):
        # 在同一缓存根预留唯一备份名称，replace 前目标必须尚不存在
        descriptor, name = tempfile.mkstemp(
            prefix=f".{filename}.pull-", suffix=".bak", dir=self._assets.cache_dir
        )
        os.close(descriptor)
        backup = Path(name)
        backup.unlink()
        return backup

    def _restore_files(self, record):
        # 回滚目标替换及旧目录搬迁，重复执行不会删除已恢复原件
        for entry in reversed(record["entries"]):
            target = self._target_path(entry["filename"], entry.get("dir", ""))
            backup_name = entry["backup"]
            backup = self._owned_path(backup_name, ".") if backup_name else None
            if backup is not None and backup.exists():
                target.unlink(missing_ok=True)
                os.replace(backup, target)
            elif not entry["had_original"]:
                target.unlink(missing_ok=True)
            source_backup = entry.get("source_backup", "")
            if source_backup:
                backup = self._owned_path(source_backup, ".")
                if backup.exists():
                    source = self._target_path(entry["filename"], entry["source_dir"])
                    source.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(backup, source)

    def _cleanup(self, record):
        # 仅在提交结果明确后删除本次暂存和两类备份
        for entry in record["entries"]:
            self._owned_path(entry["stage"], ".pull-stage-").unlink(missing_ok=True)
            backup = entry["backup"]
            if backup:
                self._owned_path(backup, ".").unlink(missing_ok=True)
            source_backup = entry.get("source_backup", "")
            if source_backup:
                self._owned_path(source_backup, ".").unlink(missing_ok=True)

    def _validate_stage(self, stage, meme):
        if stage.stat().st_size == 0:
            stage.unlink(missing_ok=True)
            raise PullCommitError(f"empty_staged_asset:{meme.filename}")
        if stage.stat().st_size > MAX_IMAGE_BYTES:
            stage.unlink(missing_ok=True)
            raise PullCommitError("invalid_staged_asset")
        digest = self._hash(stage)
        if digest != meme.sha256:
            stage.unlink(missing_ok=True)
            raise PullCommitError("invalid_staged_asset")
        try:
            with Image.open(stage) as image:
                width, height = image.size
                image.verify()
        except (
            OSError,
            SyntaxError,
            UnidentifiedImageError,
            Image.DecompressionBombError,
        ) as error:
            stage.unlink(missing_ok=True)
            raise PullCommitError("invalid_staged_asset") from error
        if not check_dimensions(width, height)[0]:
            stage.unlink(missing_ok=True)
            raise PullCommitError("invalid_staged_asset")

    def _read_journal(self):
        # 兼容旧日志；新版期望必须与本次落盘条目一致
        try:
            record = json.loads(self.journal_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise PullCommitError("invalid_journal") from error
        if not isinstance(record, dict) or record.get("version") != 2:
            raise PullCommitError("invalid_journal")
        if record.get("cache_root") != str(self._assets.cache_dir.resolve()):
            raise PullCommitError("invalid_journal")
        if record.get("operation") == "remove":
            filename = record.get("filename")
            directory = record.get("dir")
            backup = record.get("backup")
            if (
                record.get("phase") != "remove_pending"
                or not is_safe_filename(filename)
                or not is_safe_dir(directory)
                or type(record.get("id")) is not int
                or record["id"] < 1
                or not isinstance(backup, str)
                or Path(backup).name != backup
                or not backup.startswith(f".{filename}.pull-")
            ):
                raise PullCommitError("invalid_journal")
            return record
        if not isinstance(record.get("phase"), str) or not isinstance(
            record.get("entries"), list
        ):
            raise PullCommitError("invalid_journal")
        for entry in record["entries"]:
            if not isinstance(entry, dict) or not is_safe_filename(
                entry.get("filename", "")
            ):
                raise PullCommitError("invalid_journal")
            dir_path = entry.get("dir", "")
            if not isinstance(dir_path, str) or not is_safe_dir(dir_path):
                raise PullCommitError("invalid_journal")
            for field in ("stage", "backup"):
                value = entry.get(field, "")
                if not isinstance(value, str) or (value and Path(value).name != value):
                    raise PullCommitError("invalid_journal")
            if not entry["stage"].startswith(".pull-stage-"):
                raise PullCommitError("invalid_journal")
            if entry["backup"] and not entry["backup"].startswith(
                f".{entry['filename']}.pull-"
            ):
                raise PullCommitError("invalid_journal")
            if entry.get("state") not in {"pending", "backed_up", "replaced"}:
                raise PullCommitError("invalid_journal")
            source_dir = entry.get("source_dir")
            if source_dir is not None and (
                not is_safe_dir(source_dir) or source_dir == dir_path
            ):
                raise PullCommitError("invalid_journal")
            source_backup = entry.get("source_backup", "")
            if not isinstance(source_backup, str) or (
                source_backup
                and (
                    source_dir is None
                    or Path(source_backup).name != source_backup
                    or not source_backup.startswith(f".{entry['filename']}.pull-")
                )
            ):
                raise PullCommitError("invalid_journal")
        if record["version"] == 2:
            from ohmymeme.domain.manifest import (
                ManifestService,
                ManifestValidationError,
            )

            try:
                metadata = ManifestService().parse_data(
                    record.get("metadata"), strict_hash=True
                )
            except ManifestValidationError as error:
                raise PullCommitError("invalid_journal") from error
            expected = [(meme.filename, meme.dir) for meme in metadata.memes]
            actual = [
                (entry["filename"], entry.get("dir", "")) for entry in record["entries"]
            ]
            if expected != actual:
                raise PullCommitError("invalid_journal")
        return record

    def _owned_path(self, name, prefix):
        if (
            not name
            or Path(name).name != name
            or (prefix and not name.startswith(prefix))
        ):
            raise PullCommitError("invalid_journal")
        path = (
            self._assets.resolve(name) if not prefix else self._assets.cache_dir / name
        )
        if path is None:
            raise PullCommitError("invalid_journal")
        if path.is_symlink() or not path.resolve().is_relative_to(
            self._assets.cache_dir.resolve()
        ):
            raise PullCommitError("invalid_journal")
        return path

    def _target_path(self, filename, dir_path):
        # 解析并校验落盘目标：文件名与目录串均须安全且落在缓存根内
        if not is_safe_filename(filename) or not is_safe_dir(dir_path):
            raise PullCommitError("invalid_journal")
        path = self._assets.resolve(filename, dir_path)
        if path is None:
            raise PullCommitError("invalid_journal")
        if path.is_symlink() or not path.resolve().is_relative_to(
            self._assets.cache_dir.resolve()
        ):
            raise PullCommitError("invalid_journal")
        return path

    def _write_journal(self, record):
        # 恢复阶段只归此用例，落盘原语与其他 journal 共用。
        atomic_json_write(self.journal_path, record)

    def _clear_journal(self):
        self.journal_path.unlink(missing_ok=True)

    @staticmethod
    def _hash(path):
        digest = hashlib.sha256()
        with path.open("rb") as input_file:
            for chunk in iter(lambda: input_file.read(65536), b""):
                digest.update(chunk)
        return digest.hexdigest()
