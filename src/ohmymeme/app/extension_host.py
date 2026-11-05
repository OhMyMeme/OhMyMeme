import copy
import json
import logging
import tempfile
import threading
import time
import urllib.parse
import uuid
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from ohmymeme_plugin_sdk import load_descriptor, validate_value

from ohmymeme import __repository__, __version__
from ohmymeme.core.plugins.dependency_index import (
    DEFAULT_INDEXES,
    IndexWheelSource,
    normalize_indexes,
    probe_indexes,
)
from ohmymeme.core.plugins.dependency_install import prepare_dependencies
from ohmymeme.core.plugins.github_source import GithubSource, GitHubSourceError
from ohmymeme.core.plugins.package_store import PackageStore
from ohmymeme.core.plugins.settings_store import PluginSettingsStore

from .extension_services import HostServices
from .extension_transfer import ConfigurationTransfer

DEFAULT_ACTION_TIMEOUT = 30


# 解析封闭根目录内的相对路径，拒绝越界与跨盘形式。
def _contained(root, value):
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        return None
    relative = Path(value)
    if relative.is_absolute() or ".." in relative.parts:
        return None
    path = (Path(root) / relative).resolve()
    if not path.is_relative_to(Path(root).resolve()):
        return None
    return path


# 镜像事件只保留结果字段，并去掉可能出现的查询串。
def _dependency_event(event):
    index = event.get("index") if isinstance(event, dict) else None
    if isinstance(index, str):
        parts = urllib.parse.urlsplit(index)
        if parts.scheme and parts.netloc:
            index = urllib.parse.urlunsplit(
                (parts.scheme, parts.netloc, parts.path, "", "")
            )
        else:
            index = index.split("?", 1)[0].split("#", 1)[0]
    result = event.get("result") if isinstance(event, dict) else None
    reason = event.get("reason") if isinstance(event, dict) else None
    return {
        "index": index if isinstance(index, str) else "",
        "result": result if isinstance(result, str) else "",
        "reason": reason if isinstance(reason, str) else None,
    }


class ExtensionHost:
    # 管理声明式扩展，不认识任何具体来源、字段或包名。
    def __init__(self, config, coordinator, sink_factory, executor=None, runtime=None):
        self.config = config
        self.coordinator = coordinator
        self.packages = PackageStore(config.data_dir)
        self.settings = PluginSettingsStore(config.data_dir)
        source = getattr(config, "_path", None)
        if source is not None:
            self.settings.capture_initial_legacy(source, config.DEFAULTS)
        self.services = HostServices(sink_factory, self.settings)
        self.services.bind_transfers(ConfigurationTransfer(config, self))
        self.executor = executor
        self.runtime = runtime
        self._disabled = frozenset(config.get("disabled_plugins", []) or [])
        self._lock = threading.RLock()
        self._changed = threading.Condition(self._lock)
        self._tasks = {}
        self._service_owners = {}
        self._changing = set()
        self._generations = {}
        self._failures = {}
        self._healthy = set()
        self._closed = False
        self.on_library_changed = None

    # 解释器缺失不回退宿主，之后可显式装配通用执行器。
    def attach_executor(self, executor, runtime):
        self.executor, self.runtime = executor, runtime

    # 只从当前安装版本解析声明，不运行插件。
    def descriptor(self, plugin_id):
        spec = self.packages.resolve(plugin_id)
        root = Path(spec["package_dir"])
        return spec, root, load_descriptor(root)

    # 静态环境资格与运行健康分开，状态查询不会启动 worker。
    def status(self, plugin_id):
        configured = plugin_id not in (self.config.get("disabled_plugins", []) or [])
        effective = plugin_id not in self._disabled
        row = {
            "id": plugin_id,
            "schema_version": 2,
            "available": False,
            "configured_enabled": configured,
            "effective_enabled": effective,
            "enabled": configured,
            "pending_restart": configured != effective,
            "can_use": False,
            "environment_compatible": False,
            "runtime_health": "untested",
            "reason": "plugin_missing",
            "generation": self._generations.get(plugin_id, 0),
            "dependencies": {"declared": False, "materialized": False},
        }
        try:
            spec, root, descriptor = self.descriptor(plugin_id)
            row.update(
                available=True,
                version=spec["version"],
                label=descriptor["display_name"],
                descriptor=descriptor,
                dependencies=self._dependencies_state(descriptor, root),
            )
            if self.runtime is None or self.executor is None:
                row["reason"] = "runtime_missing"
                return row
            self.runtime.resolve_descriptor(descriptor, root)
            row["environment_compatible"] = True
            failure = self._failures.get((plugin_id, spec["active"]))
            if (plugin_id, spec["active"]) in self._healthy:
                row["runtime_health"] = "ready"
            if failure:
                row.update(reason="activation_failed", runtime_health="failed")
            elif not effective:
                row["reason"] = "provider_disabled"
            elif plugin_id in self._changing or self._closed:
                row["reason"] = "plugin_changing"
            else:
                row.update(can_use=True, reason="")
        except (ValueError, RuntimeError, OSError, KeyError) as error:
            row["reason"] = getattr(error, "reason", "descriptor_invalid")
        return row

    # 管理目录依据磁盘状态，不合成固定官方候选。
    def list_plugins(self):
        rows = []
        for entry in self.packages.list():
            if entry.get("schema_version") != 2:
                rows.append(
                    dict(
                        entry,
                        schema_version=1,
                        can_use=False,
                        reason="upgrade_required",
                    )
                )
            else:
                rows.append(dict(entry, **self.status(entry["id"])))
        return rows

    # 业务执行必须再次核验当前有效版本与资格。
    def _plugin_busy(self, plugin_id):
        return any(
            scope.plugin_id == plugin_id and scope.active
            for scope in self._tasks.values()
        ) or any(
            owner.plugin_id == plugin_id and owner.scope.active
            for owner in self._service_owners.values()
        )

    # 业务执行必须再次核验当前有效版本与资格。
    def _admit(self, plugin_id, action_id):
        status = self.status(plugin_id)
        if not status["can_use"]:
            raise ValueError(status["reason"])
        spec, root, descriptor = self.descriptor(plugin_id)
        action = next(
            (item for item in descriptor["actions"] if item["id"] == action_id), None
        )
        if action is None:
            raise ValueError("action_not_declared")
        return spec, root, descriptor, action

    # 请求型动作仍使用同一协调器作用域，避免回调游离于资源清单。
    def invoke(self, plugin_id, action_id, arguments, timeout=None):
        if timeout is None:
            timeout = self._action_timeout(plugin_id, action_id)
        ref = self._start(plugin_id, action_id, arguments, "request", timeout)
        self.coordinator.wait(ref["task_id"], timeout)
        result = self.get_task(ref["task_id"])
        if result["state"] not in ("completed", "failed", "cancelled"):
            self.cancel_task(ref["task_id"])
            raise RuntimeError("request_timeout")
        if result["error"]:
            raise RuntimeError(result["error"])
        if result["state"] == "cancelled":
            raise RuntimeError("request_cancelled")
        return result["result"]

    # 只读当前安装版本的动作声明，未知动作由准入流程给出稳定错误码。
    def _action_definition(self, plugin_id, action_id):
        _, _, descriptor = self.descriptor(plugin_id)
        return next(
            (item for item in descriptor["actions"] if item["id"] == action_id), None
        )

    # 调用预算取动作声明值；声明缺失或不可读时回落默认值，错误仍由准入决定。
    def _action_timeout(self, plugin_id, action_id):
        try:
            action = self._action_definition(plugin_id, action_id)
        except (KeyError, OSError, RuntimeError, ValueError):
            return DEFAULT_ACTION_TIMEOUT
        value = (action or {}).get("timeout_seconds")
        if type(value) is int and value > 0:
            return value
        return DEFAULT_ACTION_TIMEOUT

    # 长任务先准入和登记清理，再由协调线程启动 worker。
    def start_task(self, plugin_id, action_id, arguments):
        return self._start(plugin_id, action_id, arguments, "task")

    # 参数与配置校验只消费插件自己的 schema。
    def _start(self, plugin_id, action_id, arguments, execution, timeout=None):
        with self._lock:
            spec, root, descriptor, action = self._admit(plugin_id, action_id)
            if action["execution"] != execution:
                raise ValueError("action_execution_mismatch")
            if self._plugin_busy(plugin_id):
                raise ValueError("plugin_busy")
            arguments = validate_value(copy.deepcopy(arguments), action["input_schema"])
            self.migrate_settings(plugin_id)
            values = self.settings.read(
                plugin_id, descriptor["settings"]["schema"], include_secrets=True
            )
            validate_value(values, descriptor["settings"]["schema"])
            key = "plugin:%s:%s:%s" % (plugin_id, action_id, uuid.uuid4())
            scope = SimpleNamespace(
                task_id=key,
                plugin_id=plugin_id,
                action_id=action_id,
                package_dir=root,
                descriptor=descriptor,
                action=action,
                generation=self._generations.get(plugin_id, 0),
                revision=spec["active"],
                workspace=None,
                operation=None,
                handle=None,
                active=True,
                accepting_callbacks=True,
                arguments=arguments,
                settings=values,
                result=None,
                error=None,
                progress={},
                callbacks=0,
                worker_timeout=timeout,
            )
            scope.cancel_requested = lambda: bool(
                scope.operation and scope.operation.cancel_requested
            )
            self._tasks[key] = scope
            resources = action.get("task", {}).get("resources", [])
            if any(
                resource
                not in (
                    "library.read",
                    "library.write",
                    "library.transaction",
                    "config.write",
                )
                for resource in resources
            ):
                self._tasks.pop(key, None)
                raise ValueError("resource_group_unsupported")
            if "library.import@1" in action.get("uses", []) and (
                execution != "task"
                or not {"library.write", "library.transaction"}.intersection(resources)
            ):
                self._tasks.pop(key, None)
                raise ValueError("resource_declaration_required")
            concurrency = action.get("task", {}).get("concurrency", "single")
            if concurrency != "single":
                self._tasks.pop(key, None)
                raise ValueError("concurrency_unsupported")
            group = (
                "library"
                if any(item in ("library.read", "library.write") for item in resources)
                else "extension:" + plugin_id
            )
            try:
                self.coordinator.start(
                    key, lambda context: self._run(scope, context), group=group
                )
            except BaseException:
                self._tasks.pop(key, None)
                raise
        return self.get_task(key)

    # worker 调用结束不提前回收仍被宿主回调租用的工作目录。
    def _run(self, scope, operation):
        scope.operation = operation
        leases = []

        def register(lease):
            # 在启动握手阻塞之前登记，关闭超时可回收真实进程树。
            operation.register_process(lease)
            operation.register_temp(lease.release)
            leases.append(lease)

        try:
            staging = Path(self.config.data_dir) / "plugin-workspaces"
            staging.mkdir(parents=True, exist_ok=True)
            workspace = tempfile.TemporaryDirectory(prefix="task-", dir=staging)
            operation.register_temp(workspace.cleanup)
            scope.workspace = Path(workspace.name)
            with self._lock:
                obsolete = (
                    scope.generation != self._generations.get(scope.plugin_id, 0)
                    or scope.plugin_id in self._changing
                    or self._closed
                )
            if operation.cancel_requested or obsolete:
                self.coordinator.cancel(scope.task_id)
                return
            scope.handle = self.executor.start(
                scope.plugin_id,
                scope.package_dir,
                scope.descriptor,
                scope.generation,
                register_process=register,
            )
            self._healthy.add((scope.plugin_id, scope.revision))
            scope.result = scope.handle.call(
                "action.invoke",
                {
                    "task_id": scope.task_id,
                    "action": scope.action_id,
                    "arguments": scope.arguments,
                    "settings": scope.settings,
                    "workspace": str(scope.workspace),
                    "generation": scope.generation,
                },
                timeout=scope.worker_timeout,
            )
            validate_value(scope.result, scope.action["result_schema"])
        except Exception as error:
            if operation.cancel_requested:
                scope.result = None
                return
            scope.error = type(error).__name__
            scope.result = None
            if scope.handle is None and getattr(error, "reason", None) not in (
                "worker_busy",
                "runtime_closed",
                "plugin_changing",
            ):
                self._failures[(scope.plugin_id, scope.revision)] = scope.error
            raise
        finally:
            try:
                with self._changed:
                    scope.accepting_callbacks = False
                for lease in leases:
                    lease.release()
            except Exception:
                scope.error = "resource_cleanup_failed"
                scope.result = None
                raise
            finally:
                with self._changed:
                    while scope.callbacks:
                        self._changed.wait()
                    scope.active = False
                    scope.handle = None
                    scope.arguments = None
                    scope.settings = None
                    self._changed.notify_all()

    # 回调身份来自通道，不信任插件自报 plugin_id。
    def worker_call(self, plugin_id, method, params, generation=None):
        if method != "callback.call":
            raise ValueError("callback_not_declared")
        with self._changed:
            scope = self._tasks.get(params.get("task_id"))
            if scope is None:
                owner = self._service_owners.get(params.get("task_id"))
                scope = owner.scope if owner is not None else None
            if (
                scope is None
                or scope.plugin_id != plugin_id
                or not scope.active
                or not scope.accepting_callbacks
                or scope.operation is None
                or (generation is not None and str(generation) != str(scope.generation))
                or scope.generation != self._generations.get(plugin_id, 0)
            ):
                raise ValueError("inactive_task")
            scope.callbacks += 1
        try:
            result = self.services.dispatch(
                plugin_id,
                scope.descriptor,
                scope,
                params["service"],
                params["method"],
                params.get("arguments", {}),
            )
            if (
                params["service"] == "library.import@1" and result.get("imported_ids")
            ) or (
                params["service"] == "library@1"
                and params["method"] in ("apply_metadata", "apply_metadata_file")
            ):
                if self.on_library_changed is not None:
                    try:
                        self.on_library_changed()
                    except Exception:
                        logging.getLogger(__name__).warning("图库提交后的界面通知失败")
            return result
        finally:
            with self._changed:
                scope.callbacks -= 1
                self._changed.notify_all()

    # 通用进度不根据动作名或专属 status 字段推断图库变更。
    def worker_notify(self, plugin_id, method, params, generation=None):
        with self._lock:
            scope = self._tasks.get(params.get("task_id"))
            if (
                scope is not None
                and scope.plugin_id == plugin_id
                and scope.active
                and (generation is None or str(generation) == str(scope.generation))
            ):
                if method == "progress":
                    scope.progress = copy.deepcopy(params.get("value", {}))

    # 快照只暴露声明动作的公共状态，不返回配置或工作目录。
    def get_task(self, task_id):
        with self._lock:
            scope = self._tasks.get(task_id)
            if scope is None:
                raise KeyError("task_missing")
            snapshot = self.coordinator.query(task_id)
            return {
                "task_id": task_id,
                "plugin_id": scope.plugin_id,
                "action_id": scope.action_id,
                "generation": scope.generation,
                "state": str(snapshot.state),
                "cancel_requested": snapshot.cancel_requested,
                "cancellable": scope.action.get("task", {}).get("cancellable", True),
                "progress": copy.deepcopy(scope.progress),
                "result": copy.deepcopy(scope.result),
                "error": scope.error,
            }

    # 取消只请求停止，实际完成仍以协调器排空结果为准。
    def cancel_task(self, task_id, force=False):
        with self._lock:
            scope = self._tasks[task_id]
            if not scope.active:
                return self.get_task(task_id)
            if not force and scope.action.get("task", {}).get("cancellable") is False:
                raise ValueError("task_not_cancellable")
            self.coordinator.cancel(task_id)
            handle = scope.handle
        if handle is not None:
            try:
                handle.call("task.cancel", {"task_id": task_id}, timeout=5)
            except (OSError, RuntimeError):
                pass
        return self.get_task(task_id)

    # 升级和卸载先拒绝新任务并排空旧任务，再变更活动版本。
    @contextmanager
    def change(self, plugin_id, reason="change"):
        with self._lock:
            if plugin_id in self._changing:
                raise RuntimeError("plugin_changing")
            self._changing.add(plugin_id)
            keys = [
                key
                for key, scope in self._tasks.items()
                if scope.plugin_id == plugin_id and scope.active
            ]
            owners = [
                owner
                for owner in self._service_owners.values()
                if owner.plugin_id == plugin_id
            ]
        changed = False
        try:
            for owner in owners:
                owner.cancel()
            for key in keys:
                self.cancel_task(key, force=True)
                self.coordinator.wait(key, 10)
            deadline = time.monotonic() + 10
            with self._changed:
                while any(
                    scope.plugin_id == plugin_id and (scope.active or scope.callbacks)
                    for scope in self._tasks.values()
                ) or any(
                    owner.plugin_id == plugin_id and owner.scope.active
                    for owner in self._service_owners.values()
                ):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise RuntimeError("plugin_busy")
                    self._changed.wait(remaining)
            if self.executor is not None:
                self.executor.stop(plugin_id)
            changed = True
            yield
        finally:
            with self._lock:
                self._changing.discard(plugin_id)
                if changed:
                    self._generations[plugin_id] = (
                        self._generations.get(plugin_id, 0) + 1
                    )
                    self._failures = {
                        key: value
                        for key, value in self._failures.items()
                        if key[0] != plugin_id
                    }
                    self._healthy = {
                        key for key in self._healthy if key[0] != plugin_id
                    }

    # 安装数据和业务运行分离；准备失败不停止现有版本。
    def service_owner(self, plugin_id, service_id, operation):
        from .extension_sessions import ServiceOwner

        return ServiceOwner(self, plugin_id, service_id, operation)

    # 依赖平台标签只取已装配运行时，不读取宿主解释器。
    def _runtime_tags(self):
        if self.runtime is None:
            return ("py3-none-any",)
        target = getattr(self.runtime, "target_tags", None)
        if not callable(target):
            return ("py3-none-any",)
        return target()

    # 依赖状态只检查声明与选定载荷库存，不启动 worker。
    def _dependencies_state(self, descriptor, root):
        dependencies = descriptor.get("runtime", {}).get("dependencies")
        declared = isinstance(dependencies, dict)
        materialized = False
        if declared:
            rows = descriptor.get("runtime", {}).get("payloads", [])
            try:
                tags = self._runtime_tags()
            except (ValueError, OSError):
                tags = ("py3-none-any",)
            selected = next(
                (row for tag in tags for row in rows if row.get("tag") == tag), None
            )
            if selected is not None:
                payload = _contained(root, selected.get("root"))
                materialized = bool(
                    payload is not None and (payload / "inventory.json").is_file()
                )
        return {"declared": declared, "materialized": materialized}

    # 镜像探测只在真正需要下载时惰性执行，全部不可达时保留原顺序。
    def _dependency_sources(self, events, cancelled):
        def sources():
            # 供应商只在 prepare_dependencies 确认需要物化后才会被调用。
            indexes = normalize_indexes(self.config.get("dependency_indexes"))
            if bool(self.config.get("dependency_probe", True)):
                probed = probe_indexes(indexes, cancelled=cancelled)
                reachable = [item for item in probed if "error" not in item]
                if reachable:
                    indexes = reachable
            return [
                IndexWheelSource(
                    indexes,
                    on_event=lambda event: events.append(_dependency_event(event)),
                )
            ]

        return sources

    # 构建上下文只使用运行时清单内的解释器；缺失时不提供构建来源。
    def _build_context(self, build_confirm):
        if build_confirm is None or self.runtime is None:
            return None
        executable = self._runtime_executable()
        if executable is None:
            return None
        return {
            "python_executable": str(executable),
            "workspace_parent": str(Path(self.config.data_dir) / "dependency-build"),
            "confirm": build_confirm,
        }

    # 只解析 runtime.json 声明的相对解释器路径。
    def _runtime_executable(self):
        root = getattr(self.runtime, "root", None)
        if root is None:
            return None
        root = Path(root)
        try:
            document = json.loads((root / "runtime.json").read_text("utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(document, dict):
            return None
        executable = _contained(root, document.get("executable"))
        if executable is None or not executable.is_file():
            return None
        return executable

    # 构建确认默认拒绝，只显示声明信息与脚本摘要。
    def native_build_confirm(self, info):
        if not isinstance(info, dict):
            return False
        digest = info.get("script_sha256")
        message = (
            "插件目录：%s\n脚本：%s\nSHA-256：%s\n目标标签：%s\n"
            "超时：%s 秒\n需要编译器：%s\n"
            "该脚本将以当前用户权限运行，请只信任来源可靠的插件。"
            % (
                info.get("plugin_dir", ""),
                info.get("script", ""),
                digest[:12] if isinstance(digest, str) else "",
                info.get("tag", ""),
                info.get("timeout_seconds", ""),
                "是" if info.get("requires_toolchain") else "否",
            )
        )
        try:
            return self.services.confirm("允许在本机运行构建脚本", message)
        except Exception:
            return False

    # 安装数据和业务运行分离；准备失败不停止现有版本。
    def install_zip(self, path, source=None, *, build_confirm=None, cancelled=None):
        events = []
        with self.packages.prepare_zip(path) as prepared:
            materialized = prepare_dependencies(
                prepared,
                self._runtime_tags(),
                self._dependency_sources(events, cancelled),
                cancelled=cancelled,
                build_context=self._build_context(build_confirm),
            )
            metadata = (
                {"kind": "local-zip"} if source is None else copy.deepcopy(source)
            )
            if materialized.get("status") == "installed":
                metadata["dependencies"] = {
                    "status": materialized["status"],
                    "tag": materialized.get("tag"),
                    "lock_sha256": materialized.get("lock_sha256"),
                    "used": list(materialized.get("used", [])),
                    "events": events,
                }
            with self.change(prepared.plugin_id, "install"):
                return self.packages.commit(prepared, source=metadata)

    # 仓库授权独立于插件身份，新官方插件不需要修改宿主 ID 表。
    def _github(self, repo, ref):
        if repo is None or repo == "":
            repo = __repository__
        if (
            not isinstance(repo, str)
            or repo.strip().casefold() != __repository__.casefold()
        ):
            raise GitHubSourceError("github_source_not_authorized")
        if ref is None or ref == "":
            ref = __version__ if __version__ == "nightly" else "v" + __version__
        tags = (
            self.runtime.target_tags()
            if self.runtime is not None
            else ("py3-none-any",)
        )
        return GithubSource(self.config.data_dir, target_tags=tags), __repository__, ref

    # 只有显式用户操作才访问发行源，普通目录查询不进行网络请求。
    def inspect_github(self, repo, ref, plugin_id):
        source, repo, ref = self._github(repo, ref)
        return source.inspect(repo, ref, plugin_id)

    # 只返回规范化配置与默认镜像，不执行网络探测。
    def dependency_indexes(self):
        return {
            "indexes": normalize_indexes(self.config.get("dependency_indexes")),
            "defaults": [dict(item) for item in DEFAULT_INDEXES],
        }

    # 显式探测只在用户请求时访问镜像。
    def probe_dependency_indexes(self):
        configured = normalize_indexes(self.config.get("dependency_indexes"))
        return {"indexes": probe_indexes(configured)}

    # 下载/静态验证不变更活动版本；成功后复用同一安装事务与排空门禁。
    def install_github(
        self, repo, ref, plugin_id, asset_name, *, build_confirm=None, cancelled=None
    ):
        source, repo, ref = self._github(repo, ref)
        with source.fetch(repo, ref, plugin_id, asset_name) as fetched:
            return self.install_zip(
                fetched.package_file,
                source=fetched.metadata,
                build_confirm=build_confirm,
                cancelled=cancelled,
            )

    # 迁移只使用已安装且有效启用插件的声明，不猜测旧字段的含义。
    def migrate_settings(self, plugin_id):
        with self._lock:
            if self._closed or plugin_id in self._changing:
                raise ValueError("plugin_changing")
            _, _, descriptor = self.descriptor(plugin_id)
            rules = [
                rule
                for migration in descriptor.get("migrations", [])
                if migration["from"] == "legacy-flat-config-v1"
                for rule in migration["rules"]
            ]
            if rules and plugin_id not in self._disabled and self.settings.has_legacy():
                return self.settings.migrate(
                    plugin_id, descriptor["settings"]["schema"], rules
                )
            return self.settings.read(plugin_id, descriptor["settings"]["schema"])

    # 列出能力实例及惰性状态，不把对象存储类型从插件 ID 推导出来。
    def object_stores(self):
        rows = []
        for plugin in self.packages.list():
            if plugin.get("schema_version") != 2:
                continue
            status = self.status(plugin["id"])
            descriptor = status.get("descriptor", {})
            for service in descriptor.get("services", []):
                if service["protocol"] == "object-store" and service["version"] == 1:
                    rows.append(
                        {
                            "plugin_id": plugin["id"],
                            "service_id": service["id"],
                            "label": descriptor["display_name"],
                            "can_use": status["can_use"],
                            "reason": status["reason"],
                        }
                    )
        return rows

    # 连接仅保存插件/服务引用和声明参数，不复制后端字段或凭据。
    def _connection_reference(self, reference):
        if reference == {}:
            return {}
        if (
            not isinstance(reference, dict)
            or set(reference) != {"plugin_id", "service_id", "arguments"}
            or not isinstance(reference["plugin_id"], str)
            or not isinstance(reference["service_id"], str)
        ):
            raise ValueError("sync_connection_invalid")
        _, _, descriptor = self.descriptor(reference["plugin_id"])
        service = next(
            (
                row
                for row in descriptor["services"]
                if row["id"] == reference["service_id"]
                and row["protocol"] == "object-store"
            ),
            None,
        )
        if service is None:
            raise ValueError("service_not_declared")
        validate_value(reference["arguments"], service["open_schema"])
        return copy.deepcopy(reference)

    # 用户明确选择或清空后记录完成意图，旧值不会再次自动覆盖。
    def select_connection(self, reference):
        with self._lock:
            selected = self._connection_reference(reference)
            self.config.set("sync_connection", selected)
            self.config.save()
            self.settings.migration_complete("service-selection-v1", mark=True)
            return selected

    # 旧选择的匹配值和必要参数补丁均来自插件，宿主不认识别名。
    def resolve_connection(self):
        with self._lock:
            current = self.config.get("sync_connection")
            if current is not None:
                return self._connection_reference(current)
            if self.settings.migration_complete("service-selection-v1"):
                return {}
            candidates = []
            for plugin in self.packages.list():
                plugin_id = plugin["id"]
                if plugin.get("schema_version") != 2 or plugin_id in self._disabled:
                    continue
                _, _, descriptor = self.descriptor(plugin_id)
                for migration in descriptor.get("migrations", []):
                    if migration["from"] != "legacy-service-selection-v1":
                        continue
                    previous = self.settings.legacy_value(migration["source"])
                    if isinstance(previous, str) and previous in migration["aliases"]:
                        candidates.append((plugin_id, descriptor, migration, previous))
            if len(candidates) > 1:
                raise ValueError("legacy_selection_ambiguous")
            if not candidates:
                return {}
            plugin_id, descriptor, migration, previous = candidates[0]
            self.migrate_settings(plugin_id)
            patch = migration["aliases"][previous]
            if patch:
                self.settings.write(plugin_id, descriptor["settings"]["schema"], patch)
            return self.select_connection(
                {
                    "plugin_id": plugin_id,
                    "service_id": migration["service"],
                    "arguments": {},
                }
            )

    # 启停意图与本进程有效值分开，保存不启动或关闭业务 worker。
    def set_enabled(self, plugin_id, enabled):
        if type(enabled) is not bool:
            raise ValueError("enabled_must_be_boolean")
        with self._lock:
            self.descriptor(plugin_id)
            disabled = set(self.config.get("disabled_plugins", []) or [])
            if enabled:
                disabled.discard(plugin_id)
            else:
                disabled.add(plugin_id)
            self.config.set("disabled_plugins", sorted(disabled))
            self.config.save()
            return self.status(plugin_id)

    # 卸载保留插件数据及已导入图库。
    def uninstall(self, plugin_id):
        with self.change(plugin_id, "uninstall"):
            return self.packages.uninstall(plugin_id)

    # 从现有不可变版本切换，不接受任意磁盘路径。
    def activate(self, plugin_id, revision):
        with self.change(plugin_id, "activate"):
            return self.packages.activate(plugin_id, revision)

    # 退出由容器先排空协调器，之后关闭通用执行器。
    def shutdown(self):
        with self._lock:
            self._closed = True
        if self.executor is not None:
            self.executor.shutdown()
