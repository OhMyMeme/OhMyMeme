import copy
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PureWindowsPath

from .contracts import TaskCancelled
from .rpc import RpcError
from .validation import apply_defaults, validate_json, validate_value

_METHOD_FIELDS = {
    "connect": (),
    "test_connection": (),
    "clear_directory_cache": (),
    "upload_file": ("path", "key"),
    "download_file": ("key", "path"),
    "list_files": ("prefix",),
    "ensure_remote_dir": ("prefix",),
    "file_exists": ("key",),
    "delete_file": ("key",),
}


def arguments(value, required, optional=()):
    # 拒绝额外身份、工作区和任意方法参数。
    if (
        type(value) is not dict
        or not set(required) <= value.keys()
        or not value.keys() <= set(required) | set(optional)
    ):
        raise RpcError("invalid_service_arguments", "invalid service arguments")
    try:
        validate_json(value)
    except ValueError:
        raise RpcError("invalid_service_arguments", "expected JSON arguments") from None


def workspace(value):
    # 工作区由宿主作用域指定，不由后续方法参数改写。
    try:
        if not isinstance(value, str) or not value or not Path(value).is_absolute():
            raise ValueError()
        root = Path(value).resolve(strict=True)
        if not root.is_dir():
            raise ValueError()
        return root
    except (ValueError, OSError, RuntimeError):
        raise RpcError("path_invalid", "invalid service workspace") from None


def local_path(root, value, download=False):
    # 逐段创建下载目录，拒绝路径逃逸、符号链接和 Windows junction。
    if (
        not isinstance(value, str)
        or not value
        or "\\" in value
        or ":" in value
        or any(ord(character) < 32 for character in value)
        or any(part in ("", ".", "..") for part in value.split("/"))
        or any(
            PureWindowsPath(part).is_reserved() or part != part.rstrip(" .")
            for part in value.split("/")
        )
    ):
        raise RpcError("path_invalid", "expected workspace relative file")
    current = root
    parts = value.split("/")
    try:
        if root.resolve(strict=True) != root or not root.is_dir():
            raise ValueError()
        for index, part in enumerate(parts):
            current = current / part
            if current.is_symlink() or current.is_junction():
                raise ValueError()
            last = index == len(parts) - 1
            if not last and download:
                current.mkdir(exist_ok=True)
            if current.exists():
                resolved = current.resolve(strict=True)
                if not resolved.is_relative_to(root):
                    raise ValueError()
                if not (current.is_file() if last else current.is_dir()):
                    raise ValueError()
                current = resolved
            elif not (last and download):
                raise ValueError()
        if not current.is_relative_to(root):
            raise ValueError()
        return current
    except (ValueError, OSError, RuntimeError):
        raise RpcError("path_invalid", "invalid workspace file") from None


def dispatch(instance, method, values):
    # 固定 object-store v1 形状逐个显式调用，不进行任意 getattr。
    if method == "connect":
        return instance.connect()
    if method == "test_connection":
        return instance.test_connection()
    if method == "clear_directory_cache":
        return instance.clear_directory_cache()
    if method == "upload_file":
        return instance.upload_file(values["path"], values["key"])
    if method == "download_file":
        return instance.download_file(values["key"], values["path"])
    if method == "list_files":
        return instance.list_files(values["prefix"])
    if method == "ensure_remote_dir":
        return instance.ensure_remote_dir(values["prefix"])
    if method == "file_exists":
        return instance.file_exists(values["key"])
    if method == "delete_file":
        return instance.delete_file(values["key"])
    raise RpcError("service_method_unknown", "unknown object-store method")


class _Session:
    # 工厂执行、调用和关闭都持同一会话锁，owner 取消事件不等待此锁。
    def __init__(self, owner, context, event):
        self.handle = uuid.uuid4().hex
        self.owner = owner
        self.context = context
        self.event = event
        self.lock = threading.Lock()
        self.instance = None
        self.closing = False
        self.cleanup_pending = False


class ObjectStoreSessions:
    # 仅管理公共会话资源；不识别 provider、配置字段或远端路径布局。
    def __init__(self, context_factory, lock, changed, admit):
        self._context_factory = context_factory
        self._lock = lock
        self._changed = changed
        self._admit = admit
        self._sessions = {}
        self._cancelled = set()
        self._stopping = False
        self._defer_cleanup = False
        self._cleaners = ThreadPoolExecutor(4, thread_name_prefix="object-store-close")

    @property
    def idle(self):
        # 未返回的工厂和关闭失败的实例同样属于未排空资源。
        with self._lock:
            return not self._sessions

    def require_scope(self, owner, root):
        # 同 owner 多连接只允许使用同一个工作区；跨 owner 并发明确拒绝。
        with self._lock:
            if owner in self._cancelled:
                raise RpcError("task_cancelled", "service owner cancelled")
            for entry in self._sessions.values():
                if entry.owner != owner:
                    raise RpcError("owner_busy", "worker has another service owner")
                if entry.context.workspace != root:
                    raise RpcError("owner_scope_mismatch", "owner workspace changed")

    def open(self, params, descriptor, registrar):
        # 校验声明和配置后保留会话，再执行可能阻塞的工厂。
        arguments(
            params, ("service", "owner_task_id", "workspace", "settings", "arguments")
        )
        owner = params["owner_task_id"]
        if not isinstance(owner, str) or not owner:
            raise RpcError("invalid_service_arguments", "invalid owner task id")
        spec = next(
            (
                row
                for row in descriptor.get("services", [])
                if row["id"] == params["service"]
            ),
            None,
        )
        if spec is None:
            raise RpcError("service_unknown", "undeclared service")
        if spec["protocol"] != "object-store" or spec["version"] != 1:
            raise RpcError(
                "service_protocol_unsupported", "unsupported service protocol"
            )
        schema = descriptor.get("settings", {}).get(
            "schema",
            {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        )
        try:
            if type(params["settings"]) is not dict:
                raise ValueError()
            settings = apply_defaults(schema, params["settings"])
            validate_value(params["arguments"], spec["open_schema"])
        except ValueError:
            raise RpcError(
                "invalid_service_arguments", "invalid service input"
            ) from None
        root = workspace(params["workspace"])
        event = threading.Event()
        context = self._context_factory(
            owner,
            event,
            spec["uses"],
            {
                "workspace": str(root),
                "settings": settings,
            },
        )
        entry = _Session(owner, context, event)
        with entry.lock:
            with self._lock:
                if self._stopping:
                    raise RpcError("invalid_state", "worker is stopping")
                self._admit(owner, root)
                self.require_scope(owner, root)
                self._sessions[entry.handle] = entry
                self._changed()
            try:
                entry.instance = registrar.open_service(
                    spec["id"], context, copy.deepcopy(params["arguments"])
                )
                if entry.instance is None:
                    raise ValueError("factory returned no service")
                context.check_cancelled()
            except BaseException as error:
                self.cancel_owner(owner)
                if entry.instance is None:
                    self._remove(entry)
                elif not self._defer_cleanup:
                    self._close_locked(entry)
                if isinstance(error, TaskCancelled):
                    raise RpcError(
                        "task_cancelled", "service owner cancelled"
                    ) from None
                raise RpcError(
                    "service_open_failed", "service factory failed"
                ) from None
        return {"handle": entry.handle}

    def _entry(self, handle):
        # opaque handle 只定位本 worker 已登记的资源。
        with self._lock:
            entry = self._sessions.get(handle) if isinstance(handle, str) else None
            if entry is None:
                raise RpcError("service_handle_unknown", "unknown service handle")
            return entry

    def call(self, params):
        # 不在全局锁内执行网络方法，不同连接可并行，同连接始终串行。
        arguments(params, ("handle", "method"), ("arguments",))
        entry = self._entry(params["handle"])
        method = params["method"]
        if not isinstance(method, str) or method not in _METHOD_FIELDS:
            raise RpcError("service_method_unknown", "unknown object-store method")
        values = params.get("arguments", {})
        arguments(values, _METHOD_FIELDS[method])
        if any(not isinstance(value, str) for value in values.values()):
            raise RpcError("invalid_service_arguments", "expected string arguments")
        with entry.lock:
            if self._entry(entry.handle) is not entry:
                raise RpcError("service_handle_unknown", "unknown service handle")
            if entry.event.is_set() or entry.closing:
                if not entry.closing:
                    self.cancel_owner(entry.owner)
                raise RpcError("task_cancelled", "service owner cancelled")
            values = dict(values)
            if method in ("upload_file", "download_file"):
                values["path"] = local_path(
                    entry.context.workspace, values["path"], method == "download_file"
                )
            try:
                entry.context.check_cancelled()
                result = dispatch(entry.instance, method, values)
                validate_json(result)
                entry.context.check_cancelled()
                return copy.deepcopy(result)
            except TaskCancelled:
                if not entry.closing:
                    self.cancel_owner(entry.owner)
                raise RpcError("task_cancelled", "service owner cancelled") from None
            except BaseException:
                self.cancel_owner(entry.owner)
                raise RpcError(
                    "service_call_failed", "object-store call failed"
                ) from None

    def _remove(self, entry):
        # 仅已无实例或真实 close 成功的会话才能从库存删除。
        with self._lock:
            self._sessions.pop(entry.handle, None)
            self._changed()

    def _close_locked(self, entry):
        # 调用方持会话锁；失败保留实例和 handle，允许再次关闭或整树回收。
        with self._lock:
            if self._sessions.get(entry.handle) is not entry:
                return
            entry.closing = True
            entry.event.set()
        try:
            if entry.instance is not None:
                entry.instance.close()
        except BaseException:
            raise RpcError(
                "service_close_failed", "object-store close failed"
            ) from None
        entry.instance = None
        self._remove(entry)

    def close(self, params):
        # 显式关闭只关闭本连接，不取消同 owner 的其他正常连接。
        arguments(params, ("handle",))
        entry = self._entry(params["handle"])
        with self._lock:
            entry.closing = True
            entry.event.set()
        with entry.lock:
            self._close_locked(entry)
        return {"ok": True}

    def _background_close(self, entry):
        # 后台等待活动调用退出；关闭失败不丢弃资源所有权。
        try:
            with entry.lock:
                self._close_locked(entry)
        except RpcError:
            pass
        finally:
            with self._lock:
                entry.cleanup_pending = False

    def cancel_owner(self, owner, remember=False):
        # 取消立即通知所有 context，但不伪造网络调用和连接已经退出。
        with self._lock:
            entries = [row for row in self._sessions.values() if row.owner == owner]
            if entries or remember:
                self._cancelled.add(owner)
            for entry in entries:
                entry.event.set()
                if not self._defer_cleanup and not entry.cleanup_pending:
                    entry.cleanup_pending = True
                    self._cleaners.submit(self._background_close, entry)
            return bool(entries)

    def shutdown(self, cleanup=True):
        # 回复 shutdown 前只设置取消并排队清理，不占住控制线程等待网络。
        with self._lock:
            self._stopping = True
            self._defer_cleanup = not cleanup
            for owner in {row.owner for row in self._sessions.values()}:
                self.cancel_owner(owner)

    def finish(self):
        # worker 已排空实例后才等待回收线程退出。
        self._cleaners.shutdown(wait=True)
