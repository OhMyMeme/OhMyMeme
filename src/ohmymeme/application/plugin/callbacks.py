import copy
import json
import logging
from collections import deque

from ohmymeme_plugin_sdk import permission_for_call


class PluginCallbacks:
    # 只持有回调所需的共享作用域、授权和窄执行能力。
    def __init__(
        self,
        condition,
        task_scope,
        service_scope,
        generation,
        permissions,
        services,
        event_ack,
        command_registry,
        commands_enabled,
        library_changed,
    ):
        self._condition = condition
        self._task_scope = task_scope
        self._service_scope = service_scope
        self._generation = generation
        self._permissions = permissions
        self._services = services
        self._event_ack = event_ack
        self._command_registry = command_registry
        self._commands_enabled = commands_enabled
        self._library_changed = library_changed
        self._logs = {}

    def call(self, plugin_id, method, params, generation=None):
        # 通道身份由监管器绑定；登记回调后才能执行可能阻塞的操作。
        if method == "event.ack":
            return {"acknowledged": self._event_ack(plugin_id, generation, params)}
        if method not in ("callback.call", "command.invoke"):
            raise ValueError("callback_not_declared")
        with self._condition:
            scope = self._task_scope(params.get("task_id"))
            if scope is None:
                scope = self._service_scope(params.get("task_id"))
            if (
                scope is None
                or scope.plugin_id != plugin_id
                or not scope.active
                or not scope.accepting_callbacks
                or scope.operation is None
                or (generation is not None and str(generation) != str(scope.generation))
                or scope.generation != self._generation(plugin_id)
            ):
                raise ValueError("inactive_task")
            scope.callbacks += 1
        try:
            self._permissions.require(
                plugin_id,
                scope.revision,
                scope.descriptor,
                scope.action.get("uses", []),
            )
            if method == "command.invoke":
                registry = self._command_registry()
                if (
                    registry is None
                    or not self._commands_enabled(registry)
                    or set(params) != {"task_id", "command", "arguments"}
                ):
                    raise ValueError("unsupported_command")
                return registry.invoke(scope, params["command"], params["arguments"])
            capability = permission_for_call(params["service"], params["method"])
            if capability and capability not in self._permissions.grants(
                plugin_id, scope.revision, scope.descriptor
            ):
                raise ValueError("permission_not_declared:" + capability)
            result = self._services.dispatch(
                plugin_id,
                scope.descriptor,
                scope,
                params["service"],
                params["method"],
                params.get("arguments", {}),
            )
            if (
                params["service"] == "library.import@1"
                and (
                    result.get("imported_ids")
                    or any(
                        row["status"] in ("imported", "linked")
                        for row in result.get("results", [])
                    )
                )
            ) or (
                params["service"] == "library@1"
                and (
                    params["method"] in ("apply_metadata", "apply_metadata_file")
                    or (
                        params["method"] == "patch_metadata"
                        and any(
                            row.get("status") == "updated"
                            for row in result.get("results", [])
                        )
                    )
                )
            ):
                notify = self._library_changed()
                if notify is not None:
                    try:
                        notify()
                    except Exception:
                        logging.getLogger(__name__).warning("图库提交后的界面通知失败")
            return result
        finally:
            with self._condition:
                scope.callbacks -= 1
                self._condition.notify_all()

    def stop_accepting(self, scope):
        # 后续回调不得再登记，已有回调仍需排空。
        with self._condition:
            scope.accepting_callbacks = False

    def wait_drained(self, scope):
        # 退出前保留作用域和工作区，等待最后一个回调释放。
        with self._condition:
            while scope.callbacks:
                self._condition.wait()

    def notify(self, plugin_id, method, params, generation=None):
        # 日志属于通道插件，进度只更新已登记的当前作用域。
        if method == "event.ack":
            self._event_ack(plugin_id, generation, params)
            return
        with self._condition:
            if method == "log":
                if (
                    generation is None
                    or str(generation) != str(self._generation(plugin_id))
                    or type(params) is not dict
                    or type(params.get("message")) is not str
                ):
                    return
                raw = params["message"].encode("utf-8", errors="replace")[:4096]
                message = raw.decode("utf-8", errors="ignore")
                size = len(message.encode("utf-8"))
                state = self._logs.setdefault(
                    plugin_id,
                    {
                        "items": deque(),
                        "bytes": 0,
                        "dropped": 0,
                        "dropped_by_task": {},
                    },
                )
                while state["items"] and (
                    len(state["items"]) >= 256 or state["bytes"] + size > 262144
                ):
                    old = state["items"].popleft()
                    state["bytes"] -= len(old["message"].encode("utf-8"))
                    state["dropped"] += 1
                    dropped_task = old.get("task_id")
                    dropped_by_task = state["dropped_by_task"]
                    dropped_by_task[dropped_task] = (
                        dropped_by_task.get(dropped_task, 0) + 1
                    )
                level = params.get("level")
                task_id = params.get("task_id")
                state["items"].append(
                    {
                        "task_id": task_id if isinstance(task_id, str) else None,
                        "level": (
                            level
                            if level in ("debug", "info", "warning", "error")
                            else "info"
                        ),
                        "message": message,
                    }
                )
                state["bytes"] += size
                return
            scope = self._task_scope(params.get("task_id"))
            if (
                scope is not None
                and scope.plugin_id == plugin_id
                and scope.active
                and scope.generation == self._generation(plugin_id)
                and (generation is None or str(generation) == str(scope.generation))
                and method == "progress"
            ):
                scope.progress = copy.deepcopy(params.get("value", {}))

    def logs(self, plugin_id, task_id=None):
        # 原始插件日志可能含敏感内容，不额外收集设置或动作参数。
        with self._condition:
            state = self._logs.get(plugin_id)
            if state is None:
                return {"entries": [], "bytes": 0, "dropped": 0}
            entries = list(state["items"])
            dropped = state["dropped"]
            if task_id is not None:
                entries = [
                    entry for entry in entries if entry.get("task_id") == task_id
                ]
                dropped = state["dropped_by_task"].get(task_id, 0)
            return {
                "entries": copy.deepcopy(entries),
                "bytes": sum(
                    len(entry["message"].encode("utf-8")) for entry in entries
                ),
                "dropped": dropped,
            }

    def export_logs(self, plugin_id):
        # 导出纯 JSON，不自动写用户文件。
        return json.dumps(self.logs(plugin_id), ensure_ascii=False)
