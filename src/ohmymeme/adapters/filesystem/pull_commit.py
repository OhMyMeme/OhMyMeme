"""Durable local pull commit coordination."""

import ctypes
import errno
import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import stat
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from ohmymeme.adapters.filesystem.journal import atomic_json_write
from ohmymeme.adapters.filesystem.storage_recovery import StorageRecovery
from ohmymeme.domain import MAX_IMAGE_BYTES, check_dimensions
from ohmymeme.domain.collation import identity_key
from ohmymeme.domain.paths import is_safe_dir, is_safe_filename
from ohmymeme.ports.pull_commit import (
    PullCommitError,
    PullRemovalChanged,
    removal_row_matches,
)

_JOURNAL_NAME = ".ohmymeme-pull-recovery.json"
_SHA256 = re.compile(r"[0-9a-f]{64}")
logger = logging.getLogger(__name__)


def _rename_noreplace(source, target):
    # Windows 的 rename 自带排他语义，POSIX 需要显式的排他重命名原语。
    if os.name == "nt":
        os.rename(source, target)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    source_bytes, target_bytes = os.fsencode(source), os.fsencode(target)
    if sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        result = libc.renameat2(-100, source_bytes, -100, target_bytes, 1)
    elif sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        result = libc.renamex_np(source_bytes, target_bytes, 4)
    else:
        raise OSError(errno.ENOTSUP, "atomic exclusive rename unavailable")
    if result != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), os.fspath(target))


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

    def assert_ready(self):
        # 未完成恢复时磁盘索引可能落后于已提交的图库。
        if self.journal_path.exists():
            raise PullCommitError("有尚未完成的下载恢复，请重启应用后重新预览")

    def replacement_plan(self, projection):
        # 同一目录只枚举一次，并保留实际拼写及文件状态以供提交前复核。
        directories = {}
        replacements = {}
        for meme in projection.memes:
            if not is_safe_dir(meme.dir):
                continue
            target = self._find_existing(meme.filename, meme.dir, directories)
            previous = self._previous_location(meme.filename)
            source = None
            if isinstance(previous, dict):
                source = self._find_existing(
                    previous["filename"], previous.get("rel_path") or "", directories
                )
            elif previous is not None:
                source = self._find_existing(meme.filename, previous, directories)
            if source == target:
                source = None
            if target is not None or source is not None:
                replacements[meme.filename] = (target, source)
        return replacements

    def _find_existing(self, filename, directory, directories):
        # 枚举真实目录项，准确识别 Windows 别名与归一化不同的 Unicode 文件名。
        parent = self._target_path(filename, directory).parent.resolve()
        if parent not in directories:
            by_identity = {}
            try:
                for child in parent.iterdir():
                    by_identity.setdefault(identity_key(child.name), []).append(child)
            except FileNotFoundError:
                pass
            directories[parent] = by_identity
        matches = directories[parent].get(identity_key(filename), ())
        if not matches:
            return None
        if len(matches) != 1:
            raise PullCommitError("本地有多个同身份文件，请整理后重新预览下载")
        path = matches[0]
        if path.is_symlink() or not path.is_file() or not is_safe_filename(path.name):
            raise PullCommitError("下载目标包含目录或不安全的文件，请检查本地文件")
        metadata = path.stat()
        relative = parent.relative_to(self._assets.cache_dir.resolve())
        return (
            path.name,
            "" if relative == Path(".") else relative.as_posix(),
            self._stamp(metadata),
        )

    def commit(
        self,
        projection,
        download,
        cancelled=None,
        *,
        replacements=None,
        staged=None,
        before_write=None,
    ):
        # 先持久化提交期望，再替换文件并提交元数据
        if self.journal_path.exists():
            if replacements is not None:
                self.assert_ready()
            self.recover()
        with self._storage_recovery.locked(self._assets.cache_dir):
            current = self.replacement_plan(projection)
            if replacements is not None and current != replacements:
                raise PullCommitError("下载目标已变化，请重新预览")
            entries, skipped = self._stage(projection, download, current, staged)
            try:
                if cancelled is not None and cancelled():
                    raise PullCommitError("cancelled")
                if self.replacement_plan(projection) != current:
                    raise PullCommitError("下载目标已变化，请重新预览")
                if before_write is not None:
                    before_write()
            except BaseException:
                self._cleanup({"entries": entries})
                raise
            if skipped:
                filenames = {entry["filename"] for entry in entries}
                projection = replace(
                    projection,
                    memes=tuple(
                        meme for meme in projection.memes if meme.filename in filenames
                    ),
                )
            record = {
                "version": 2,
                "publication": "hardlink",
                "cache_root": str(self._assets.cache_dir.resolve()),
                "phase": "staged",
                "entries": entries,
                "metadata": projection.to_data(),
            }
            self._write_journal(record)
            try:
                self._replace_staged(record)
            except (OSError, sqlite3.Error, PullCommitError) as error:
                self._restore_files(record)
                self._cleanup(record)
                self._clear_journal()
                if isinstance(error, PullCommitError):
                    raise
                if isinstance(error, FileExistsError):
                    raise PullCommitError("下载目标已变化，请重新预览") from error
                if getattr(error, "errno", None) in {
                    errno.EXDEV,
                    errno.ENOTSUP,
                    errno.EPERM,
                }:
                    raise PullCommitError("下载需要在缓存目标卷上创建硬链接") from error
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
            try:
                self._write_journal(record)
                self._restore_published_times(record)
                self._write_manifest(projection)
            except (OSError, sqlite3.Error, ValueError) as error:
                raise PullCommitError(
                    "manifest_failed", committed_files=len(entries), skipped=skipped
                ) from error
            record["phase"] = "manifest_committed"
            try:
                self._write_journal(record)
                self._cleanup(record)
                self._clear_journal()
            except OSError:
                record["phase"] = "cleanup_pending"
                try:
                    self._write_journal(record)
                except OSError:
                    logger.warning("pull cleanup journal update failed", exc_info=True)
                return {"ok": True, "cleanup_pending": True, "skipped": skipped}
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
                    self._restore_published_times(record)
                    self._rebuild_manifest()
                else:
                    self._restore_files(record)
                self._cleanup(record)
                self._clear_journal()
                return True
            if phase in ("db_committed", "manifest_committed", "cleanup_pending"):
                self._restore_published_times(record)
                self._rebuild_manifest()
                self._cleanup(record)
                self._clear_journal()
                return True
            raise PullCommitError("invalid_journal")

    def removal_plan(self, database, entries):
        # 仅确认清单精确位置上内容一致的原件。
        removals = {}
        for filename, entry in entries.items():
            digest = entry["sha256"]
            if not isinstance(digest, str) or _SHA256.fullmatch(digest) is None:
                raise PullRemovalChanged("本地待删除条目的索引缺少有效 SHA-256")
            target, identity = self._removal_identity(
                database, filename, entry["dir"], digest
            )
            try:
                if (
                    self._hash(target) != digest
                    or self._stamp(target.lstat()) != identity["stamp"]
                ):
                    raise PullRemovalChanged("本地待删除文件的内容与索引不一致")
            except (FileNotFoundError, NotADirectoryError) as error:
                raise PullRemovalChanged("本地待删除文件的索引位置已变化") from error
            removals[filename] = {**identity, "sha256": digest}
        return removals

    def _removal_identity(self, database, filename, directory, digest):
        # 只在清单指定的缓存路径取原件，目录别名也不能重定向删除。
        row = database.get_by_filename(filename)
        if not removal_row_matches(row, filename, directory, digest):
            raise PullRemovalChanged("本地待删除文件的图库记录与索引不一致")
        try:
            target = self._target_path(filename, directory)
            metadata = target.lstat()
        except (FileNotFoundError, NotADirectoryError, PullCommitError) as error:
            raise PullRemovalChanged("本地待删除文件的索引位置已变化") from error
        root = self._assets.cache_dir.resolve()
        if (
            not stat.S_ISREG(metadata.st_mode)
            or target.parent.resolve() != root / directory
        ):
            raise PullRemovalChanged("本地待删除文件的索引位置已变化")
        return target, {
            "id": row["id"],
            "dir": directory,
            "stamp": self._stamp(metadata),
        }

    def remove_local(self, database, filename, *, expected):
        # 清理缩略图的时机与旧同步调用一致。
        removed = self._remove_local(database, filename, expected)
        try:
            (self._assets.thumbnail_dir / filename).unlink(missing_ok=True)
        except OSError:
            logger.warning("pull thumbnail cleanup failed", exc_info=True)
        return removed

    def _remove_local(self, database, filename, expected):
        # 删除前登记原文件和记录身份；数据库结果不明时保留日志。
        if self.journal_path.exists():
            self.recover()
        with self._storage_recovery.locked(self._assets.cache_dir):
            directory, digest = expected["dir"], expected["sha256"]
            target, current = self._removal_identity(
                database, filename, directory, digest
            )
            if {**current, "sha256": digest} != expected:
                raise PullRemovalChanged()
            backup = self._new_backup(filename)
            record = {
                "version": 2,
                "operation": "remove",
                "cache_root": str(self._assets.cache_dir.resolve()),
                "phase": "remove_pending",
                "filename": filename,
                "dir": directory,
                "sha256": digest,
                "id": current["id"],
                "backup": backup.name,
            }
            self._write_journal(record)
            try:
                _, actual = self._removal_identity(
                    database, filename, directory, digest
                )
                if actual != current:
                    raise PullRemovalChanged()
                try:
                    self._move_original(
                        target, backup, current["stamp"], renaming=False
                    )
                except (FileExistsError, FileNotFoundError) as error:
                    raise PullRemovalChanged() from error
                if self._hash(backup) != digest:
                    raise PullRemovalChanged("本地待删除文件的内容与索引不一致")
                if not database.delete_pull_meme(
                    current["id"], filename, digest, directory
                ):
                    raise PullRemovalChanged("本地待删除文件的图库记录已变化")
            except PullRemovalChanged:
                try:
                    if backup.is_symlink():
                        self._publish_rename(backup, target)
                    elif backup.exists():
                        self._restore_backup(backup, target)
                    self._clear_journal()
                except (OSError, PullCommitError) as error:
                    raise PullRemovalChanged(cleanup_pending=True) from error
                raise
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
            try:
                committed = self._recover_removal(record)
            except Exception as error:
                if self._metadata_committed(record):
                    raise PullCommitError(
                        "remove_cleanup_pending", committed_files=1
                    ) from error
                raise
            if not committed:
                raise PullCommitError("remove_metadata_not_committed")
            return True

    def _recover_removal(self, record):
        # 数据库状态决定前滚或回滚，而非根据 replace 后的时间窗口猜测。
        target = self._target_path(record["filename"], record["dir"])
        backup = self._owned_path(record["backup"], ".")
        committed = self._metadata_committed(record)
        if committed:
            if (
                "sha256" in record
                and backup.exists()
                and self._hash(backup) != record["sha256"]
            ):
                raise PullCommitError("remove_backup_identity_conflict")
            self._rebuild_manifest()
            backup.unlink(missing_ok=True)
        elif backup.exists():
            self._restore_backup(backup, target)
        elif not target.exists():
            raise PullCommitError("remove_original_missing")
        self._clear_journal()
        return committed

    def _stage(self, projection, download, replacements, staged):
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
                if staged is not None:
                    staged(stage.stat().st_size)
                target, source = replacements.get(meme.filename, (None, None))
                entries.append(
                    {
                        "filename": meme.filename,
                        "dir": meme.dir,
                        "stage": stage.name,
                        "backup": "",
                        "state": "pending",
                        "had_original": target is not None,
                        "original_stamp": target[2] if target is not None else None,
                        "original_name": (
                            target[0] if target is not None else meme.filename
                        ),
                        "source_dir": source[1] if source is not None else None,
                        "source_name": (
                            source[0] if source is not None else meme.filename
                        ),
                        "source_backup": "",
                        "source_stamp": source[2] if source is not None else None,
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
        entries = record["entries"]
        if entries:
            # 在修改活动文件前确定发布模式，并记录重命名所需的暂存身份。
            stage = self._owned_path(entries[0]["stage"], ".pull-stage-")
            try:
                os.link(stage, self._link_probe(stage))
            except FileExistsError:
                raise
            except OSError:
                self._mark_rename_stages(entries)
                record["publication"] = "rename"
                self._write_journal(record)
            else:
                self._clear_link_probe(stage)
        renaming = record["publication"] == "rename"
        for entry in entries:
            target = self._target_path(entry["filename"], entry.get("dir", ""))
            stage = self._assets.cache_dir / entry["stage"]
            source_dir = entry.get("source_dir")
            if source_dir is not None:
                source = self._target_path(
                    entry.get("source_name", entry["filename"]), source_dir
                )
                backup = self._new_backup(entry["filename"])
                entry["source_backup"] = backup.name
                self._write_journal(record)
                self._move_original(source, backup, entry["source_stamp"], renaming)
                self._write_journal(record)
            if entry["had_original"]:
                backup = self._new_backup(entry["filename"])
                entry["backup"] = backup.name
                self._write_journal(record)
                original = self._target_path(
                    entry.get("original_name", entry["filename"]), entry.get("dir", "")
                )
                self._move_original(original, backup, entry["original_stamp"], renaming)
                entry["state"] = "backed_up"
                self._write_journal(record)
            target.parent.mkdir(parents=True, exist_ok=True)
            if renaming:
                self._publish_rename(stage, target)
            else:
                self._publish_link(stage, target)
            entry["state"] = "replaced"
            self._write_journal(record)

    def _mark_rename_stages(self, entries):
        # FAT 可量化到两秒。用其日期范围内的随机时间，并以卷实际读回值为准。
        def mark(path):
            before = path.stat()
            marker = (473385600 + secrets.randbelow(236684800)) * 1_000_000_000
            os.utime(path, ns=(before.st_atime_ns, marker))
            observed = path.stat().st_mtime_ns
            if (
                observed == before.st_mtime_ns
                or abs(observed - marker) >= 2_000_000_000
            ):
                raise PullCommitError("缓存目标卷无法保留下载文件的恢复标记")
            with path.open("r+b") as stream:
                os.fsync(stream.fileno())
            return before.st_mtime_ns, observed

        with tempfile.TemporaryDirectory(
            prefix=".pull-probe-", dir=self._assets.cache_dir
        ) as directory:
            probe = Path(directory) / "before"
            moved = Path(directory) / "after"
            probe.touch()
            _, marker = mark(probe)
            self._publish_rename(probe, moved)
            if moved.stat().st_mtime_ns != marker:
                raise PullCommitError("缓存目标卷无法保留下载文件的恢复标记")
        for entry in entries:
            stage = self._owned_path(entry["stage"], ".pull-stage-")
            entry["stage_mtime"], entry["rename_marker"] = mark(stage)

    def _restore_published_times(self, record):
        # 数据库提交后才移除标记，避免恢复或重建清单时把标记当成图片修改时间。
        if record.get("publication") != "rename":
            return
        hashes = {
            item["filename"]: item["sha256"] for item in record["metadata"]["memes"]
        }
        for entry in record["entries"]:
            if "rename_marker" not in entry:
                continue
            target = self._target_path(entry["filename"], entry.get("dir", ""))
            try:
                with target.open("r+b") as stream:
                    current = os.fstat(stream.fileno())
                    if current.st_mtime_ns != entry["rename_marker"]:
                        continue
                    if (
                        hashlib.file_digest(stream, "sha256").hexdigest()
                        != hashes[entry["filename"]]
                    ):
                        continue
                    # 用已打开的文件句柄，避免路径被换掉后改写新文件的时间。
                    if os.name == "nt":
                        self._restore_windows_mtime(stream, entry["stage_mtime"])
                    else:
                        os.utime(
                            stream.fileno(),
                            ns=(current.st_atime_ns, entry["stage_mtime"]),
                        )
            except FileNotFoundError:
                continue

    @staticmethod
    def _restore_windows_mtime(stream, mtime):
        # Windows 的 os.utime 不接受文件描述符，使用同一已打开句柄设置写入时间。
        import msvcrt
        from ctypes import wintypes

        ticks = mtime // 100 + 116444736000000000
        value = wintypes.FILETIME(ticks & 0xFFFFFFFF, ticks >> 32)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        if not kernel.SetFileTime(
            wintypes.HANDLE(msvcrt.get_osfhandle(stream.fileno())),
            None,
            None,
            ctypes.byref(value),
        ):
            raise ctypes.WinError(ctypes.get_last_error())

    @staticmethod
    def _publish_rename(source, target):
        # 无硬链接时也只允许同卷原子排他发布。
        try:
            _rename_noreplace(source, target)
        except FileExistsError:
            raise
        except OSError as error:
            raise PullCommitError("缓存目标卷无法原子排他重命名，下载未提交") from error

    @staticmethod
    def _publish_link(stage, target):
        # 创建目标名字是单次原子操作，任何错误都禁止覆盖回退。
        try:
            os.link(stage, target)
        except FileExistsError:
            raise
        except OSError as error:
            raise PullCommitError("无法在缓存目标卷上创建硬链接，下载未提交") from error

    def _link_probe(self, stage):
        # 探测名可从日志中已有的暂存名推导，供崩溃后清理。
        return self._owned_path(stage.name + ".link-check", ".pull-stage-")

    def _clear_link_probe(self, stage):
        probe = self._link_probe(stage)
        if self._same_file(stage, probe):
            probe.unlink(missing_ok=True)

    @staticmethod
    def _stamp(metadata):
        # 复核原件身份与内容属性时复用相同的 stat 投影。
        return (
            metadata.st_dev,
            metadata.st_ino,
            metadata.st_size,
            metadata.st_mtime_ns,
            metadata.st_ctime_ns,
        )

    def _move_original(self, original, backup, stamp, renaming):
        # 备份前核对已批准原件，移动后再核对身份和内容属性。
        if self._stamp(original.lstat()) != stamp:
            raise FileExistsError(original)
        if renaming:
            # 某些卷重命名时会改变文件标识，验证移走的原件内容。
            digest = self._hash(original)
            self._publish_rename(original, backup)
            same = self._hash(backup) == digest
        else:
            os.replace(original, backup)
            same = self._stamp(backup.lstat())[:-1] == stamp[:-1]
        if not same:
            raise FileExistsError(original)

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
        # 某个目标冲突时仍回滚其它条目，并保留冲突条目的备份和日志。
        hashes = {
            item["filename"]: item["sha256"] for item in record["metadata"]["memes"]
        }
        first_error = None
        for entry in reversed(record["entries"]):
            try:
                self._restore_entry(record, entry, hashes[entry["filename"]])
            except (OSError, PullCommitError) as error:
                if first_error is None:
                    first_error = error
        if first_error is not None:
            raise first_error

    def _restore_entry(self, record, entry, digest):
        # 旧日志缺少暂存硬链接证据，只能凭已发布状态和清单哈希恢复。
        filename, directory = entry["filename"], entry.get("dir", "")
        target = self._target_path(filename, directory)
        stage = self._owned_path(entry["stage"], ".pull-stage-")
        backup = self._owned_path(entry["backup"], ".") if entry["backup"] else None
        has_backup = backup is not None and backup.exists()
        publication = record.get("publication")
        renaming = publication == "rename"
        legacy_publication = (
            publication is None
            and (has_backup or not entry["had_original"])
            and (entry["state"] == "replaced" or not stage.exists())
        )
        quarantine = self._owned_path(stage.name + ".rollback", ".pull-stage-")

        def owns(path):
            if not path.is_file() or path.is_symlink():
                return False
            if renaming:
                metadata = path.lstat()
                if stage.exists():
                    return False
                if "rename_marker" in entry:
                    owned = metadata.st_mtime_ns == entry["rename_marker"]
                else:
                    stamp = tuple(entry["stage_stamp"])
                    owned = bool(stamp[1]) and self._stamp(metadata)[:-1] == stamp
            elif publication == "hardlink":
                owned = self._same_file(stage, path)
            else:
                owned = legacy_publication
            return owned and self._hash(path) == digest

        if entry["state"] != "unpublished" and not quarantine.exists() and owns(target):
            # 检查后路径仍可能被外部进程换掉，移入私有名称后才决定是否删除。
            try:
                if renaming:
                    _rename_noreplace(target, quarantine)
                else:
                    os.replace(target, quarantine)
            except FileNotFoundError:
                pass
        if quarantine.is_symlink():
            raise PullCommitError("回滚发现外来链接，已保留现场和恢复记录")
        if quarantine.exists():
            if owns(quarantine):
                quarantine.unlink()
            else:
                self._restore_backup(quarantine, target)
        if renaming and entry["state"] != "unpublished":
            if not stage.exists() and target.exists():
                raise PullCommitError("无法确认下载目标归属，已保留现场和恢复记录")
            # 原件恢复后可重试，不再把同一路径上的原件视为本次发布。
            entry["state"] = "unpublished"
            self._write_journal(record)
        if has_backup:
            original = self._target_path(
                entry.get("original_name", filename), directory
            )
            if target.exists() and not self._same_file(backup, target):
                raise PullCommitError("目标被其他文件占用，已保留原件备份和恢复记录")
            self._restore_backup(backup, original)
        source_backup = entry.get("source_backup", "")
        if source_backup:
            source = self._target_path(
                entry.get("source_name", filename), entry["source_dir"]
            )
            self._restore_backup(self._owned_path(source_backup, "."), source)

    @staticmethod
    def _same_file(left, right):
        # 不跟随符号链接，且要有真实文件标识才能判断所有权。
        try:
            a, b = left.lstat(), right.lstat()
        except FileNotFoundError:
            return False
        return bool(
            a.st_ino
            and stat.S_ISREG(a.st_mode)
            and stat.S_ISREG(b.st_mode)
            and os.path.samestat(a, b)
        )

    def _restore_backup(self, backup, target):
        # 原子恢复且可重试：崩溃可能留下指向同一原件的两个名字。
        if not backup.exists():
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(backup, target)
        except FileExistsError as error:
            if not self._same_file(backup, target):
                raise PullCommitError(
                    "目标被其他文件占用，已保留原件备份和恢复记录"
                ) from error
        except OSError:
            try:
                self._publish_rename(backup, target)
            except FileExistsError as error:
                raise PullCommitError(
                    "目标被其他文件占用，已保留原件备份和恢复记录"
                ) from error
            return
        backup.unlink()

    def _cleanup(self, record):
        # 仅在提交结果明确后删除本次暂存和两类备份
        for entry in record["entries"]:
            stage = self._owned_path(entry["stage"], ".pull-stage-")
            self._clear_link_probe(stage)
            stage.unlink(missing_ok=True)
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
        if record.get("publication") not in (None, "hardlink", "rename"):
            raise PullCommitError("invalid_journal")
        if record.get("cache_root") != str(self._assets.cache_dir.resolve()):
            raise PullCommitError("invalid_journal")
        if record.get("operation") == "remove":
            filename = record.get("filename")
            directory = record.get("dir")
            backup = record.get("backup")
            digest = record.get("sha256")
            if (
                record.get("phase") != "remove_pending"
                or not is_safe_filename(filename)
                or not is_safe_dir(directory)
                or type(record.get("id")) is not int
                or record["id"] < 1
                or not isinstance(backup, str)
                or Path(backup).name != backup
                or not backup.startswith(f".{filename}.pull-")
                or (
                    "sha256" in record
                    and (
                        not isinstance(digest, str) or _SHA256.fullmatch(digest) is None
                    )
                )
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
            if entry.get("state") not in {
                "pending",
                "backed_up",
                "replaced",
                "unpublished",
            }:
                raise PullCommitError("invalid_journal")
            if record.get("publication") == "rename":
                if "rename_marker" in entry:
                    if any(
                        type(entry.get(field)) is not int
                        for field in ("rename_marker", "stage_mtime")
                    ):
                        raise PullCommitError("invalid_journal")
                else:
                    stamp = entry.get("stage_stamp")
                    if (
                        not isinstance(stamp, list)
                        or len(stamp) != 4
                        or any(type(value) is not int for value in stamp)
                    ):
                        raise PullCommitError("invalid_journal")
            source_dir = entry.get("source_dir")
            source_name = entry.get("source_name", entry["filename"])
            original_name = entry.get("original_name", entry["filename"])
            if any(
                not is_safe_filename(name)
                or identity_key(name) != identity_key(entry["filename"])
                for name in (original_name, source_name)
            ):
                raise PullCommitError("invalid_journal")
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
