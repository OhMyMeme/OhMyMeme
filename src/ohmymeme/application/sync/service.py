"""同步用例准入、运行上下文与资源排空。"""

import logging
import uuid
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass

from ohmymeme.application.library.errors import (
    RemoteMutationBarrierError,
    RemoteMutationBusyError,
    RemoteMutationClosedError,
    RemoteMutationConflictError,
    RemoteMutationInvalidWorkerCountError,
    RemoteMutationReentrantError,
    RemoteMutationWorkerError,
)
from ohmymeme.application.operations.contracts import (
    OperationBusyError,
    OperationClosedError,
    ResourceKind,
)
from ohmymeme.domain.manifest import INDEX_FILENAME, ManifestService
from ohmymeme.ports.pull_commit import PullCommitPort

from . import plan, pull, push, transfer
from .backends import ObjectStoreBackend, SyncError, connection, get_backend
from .cancellation import CancellationToken
from .status import SyncStatus

logger = logging.getLogger(__name__)
OPERATION_TIMEOUT = 2400


@dataclass(frozen=True, slots=True)
class _SyncRuntime:
    config: object
    database: object
    build_manifest: object
    write_manifest: object
    coordinator: object
    lease: object
    status: object
    backend_factory: object
    operation: object
    token: object
    load_manifest: object
    pull_commit: PullCommitPort
    locate_file: object


_SYNC_RUNTIME = ContextVar("ohmymeme_sync_runtime", default=None)


class SyncService:
    """以实例状态编排对象存储同步。"""

    def __init__(
        self,
        config,
        database,
        build_manifest,
        write_manifest,
        coordinator,
        pull_commit: PullCommitPort,
        locate_file,
    ):
        # 图库、配置和进度全部由当前 Container 显式注入。
        self._config = config
        self._database = database
        self._build_manifest = build_manifest
        self._write_manifest = write_manifest
        self._coordinator = coordinator
        if pull_commit is None:
            raise ValueError("pull_commit_port_required")
        self._pull_commit = pull_commit
        if not callable(locate_file):
            raise ValueError("locate_file_required")
        self._locate_file = locate_file
        self._extensions = None
        self._events = None
        self._status = SyncStatus()

    def bind_events(self, events):
        # 事件存储必须使用同一图库数据库。
        if events is not None and events.database is not self._database:
            raise ValueError("event_store_database_mismatch")
        self._events = events

    def bind_extensions(self, host):
        # 网络连接由当前扩展宿主持有，不扫描全局 provider。
        self._extensions = host

    def _sync_operation(self, kind, callback, mutate=False, commit=None):
        # 取消后仍等操作线程和 owner 退出，不提前释放写租约。
        host = self._extensions
        if host is None:
            raise SyncError("对象存储服务未绑定")
        if self._config.get("sync_connection") is None:
            host.resolve_connection()
        reference = connection(self._config)
        key = "plugin:%s:sync.%s:%s" % (reference["plugin_id"], kind, uuid.uuid4())
        results, failures, cancelled = [], [], []
        caller = copy_context()

        def execute(operation):
            # owner 的关闭发生在 mutation lease 释放之前。
            try:
                with ExitStack() as resources:
                    resources.enter_context(operation.lease(ResourceKind.CONFIG))
                    resources.enter_context(operation.lease(ResourceKind.DATABASE))
                    lease = (
                        resources.enter_context(
                            self._coordinator.mutation("sync." + kind)
                        )
                        if mutate
                        else None
                    )
                    if operation.cancel_requested:
                        raise SyncError("同步已取消")
                    try:
                        owner = host.service_owner(
                            reference["plugin_id"], reference["service_id"], operation
                        )
                    except Exception:
                        raise SyncError("对象存储服务不可用") from None
                    resources.enter_context(owner)

                    def backend_factory():
                        # 每个连接独立，整次操作共享 worker owner。
                        return ObjectStoreBackend(owner, reference["arguments"])

                    with self._bind(lease, backend_factory, operation):
                        result = callback()
                        committed = (
                            isinstance(result, dict) and result.get("committed") is True
                        )
                        if lease is not None and (
                            not operation.cancel_requested or committed
                        ):
                            if commit is None or commit(result):
                                lease.commit()
                        results.append(result)
            except BaseException as error:
                safe = (
                    error
                    if isinstance(
                        error,
                        (
                            SyncError,
                            RemoteMutationBarrierError,
                            RemoteMutationBusyError,
                            RemoteMutationClosedError,
                            RemoteMutationConflictError,
                            RemoteMutationInvalidWorkerCountError,
                            RemoteMutationReentrantError,
                            RemoteMutationWorkerError,
                        ),
                    )
                    else SyncError("同步操作失败")
                )
                failures.append(safe)
                self._status.update(
                    status="cancelled" if operation.cancel_requested else "error",
                    error=str(safe),
                )
                if not operation.cancel_requested:
                    operation.fail("同步操作失败")
            finally:
                cancelled.append(operation.cancel_requested)

        if self._events is not None and kind in ("push", "pull"):
            self._events.begin_sync(key, kind)
        try:
            host.coordinator.start(
                key, lambda operation: caller.run(execute, operation), group="sync"
            )
        except BaseException:
            if self._events is not None and kind in ("push", "pull"):
                self._events.finish_sync(key, "failed")
            raise
        while host.coordinator.wait(key, timeout=0.1).inventory.threads:
            pass
        if self._events is not None and kind in ("push", "pull"):
            committed = bool(
                results
                and isinstance(results[0], dict)
                and results[0].get("committed") is True
            )
            if cancelled and cancelled[0] and not committed:
                status = "cancelled"
            elif (
                failures
                or not results
                or (isinstance(results[0], dict) and not results[0].get("ok"))
            ):
                status = "failed"
            else:
                status = "completed"
            self._events.finish_sync(key, status)
        if failures:
            raise failures[0]
        if not results:
            raise SyncError("同步操作未完成")
        return results[0]

    def push(self, delete_remote=None):
        # 算法只消费显式上下文，不反向调用编排模块。
        return self._sync_operation(
            "push", lambda: push.push(self._context(), delete_remote), True
        )

    def pull(self, remove_local=None):
        # 下载与持久提交的取消边界由 pull 用例定义。
        return self._sync_operation(
            "pull", lambda: pull.pull(self._context(), remove_local), True
        )

    def upload_index(self):
        # 单独发布索引同样受写租约保护。
        return self._sync_operation("upload_index", _upload_index_impl, True, bool)

    def delete_all_remote(self):
        # 仅确认成功后推进代次。
        return self._sync_operation(
            "delete_all",
            _delete_all_remote_impl,
            True,
            lambda result: bool(result.get("ok")),
        )

    def cleanup_remote_orphans(self, delete=False):
        # 扫描不申请写租约，删除申请一次写租约。
        return self._sync_operation(
            "cleanup",
            lambda: _cleanup_remote_orphans_impl(delete),
            delete,
            lambda result: bool(result.get("ok")),
        )

    def download_index(self):
        # 只读索引使用有预算的独立连接。
        return self._sync_operation(
            "download_index",
            lambda: transfer.download_index(
                self._context(), self._context().token.phase(push.PLAN_TIMEOUT)
            ),
        )

    def sync_test(self):
        # 保持现有 Bridge 的结果字符串形状。
        try:
            return self._sync_operation("test", _sync_test)
        except (SyncError, OperationBusyError, OperationClosedError) as error:
            return str(error)

    def get_sync_progress(self):
        # 轮询只读取当前实例，不改变正在运行的上下文。
        return self._status.snapshot()

    def apply_remote_order(self, remote_data, lease=None):
        # 公共元数据入口可复用调用方已有的 mutation lease。
        if lease is not None:
            self._coordinator.validate_lease(lease, owner_required=False)
            plan._apply_remote_order(remote_data, self._database)
            return
        with self._coordinator.mutation("sync.apply_remote_order") as owned:
            plan._apply_remote_order(remote_data, self._database)
            owned.commit()

    def apply_remote_collections(self, remote_data, lease=None):
        # 合并分组不重复准入已持有租约的调用者。
        if lease is not None:
            self._coordinator.validate_lease(lease, owner_required=False)
            plan._apply_remote_collections(remote_data, self._database)
            return
        with self._coordinator.mutation("sync.apply_remote_collections") as owned:
            plan._apply_remote_collections(remote_data, self._database)
            owned.commit()

    def load_manifest(self):
        # 只读取本实例的数据根，不借用全局 Config。
        path = self._config.data_dir / INDEX_FILENAME
        if not path.exists():
            return {"version": 5, "memes": [], "collections": []}
        return ManifestService().parse_json(path.read_bytes()).to_data()

    def _context(self):
        # 内部上下文只在明确绑定期间有效。
        return _require_runtime()

    @contextmanager
    def _bind(self, lease, backend_factory=None, operation=None):
        # ContextVar 只传递所属实例，传输线程直接接收同一个对象。
        cancellation = CancellationToken(operation).phase(OPERATION_TIMEOUT)
        token = _SYNC_RUNTIME.set(
            _SyncRuntime(
                self._config,
                self._database,
                self._build_manifest,
                self._write_manifest,
                self._coordinator,
                lease,
                self._status,
                backend_factory,
                operation,
                cancellation,
                self.load_manifest,
                self._pull_commit,
                self._locate_file,
            )
        )
        previous = self._status.operation
        self._status.operation = operation
        try:
            yield
        finally:
            self._status.operation = previous
            _SYNC_RUNTIME.reset(token)


def _runtime():
    # 返回当前调用上下文，无未绑定回退。
    return _SYNC_RUNTIME.get()


def _require_runtime():
    # 禁止模块级调用偷偷访问全局数据库和配置。
    runtime = _runtime()
    if runtime is None:
        raise SyncError("同步运行时未绑定")
    return runtime


def _get_backend():
    # 单次辅助操作也必须有显式工厂和取消令牌。
    runtime = _require_runtime()
    runtime.token.check()
    return get_backend(runtime.config, runtime=runtime)


def _upload_index_impl():
    # 本地重建完成后才发布索引，所有退出路径关闭连接。
    ctx = _require_runtime()
    token = ctx.token.phase(push.COMMIT_TIMEOUT)
    token.check()
    ctx.build_manifest()
    backend = _get_backend()
    try:
        backend.connect()
        token.check()
        backend.ensure_remote_dir(plan._remote_root(ctx.config))
        token.check()
        return backend.upload_file(
            ctx.config.data_dir / INDEX_FILENAME,
            plan._remote_root(ctx.config).rstrip("/") + "/" + plan.REMOTE_INDEX,
        )
    finally:
        backend.close()


def _sync_test():
    # 探测返回既有字符串，不泄露配置或插件异常参数。
    backend = _get_backend()
    try:
        backend.connect()
        _require_runtime().token.check()
        backend.test_connection()
        return "ok"
    finally:
        backend.close()


def _delete_all_remote_impl():
    # 每次删除前检查预算和取消；删除失败不报告成功。
    ctx = _require_runtime()
    token = ctx.token.phase(transfer.TRANSFER_TIMEOUT)
    root = plan._remote_root(ctx.config)
    backend = _get_backend()
    try:
        backend.connect()
        remote = plan._fetch_remote_memes(backend, root, ctx.config)
        count, failed = 0, 0
        for filename in remote:
            token.check()
            try:
                if backend.delete_file(
                    root.rstrip("/") + "/" + plan.REMOTE_MEME_DIR + "/" + filename
                ):
                    count += 1
                else:
                    failed += 1
            except Exception:
                failed += 1
        token.check()
        try:
            if not backend.delete_file(root.rstrip("/") + "/" + plan.REMOTE_INDEX):
                failed += 1
        except Exception:
            failed += 1
        result = {"ok": failed == 0, "deleted": count}
        if failed:
            result["failed"] = failed
        return result
    except Exception as error:
        return {"ok": False, "error": str(error)}
    finally:
        backend.close()


def _cleanup_remote_orphans_impl(delete=False):
    # 孤儿扫描和删除共用安全的远端文件名规则。
    ctx = _require_runtime()
    token = ctx.token.phase(transfer.TRANSFER_TIMEOUT)
    root = plan._remote_root(ctx.config)
    backend = _get_backend()
    try:
        backend.connect()
        token.check()
        orphans = plan.list_remote_orphans(backend, root, ctx.config)
        removed, failed = 0, 0
        if delete:
            for filename in orphans:
                token.check()
                if backend.delete_file(
                    root.rstrip("/") + "/" + plan.REMOTE_MEME_DIR + "/" + filename
                ):
                    removed += 1
                else:
                    failed += 1
        result = {"ok": failed == 0, "orphans": orphans, "removed": removed}
        if failed:
            result["failed"] = failed
        return result
    except Exception as error:
        logger.warning("cleanup_remote_orphans failed: %s", error)
        return {"ok": False, "error": str(error)}
    finally:
        backend.close()
