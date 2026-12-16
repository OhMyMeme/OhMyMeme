# pyright: basic

"""图片导入应用服务。"""

import base64
import binascii
import json
import logging
import uuid
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from typing import Protocol

from ohmymeme.domain.imports import (
    ImportBytes,
    ImportResult,
    ValidatedImage,
)
from ohmymeme.domain.paths import is_safe_dir, is_safe_filename
from ohmymeme.ports.imports import (
    ImportFilesPort,
    ImportMetadataPort,
    ImportPath,
    ImportRequest,
)

logger = logging.getLogger(__name__)


class _MutationLease(Protocol):
    def commit(self) -> None: ...


class _MutationCoordinator(Protocol):
    def mutation(
        self, entrypoint: str, *, wait: bool = False
    ) -> AbstractContextManager[_MutationLease]: ...

    def validate_lease(self, lease: _MutationLease) -> None: ...


class ImportDecoderPort(Protocol):
    def validate(self, data: bytes, original_name: str) -> ValidatedImage | None: ...
    def is_oversized(self, data: bytes) -> bool: ...


class ImageImportService:
    """原子接收图片并同步缓存、数据库和 manifest。"""

    def __init__(
        self,
        metadata: ImportMetadataPort,
        files: ImportFilesPort,
        build_manifest: Callable[[], None],
        decoder: ImportDecoderPort,
        mutation_coordinator: _MutationCoordinator | None = None,
    ) -> None:
        self._metadata = metadata
        self._files = files
        self._build_manifest = build_manifest
        self._decoder = decoder
        if mutation_coordinator is None:
            raise ValueError("write_gate_required")
        self._mutation_coordinator = mutation_coordinator

    def import_path(self, request: ImportPath) -> ImportResult:
        return self.import_batch((request,))

    def import_bytes(self, request: ImportBytes) -> ImportResult:
        return self.import_batch((request,))

    def register_existing_path(self, request: ImportPath, lease=None) -> ImportResult:
        if lease is not None:
            self._mutation_coordinator.validate_lease(lease)
            return self._register_existing_path_locked(request)
        with self._mutation_coordinator.mutation("library.import.scan") as lease:
            result = self._register_existing_path_locked(request)
            if result.imported_ids or result.quarantined:
                lease.commit()
            return result

    def _register_existing_path_locked(self, request: ImportPath) -> ImportResult:
        # 扫描只移出可确认的重复或超限图片，用户从图库外导入的源文件不参与。
        data = self._files.read_path(request.path)
        if data is None:
            return ImportResult((), 1)
        validated = self._decoder.validate(data, request.original_name)
        if validated is None:
            if self._decoder.is_oversized(data) and self._files.quarantine(
                request.path, data, "oversized"
            ):
                return ImportResult((), 1, "oversized")
            return ImportResult((), 1)
        existing = self._metadata.get_by_hash(validated.file_hash)
        if existing is not None:
            if self._files.quarantine(request.path, data, "duplicates", existing):
                return ImportResult((), 0, "duplicates")
            return ImportResult((), 0)
        rel_path = self._files.relative_dir(request.path)
        result = self._import_batch_locked((), rel_path=rel_path, scanned=validated)
        if result.imported_ids:
            self._files.remove_source(
                request.path,
                f"{validated.file_hash[:16]}{validated.extension}",
                rel_path,
            )
        return result

    def import_batch(
        self,
        requests: Sequence[ImportRequest],
        cancelled: Callable[[], bool] | None = None,
        lease=None,
    ) -> ImportResult:
        if lease is not None:
            self._mutation_coordinator.validate_lease(lease)
            return self._import_batch_locked(requests, cancelled)
        with self._mutation_coordinator.mutation("library.import") as lease:
            result = self._import_batch_locked(requests, cancelled)
            if result.imported_ids:
                lease.commit()
            return result

    def _import_batch_locked(
        self,
        requests: Sequence[ImportRequest],
        cancelled: Callable[[], bool] | None = None,
        rel_path: str = "",
        scanned: ValidatedImage | None = None,
    ) -> ImportResult:
        rejected = 0
        manifest_snapshot = self._files.manifest_snapshot()
        validated_requests = [scanned] if scanned is not None else []
        seen_hashes = set()
        for request in requests:
            validated = self._validate(request)
            if validated is None:
                rejected += 1
                continue
            if (
                validated.file_hash not in seen_hashes
                and self._metadata.get_by_hash(validated.file_hash) is None
            ):
                validated_requests.append(validated)
                seen_hashes.add(validated.file_hash)
        if cancelled is not None and cancelled():
            return ImportResult((), rejected)
        if not validated_requests:
            return ImportResult((), rejected)
        recipients = None
        if self._metadata.has_events:
            recipients = self._metadata.recipients()
        record = self._new_journal(validated_requests, manifest_snapshot, rel_path)
        if self._metadata.has_events:
            record["operation_id"] = str(uuid.uuid4())
        self._write_import_journal(record)
        record["phase"] = "staged"
        self._write_import_journal(record)
        imported_ids = []
        try:
            record["phase"] = "files_committing"
            self._write_import_journal(record)
            for entry, validated in zip(record["entries"], validated_requests):
                created = self._files.commit_bytes(
                    validated.data, validated.extension, rel_path
                )
                entry["created"] = created
                entry["state"] = "replaced" if created else "preserved"
                self._write_import_journal(record)
            record["phase"] = "files_committed"
            self._write_import_journal(record)
            record["phase"] = "metadata_committing"
            self._write_import_journal(record)

            def values(entry, validated):
                # 已落盘的文件与识别结果一起记录，供后续重扫复核。
                version = (
                    self._files.file_version(entry["filename"], rel_path)
                    if validated.is_animated is not None
                    else None
                )
                return dict(
                    filename=entry["filename"],
                    file_hash=validated.file_hash,
                    width=validated.width,
                    height=validated.height,
                    file_size=len(validated.data),
                    mime_type=f"image/{validated.extension[1:]}",
                    original_name=validated.original_name,
                    from_stego=validated.from_stego,
                    rel_path=rel_path,
                    is_animated=validated.is_animated if version is not None else None,
                    animation_file_version=version,
                )

            if not self._metadata.has_events:
                for entry, validated in zip(record["entries"], validated_requests):
                    meme_id = self._metadata.insert_one(values(entry, validated))
                    entry["meme_id"] = meme_id
                    imported_ids.append(meme_id)
                    self._write_import_journal(record)
            else:
                imported_ids = self._metadata.insert_with_events(
                    [
                        values(entry, image)
                        for entry, image in zip(record["entries"], validated_requests)
                    ],
                    record["operation_id"],
                    rejected,
                    recipients,
                )
                for entry, meme_id in zip(record["entries"], imported_ids):
                    entry["meme_id"] = meme_id
            record["phase"] = "db_committed"
            self._write_import_journal(record)
            record["phase"] = "manifest_committing"
            self._write_import_journal(record)
            self._build_manifest()
            record["phase"] = "manifest_committed"
            self._write_import_journal(record)
        except (OSError, RuntimeError) as error:
            record["phase"] = "rollback"
            try:
                self._write_import_journal(record)
            except OSError:
                logger.exception("无法记录导入回滚，保留现有恢复现场")
                raise error
            self._finish_event_record(record, False)
            cleanup_failures = self._rollback_record(record)
            self._restore_manifest(manifest_snapshot, cleanup_failures)
            if not cleanup_failures:
                self._clear_import_journal()
            raise
        self._finish_event_record(record, True)
        self._clear_import_journal()
        return ImportResult(tuple(imported_ids), rejected)

    def _new_journal(
        self,
        validated_requests: Sequence[ValidatedImage],
        manifest_snapshot: bytes | None,
        rel_path: str = "",
    ) -> dict:
        entries = []
        for validated in validated_requests:
            filename = f"{validated.file_hash[:16]}{validated.extension}"
            entries.append(
                {
                    "created": False,
                    "file_hash": validated.file_hash,
                    "filename": filename,
                    "had_target": self._files.target_exists(filename, rel_path),
                    "meme_id": None,
                    "rel_path": rel_path,
                    "state": "pending",
                }
            )
        return {
            "cache_dir": self._files.cache_root,
            "data_dir": self._files.data_root,
            "entries": entries,
            "manifest_snapshot": (
                None
                if manifest_snapshot is None
                else base64.b64encode(manifest_snapshot).decode("ascii")
            ),
            "phase": "staging",
            "version": 2,
        }

    def _validate(self, request: ImportRequest) -> ValidatedImage | None:
        match request:
            case ImportBytes(data=data, original_name=original_name):
                return self._decoder.validate(data, original_name)
            case ImportPath():
                return self._validate_path(request)

    def _validate_path(self, request: ImportPath) -> ValidatedImage | None:
        data = self._files.read_path(request.path)
        if data is None:
            return None
        return self._decoder.validate(data, request.original_name)

    def _restore_manifest(self, snapshot: bytes | None, failures: list[str]) -> None:
        try:
            self._files.restore_manifest(snapshot, cleanup=False)
        except OSError as error:
            failures.append(f"manifest_restore:{error}")

    def recover(self) -> bool:
        """在暴露媒体消费者前回滚未完成的导入事务。"""
        with self._mutation_coordinator.mutation("library.import.recover") as lease:
            result = self._recover_locked()
            if result:
                lease.commit()
            return result

    def _recover_locked(self) -> bool:
        try:
            marker_text = self._files.read_journal()
        except OSError as error:
            raise RuntimeError("invalid_import_recovery_marker") from error
        if marker_text is None:
            return False
        try:
            record = json.loads(marker_text)
        except json.JSONDecodeError as error:
            if (
                not marker_text.startswith("manifest_restore:")
                or not marker_text[len("manifest_restore:") :].strip()
            ):
                raise RuntimeError("invalid_import_recovery_marker") from error
            self._build_manifest()
            self._files.clear_journal()
            return True
        if isinstance(record, dict) and record.get("version") == 2:
            return self._recover_journal(record)
        raise RuntimeError("invalid_import_recovery_marker")

    # receipt 是 metadata_committing 崩溃窗口中唯一的提交判据。
    def _event_receipt_exists(self, record):
        operation_id = record.get("operation_id")
        if operation_id is None:
            return False
        return self._metadata.receipt_exists(operation_id)

    # 在恢复和正常路径共用同一持久状态转换，重复执行安全。
    def _finish_event_record(self, record, committed):
        operation_id = record.get("operation_id")
        if operation_id is None:
            return
        self._metadata.finish(operation_id, committed)

    def _recover_journal(self, record: dict) -> bool:
        manifest_snapshot = self._validate_journal(record)
        phase = record["phase"]
        if phase == "metadata_committing" and self._event_receipt_exists(record):
            phase = "db_committed"
        if phase in {
            "db_committed",
            "manifest_committing",
            "manifest_committed",
            "cleanup_pending",
        }:
            self._build_manifest()
            self._finish_event_record(record, True)
            self._clear_import_journal()
            return True
        self._finish_event_record(record, False)
        failures = self._rollback_record(record)
        self._restore_manifest_or_raise(manifest_snapshot)
        if failures:
            raise RuntimeError("import_recovery_failed")
        self._clear_import_journal()
        return True

    def _validate_journal(self, record: dict) -> bytes | None:
        required = {
            "cache_dir",
            "data_dir",
            "entries",
            "manifest_snapshot",
            "phase",
            "version",
        }
        if not required <= set(record) <= required | {"operation_id"}:
            raise RuntimeError("invalid_import_recovery_marker")
        if "operation_id" in record:
            try:
                uuid.UUID(record["operation_id"])
            except (ValueError, TypeError, AttributeError):
                raise RuntimeError("invalid_import_recovery_marker") from None
        if type(record["version"]) is not int or record["version"] != 2:
            raise RuntimeError("invalid_import_recovery_marker")
        if record["data_dir"] != self._files.data_root:
            raise RuntimeError("invalid_import_recovery_marker")
        if record["cache_dir"] != self._files.cache_root:
            raise RuntimeError("invalid_import_recovery_marker")
        if not isinstance(record["phase"], str) or record["phase"] not in {
            "staging",
            "staged",
            "files_committing",
            "files_committed",
            "metadata_committing",
            "db_committed",
            "manifest_committing",
            "manifest_committed",
            "rollback",
            "cleanup_pending",
        }:
            raise RuntimeError("invalid_import_recovery_marker")
        if not isinstance(record["entries"], list) or not record["entries"]:
            raise RuntimeError("invalid_import_recovery_marker")
        snapshot = record["manifest_snapshot"]
        if snapshot is not None and not isinstance(snapshot, str):
            raise RuntimeError("invalid_import_recovery_marker")
        for entry in record["entries"]:
            required = {
                "created",
                "file_hash",
                "filename",
                "had_target",
                "meme_id",
                "state",
            }
            allowed = required | {"rel_path"}
            if not isinstance(entry, dict) or not required <= set(entry) <= allowed:
                raise RuntimeError("invalid_import_recovery_marker")
            if not is_safe_dir(entry.get("rel_path", "")):
                raise RuntimeError("invalid_import_recovery_marker")
            file_hash = entry["file_hash"]
            if (
                not isinstance(file_hash, str)
                or len(file_hash) != 64
                or any(character not in "0123456789abcdef" for character in file_hash)
            ):
                raise RuntimeError("invalid_import_recovery_marker")
            filename = entry["filename"]
            if (
                not isinstance(filename, str)
                or not is_safe_filename(filename)
                or not filename.startswith(file_hash[:16])
            ):
                raise RuntimeError("invalid_import_recovery_marker")
            if (
                type(entry["created"]) is not bool
                or type(entry["had_target"]) is not bool
            ):
                raise RuntimeError("invalid_import_recovery_marker")
            if not isinstance(entry["state"], str) or entry["state"] not in {
                "pending",
                "preserved",
                "replaced",
            }:
                raise RuntimeError("invalid_import_recovery_marker")
            meme_id = entry["meme_id"]
            if meme_id is not None and (type(meme_id) is not int or meme_id < 1):
                raise RuntimeError("invalid_import_recovery_marker")
        if snapshot is None:
            return None
        try:
            return base64.b64decode(snapshot, validate=True)
        except (ValueError, binascii.Error) as error:
            raise RuntimeError("invalid_import_recovery_marker") from error

    def _rollback_record(self, record: dict) -> list[str]:
        failures = []
        for entry in reversed(record["entries"]):
            try:
                row = self._metadata.get_by_hash(entry["file_hash"])
                if row is not None:
                    self._metadata.delete_meme(row["id"])
            except (KeyError, OSError, RuntimeError) as error:
                failures.append(f"delete_meme:{entry['filename']}:{error}")
            if entry["had_target"]:
                continue
            try:
                self._files.remove_entry(entry["filename"], entry.get("rel_path", ""))
            except (OSError, RuntimeError) as error:
                failures.append(f"unlink:{entry['filename']}:{error}")
        failures.extend(self._files.cleanup_temporary())
        return failures

    def _restore_manifest_or_raise(self, snapshot: bytes | None) -> None:
        self._files.restore_manifest(snapshot, cleanup=True)

    def _write_import_journal(self, record: dict) -> None:
        self._files.write_journal(record)

    def _clear_import_journal(self) -> None:
        self._files.clear_journal()


class HostImportSink:
    """向来源提供者暴露的宿主图片导入端口。"""

    def __init__(self, service: ImageImportService) -> None:
        self._service = service

    def import_path(
        self, request: ImportPath, cancelled: Callable[[], bool] | None = None
    ) -> ImportResult:
        return self._service.import_batch((request,), cancelled)

    def import_bytes(
        self, request: ImportBytes, cancelled: Callable[[], bool] | None = None
    ) -> ImportResult:
        return self._service.import_batch((request,), cancelled)

    def import_batch(
        self,
        requests: Sequence[ImportRequest],
        cancelled: Callable[[], bool] | None = None,
    ) -> ImportResult:
        return self._service.import_batch(requests, cancelled)
