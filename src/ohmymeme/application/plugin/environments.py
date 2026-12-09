import copy
import threading
from uuid import uuid4

from ohmymeme_plugin_sdk.descriptor import python_requirements


class PluginEnvironmentTasks:
    # 安装任务走自己的协调器分组，不持有业务 worker 或图库租约。
    def __init__(self, coordinator, installer, runtime, resolve, change, confirm):
        self.coordinator = coordinator
        self.installer = installer
        self.runtime = runtime
        self.resolve = resolve
        self.change = change
        self.confirm = confirm
        self._lock = threading.Lock()
        self._tasks = {}

    # 只暴露当前插件本身已提交的安装任务及其结果。
    def call(self, scope, method, arguments):
        if scope.descriptor["runtime"].get("environment") is None:
            raise ValueError("environment_mode_required")
        if method in ("status", "cancel") and set(arguments) == {"task_id"}:
            return self.status(
                scope.plugin_id, arguments["task_id"], method == "cancel"
            )
        if method == "rollback" and not arguments:
            requirements = None
        elif method == "install" and set(arguments) == {"requirements"}:
            requirements = python_requirements(arguments["requirements"])
            if not requirements:
                raise ValueError("environment_requirements_required")
        else:
            raise ValueError("environment_arguments_invalid")
        environments = self.runtime().environments()
        package = self.resolve(scope.plugin_id)
        if package["active"] != scope.revision:
            raise ValueError("environment_revision_changed")
        request = (
            "\n".join(requirements) if requirements else "切换到上一代 Python 环境"
        )
        if not self.confirm("插件 Python 环境", f"{scope.plugin_id}\n{request}"):
            raise ValueError("environment_install_denied")
        if scope.cancel_requested():
            raise ValueError("operation_cancelled")
        plugin_id = scope.plugin_id
        task_id = f"plugin:{plugin_id}:python-environment:{uuid4()}"
        with self._lock:
            self._tasks = {
                key: value
                for key, value in self._tasks.items()
                if self.coordinator.query(key) is not None
            }
            self._tasks[task_id] = {"phase": "queued"}
            try:
                self.coordinator.start(
                    task_id,
                    lambda operation: self._run(
                        task_id,
                        plugin_id,
                        package,
                        environments,
                        requirements,
                        operation,
                    ),
                    group="python-environment:" + plugin_id,
                )
            except BaseException:
                del self._tasks[task_id]
                raise
        return {"task_id": task_id}

    # 状态查询与取消都复核任务归属，切换发布和取消在同一锁内仲裁。
    def status(self, plugin_id, task_id, cancel=False):
        if not isinstance(task_id, str) or not task_id.startswith(
            f"plugin:{plugin_id}:"
        ):
            raise ValueError("environment_task_missing")
        with self._lock:
            details = self._tasks.get(task_id)
            if details is None:
                raise ValueError("environment_task_missing")
            snapshot = self.coordinator.query(task_id)
            if snapshot is None:
                raise ValueError("environment_task_missing")
            if (
                cancel
                and snapshot.state == "running"
                and details["phase"] != "published"
            ):
                snapshot = self.coordinator.cancel(task_id)
            settled = self.coordinator.query_settled(task_id)
            details = copy.deepcopy(details)
            if settled is None:
                if snapshot.state != "running" and details["phase"] != "published":
                    details["phase"] = "cleaning_up"
                state = "running"
                error = None
            else:
                snapshot = settled
                state = str(snapshot.state)
                error = snapshot.error
                if state == "cancelled" and details["phase"] == "published":
                    state = "completed"
            return {
                "task_id": task_id,
                "state": state,
                "error": error,
                "cancel_requested": snapshot.cancel_requested,
                **details,
            }

    # 已有的宿主任务入口可观察、取消独立环境任务。
    def contains(self, task_id):
        with self._lock:
            return task_id in self._tasks

    def host_status(self, task_id, cancel=False):
        plugin_id = task_id.split(":", 3)[1]
        item = self.status(plugin_id, task_id, cancel)
        return {
            "task_id": task_id,
            "plugin_id": plugin_id,
            "action_id": "python-environment",
            "generation": None,
            "state": item["state"],
            "error": item["error"],
            "cancel_requested": item["cancel_requested"],
            "cancellable": item["state"] == "running"
            and item["phase"] not in ("published", "cleaning_up"),
            "progress": {"phase": item["phase"]},
            "result": {
                key: item[key]
                for key in ("generation", "resolution", "detail")
                if key in item
            },
        }

    # 候选先在旧代次仍可工作的情况下构建，再等待自然排空。
    def _run(self, task_id, plugin_id, package, environments, requirements, operation):
        revision = package["active"]

        def cancelled():
            return operation.cancel_requested

        def progress(value):
            with self._lock:
                self._tasks[task_id].update(value)

        def publish(candidate):
            progress({"phase": "waiting_for_worker"})
            with self.change(plugin_id, "environment", drain=True, cancelled=cancelled):
                with self._lock:
                    if self.resolve(plugin_id)["active"] != revision:
                        raise ValueError("environment_revision_changed")
                    if cancelled():
                        return
                    if candidate is None:
                        path, record = environments.rollback(plugin_id, revision)
                    else:
                        path, record = candidate
                        environments.publish(path)
                    self._tasks[task_id].update(
                        phase="published",
                        generation=path.name,
                        resolution=record,
                    )

        try:
            with self.installer.environment_change(plugin_id):
                if self.resolve(plugin_id)["active"] != revision:
                    raise ValueError("environment_revision_changed")
                if requirements is None:
                    publish(None)
                    return
                _, active = environments.active(plugin_id, revision)
                requested = python_requirements(
                    [*active["requirements"], *requirements]
                )
                with environments.candidate(
                    plugin_id,
                    revision,
                    package["package_dir"],
                    requested,
                    cancelled,
                    operation=operation,
                    progress=progress,
                ) as candidate:
                    publish(candidate)
        except Exception as error:
            reason = getattr(error, "reason", str(error))
            if not cancelled() or reason == "environment_cleanup_failed":
                progress({"phase": "failed", "detail": str(error)[:16384]})
                operation.fail(reason)
