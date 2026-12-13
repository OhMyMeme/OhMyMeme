"""同步用例准入、运行上下文与资源排空。"""

import json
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
from ohmymeme.domain.sync_targets import sync_policy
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
    scope_key: bytes
    target: object
    target_label: str
    begin_write: object
    policy: object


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
        self._scope_key = uuid.uuid4().bytes

    def bind_events(self, events):
        # 事件存储必须使用同一图库数据库。
        if events is not None and events.database is not self._database:
            raise ValueError("event_store_database_mismatch")
        self._events = events

    def bind_extensions(self, host):
        # 网络连接由当前扩展宿主持有，不扫描全局 provider。
        self._extensions = host

    def _sync_operation(
        self,
        kind,
        callback,
        mutate=False,
        commit=None,
        scoped=False,
        *,
        target=None,
        migrate=True,
    ):
        # 取消后仍等操作线程和 owner 退出，不提前释放写租约。
        host = self._extensions
        if host is None:
            raise SyncError("对象存储服务未绑定")
        migrate = migrate and not scoped and target is None
        if migrate and self._config.get("sync_connection") is None:
            host.resolve_connection()
        reference = connection(self._config, target, host)
        reference_digest = plan.scope_digest(self._scope_key, reference)
        key = "plugin:%s:sync.%s:%s" % (reference["plugin_id"], kind, uuid.uuid4())
        results, failures, cancelled = [], [], []
        caller = copy_context()
        is_transfer = kind in ("push", "pull")
        event_started = False

        def begin_write():
            # 过期预览不登记持久化回执。
            nonlocal event_started
            if is_transfer and self._events is not None:
                self._events.begin_sync(key, kind)
                event_started = True

        def execute(operation):
            # owner 的关闭发生在 mutation lease 释放之前。
            try:
                if is_transfer:
                    self._status.reset("upload" if kind == "push" else "download", 0, 0)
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
                            reference["plugin_id"],
                            reference["service_id"],
                            operation,
                            **({} if migrate else {"migrate": False}),
                        )
                    except Exception:
                        raise SyncError("对象存储服务不可用") from None
                    resources.enter_context(owner)
                    try:
                        current = connection(self._config, target, host)
                    except (SyncError, ValueError):
                        raise SyncError(
                            "对象存储连接已变化，请重新预览或扫描"
                        ) from None
                    if reference_digest != plan.scope_digest(self._scope_key, current):
                        raise SyncError("对象存储连接已变化，请重新预览或扫描")
                    scope = None
                    label = ""
                    policy = None
                    direction = kind.removeprefix("preview.")
                    if target is not None and direction in ("push", "pull"):
                        selected = sync_policy(
                            self._config,
                            reference["plugin_id"],
                            reference["service_id"],
                        )
                        keys = (
                            ("sync_threads", "sync_delete_remote")
                            if direction == "push"
                            else ("sync_remove_local",)
                        )
                        policy = {key: selected[key] for key in keys}
                    if scoped:
                        scope = plan.scope_digest(
                            self._scope_key,
                            reference,
                            owner.scope.revision,
                            owner.scope.generation,
                            owner.scope.settings,
                            policy,
                        )
                        label = reference["plugin_id"] + " / " + reference["service_id"]

                    def backend_factory():
                        # 每个连接独立，整次操作共享 worker owner。
                        return ObjectStoreBackend(owner, reference["arguments"])

                    with self._bind(
                        lease,
                        backend_factory,
                        operation,
                        scope,
                        label,
                        begin_write,
                        policy,
                    ):
                        result = callback()
                        results.append(result)
                        committed = (
                            isinstance(result, dict) and result.get("committed") is True
                        )
                        if lease is not None and (
                            not operation.cancel_requested or committed
                        ):
                            if commit is None or commit(result):
                                lease.commit()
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
                if is_transfer and results and results[0].get("committed"):
                    result = results[0]
                    result.update(partial=True, errors=result.get("errors", 0) + 1)
                    result["failed_files"].append(
                        {"filename": "", "status": "error", "error": "同步资源关闭失败"}
                    )
                    self._status.update(status="error", results=result)
                elif (
                    kind == "cleanup"
                    and scoped
                    and results
                    and results[0].get("committed")
                ):
                    results[0].update(ok=False, error="清理资源关闭失败，请重新扫描")
                else:
                    failures.append(safe)
                    if is_transfer:
                        self._status.update(
                            status=(
                                "cancelled" if operation.cancel_requested else "error"
                            ),
                            error=str(safe),
                        )
                if not operation.cancel_requested:
                    operation.fail("同步操作失败")
            finally:
                cancelled.append(operation.cancel_requested)

        if not scoped:
            begin_write()
        try:
            host.coordinator.start(
                key, lambda operation: caller.run(execute, operation), group="sync"
            )
        except BaseException:
            if event_started:
                self._events.finish_sync(key, "failed")
            raise
        while host.coordinator.wait(key, timeout=0.1).inventory.threads:
            pass
        if event_started:
            result = results[0] if results and isinstance(results[0], dict) else {}
            if result.get("cancelled") or (
                cancelled[0] and not result.get("committed")
            ):
                status = "cancelled"
            elif (
                failures
                or not results
                or result.get("ok") is False
                or result.get("errors")
                or result.get("partial")
            ):
                status = "failed"
            else:
                status = "completed"
            try:
                self._events.finish_sync(key, status)
            except Exception:
                logger.exception("记录同步终态失败")
        if failures:
            if scoped and is_transfer:
                state = self._status.snapshot()
                return {
                    "outcome": "cancelled" if cancelled[0] else "failed",
                    "error": str(failures[0]),
                    "failed_files": state["failed_items"],
                    "final_manifest_committed": False,
                }
            raise failures[0]
        if not results:
            raise SyncError("同步操作未完成")
        return results[0]

    def preview(self, direction, option=None, target=None):
        # 只读预览获取当前清单及目标，不写入索引或配置。
        algorithm = push.push if direction == "push" else pull.pull
        return self._sync_operation(
            "preview." + direction,
            lambda: algorithm(self._context(), option, preview=True),
            scoped=True,
            target=target,
        )

    def push(self, delete_remote=None, approval=None, target=None):
        # 算法只消费显式上下文，不反向调用编排模块。
        if target is not None and (
            not isinstance(approval, str) or not approval.strip()
        ):
            raise SyncError("请先预览并确认同步范围")
        return self._sync_operation(
            "push",
            lambda: push.push(self._context(), delete_remote, approval=approval),
            True,
            (
                (lambda result: bool(result.get("committed")))
                if approval is not None
                else None
            ),
            scoped=approval is not None,
            target=target,
        )

    def pull(self, remove_local=None, approval=None, target=None):
        # 下载与持久提交的取消边界由 pull 用例定义。
        if target is not None and (
            not isinstance(approval, str) or not approval.strip()
        ):
            raise SyncError("请先预览并确认同步范围")
        return self._sync_operation(
            "pull",
            lambda: pull.pull(self._context(), remove_local, approval=approval),
            True,
            (
                (lambda result: bool(result.get("committed")))
                if approval is not None
                else None
            ),
            scoped=approval is not None,
            target=target,
        )

    def automatic(self):
        # 固定本轮可用目标和策略，按服务身份串行排空每个操作。
        aggregate = {"fetched": False, "synced": False, "error": "", "results": []}
        if self._extensions is None:
            return {**aggregate, "error": "对象存储服务未绑定"}
        try:
            identities = sorted(
                {
                    (row["plugin_id"], row["service_id"])
                    for row in self._extensions.object_stores()
                    if row["can_use"]
                }
            )
        except Exception:
            return {**aggregate, "error": "无法读取可用同步目标"}
        targets = []
        for plugin_id, service_id in identities:
            result = {
                "plugin_id": plugin_id,
                "service_id": service_id,
                "fetched": False,
                "synced": False,
                "error": "",
            }
            try:
                policy = sync_policy(self._config, plugin_id, service_id)
            except Exception:
                result["error"] = "同步策略无效"
                policy = None
            if (
                policy is None
                or policy["sync_auto_fetch_index"]
                or policy["sync_auto_sync"]
            ):
                targets.append((result, policy))
        allow_removal = all(policy is not None for _, policy in targets) and (
            sum(policy["sync_auto_sync"] for _, policy in targets) == 1
        )
        for result, policy in targets:
            if policy is not None:
                self._automatic_target(result, policy, allow_removal)
            aggregate["results"].append(result)
        aggregate["fetched"] = any(row["fetched"] for row in aggregate["results"])
        aggregate["synced"] = any(row["synced"] for row in aggregate["results"])
        aggregate["error"] = "\n".join(
            f'{row["plugin_id"]} / {row["service_id"]}：{row["error"]}'
            for row in aggregate["results"]
            if row["error"]
        )
        return aggregate

    def _automatic_target(self, result, policy, allow_removal):
        # 同一目标的索引检查和下载共享 owner 与设置快照。
        target = json.dumps([result["plugin_id"], result["service_id"]])
        fetch = policy["sync_auto_fetch_index"] is True
        sync = policy["sync_auto_sync"] is True
        remove = allow_removal and policy["sync_auto_remove_local"] is True

        def run():
            ctx = self._context()
            manifest = None
            if fetch:
                manifest = transfer.download_index(
                    ctx, ctx.token.phase(push.PLAN_TIMEOUT)
                )
                if manifest is None:
                    raise SyncError("无法获取远端索引")
                result["fetched"] = True
            if sync:
                return pull.pull(ctx, remove, automatic=True, remote_index=manifest)

        try:
            outcome = (
                self._sync_operation(
                    "pull" if sync else "download_index",
                    run,
                    sync,
                    commit=lambda value: bool(value.get("committed")),
                    scoped=True,
                    target=target,
                )
                or {}
            )
            result["synced"] = outcome.get("downloaded", 0) > 0
            if outcome.get("error"):
                result["error"] = outcome["error"]
            elif outcome.get("cancelled"):
                result["error"] = "同步已取消"
            elif outcome.get("errors") or outcome.get("partial"):
                failures = outcome.get("failed_files", [])
                result["error"] = failures[0]["error"] if failures else "下载未完成"
        except Exception as error:
            result["error"] = str(error)

    def upload_index(self):
        # 单独发布索引同样受写租约保护。
        return self._sync_operation("upload_index", _upload_index_impl, True, bool)

    def delete_all_remote(self, target=None):
        # 仅确认成功后推进代次。
        return self._sync_operation(
            "delete_all",
            _delete_all_remote_impl,
            True,
            lambda result: bool(result.get("ok")),
            target=target,
            migrate=False,
        )

    def cleanup_remote_orphans(self, delete=False, approval=None, target=None):
        # 扫描不申请写租约，删除申请一次写租约。
        if delete and (not isinstance(approval, str) or not approval.strip()):
            return {"ok": False, "error": "请先扫描并确认云端孤儿文件"}
        return self._sync_operation(
            "cleanup",
            lambda: _cleanup_remote_orphans_impl(delete, approval),
            delete,
            lambda result: bool(result.get("ok") or result.get("removed")),
            scoped=True,
            target=target,
        )

    def download_index(self, *, read_only=False, target=None):
        # 只读索引使用有预算的独立连接。
        return self._sync_operation(
            "download_index",
            lambda: transfer.download_index(
                self._context(), self._context().token.phase(push.PLAN_TIMEOUT)
            ),
            scoped=read_only,
            target=target,
        )

    def sync_test(self, target=None):
        # 保持现有 Bridge 的结果字符串形状。
        try:
            return self._sync_operation("test", _sync_test, target=target)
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
    def _bind(
        self,
        lease,
        backend_factory=None,
        operation=None,
        target=None,
        label="",
        begin_write=None,
        policy=None,
    ):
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
                self._scope_key,
                target,
                label,
                begin_write,
                policy,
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


def _cleanup_remote_orphans_impl(delete=False, approval=None):
    # 孤儿扫描和删除共用安全的远端文件名规则。
    ctx = _require_runtime()
    token = ctx.token.phase(transfer.TRANSFER_TIMEOUT)
    root = plan._remote_root(ctx.config)
    backend = _get_backend()
    removed = 0
    result = None
    try:
        backend.connect()
        token.check()
        orphans = plan.list_remote_orphans(backend, root, ctx.config)
        digest = plan.scope_digest(ctx.scope_key, ctx.target, "orphans", orphans)
        removed, failed = 0, 0
        if delete:
            plan.validate_scope(
                approval or "", digest, "连接或孤儿文件清单已变化，请重新扫描"
            )
            for filename in orphans:
                if token.cancelled or token.expired:
                    failed = len(orphans) - removed
                    break
                path = root.rstrip("/") + "/" + plan.REMOTE_MEME_DIR + "/" + filename
                try:
                    deleted = backend.delete_file(path)
                except Exception:
                    deleted = False
                if deleted:
                    removed += 1
                else:
                    failed += 1
        result = {"ok": failed == 0, "orphans": orphans, "removed": removed}
        if failed:
            result["failed"] = failed
        result.update(approval=digest, target=ctx.target_label, committed=removed > 0)
        return result
    except Exception as error:
        logger.warning("cleanup_remote_orphans failed: %s", error)
        return {"ok": False, "error": str(error)}
    finally:
        try:
            backend.close()
        except Exception:
            if not removed or result is None:
                raise
            result.update(ok=False, error="连接关闭失败，请重新扫描确认剩余文件")
