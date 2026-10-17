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
from .registry import Registrar
from .rpc import RpcChannel, RpcError
from .validation import apply_defaults, validate_value


class WorkerContext(PluginContext):
    # 给公共上下文补充本次调用的窄配置和临时工作区。
    def __init__(self, task_id, channel, event, uses, values):
        self.workspace = Path(values["workspace"]).resolve(strict=True)
        if not self.workspace.is_dir():
            raise ValueError("workspace must be a directory")
        self.settings = MappingProxyType(copy.deepcopy(values.get("settings") or {}))
        self.secrets = MappingProxyType(copy.deepcopy(values.get("secrets") or {}))
        super().__init__(
            task_id,
            lambda service, method, arguments, timeout=None: channel.call(
                "callback.call", {"task_id": task_id, "service": service,
                                  "method": method, "arguments": arguments},
                timeout=timeout,
            ),
            report=lambda value: channel.notify(
                "progress", {"task_id": task_id, "value": value}
            ),
            log=lambda level, message: channel.notify("log", {
                "task_id": task_id, "level": level, "message": message}),
            cancelled=event.is_set,
            uses=uses,
        )


# 在执行任何插件代码之前限制模块来源；不是恶意代码沙箱。
def check_module_origins(payload_root, sdk_root, stdlib_paths):
    allowed = [Path(payload_root).resolve(), Path(sdk_root).resolve()]
    allowed.extend(Path(path).resolve() for path in stdlib_paths)
    for name, module in tuple(sys.modules.items()):
        origin = getattr(module, "__file__", None)
        if origin is None:
            continue
        path = Path(origin).resolve()
        if not any(path == root or path.is_relative_to(root) for root in allowed):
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
    def __init__(self, plugin_id, package_root, payload_root, generation):
        self.plugin_id = plugin_id
        self.package_root = Path(package_root).resolve(strict=True)
        self.payload_root = Path(payload_root).resolve(strict=True)
        self.generation = str(generation)
        self.channel = None
        self._registrar = None
        self._descriptor = None
        self._tasks = {}
        self._lock = threading.RLock()
        self._stopping = False
        self.closed = threading.Event()
        self.drained = threading.Event()
        self.drained.set()

    # 只分派四种公共方法。
    def handle_request(self, method, params):
        if type(params) is not dict:
            raise RpcError(-32602, "parameters must be an object")
        if method == "runtime.initialize":
            return self.initialize(params)
        if method == "action.invoke":
            return self.invoke(params)
        if method == "task.cancel":
            return self.cancel(params)
        if method == "runtime.shutdown":
            with self._lock:
                self._stopping = True
                for task in self._tasks.values():
                    task["cancel"].set()
            return {"ok": True}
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
            descriptor = load_descriptor(self.package_root)
            if descriptor["id"] != self.plugin_id:
                raise RpcError("identity_mismatch", "descriptor identity mismatch")
            if any(
                action.get("task", {}).get("concurrency") == "parallel"
                for action in descriptor["actions"]
            ):
                raise RpcError("parallel_not_supported", "single worker only")
            roots = [
                (self.package_root / row["root"]).resolve()
                for row in descriptor["runtime"]["payloads"]
            ]
            if self.payload_root not in roots:
                raise RpcError("identity_mismatch", "payload not declared by plugin")
            module_name, _, attribute = (
                descriptor["runtime"]["entry_point"]["value"].partition(":")
            )
            if attribute != "create_plugin" or module_name.startswith(
                ("ohmymeme.", "ohmymeme_plugin_sdk")
            ):
                raise RpcError("invalid_entry", "invalid plugin entry")
            module = importlib.import_module(module_name)
            origin = Path(module.__file__).resolve()
            if not origin.is_relative_to(self.payload_root / "site-packages"):
                raise RpcError(
                    "environment_contaminated", "entry outside plugin payload"
                )
            factory = getattr(module, attribute, None)
            if not callable(factory):
                raise RpcError("invalid_entry", "plugin factory missing")
            registrar = Registrar(descriptor["actions"], descriptor.get("services", []))
            instance = factory()
            instance.register(registrar)
            registrar.freeze()
            self._registrar = registrar
            self._descriptor = descriptor
            return {
                "protocol_version": 2, "plugin_id": self.plugin_id,
                "generation": self.generation,
                "actions": [row["id"] for row in descriptor["actions"]],
            }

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
            }
            self.drained.clear()
        try:
            arguments = params.get("arguments", {})
            validate_value(arguments, spec["input_schema"])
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
                task_id, self.channel, event, spec.get("uses", []), values
            )
            result = self._registrar.dispatch(action_id, context, arguments)
            context.check_cancelled()
            return result
        except TaskCancelled:
            raise RpcError("task_cancelled", "task cancelled") from None
        except RpcError:
            raise
        except Exception:
            raise RpcError("action_failed", "plugin action failed") from None
        finally:
            with self._lock:
                self._tasks.pop(task_id, None)
                if not self._tasks:
                    self.drained.set()

    # 取消仅设置当前任务事件，完成或未知任务不影响其他任务。
    def cancel(self, params):
        with self._lock:
            record = self._tasks.get(params.get("task_id"))
            if record is None:
                return {"cancelled": False, "reason": "task_unknown"}
            if not record["cancellable"]:
                return {"cancelled": False, "reason": "not_cancellable"}
            record["cancel"].set()
            return {"cancelled": True}


# 执行通道生命周期，宿主在 shutdown 响应后负责整树排空。
def run(arguments, reader, writer):
    worker = PluginWorker(arguments.plugin_id, arguments.package_root,
                          arguments.payload_root, arguments.generation)
    channel = RpcChannel(reader, writer, on_request=worker.handle_request,
                         on_close=lambda _reason: worker.closed.set(),
                         on_request_complete=lambda method: worker.closed.set()
                         if method == "runtime.shutdown" else None)
    worker.channel = channel
    channel.start()
    worker.closed.wait()
    worker.handle_request("runtime.shutdown", {})
    worker.drained.wait()
    channel.close("runtime shutdown")
    return 0
