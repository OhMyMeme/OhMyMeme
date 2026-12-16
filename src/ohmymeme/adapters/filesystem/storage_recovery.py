"""跨根存储变更的可恢复协调事务。"""

import hashlib
import json
import os
import shutil
import threading
from contextlib import contextmanager
from pathlib import Path

from ohmymeme.adapters.filesystem.journal import atomic_json_write
from ohmymeme.domain.paths import is_delete_stage, is_safe_dir

_MARKER_NAME = ".ohmymeme-storage-recovery.json"
_LOCK_NAME = ".ohmymeme-storage-recovery.lock"
_PROCESS_LOCK = threading.Lock()
_HELD_ROOTS = set()


class RecoveryLocked(RuntimeError):
    """另一个进程正在修改同一数据或缓存根。"""


class RecoveryUnavailable(RuntimeError):
    """恢复所需的根目录或状态不可安全访问。"""


class StorageRecovery:
    """为缓存迁移协调文件、持久元数据和 manifest。"""

    def __init__(self, data_dir, cache_root):
        self._data_dir = Path(data_dir).resolve()
        self._cache_root = Path(cache_root).resolve()
        self._record = None

    @property
    def marker_path(self):
        return self._data_dir / _MARKER_NAME

    @contextmanager
    def locked(self, *roots):
        handles = []
        claimed = []
        try:
            ordered_roots = sorted(
                {
                    self._data_dir,
                    self._cache_root,
                    *(Path(root).resolve() for root in roots),
                },
                key=str,
            )
            with _PROCESS_LOCK:
                for root in ordered_roots:
                    if root in _HELD_ROOTS:
                        raise RecoveryLocked(str(root))
                    _HELD_ROOTS.add(root)
                    claimed.append(root)
            for root in ordered_roots:
                root.mkdir(parents=True, exist_ok=True)
                handle = open(root / _LOCK_NAME, "a+b")
                handle.seek(0)
                handle.write(b"0")
                handle.flush()
                handle.seek(0)
                try:
                    self._lock_file(handle)
                except OSError as error:
                    handle.close()
                    raise RecoveryLocked(str(root)) from error
                handles.append(handle)
            yield
        finally:
            for handle in reversed(handles):
                self._unlock_file(handle)
                handle.close()
            with _PROCESS_LOCK:
                for root in claimed:
                    _HELD_ROOTS.remove(root)

    def begin(self, destination, move_files):
        target_root = Path(destination).resolve()
        self._record = {
            "version": 1,
            "phase": "prepared",
            "source_root": str(self._cache_root),
            "target_root": str(target_root),
            "move_files": bool(move_files),
            "entries": [],
            "dirs": [],
        }
        self._write_record()
        if not move_files:
            return
        try:
            self._record["dirs"] = self._plan_dirs(self._cache_root, target_root)
            self._record["entries"] = self._plan_entries(self._cache_root, target_root)
        except OSError as error:
            self._record["phase"] = "collision"
            self._record["collision"] = str(error)
            self._write_record()
            raise RecoveryUnavailable("storage target collision") from error
        self._write_record()

    def copy_files(self):
        record = self._require_record()
        source_root, target_root = self._roots(record)
        target_root.mkdir(parents=True, exist_ok=True)
        self._create_dirs(record, target_root)
        for entry in record["entries"]:
            source = source_root / entry["relative"]
            destination = target_root / entry["relative"]
            destination.parent.mkdir(parents=True, exist_ok=True)
            if entry["strategy"] == "replace":
                os.replace(source, destination)
            else:
                self._copy_and_verify(source, destination, entry["sha256"])
            entry["complete"] = True
            self._write_record()
        record["phase"] = "files_copied"
        self._write_record()

    def migrate(self, destination, move_files, commit_database, write_manifest):
        with self.locked(destination):
            self.begin(destination, move_files)
            try:
                self.copy_files()
                self._require_record()["phase"] = "metadata_committing"
                self._write_record()
                commit_database()
            except OSError:
                self._rollback_before_database()
                raise
            self._require_record()["phase"] = "db_committed"
            self._write_record()
            self._forward_files()
            write_manifest()
            moved = len(self._require_record()["entries"])
            self._clear_record()
            return moved

    def recover_before_database(self, metadata_target=None):
        if not self.marker_path.exists():
            return False
        record = self._read_record()
        source_root, target_root = self._roots(record)
        self._ensure_roots_available(source_root, target_root)
        with self.locked(source_root, target_root):
            self._record = record
            phase = record["phase"]
            if phase in ("prepared", "files_copied"):
                self._rollback_before_database()
                return True
            if phase == "metadata_committing":
                target_persisted = (
                    metadata_target is not None
                    and Path(metadata_target).resolve() == target_root
                )
                if target_persisted:
                    self._forward_files()
                    record["phase"] = "db_committed"
                    self._write_record()
                    return True
                self._rollback_before_database()
                return True
            if phase == "db_committed":
                self._forward_files()
                return True
            raise RecoveryUnavailable("unknown recovery phase")

    def finish_manifest(self, write_manifest):
        if not self.marker_path.exists():
            return False
        record = self._read_record()
        source_root, target_root = self._roots(record)
        self._ensure_roots_available(source_root, target_root)
        with self.locked(source_root, target_root):
            self._record = record
            if record["phase"] != "db_committed":
                raise RecoveryUnavailable("manifest requested before database commit")
            write_manifest()
            self._clear_record()
            return True

    @staticmethod
    def _source_paths(source_root):
        # 迁移计划跳过删除暂存目录及其所有内容。
        for current, subdirs, names in source_root.walk():
            if current == source_root:
                subdirs[:] = [name for name in subdirs if not is_delete_stage(name)]
            for name in (*subdirs, *names):
                yield current / name

    def _plan_entries(self, source_root, target_root):
        # 文件计划继续保持既有格式；缩略图不属于本地原图迁移。
        entries = []
        for source in self._source_paths(source_root):
            if (
                not source.is_file()
                or _LOCK_NAME in source.name
                or _MARKER_NAME in source.name
            ):
                continue
            relative = source.relative_to(source_root)
            if "thumbnails" in relative.parts:
                continue
            destination = target_root / relative
            if destination.exists():
                raise OSError(f"storage destination exists: {relative}")
            strategy = "replace" if self._same_volume(source, destination) else "copy"
            entries.append(
                {
                    "relative": str(relative),
                    "sha256": self._hash(source),
                    "strategy": strategy,
                    "complete": False,
                }
            )
        return entries

    def _plan_dirs(self, source_root, target_root):
        # optional dirs 只服务本地迁移，包含空分组与非空分组的父目录。
        directories = []
        for source in self._source_paths(source_root):
            relative = source.relative_to(source_root)
            if (
                not source.is_dir()
                or source.is_symlink()
                or "thumbnails" in relative.parts
                or not is_safe_dir(relative.as_posix())
            ):
                continue
            destination = target_root / relative
            if destination.exists() and not destination.is_dir():
                raise OSError(f"storage destination exists: {relative}")
            directories.append({"relative": relative.as_posix(), "created": False})
        return sorted(directories, key=lambda entry: entry["relative"].count("/"))

    def _create_dirs(self, record, target_root):
        # 只记录本事务实际创建的目录，旧 marker 无 dirs 时保持原行为。
        for entry in record.get("dirs", []):
            destination = target_root / entry["relative"]
            try:
                destination.mkdir()
            except FileExistsError:
                if not destination.is_dir():
                    raise
            else:
                entry["created"] = True
                self._write_record()

    def _rollback_before_database(self):
        # 文件回滚后仅回收本事务创建且仍为空的目标目录。
        record = self._require_record()
        source_root, target_root = self._roots(record)
        for entry in reversed(record["entries"]):
            source = source_root / entry["relative"]
            destination = target_root / entry["relative"]
            if entry["strategy"] == "replace":
                if destination.exists() and not source.exists():
                    source.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(destination, source)
            elif destination.exists():
                destination.unlink()
        for entry in reversed(record.get("dirs", [])):
            if entry["created"]:
                try:
                    (target_root / entry["relative"]).rmdir()
                except OSError:
                    pass
        self._clear_record()

    def _forward_files(self):
        # Config 已提交后前滚，连同 optional 空目录恢复目标布局。
        record = self._require_record()
        source_root, target_root = self._roots(record)
        self._create_dirs(record, target_root)
        for entry in record["entries"]:
            source = source_root / entry["relative"]
            destination = target_root / entry["relative"]
            if entry["strategy"] == "replace":
                if destination.exists() and not source.exists():
                    continue
                if source.exists() and not destination.exists():
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(source, destination)
                    continue
                raise RecoveryUnavailable(
                    f"ambiguous same-volume state: {entry['relative']}"
                )
            if not destination.exists():
                if not source.exists():
                    raise RecoveryUnavailable(
                        f"missing cross-root data: {entry['relative']}"
                    )
                destination.parent.mkdir(parents=True, exist_ok=True)
                self._copy_and_verify(source, destination, entry["sha256"])
            if self._hash(destination) != entry["sha256"]:
                raise RecoveryUnavailable(f"hash mismatch: {entry['relative']}")
            if source.exists():
                source.unlink()

    def _copy_and_verify(self, source, destination, expected_hash):
        temporary = destination.with_name(destination.name + ".recovery.tmp")
        try:
            with source.open("rb") as input_file, temporary.open("xb") as output_file:
                shutil.copyfileobj(input_file, output_file)
                output_file.flush()
                os.fsync(output_file.fileno())
            if self._hash(temporary) != expected_hash:
                raise OSError(f"copy hash mismatch: {source.name}")
            os.replace(temporary, destination)
        except OSError:
            if temporary.exists():
                temporary.unlink()
            raise

    def _read_record(self):
        try:
            record = json.loads(self.marker_path.read_text(encoding="utf-8"))
            if record["version"] != 1 or not isinstance(record["entries"], list):
                raise KeyError
            directories = record.get("dirs", [])
            if not isinstance(directories, list) or any(
                not isinstance(entry, dict)
                or not is_safe_dir(entry.get("relative"))
                or not entry["relative"]
                or type(entry.get("created")) is not bool
                for entry in directories
            ):
                raise KeyError
            return record
        except (json.JSONDecodeError, KeyError, OSError, TypeError) as error:
            raise RecoveryUnavailable("invalid recovery marker") from error

    def _write_record(self):
        record = self._require_record()
        source_root, target_root = self._roots(record)
        markers = (
            self.marker_path,
            source_root / _MARKER_NAME,
            target_root / _MARKER_NAME,
        )
        for marker in markers:
            atomic_json_write(marker, record)

    def _clear_record(self):
        record = self._require_record()
        source_root, target_root = self._roots(record)
        markers = (
            self.marker_path,
            source_root / _MARKER_NAME,
            target_root / _MARKER_NAME,
        )
        for marker in markers:
            if marker.exists():
                marker.unlink()
        self._record = None

    def _roots(self, record):
        try:
            source_root = Path(record["source_root"]).resolve()
            target_root = Path(record["target_root"]).resolve()
            if not source_root.is_absolute() or not target_root.is_absolute():
                raise ValueError
            return source_root, target_root
        except (KeyError, TypeError, ValueError) as error:
            raise RecoveryUnavailable("invalid recovery roots") from error

    def _ensure_roots_available(self, source_root, target_root):
        if not source_root.exists() or not target_root.exists():
            raise RecoveryUnavailable("cache root unavailable")

    def _require_record(self):
        if self._record is None:
            raise RecoveryUnavailable("recovery transaction not started")
        return self._record

    @staticmethod
    def _hash(path):
        digest = hashlib.sha256()
        with path.open("rb") as input_file:
            for chunk in iter(lambda: input_file.read(65536), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _same_volume(source, destination):
        # 制定计划不创建目录，避免尚未记账的副作用影响回滚归属。
        parent = destination.parent
        while not parent.exists():
            parent = parent.parent
        return os.stat(source.parent).st_dev == os.stat(parent).st_dev

    @staticmethod
    def _lock_file(handle):
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    @staticmethod
    def _unlock_file(handle):
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
