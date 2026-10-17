import copy
import tempfile
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace

from ohmymeme_plugin_sdk import validate_value


class ServiceOwner:
    # 同一宿主操作共享 worker 租约，不同后端连接仍拥有独立会话。
    def __init__(self, host, plugin_id, service_id, operation):
        self.host = host
        self.plugin_id = plugin_id
        self.service_id = service_id
        self.operation = operation
        self._cancel = threading.Event()
        self._lock = threading.RLock()
        self._sessions = set()
        self._lease = None
        self._handle = None
        self._workspace = None
        self._closed = False
        self._closing = False
        with host._lock:
            status = host.status(plugin_id)
            if not status["can_use"]:
                raise ValueError(status["reason"])
            if host._plugin_busy(plugin_id):
                raise ValueError("plugin_busy")
            spec, root, descriptor = host.descriptor(plugin_id)
            service = next(
                (item for item in descriptor["services"] if item["id"] == service_id),
                None,
            )
            if (
                service is None
                or service["protocol"] != "object-store"
                or service["version"] != 1
            ):
                raise ValueError("service_not_declared")
            host.migrate_settings(plugin_id)
            settings = host.settings.read(
                plugin_id, descriptor["settings"]["schema"], include_secrets=True
            )
            validate_value(settings, descriptor["settings"]["schema"])
            key = "plugin:%s:service:%s" % (plugin_id, uuid.uuid4())
            self.scope = SimpleNamespace(
                task_id=key,
                plugin_id=plugin_id,
                action_id=service_id,
                package_dir=root,
                descriptor=descriptor,
                action={"uses": service["uses"]},
                service=service,
                generation=host._generations.get(plugin_id, 0),
                revision=spec["active"],
                workspace=None,
                operation=operation,
                active=True,
                accepting_callbacks=True,
                callbacks=0,
                cancel_requested=lambda: self._cancel.is_set()
                or operation.cancel_requested,
                settings=settings,
            )
            host._service_owners[key] = self
        try:
            staging = Path(host.config.data_dir) / "plugin-workspaces"
            staging.mkdir(parents=True, exist_ok=True)
            self._workspace = tempfile.TemporaryDirectory(
                prefix="service-", dir=staging
            )
            operation.register_temp(self._workspace.cleanup)
            self.scope.workspace = Path(self._workspace.name)
            if self.scope.cancel_requested():
                raise RuntimeError("service_cancelled")

            def register(lease):
                # 握手前纳入调用方资源清单，关闭时不能遗留后台进程。
                self._lease = lease
                operation.register_process(lease)
                operation.register_temp(lease.release)

            self._handle = host.executor.start(
                plugin_id,
                root,
                descriptor,
                self.scope.generation,
                register_process=register,
            )
            host._healthy.add((plugin_id, self.scope.revision))
        except BaseException as error:
            if self._handle is None and not self.scope.cancel_requested():
                host._failures[(plugin_id, self.scope.revision)] = type(error).__name__
            self.close()
            raise

    # 多连接只共享解释器，不共享远端连接实例或配置对象。
    def open(self, arguments=None):
        with self._lock:
            if self._closed or self._closing or self.scope.cancel_requested():
                raise RuntimeError("service_owner_closed")
            arguments = validate_value(
                copy.deepcopy(arguments if arguments is not None else {}),
                self.scope.service["open_schema"],
            )
            result = self._handle.call(
                "service.open",
                {
                    "service": self.service_id,
                    "owner_task_id": self.scope.task_id,
                    "workspace": str(self.scope.workspace),
                    "settings": self.scope.settings,
                    "arguments": arguments,
                },
                timeout=30,
            )
            if not isinstance(result, dict) or not isinstance(
                result.get("handle"), str
            ):
                raise ValueError("invalid_service_handle")
            session = ServiceSession(self, result["handle"])
            self._sessions.add(session)
            return session

    # 变更先请求停止；是否排空仍由真实操作和会话退出决定。
    def cancel(self):
        self._cancel.set()
        if self._handle is not None:
            try:
                self._handle.call(
                    "task.cancel", {"task_id": self.scope.task_id}, timeout=5
                )
            except (OSError, RuntimeError):
                pass

    # 回收失败时保留 owner 供上层报告忙碌，不提前解开版本变更门禁。
    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closing = True
            sessions = tuple(self._sessions)
        self.scope.accepting_callbacks = False
        error = None
        try:
            for session in sessions:
                try:
                    session.close()
                except (OSError, RuntimeError) as failure:
                    error = failure
        finally:
            if self._lease is not None:
                self._lease.release()
            with self.host._changed:
                while self.scope.callbacks:
                    self.host._changed.wait()
                if self._workspace is not None:
                    self._workspace.cleanup()
                self.scope.settings = None
                self.scope.active = False
                self.host._service_owners.pop(self.scope.task_id, None)
                self.host._changed.notify_all()
            with self._lock:
                self._closed = True
        if error is not None:
            raise RuntimeError("service_close_failed") from None

    def __enter__(self):
        # owner 生命周期由实际调用操作包围。
        return self

    def __exit__(self, *_args):
        # 不因调用方异常跳过网络连接和进程资源回收。
        self.close()


class ServiceSession:
    # 句柄始终绑定 owner，不允许请求任意另一插件会话。
    def __init__(self, owner, handle):
        self.owner = owner
        self.handle = handle
        self._closed = False
        self._lock = threading.Lock()

    @property
    def workspace(self):
        return self.owner.scope.workspace

    def call(self, method, arguments=None, timeout=60):
        # 同一连接串行，不同会话可由宿主传输线程池并行驱动。
        with self._lock:
            if self._closed or self.owner.scope.cancel_requested():
                raise RuntimeError("service_closed")
            return self.owner._handle.call(
                "service.call",
                {
                    "handle": self.handle,
                    "method": method,
                    "arguments": arguments if arguments is not None else {},
                },
                timeout=timeout,
            )

    def close(self):
        # 关闭成功前保留记录；失败仍由 owner 的树级租约兜底回收。
        with self._lock:
            if self._closed:
                return
            try:
                self.owner._handle.call(
                    "service.close", {"handle": self.handle}, timeout=10
                )
            except RuntimeError as error:
                # SDK 在失败/取消后可能已经排空此已登记会话；不能再掩盖原错误。
                if getattr(error, "code", None) != "service_handle_unknown":
                    raise
            self._closed = True
        with self.owner._lock:
            self.owner._sessions.discard(self)
