"""备份任务准入、进度与错误协调。"""

import logging
import threading

from ohmymeme.application.operations.contracts import (
    OperationBusyError,
    OperationClosedError,
    ResourceKind,
)
from ohmymeme.domain import TaskKind
from ohmymeme.ports.backup import BackupArchivePort, InvalidBackupPackage

logger = logging.getLogger(__name__)


class BackupService:
    def __init__(
        self,
        config,
        database,
        build_manifest,
        mutations,
        operations,
        archive: BackupArchivePort,
    ):
        # 写入租约和归档能力均由调用方注入。
        self._config = config
        self._database = database
        self._build_manifest = build_manifest
        self._mutations = mutations
        self._operations = operations
        self._archive = archive
        self._lock = threading.Lock()
        self._state = {"status": "idle", "progress": 0}

    @property
    def directory(self):
        return self._archive.directory(
            self._config.get("backup_dir"), self._config.data_dir
        )

    def get_info(self):
        # 只读取备份目录列表，不创建任务。
        return {
            "ok": True,
            "directory": str(self.directory),
            "custom": bool(self._config.get("backup_dir")),
            "backups": self._archive.list(self.directory),
        }

    def set_directory(self, path):
        # 写盘失败时恢复之前的配置。
        directory = self._archive.prepare_directory(path, self._config.cache_dir)
        previous = self._config.get("backup_dir", "")
        self._config.set("backup_dir", str(directory))
        try:
            self._config.save()
        except OSError:
            self._config.set("backup_dir", previous)
            raise
        return self.get_info()

    def delete(self, name):
        # 只允许归档能力删除符合约束的文件名。
        return self._archive.delete(self.directory, name)

    def get_progress(self):
        with self._lock:
            return dict(self._state)

    def restore_listed(self, name):
        # 解析当前备份目录中的文件，再走公共恢复任务。
        try:
            path = self._archive.resolve_listed(self.directory, name)
        except ValueError as error:
            return {"ok": False, "error": str(error)}
        except FileNotFoundError:
            return {"ok": False, "error": "备份文件不存在"}
        except OSError:
            return {"ok": False, "error": "无法读取备份文件"}
        return self.start(path)

    def start(self, path=None):
        # 创建与恢复均由同一操作协调器和写门管理。
        if path and self._database.has_any_data():
            return {"ok": False, "error": "只能恢复到空库"}
        kind = TaskKind.BACKUP_RESTORE if path else TaskKind.BACKUP_CREATE
        with self._lock:
            if self._state["status"] == "running":
                return {"ok": False, "error": "备份或恢复正在进行中"}
            self._state = {"status": "running", "progress": 0}

        def run(context):
            def tick(done, total):
                if context.cancel_requested:
                    raise InterruptedError("操作已取消")
                with self._lock:
                    self._state.update(
                        progress=round(done * 100 / total), done=done, total=total
                    )
                context.update_progress(min(1, done / total))

            try:
                with (
                    context.lease(ResourceKind.DATABASE),
                    context.lease(ResourceKind.CONFIG),
                    self._mutations.mutation(kind.value) as lease,
                ):
                    if path:
                        result = self._archive.restore(
                            path,
                            self._config.data_dir,
                            self._config.cache_dir,
                            self._database,
                            tick,
                        )
                        self._build_manifest()
                        lease.commit()
                    else:
                        self._build_manifest()
                        result = self._archive.create(
                            self.directory,
                            self._config.data_dir,
                            self._config.cache_dir,
                            self._database,
                            tick,
                        )
                    with self._lock:
                        self._state.update(status="done", progress=100, result=result)
            except Exception as error:
                if isinstance(error, InterruptedError):
                    status, code, message = "cancelled", "cancelled", "操作已取消"
                elif isinstance(error, InvalidBackupPackage):
                    status, code, message = (
                        "error",
                        "invalid_package",
                        "备份包无效或已损坏",
                    )
                elif isinstance(error, OSError):
                    status, code, message = "error", "io_error", "备份文件读写失败"
                else:
                    status, code, message = (
                        "error",
                        "operation_failed",
                        "备份或恢复失败",
                    )
                if status == "error":
                    context.fail(code)
                    logger.warning("备份任务失败: %s", kind.value, exc_info=True)
                with self._lock:
                    self._state.update(status=status, error_code=code, error=message)
            finally:
                self._database.close()

        try:
            previous = self._operations.query(kind)
            snapshot = self._operations.start(kind, run)
            if previous and snapshot.task_id == previous.task_id:
                raise OperationBusyError("library")
        except (OperationBusyError, OperationClosedError) as error:
            with self._lock:
                self._state.update(status="idle", error=str(error))
            return {"ok": False, "error": "其他导入或备份正在进行中"}
        except Exception:
            logger.exception("无法启动备份任务: %s", kind.value)
            with self._lock:
                self._state.update(
                    status="error",
                    error_code="operation_failed",
                    error="无法启动备份任务",
                )
            return {"ok": False, "error": "无法启动备份任务"}
        return {"ok": True, "started": True}
