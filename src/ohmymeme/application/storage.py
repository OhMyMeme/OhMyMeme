import logging
from pathlib import Path

from ohmymeme.application.library.transactions import (
    RemoteMutationBusyError,
    RemoteMutationConflictError,
)

logger = logging.getLogger(__name__)


class StorageSwitch:
    """协调存储根切换与已持有资源的重新绑定。"""

    def __init__(
        self,
        config,
        assets,
        gate,
        recovery_factory,
        validate,
        rebind,
        publish,
        watcher,
        invalidate,
        refresh,
        statistics,
        deletion_pending,
    ):
        # 实际文件、恢复、监控和展示能力由装配方注入。
        self._config = config
        self._assets = assets
        self._gate = gate
        self._recovery_factory = recovery_factory
        self._validate = validate
        self._rebind = rebind
        self._publish = publish
        self._watcher = watcher
        self._invalidate = invalidate
        self._refresh = refresh
        self._statistics = statistics
        self._deletion_pending = deletion_pending

    def info(self):
        # 从注入的统计适配器读取文件数量与大小。
        cache = self._config.cache_dir
        count, total = self._statistics(cache)
        return {
            "cache_dir": str(cache),
            "data_dir": str(self._config.data_dir),
            "custom": bool(self._config.get("cache_dir", "")),
            "file_count": count,
            "total_size": total,
        }

    def apply(self, path, move_files=False):
        # watcher 必须在申请写门之前排空。
        lock = self._assets.storage_switch_lock
        if not lock.acquire(blocking=False):
            return {"ok": False, "error": "存储目录正在切换"}
        watch = None
        drained = False
        try:
            watch = self._watcher()
            if watch is not None:
                drained = watch.stop()
                if not drained:
                    return {"ok": False, "error": "目录监控任务尚未排空，请稍后重试"}
            with self._gate.mutation("storage.apply", wait=True) as lease:
                before = self._assets.cache_dir
                try:
                    return self._apply(path, move_files, lease)
                finally:
                    if self._assets.cache_dir != before:
                        lease.commit()
        except (RemoteMutationBusyError, RemoteMutationConflictError) as error:
            return {"ok": False, "error": str(error)}
        finally:
            try:
                if watch is not None and drained:
                    try:
                        watch.rebind(self._assets.cache_dir)
                        watch.start()
                    except Exception as error:
                        logger.warning("存储切换后目录监控恢复失败: %s", error)
            finally:
                lock.release()

    def _apply(self, path, move_files, lease):
        # 已提交配置必须前滚共享根；失败时保留恢复现场。
        old = self._config.cache_dir
        valid, error = self._validate(
            path, str(old), (self._config.data_dir, self._config.thumbnail_dir)
        )
        if not valid:
            return {"ok": False, "error": error}
        new = Path(path).resolve()
        previous = self._config.get("cache_dir", "")
        dirty = self._config._dirty
        committed = False

        def commit_config():
            # 配置持久化失败时恢复内存状态。
            nonlocal committed
            self._config.set("cache_dir", str(new))
            try:
                self._config.save()
            except OSError:
                self._config._data["cache_dir"] = previous
                self._config._dirty = dirty
                raise
            committed = True

        def publish():
            # 发布 manifest 之前重新绑定共享资源。
            self._rebind(lease)
            self._publish()

        try:
            self._gate.validate_lease(lease)
            recovery = self._recovery_factory(self._config.data_dir, old)
            if (
                recovery.marker_path.exists()
                or self._assets.recovery_marker_path.exists()
                or self._deletion_pending()
            ):
                return {"ok": False, "error": "存在未完成的存储恢复，请重启恢复后重试"}
            try:
                moved = recovery.migrate(new, move_files, commit_config, publish)
            finally:
                if committed:
                    self._rebind(lease)
                    self._invalidate()
        except OSError as error:
            return {"ok": False, "error": f"迁移失败: {error}", "failed": []}
        self._invalidate()
        self._refresh()
        return {"ok": True, "cache_dir": str(new), "moved": moved, "failed": []}
