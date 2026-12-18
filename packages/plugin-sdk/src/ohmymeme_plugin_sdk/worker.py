import copy
import importlib
import importlib.abc
import importlib.machinery
import sys
import threading
from pathlib import Path
from types import MappingProxyType

from .context import PluginContext
from .contracts import TaskCancelled
from .descriptor import (
    PYTHON_ENVIRONMENT,
    host_api_matches,
    permission_for_call,
    validate_action_arguments,
    validate_action_result,
)
from .object_store import ObjectStoreSessions, workspace
from .registry import Registrar
from .rpc import RpcChannel, RpcError
from .validation import apply_defaults, validate_json, validate_value


class WorkerContext(PluginContext):
    # 给公共上下文补充本次调用的窄配置和临时工作区。
    def __init__(
        self, task_id, channel, event, uses, values, host=None, permissions=None,
    ):
        self.workspace = Path(values["workspace"]).resolve(strict=True)
        if not self.workspace.is_dir():
            raise ValueError("workspace must be a directory")
        self.settings = MappingProxyType(copy.deepcopy(values.get("settings") or {}))
        self.secrets = MappingProxyType(copy.deepcopy(values.get("secrets") or {}))
        declared = frozenset((permissions or {}).get("library", []))

        def callback(service, method, arguments, timeout=None):
            # 图库读写按方法细分；未知方法仍交宿主注册表拒绝。
            capability = permission_for_call(service, method)
            if (capability and capability.startswith("library.")
                    and capability.removeprefix("library.") not in declared):
                raise ValueError("permission_not_declared: " + capability)
            return channel.call(
                "callback.call", {"task_id": task_id, "service": service,
                                  "method": method, "arguments": arguments},
                timeout=timeout,
            )

        super().__init__(
            task_id,
            callback,
            report=lambda value: channel.notify(
                "progress", {"task_id": task_id, "value": value}
            ),
            log=lambda level, message: channel.notify("log", {
                "task_id": task_id, "level": level, "message": message}),
            cancelled=event.is_set,
            uses=uses,
            host=host,
            command=lambda command_id, arguments: channel.call(
                "command.invoke", {"task_id": task_id, "command": command_id,
                                   "arguments": arguments}
            ),
        )


# 解释器同目录允许原生扩展，但不放行其下的 site-packages/Scripts。
def _native_member(path, root):
    if not path.is_relative_to(root):
        return False
    return not any(
        part.casefold() in ("site-packages", "scripts")
        for part in path.relative_to(root).parts
    )


# 在执行任何插件代码之前限制模块来源；不是恶意代码沙箱。
def check_module_origins(payload_root, sdk_root, stdlib_paths, interpreter_dir=None):
    allowed = [Path(payload_root).resolve(), Path(sdk_root).resolve()]
    allowed.extend(Path(path).resolve() for path in stdlib_paths)
    interpreter = None if interpreter_dir is None else Path(interpreter_dir).resolve()
    for name, module in tuple(sys.modules.items()):
        spec = getattr(module, "__spec__", None)
        if getattr(spec, "origin", None) in ("built-in", "frozen"):
            continue
        origin = getattr(module, "__file__", None)
        if origin is None:
            continue
        path = Path(origin).resolve()
        if any(path == root or path.is_relative_to(root) for root in allowed):
            continue
        if interpreter is not None and _native_member(path, interpreter):
            continue
        raise RpcError(
            "environment_contaminated", f"module outside runtime: {name}"
        )


class ImportBoundary(importlib.abc.MetaPathFinder):
    # 在执行普通模块之前拒绝宿主命名空间与外部搜索路径。
    def __init__(self, paths):
        self.paths = [Path(path).resolve() for path in paths]

    # 内建/冻结模块继续交给解释器，文件模块必须来自允许目录。
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "ohmymeme" or fullname.startswith("ohmymeme."):
            raise ImportError("host modules unavailable in isolated worker")
        spec = importlib.machinery.PathFinder.find_spec(fullname, path)
        if spec is None:
            return None
        locations = []
        if spec.origin and spec.origin not in ("built-in", "frozen"):
            locations.append(spec.origin)
        locations.extend(spec.submodule_search_locations or ())
        for location in locations:
            candidate = Path(location).resolve()
            if not any(
                candidate == root or candidate.is_relative_to(root)
                for root in self.paths
            ):
                raise ImportError("module outside isolated search paths")
        return spec


class PluginWorker:
    # 工作者只认识描述符动作和公共上下文。
    def __init__(self, plugin_id, package_root, payload_root, generation,
                 environment_root=None):
        self.plugin_id = plugin_id
        self.package_root = Path(package_root).resolve(strict=True)
        self.payload_root = Path(payload_root).resolve(strict=True) if payload_root else None
        self.environment_root = environment_root
        self.generation = str(generation)
        self.channel = None
        self._registrar = None
        self._descriptor = None
        self._host = None
        self._tasks = {}
        self._lock = threading.RLock()
        self._stopping = False
        self.closed = threading.Event()
        self.drained = threading.Event()
        self.drained.set()
        self._services = ObjectStoreSessions(
            lambda owner, event, uses, values: WorkerContext(
                owner, self.channel, event, uses, values, self._host,
                (self._descriptor or {}).get("permissions", {}),
            ),
            self._lock,
            self._refresh_drained,
            self._admit_service,
        )

    # 仅分派已冻结的公共动作、会话和生命周期方法。
    def handle_request(self, method, params):
        if type(params) is not dict:
            raise RpcError(-32602, "parameters must be an object")
        if method == "runtime.initialize":
            return self.initialize(params)
        if method == "action.invoke":
            return self.invoke(params)
        if method == "task.cancel":
            return self.cancel(params)
        if method == "service.open":
            with self._lock:
                if self._registrar is None or self._stopping:
                    raise RpcError("invalid_state", "worker not accepting services")
            return self._services.open(params, self._descriptor, self._registrar)
        if method == "service.call":
            return self._services.call(params)
        if method == "service.close":
            return self._services.close(params)
        if method == "runtime.shutdown":
            return self.shutdown(cleanup=False)
        raise RpcError(-32601, "unknown runtime method")

    # 从安装目录重新读取声明，加载前核对动作、入口和实例注册。
    def initialize(self, params):
        from . import load_descriptor

        with self._lock:
            if self._registrar is not None or self._stopping:
                raise RpcError(
                    "invalid_state", "worker already initialized or stopping"
                )
            if (
                params.get("plugin_id") != self.plugin_id
                or str(params.get("generation")) != self.generation
            ):
                raise RpcError("identity_mismatch", "worker identity mismatch")
            if (type(params.get("protocol_version")) is not int
                    or params["protocol_version"] != 3):
                raise RpcError("protocol_mismatch", "protocol version 3 required")
            descriptor = load_descriptor(self.package_root)
            host = params.get("host")
            if (type(host) is not dict or type(host.get("host_api")) is not str
                    or type(host.get("features")) is not list
                    or any(type(item) is not str for item in host["features"])):
                raise RpcError("protocol_mismatch", "host capability snapshot required")
            validate_json(host)
            if not host_api_matches(
                descriptor["engines"]["host_api"], host["host_api"]
            ):
                raise RpcError("protocol_mismatch", "host API not supported")
            if descriptor["id"] != self.plugin_id:
                raise RpcError("identity_mismatch", "descriptor identity mismatch")
            if any(
                action.get("task", {}).get("concurrency") == "parallel"
                for action in descriptor["actions"]
            ):
                raise RpcError("parallel_not_supported", "single worker only")
            runtime = descriptor["runtime"]
            environment = runtime.get("environment")
            if self.environment_root and environment:
                code_root = (self.package_root / environment["code_root"]).resolve()
                sys.path.insert(0, str(code_root))
            else:
                roots = [
                    (self.package_root / row["root"]).resolve()
                    for row in runtime.get("payloads", [])
                ]
                if self.payload_root not in roots:
                    raise RpcError("identity_mismatch", "payload not declared by plugin")
                code_root = self.payload_root / "site-packages"
            module_name, _, attribute = (
                descriptor["runtime"]["entry_point"]["value"].partition(":")
            )
            if attribute != "create_plugin" or module_name.startswith(
                ("ohmymeme.", "ohmymeme_plugin_sdk")
            ):
                raise RpcError("invalid_entry", "invalid plugin entry")
            module = importlib.import_module(module_name)
            origin = Path(module.__file__).resolve()
            if not origin.is_relative_to(code_root):
                raise RpcError(
                    "environment_contaminated", "entry outside plugin payload"
                )
            factory = getattr(module, attribute, None)
            if not callable(factory):
                raise RpcError("invalid_entry", "plugin factory missing")
            events = [
                row["event"] for row in descriptor.get("triggers", [])
                if row["type"] == "event"
            ]
            registrar = Registrar(
                descriptor["actions"], descriptor.get("services", []), events
            )
            instance = factory()
            instance.register(registrar)
            registrar.freeze()
            self._registrar = registrar
            self._descriptor = descriptor
            self._host = copy.deepcopy(host)
            if environment is None and PYTHON_ENVIRONMENT in self._host["features"]:
                self._host["features"].remove(PYTHON_ENVIRONMENT)
            return {
                "protocol_version": 3, "plugin_id": self.plugin_id,
                "generation": self.generation,
                "actions": [row["id"] for row in descriptor["actions"]],
            }

    # 处理成功后才发送确认；失败留给宿主队列重投。
    def handle_notification(self, method, params):
        if method != "event.deliver" or type(params) is not dict:
            return
        event_id = params.get("event_id")
        token = params.get("token")
        topic = params.get("topic")
        if (type(event_id) is not str or not event_id or type(token) is not str
                or not token or type(topic) is not str):
            return
        with self._lock:
            registrar = self._registrar
            if registrar is None or self._stopping:
                return
        try:
            validate_json(params)
            registrar.deliver_event(topic, params)
            self.channel.call("event.ack", {"event_id": event_id, "token": token})
        except Exception:
            return

    # 同步返回动作结果，取消在独立控制线程处理。
    def invoke(self, params):
        task_id = params.get("task_id")
        action_id = params.get("action")
        if not isinstance(task_id, str) or not task_id:
            raise RpcError(-32602, "task_id required")
        with self._lock:
            if self._registrar is None or self._stopping:
                raise RpcError("invalid_state", "worker not accepting actions")
            spec = next(
                (row for row in self._descriptor["actions"] if row["id"] == action_id),
                None,
            )
            if spec is None:
                raise RpcError("action_unknown", "undeclared action")
            if task_id in self._tasks:
                raise RpcError("task_duplicate", "task already exists")
            if self._tasks:
                raise RpcError("task_busy", "single worker already in use")
            if not self._services.idle:
                self._services.require_scope(
                    task_id, workspace(params.get("workspace"))
                )
            task = spec.get("task") or {}
            concurrency = task.get("concurrency", "single")
            if concurrency not in ("single", "parallel"):
                raise RpcError("invalid_descriptor", "invalid concurrency policy")
            if concurrency == "single" and any(
                row["action"] == action_id for row in self._tasks.values()
            ):
                raise RpcError("task_busy", "action concurrency limit")
            resources = set(task.get("resources") or [])
            if any(
                resources.intersection(row["resources"])
                for row in self._tasks.values()
            ):
                raise RpcError("task_busy", "resource already in use")
            event = threading.Event()
            self._tasks[task_id] = {
                "action": action_id, "cancel": event, "resources": resources,
                "cancellable": bool(task.get("cancellable", False)),
                "workspace": params.get("workspace"),
            }
            self.drained.clear()
        try:
            arguments = params.get("arguments", {})
            validate_action_arguments(self._descriptor, spec, arguments)
            if (
                type(params.get("settings", {})) is not dict
                or type(params.get("secrets", {})) is not dict
            ):
                raise ValueError("settings and secrets must be objects")
            schema = self._descriptor.get("settings", {}).get(
                "schema", {"type": "object", "additionalProperties": False}
            )
            settings = apply_defaults(schema, params.get("settings") or {})
            validate_value(settings, schema)
            values = dict(params)
            values["settings"] = settings
            context = WorkerContext(
                task_id, self.channel, event, spec.get("uses", []), values, self._host,
                self._descriptor.get("permissions", {}),
            )
            result = self._registrar.dispatch(action_id, context, arguments)
            context.check_cancelled()
            return validate_action_result(self._descriptor, spec, result, arguments)
        except TaskCancelled:
            self._services.cancel_owner(task_id)
            raise RpcError("task_cancelled", "task cancelled") from None
        except RpcError:
            self._services.cancel_owner(task_id)
            raise
        except Exception:
            self._services.cancel_owner(task_id)
            raise RpcError("action_failed", "plugin action failed") from None
        finally:
            with self._lock:
                self._tasks.pop(task_id, None)
                self._refresh_drained()

    # drained 只在动作、未返回的工厂与真实连接都已退出时成立。
    def _refresh_drained(self):
        with self._lock:
            if not self._tasks and self._services.idle:
                self.drained.set()
            else:
                self.drained.clear()

    # 与动作准入共用全局锁，避免工厂校验期间另一个 owner 抢入。
    def _admit_service(self, owner, root):
        if self._stopping:
            raise RpcError("invalid_state", "worker not accepting services")
        if any(key != owner for key in self._tasks):
            raise RpcError("owner_busy", "worker has another action owner")
        active = self._tasks.get(owner)
        if active is not None:
            if active["cancel"].is_set():
                raise RpcError("task_cancelled", "service owner cancelled")
            if root != workspace(active["workspace"]):
                raise RpcError("owner_scope_mismatch", "owner workspace changed")

    # 取消仅设置当前任务事件，完成或未知任务不影响其他任务。
    def cancel(self, params):
        with self._lock:
            record = self._tasks.get(params.get("task_id"))
            service_cancelled = self._services.cancel_owner(
                params.get("task_id"),
                remember=record is not None and record["cancellable"],
            )
            if record is None:
                if service_cancelled:
                    return {"cancelled": True}
                return {"cancelled": False, "reason": "task_unknown"}
            if not record["cancellable"] and not service_cancelled:
                return {"cancelled": False, "reason": "not_cancellable"}
            record["cancel"].set()
            return {"cancelled": True}

    # 控制请求不等待阻塞调用；主循环和宿主 deadline 负责真实排空。
    def shutdown(self, cleanup=True):
        with self._lock:
            self._stopping = True
            for task in self._tasks.values():
                task["cancel"].set()
            self._services.shutdown(cleanup=cleanup)
        return {"ok": True}


# 执行通道生命周期，宿主在 shutdown 响应后负责整树排空。
def run(arguments, reader, writer):
    worker = PluginWorker(arguments.plugin_id, arguments.package_root,
                          arguments.payload_root, arguments.generation,
                          getattr(arguments, "environment_root", None))

    def disconnected(_reason):
        # EOF/传输失败与显式 shutdown 使用相同的取消和资源归属。
        worker.shutdown()
        worker.closed.set()

    channel = RpcChannel(reader, writer, on_request=worker.handle_request,
                         on_notification=worker.handle_notification,
                         on_close=disconnected,
                         on_request_complete=lambda method: worker.closed.set()
                         if method == "runtime.shutdown" else None)
    worker.channel = channel
    try:
        channel.start()
        worker.closed.wait()
    finally:
        worker.shutdown()
        worker.drained.wait()
        worker._services.finish()
        channel.close("runtime shutdown")
    return 0
