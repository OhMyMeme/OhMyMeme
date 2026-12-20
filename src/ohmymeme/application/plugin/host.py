import copy
import logging
import threading
import time
import uuid
from contextlib import contextmanager
from types import SimpleNamespace

from ohmymeme_plugin_sdk import (
    host_api_matches,
    localize_descriptor,
    validate_value,
)
from ohmymeme_plugin_sdk.descriptor import (
    GROUPED_IMPORT,
    PYTHON_ENVIRONMENT,
    validate_action_arguments,
)

from ohmymeme.application.plugin.callbacks import PluginCallbacks
from ohmymeme.application.plugin.catalog import PluginCatalog
from ohmymeme.application.plugin.connections import PluginConnections
from ohmymeme.application.plugin.environments import PluginEnvironmentTasks
from ohmymeme.application.plugin.install import PluginInstaller
from ohmymeme.application.plugin.invoke import PluginInvoker
from ohmymeme.application.plugin.points import point_specs
from ohmymeme.application.plugin.repositories import PluginRepositories
from ohmymeme.application.plugin.services.host import HostServices
from ohmymeme.application.plugin.tasks import PluginTaskRunner
from ohmymeme.application.plugin.transfer import ConfigurationTransfer
from ohmymeme.ports.plugin_files import PluginFilesPort
from ohmymeme.ports.plugin_stores import (
    PluginPackagesPort,
    PluginPathGrantsPort,
    PluginPermissionsPort,
    PluginSettingsPort,
    PluginStorageFactory,
)
from ohmymeme.ports.plugin_workspace import PluginWorkspaceFactory


class _AuthorizedServiceHandle:
    # 每次服务调用都重新确认当前版本授权，关闭仍允许清理。
    def __init__(self, host, scope, handle):
        self.host, self.scope, self.handle = host, scope, handle

    def call(self, method, params=None, timeout=30):
        if method in ("service.open", "service.call"):
            scope = self.scope
            self.host.permissions.require(
                scope.plugin_id,
                scope.revision,
                scope.descriptor,
                scope.action.get("uses", []),
            )
        try:
            return self.handle.call(method, params, timeout=timeout)
        except RuntimeError as error:
            if getattr(error, "code", None) == "channel_closed":
                self.host._mark_worker_failed(self.scope, "worker_exited")
            raise


class ExtensionHost:
    # 管理声明式扩展，不认识任何具体来源、字段或包名。
    def __init__(
        self,
        config,
        coordinator,
        sink_factory,
        executor=None,
        runtime=None,
        *,
        github_source_factory,
        validate_payload,
        packages: PluginPackagesPort,
        settings: PluginSettingsPort,
        permissions: PluginPermissionsPort,
        storage_factory: PluginStorageFactory,
        workspace_factory: PluginWorkspaceFactory,
        service_files: PluginFilesPort,
        repository_store=None,
    ):
        self.config = config
        self.coordinator = coordinator
        self.workspace_factory = workspace_factory
        self.packages = packages
        self.settings = settings
        source = getattr(config, "_path", None)
        if source is not None:
            self.settings.capture_initial_legacy(source, config.DEFAULTS)
        self.permissions = permissions
        self.services = HostServices(
            sink_factory,
            self.settings,
            storage_factory=storage_factory,
            service_files=service_files,
        )
        self.services.bind_transfers(ConfigurationTransfer(config, self))
        self.attach_executor(executor, runtime)
        self._disabled = frozenset(config.get("disabled_plugins", []) or [])
        self._lock = threading.RLock()
        self._changed = threading.Condition(self._lock)
        self._tasks = {}
        self._trigger_pins = set()
        self._service_owners = {}
        self._changing = set()
        self._draining = set()
        self._generations = {}
        self._failures = {}
        self._healthy = set()
        self._closed = False
        self.on_library_changed = None
        self._event_store = None
        self._event_inflight = {}
        self._command_registry = None
        self._user_gesture_check = None
        self._pending_interactions = set()

        def service_scope(task_id):
            # 作用域只从已登记 owner 获取。
            owner = self._service_owners.get(task_id)
            return owner.scope if owner is not None else None

        self.callbacks = PluginCallbacks(
            self._changed,
            self._tasks.get,
            service_scope,
            lambda plugin_id: self._generations.get(plugin_id, 0),
            self.permissions,
            self.services,
            self.acknowledge_event,
            lambda: self._command_registry,
            lambda registry: self.config.get("experimental_commands", False) is True
            and registry.enabled is True,
            lambda: self.on_library_changed,
        )
        self.task_runner = PluginTaskRunner(
            self._changed,
            workspace_factory,
            coordinator,
            self.permissions,
            self.callbacks,
            self.services,
            lambda: self.executor,
            lambda scope: scope.generation != self._generations.get(scope.plugin_id, 0)
            or (
                scope.plugin_id in self._changing
                and scope.plugin_id not in self._draining
            )
            or self._closed,
            self._mark_worker_healthy,
            self._mark_worker_failed,
            self._worker_features,
        )
        self.installer = PluginInstaller(
            config,
            self.packages,
            lambda: self.runtime,
            self.change,
            self.permissions,
            lambda data_dir, tags: github_source_factory(
                data_dir, target_tags=tags, packages=self.packages
            ),
            validate_payload,
            coordinator,
        )
        self.environment_tasks = PluginEnvironmentTasks(
            coordinator,
            self.installer,
            lambda: self.runtime,
            self.packages.resolve,
            self.change,
            self.services.confirm,
        )
        self.services.bind_python_environments(self.environment_tasks)
        self.repositories = (
            PluginRepositories(repository_store, self.installer)
            if repository_store is not None
            else None
        )
        self.catalog = PluginCatalog(
            config,
            self.packages,
            lambda: self.runtime,
            lambda: self.executor,
            self.catalog_state,
            self.installer.runtime_tags,
        )
        self.connections = PluginConnections(
            config,
            self.packages,
            self.settings,
            self.catalog,
            self.atomic_change,
            lambda plugin_id: not self.catalog_state(plugin_id)["effective"],
            self.migrate_settings,
        )
        self.invoker = PluginInvoker(
            lambda plugin_id: self.descriptor(plugin_id),
            self._start,
            self.coordinator.wait,
            self.get_task,
            self.cancel_task,
        )

    # 一次成功握手清除上一实例的启动或传输故障。
    def _mark_worker_healthy(self, scope):
        with self._lock:
            key = scope.plugin_id, scope.revision
            self._failures.pop(key, None)
            self._healthy.add(key)

    # 迟到的服务退出或握手失败只更新当前宿主代次。
    def _mark_worker_failed(self, scope, reason):
        with self._lock:
            if self._generations.get(scope.plugin_id, 0) == scope.generation:
                self._failures[(scope.plugin_id, scope.revision)] = reason

    def atomic_change(self, callback):
        # 对外提供原子执行边界，不暴露内部锁。
        with self._lock:
            return callback()

    def catalog_state(self, plugin_id):
        # 返回不可反向修改宿主状态的当前版本健康快照。
        with self._lock:
            return {
                "effective": plugin_id not in self._disabled,
                "generation": self._generations.get(plugin_id, 0),
                "changing": self._closed or plugin_id in self._changing,
                "healthy": frozenset(
                    rev for pid, rev in self._healthy if pid == plugin_id
                ),
                "failures": frozenset(
                    rev for pid, rev in self._failures if pid == plugin_id
                ),
            }

    # 解释器缺失不回退宿主，之后可显式装配通用执行器。
    def attach_executor(self, executor, runtime):
        bind = getattr(runtime, "bind_environment_base", None)
        base = getattr(self.packages, "environment_base", None)
        if callable(bind) and callable(base):
            bind(base)
        self.executor, self.runtime = executor, runtime

    def bind_event_store(self, store):
        # 注入已配置订阅者的公共持久队列；不会自行创建数据库或启动 worker。
        with self._lock:
            self._event_store = store
            self._event_inflight.clear()

    def bind_confirm_permissions(self, confirm_permissions):
        # 只允许可信宿主注入确认回调。
        self.permissions.bind_confirm(confirm_permissions)

    def bind_user_gesture_check(self, checker):
        # 仅可信桌面宿主可提供手势证明；无证明不得执行交互动作。
        if checker is not None and not callable(checker):
            raise ValueError("invalid_gesture_checker")
        with self._lock:
            self._user_gesture_check = checker

    def bind_path_grants(self, store: PluginPathGrantsPort):
        # 当前授权来自宿主权限账本，不信任插件传入批准标志。
        self.services.bind_path_grants(store, self.permissions.approved)

    def bind_notify(self, notify):
        self.services.bind_notify(notify)

    def bind_clipboard(self, clipboard):
        self.services.bind_clipboard(clipboard)

    def bind_command_registry(self, registry):
        # 实验命令必须同时显式启用且装配完整注册表。
        if registry is not None and not callable(getattr(registry, "invoke", None)):
            raise ValueError("invalid_command_registry")
        with self._lock:
            self._command_registry = registry

    def command_snapshot(self, plugin_id):
        # 只返回声明与静态资格，绝不启动 worker。
        return copy.deepcopy(self.status(plugin_id))

    def authorize_command(self, caller_scope, target, action):
        # 来自通道的 scope 必须仍是当前任务且目标授权有效。
        with self._lock:
            current = self._tasks.get(caller_scope.task_id)
            owner = self._service_owners.get(caller_scope.task_id)
            if current is not caller_scope and (
                owner is None or owner.scope is not caller_scope
            ):
                raise ValueError("inactive_task")
            if (
                not caller_scope.active
                or not caller_scope.accepting_callbacks
                or caller_scope.cancel_requested()
                or caller_scope.generation
                != self._generations.get(caller_scope.plugin_id, 0)
            ):
                raise ValueError("inactive_task")
            self.permissions.require(
                caller_scope.plugin_id,
                caller_scope.revision,
                caller_scope.descriptor,
                caller_scope.action.get("uses", []),
            )
            spec, _, descriptor, _ = self._admit(target["id"], action["id"])
            if (
                spec["version"] != target["version"]
                or self._generations.get(target["id"], 0) != target["generation"]
            ):
                raise ValueError("stale_generation")
            self.permissions.require(
                target["id"], spec["active"], descriptor, action.get("uses", [])
            )

    def invoke_command_target(
        self, provider, action_id, args, caller_scope, chain, *, expected
    ):
        # 再次在准入锁内核对依赖、版本和双方授权；等待请求结果时不持锁。
        with self._lock:
            target = self.status(provider)
            spec, _, descriptor, action = self._admit(provider, action_id)
            caller_spec, _, caller_descriptor = self.descriptor(caller_scope.plugin_id)
            if (
                type(expected) is not dict
                or expected.get("caller_generation") != caller_scope.generation
                or expected.get("target_generation")
                != self._generations.get(provider, 0)
                or expected.get("target_version") != spec["version"]
                or caller_spec["active"] != caller_scope.revision
                or caller_descriptor != caller_scope.descriptor
            ):
                raise ValueError("stale_generation")
            commands = [
                item
                for contribution in descriptor.get("contributes", [])
                for item in contribution.get("commands", [])
                if item.get("id") == expected.get("command_id")
            ]
            if len(commands) != 1 or commands[0].get("action") != action_id:
                raise ValueError("unsupported_command")
            dependency = next(
                (
                    row
                    for row in caller_descriptor.get("extension_dependencies", [])
                    if isinstance(row, dict) and row.get("id") == provider
                ),
                None,
            )
            if not dependency or not host_api_matches(
                dependency.get("version", ""), spec["version"]
            ):
                raise ValueError("command_dependency_unsatisfied")
            self.authorize_command(caller_scope, target, action)
            if action.get("interaction", "none") != "none":
                raise ValueError("command_interaction_unsupported")
            if (
                type(chain) is not tuple
                or chain != caller_scope.command_chain + (provider,)
                or len(set(chain)) != len(chain)
            ):
                raise ValueError("command_cycle")
            execution = action["execution"]
            timeout = (
                self.invoker.timeout(provider, action_id)
                if execution == "request"
                else None
            )
            ref = self._start(
                provider, action_id, args, execution, timeout, command_chain=chain
            )
        if execution == "task":
            return ref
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

    def _worker_features(self, descriptor):
        registry = self._command_registry
        features = self.services.available_features()
        if any(
            "library@1" in entry.get("uses", [])
            for group in ("actions", "services")
            for entry in descriptor.get(group, [])
        ):
            permissions = set(descriptor.get("permissions", {}).get("library", []))
            features.extend(self.services.library_features(permissions))
        if any(
            "library.import@1" in action.get("uses", [])
            for action in descriptor.get("actions", [])
        ):
            features.append(GROUPED_IMPORT)
        if descriptor.get("runtime", {}).get("environment") is not None and callable(
            getattr(self.runtime, "environments", None)
        ):
            try:
                self.runtime.environments()
            except ValueError:
                pass
            else:
                features.append(PYTHON_ENVIRONMENT)
        if (
            self._event_store is not None
            and callable(getattr(self._event_store, "ack", None))
            and callable(getattr(self.executor, "notify_event", None))
        ):
            features.append("events@1")
        if (
            self.config.get("experimental_commands", False) is True
            and registry is not None
            and getattr(registry, "enabled", False) is True
        ):
            features.append("x-commands")
        return list(dict.fromkeys(features))

    def revoke_permissions(self, plugin_id):
        # 后续动作、服务调用和回调立即重新读取授权。
        with self._lock:
            self.permissions.revoke(plugin_id)

    def automation_snapshot(self):
        # 独立快照不暴露内部可变声明；未获批准不授予任何动作或主题。
        result = []
        with self._lock:
            for row in self.list_plugins():
                plugin_id = row["id"]
                descriptor = copy.deepcopy(row.get("descriptor", {}))
                approved = False
                if row.get("can_use") is True:
                    try:
                        spec, _, descriptor = self.descriptor(plugin_id)
                        approved = self.permissions.approved(
                            plugin_id, spec["active"], descriptor
                        )
                    except (ValueError, RuntimeError, OSError, KeyError):
                        pass
                events = (
                    descriptor.get("permissions", {}).get("events", [])
                    if approved
                    else []
                )
                actions = []
                if approved:
                    for action in descriptor.get("actions", []):
                        try:
                            self.permissions.require(
                                plugin_id,
                                spec["active"],
                                descriptor,
                                action.get("uses", []),
                            )
                        except ValueError:
                            continue
                        actions.append(action["id"])
                result.append(
                    {
                        "id": plugin_id,
                        "can_use": row.get("can_use") is True,
                        "descriptor": copy.deepcopy(descriptor),
                        "generation": self._generations.get(plugin_id, 0),
                        "authorized_events": list(events),
                        "authorized_actions": actions,
                    }
                )
        return result

    def start_trigger(
        self, plugin_id, action_id, args, expected_generation, event_topic=None
    ):
        # 代次、授权和任务登记在同一准入锁内，撤权与版本切换不能插入。
        with self._lock:
            if expected_generation != self._generations.get(plugin_id, 0):
                raise ValueError("stale_generation")
            if event_topic is None:
                if args != {}:
                    raise ValueError("invalid_trigger_arguments")
            elif (
                type(args) is not dict
                or set(args) != {"event"}
                or type(args["event"]) is not dict
                or set(args["event"]) != {"event_id", "topic", "occurred_at", "payload"}
                or args["event"]["topic"] != event_topic
            ):
                raise ValueError("invalid_trigger_arguments")
            spec, _, descriptor, action = self._admit(plugin_id, action_id)
            if event_topic is not None and event_topic not in descriptor.get(
                "permissions", {}
            ).get("events", []):
                raise ValueError("permission_denied:events." + str(event_topic))
            if not self.permissions.approved(plugin_id, spec["active"], descriptor):
                raise ValueError("permission_denied:grant")
            if action["execution"] != "task":
                raise ValueError("action_execution_mismatch")
            if (
                action.get("interaction", "none") != "none"
                or action.get("task", {}).get("concurrency", "single") != "single"
            ):
                raise ValueError("trigger_action_unsupported")
            triggers = descriptor.get("triggers", [])
            if not any(
                row.get("action") == action_id
                and (
                    (event_topic is None and row.get("type") in ("startup", "interval"))
                    or (row.get("type") == "event" and row.get("event") == event_topic)
                )
                for row in triggers
            ):
                raise ValueError("trigger_not_declared")
            return self._start(plugin_id, action_id, args, "task", pin=True)

    def event_subscribers(self, topic):
        # 只返回当前可用且声明、授权了该主题的插件。
        if not isinstance(topic, str) or not topic:
            return []
        result = []
        for plugin in self.list_plugins():
            descriptor = plugin.get("descriptor", {})
            declared = descriptor.get("permissions", {}).get("events", [])
            if plugin.get("can_use") is not True or topic not in declared:
                continue
            try:
                spec, _, current = self.descriptor(plugin["id"])
                granted = self.permissions.approved(
                    plugin["id"], spec["active"], current
                )
            except Exception:
                granted = False
            if granted:
                result.append(plugin["id"])
        return result

    def publish_event(self, connection, operation_id, topic, payload, *, held=True):
        # 调用方拥有事务；这里只写 outbox，绝不等待 worker。
        with self._lock:
            store = self._event_store
        if store is None:
            raise RuntimeError("event_store_unavailable")
        recipients = store.recipients(topic)
        return store.append(
            connection, operation_id, topic, payload, recipients=recipients, held=held
        )

    def pump_event(self, plugin_id):
        # 先提交 claim，之后才向当前运行中的 worker 发送通知。
        with self._lock:
            store = self._event_store
            executor = self.executor
            if store is None or executor is None or not self._plugin_busy(plugin_id):
                return False
            status = self.status(plugin_id)
            if not status["can_use"]:
                return False
            topics = (
                status.get("descriptor", {}).get("permissions", {}).get("events", [])
            )
        if not any(plugin_id in self.event_subscribers(topic) for topic in topics):
            return False
        event = store.claim(plugin_id)
        if event is None:
            return False
        return self.pump_claimed_event(plugin_id, event)

    def pump_claimed_event(self, plugin_id, event):
        # 消费方已 claim；这里只核验当前授权并投递，不再次访问队列。
        if type(event) is not dict or any(
            type(event.get(key)) is not str or not event[key]
            for key in ("event_id", "token", "topic")
        ):
            return False
        with self._lock:
            store = self._event_store
            executor = self.executor
            generation = self._generations.get(plugin_id, 0)
            if (
                store is None
                or executor is None
                or self._closed
                or not self._plugin_busy(plugin_id)
                or plugin_id not in self.event_subscribers(event["topic"])
            ):
                return False
            key = (plugin_id, str(generation), event["event_id"])
            self._event_inflight[key] = event["token"]
        if not executor.notify_event(plugin_id, generation, event):
            with self._lock:
                if self._event_inflight.get(key) == event["token"]:
                    self._event_inflight.pop(key, None)
            return False
        return True

    def acknowledge_event(self, plugin_id, generation, params):
        # 身份来自通道，token 必须是本代次真实投递的值。
        if (
            generation is None
            or type(params) is not dict
            or set(params) != {"event_id", "token"}
            or type(params["event_id"]) is not str
            or type(params["token"]) is not str
        ):
            return False
        key = (plugin_id, str(generation), params["event_id"])
        store = self._event_store
        if store is not None and hasattr(store, "database"):
            # 始终先取得数据库写事务再取宿主锁，避免回调占宿主锁等待数据库。
            with store.database.write_unit() as conn:
                topic = store.delivery_topic(conn, plugin_id, params["event_id"])
                with self._lock:
                    if (
                        topic is None
                        or store is not self._event_store
                        or self._closed
                        or str(self._generations.get(plugin_id, 0)) != str(generation)
                        or not self._plugin_busy(plugin_id)
                        or plugin_id not in self.event_subscribers(topic)
                        or self._event_inflight.get(key) != params["token"]
                    ):
                        return False
                    ok = store.ack_in_unit(
                        conn, plugin_id, params["event_id"], params["token"]
                    )
                    if ok:
                        self._event_inflight.pop(key, None)
                    return ok
        with self._lock:
            if (
                self._closed
                or str(self._generations.get(plugin_id, 0)) != str(generation)
                or not self._plugin_busy(plugin_id)
                or self._event_inflight.get(key) != params["token"]
                or self._event_store is None
            ):
                return False
            if not self._event_store.ack(
                plugin_id, params["event_id"], params["token"]
            ):
                return False
            self._event_inflight.pop(key, None)
            return True

    def ack_trigger_event(self, plugin_id, event_id, token, expected_generation):
        # 可信 scheduler 的 token 对应主题从持久队列读取，不接受插件自报主题。
        if any(
            type(value) is not str or not value
            for value in (plugin_id, event_id, token)
        ):
            return False
        store = self._event_store
        if store is None or not hasattr(store, "database"):
            return False
        with store.database.write_unit() as conn:
            topic = store.delivery_topic(conn, plugin_id, event_id)
            if topic is None:
                return False
            with self._lock:
                if (
                    store is not self._event_store
                    or self._closed
                    or self._generations.get(plugin_id, 0) != expected_generation
                    or plugin_id not in self.event_subscribers(topic)
                ):
                    return False
                return store.ack_in_unit(conn, plugin_id, event_id, token)

    # 只从当前安装版本解析声明，不运行插件。
    def descriptor(self, plugin_id):
        return self.catalog.descriptor(plugin_id)

    # 静态环境资格与运行健康分开，状态查询不会启动 worker。
    def status(self, plugin_id):
        return self.catalog.status(plugin_id)

    # 管理目录依据磁盘状态，不合成固定官方候选。
    def list_plugins(self):
        return self.catalog.list_plugins()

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
        self.permissions.require(
            plugin_id, spec["active"], descriptor, action.get("uses", [])
        )
        return spec, root, descriptor, action

    # 请求型动作仍使用同一协调器作用域，避免回调游离于资源清单。
    def invoke(
        self, plugin_id, action_id, arguments, timeout=None, *, expected_generation=None
    ):
        return self.invoker.invoke(
            plugin_id,
            action_id,
            arguments,
            timeout,
            expected_generation=expected_generation,
        )

    # 长任务先准入和登记清理，再由协调线程启动 worker。
    def start_task(self, plugin_id, action_id, arguments, *, expected_generation=None):
        return self._start(
            plugin_id,
            action_id,
            arguments,
            "task",
            expected_generation=expected_generation,
        )

    # HTTP 入口固定判定执行方式时的代次，实际登记在 _start 内原子复核。
    def invoke_action(
        self, plugin_id, action_id, arguments, *, expected_generation=None
    ):
        with self._lock:
            generation = self._check_action_generation(plugin_id, expected_generation)
            _, _, descriptor = self.descriptor(plugin_id)
            action = next(
                (row for row in descriptor["actions"] if row["id"] == action_id), None
            )
            if action is None:
                raise ValueError("action_not_declared")
            run = self.start_task if action["execution"] == "task" else self.invoke
            confirm_background = action.get("background") is True
        if confirm_background:
            return self._start(
                plugin_id,
                action_id,
                arguments,
                "task",
                expected_generation=generation,
                confirm_background=True,
            )
        return run(plugin_id, action_id, arguments, expected_generation=generation)

    # 调用者持准入锁，旧调用可以省略代次。
    def _check_action_generation(self, plugin_id, expected_generation):
        generation = self._generations.get(plugin_id, 0)
        if expected_generation is not None and expected_generation != generation:
            raise ValueError("stale_generation")
        return generation

    # 参数校验同时复核稳定扩展点协议和插件声明。
    def _start(
        self,
        plugin_id,
        action_id,
        arguments,
        execution,
        timeout=None,
        *,
        pin=False,
        command_chain=None,
        expected_generation=None,
        confirm_background=False,
    ):
        # 原生确认等待期间不持准入锁，也不登记任务或占用资源。
        with self._lock:
            self._check_action_generation(plugin_id, expected_generation)
            if plugin_id in self._pending_interactions:
                raise ValueError("confirmation_pending")
            spec, _, descriptor, action = self._admit(plugin_id, action_id)
            if action["execution"] != execution:
                raise ValueError("action_execution_mismatch")
            if self._plugin_busy(plugin_id):
                raise ValueError("plugin_busy")
            arguments = validate_action_arguments(
                descriptor, action, copy.deepcopy(arguments)
            )
            interaction = action.get("interaction", "none")
            if interaction != "none" and (pin or command_chain is not None):
                raise ValueError("interaction_unsupported")
            # 普通对话框由安装授权覆盖，实际选择仍由宿主原生窗口完成。
            if interaction in ("none", "dialog") and not confirm_background:
                return self._start_admitted(
                    plugin_id,
                    action_id,
                    arguments,
                    execution,
                    timeout,
                    pin=pin,
                    command_chain=command_chain,
                )
            if pin or command_chain is not None:
                raise ValueError("interaction_unsupported")
            checker = self._user_gesture_check
            if checker is None:
                raise ValueError("user_gesture_required")
            revision = spec["active"]
            generation = self._generations.get(plugin_id, 0)
            self._pending_interactions.add(plugin_id)
        try:
            if checker(plugin_id, action_id) is not True:
                raise ValueError("user_gesture_required")
            with self._lock:
                current, _, declaration, _ = self._admit(plugin_id, action_id)
                if (
                    current["active"] != revision
                    or self._generations.get(plugin_id, 0) != generation
                    or declaration != descriptor
                    or checker is not self._user_gesture_check
                ):
                    raise ValueError("stale_generation")
                return self._start_admitted(
                    plugin_id,
                    action_id,
                    arguments,
                    execution,
                    timeout,
                    pin=pin,
                    command_chain=command_chain,
                )
        finally:
            with self._lock:
                self._pending_interactions.discard(plugin_id)

    def _start_admitted(
        self,
        plugin_id,
        action_id,
        arguments,
        execution,
        timeout=None,
        *,
        pin=False,
        command_chain=None,
    ):
        with self._lock:
            # 协调器只返回真实排空的记录，插件快照与其同步淘汰。
            prune = getattr(self.coordinator, "prune_plugin_records", None)
            if prune is not None:
                for key in prune():
                    scope = self._tasks.get(key)
                    if scope is not None and not scope.active and not scope.callbacks:
                        self._tasks.pop(key, None)
            spec, root, descriptor, action = self._admit(plugin_id, action_id)
            if action["execution"] != execution:
                raise ValueError("action_execution_mismatch")
            if self._plugin_busy(plugin_id):
                raise ValueError("plugin_busy")
            arguments = validate_action_arguments(
                descriptor, action, copy.deepcopy(arguments)
            )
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
                command_chain=command_chain or (plugin_id,),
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
                deadline_timer=None,
                cancel_timer=None,
                process_lease=None,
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
                kwargs = {"group": group}
                if pin:
                    self._trigger_pins.add(key)
                    kwargs["pin"] = True
                self.coordinator.start(
                    key, lambda context: self.task_runner.run(scope, context), **kwargs
                )
                deadline = (
                    action.get("deadline_seconds", 0) if execution == "task" else 0
                )
                if type(deadline) is int and deadline > 0:

                    def expire():
                        try:
                            self.cancel_task(key, force=True)
                        except (KeyError, ValueError, RuntimeError):
                            pass

                    timer = threading.Timer(deadline, expire)
                    timer.daemon = True
                    scope.deadline_timer = timer
                    timer.start()
            except BaseException:
                self._tasks.pop(key, None)
                self._trigger_pins.discard(key)
                raise
        return self.get_task(key)

    # 回调身份来自通道，不信任插件自报 plugin_id。
    def worker_call(self, plugin_id, method, params, generation=None):
        return self.callbacks.call(plugin_id, method, params, generation)

    # 通用进度不根据动作名或专属 status 字段推断图库变更。
    def worker_notify(self, plugin_id, method, params, generation=None):
        return self.callbacks.notify(plugin_id, method, params, generation)

    def worker_logs(self, plugin_id):
        return self.callbacks.logs(plugin_id)

    def task_logs(self, task_id):
        # 任务日志只返回同一任务身份的记录，避免把插件其他任务混入面板。
        with self._lock:
            scope = self._tasks.get(task_id)
            if scope is None:
                raise KeyError("task_missing")
            return self.callbacks.logs(scope.plugin_id, task_id)

    def export_worker_logs(self, plugin_id):
        return self.callbacks.export_logs(plugin_id)

    # 快照只暴露声明动作的公共状态，不返回配置或工作目录。
    def get_task(self, task_id):
        if self.environment_tasks.contains(task_id):
            return self.environment_tasks.host_status(task_id)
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

    def task_settled_state(self, task_id):
        # 协调器资源与回调都排空后才暴露可释放配额的终态。
        with self._lock:
            scope = self._tasks.get(task_id)
            if scope is None:
                raise KeyError("task_missing")
            if (
                scope.active
                or scope.callbacks
                or any(
                    owner.scope is scope and owner.scope.active
                    for owner in self._service_owners.values()
                )
            ):
                return None
            return self.coordinator.settled_state(task_id)

    def release_trigger_task(self, task_id):
        # 未排空不能解除 pin，更不能丢弃配额仍被占用的任务。
        with self._lock:
            if task_id not in self._trigger_pins:
                raise KeyError("trigger_task_missing")
            if self.task_settled_state(task_id) is None:
                return False
            self.coordinator.unpin(task_id)
            self._trigger_pins.remove(task_id)
            return True

    # 取消只请求停止，实际完成仍以协调器排空结果为准。
    def cancel_task(self, task_id, force=False):
        if self.environment_tasks.contains(task_id):
            return self.environment_tasks.host_status(task_id, cancel=True)
        with self._lock:
            scope = self._tasks[task_id]
            if not scope.active:
                return self.get_task(task_id)
            if not force and scope.action.get("task", {}).get("cancellable") is False:
                raise ValueError("task_not_cancellable")
            if scope.cancel_timer is not None:
                return self.get_task(task_id)
            self.coordinator.cancel(task_id)
            handle = scope.handle

            def enforce_deadline():
                with self._lock:
                    lease = scope.process_lease if scope.active else None
                if lease is not None:
                    try:
                        lease.kill()
                    except (OSError, RuntimeError):
                        logging.getLogger(__name__).exception(
                            "插件取消后进程树仍待回收"
                        )

            scope.cancel_timer = threading.Timer(5, enforce_deadline)
            scope.cancel_timer.daemon = True
            scope.cancel_timer.start()

        def request_cancel():
            try:
                handle.call("task.cancel", {"task_id": task_id}, timeout=5)
            except (OSError, RuntimeError):
                pass

        if handle is not None:
            threading.Thread(target=request_cancel, daemon=True).start()
        return self.get_task(task_id)

    # 升级和卸载先拒绝新任务并排空旧任务，再变更活动版本。
    @contextmanager
    def change(self, plugin_id, reason="change", *, drain=False, cancelled=None):
        with self._lock:
            if self._closed:
                raise RuntimeError("runtime_closed")
            if plugin_id in self._changing:
                raise RuntimeError("plugin_changing")
            self._changing.add(plugin_id)
            if drain:
                self._draining.add(plugin_id)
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
            if not drain:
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
                    if self._closed or (cancelled is not None and cancelled()):
                        raise RuntimeError("cancelled")
                    if drain:
                        self._changed.wait(0.25)
                    else:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise RuntimeError("plugin_busy")
                        self._changed.wait(remaining)
                if self._closed or (cancelled is not None and cancelled()):
                    raise RuntimeError("cancelled")
            if self.executor is not None:
                self.executor.stop(plugin_id)
            changed = True
            yield
        finally:
            with self._lock:
                self._changing.discard(plugin_id)
                self._draining.discard(plugin_id)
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
    def service_owner(self, plugin_id, service_id, operation, *, migrate=True):
        from .sessions import ServiceOwner

        return ServiceOwner(self, plugin_id, service_id, operation, migrate=migrate)

    # 原子核验目录、服务与配置，并登记 owner 以阻止并发版本变更。
    def reserve_service_scope(
        self, owner, plugin_id, service_id, operation, cancelled, *, migrate=True
    ):
        with self._lock:
            status = self.status(plugin_id)
            if not status["can_use"]:
                raise ValueError(status["reason"])
            if self._plugin_busy(plugin_id):
                raise ValueError("plugin_busy")
            spec, root, descriptor = self.descriptor(plugin_id)
            service = next(
                (row for row in descriptor["services"] if row["id"] == service_id),
                None,
            )
            if (
                service is None
                or service["protocol"] != "object-store"
                or service["version"] != 1
            ):
                raise ValueError("service_not_declared")
            if service.get("mode", "on_demand") != "on_demand":
                raise ValueError("service_mode_unsupported")
            self.permissions.require(
                plugin_id, spec["active"], descriptor, service.get("uses", [])
            )
            if migrate:
                self.migrate_settings(plugin_id)
            settings = self.settings.read(
                plugin_id, descriptor["settings"]["schema"], include_secrets=True
            )
            validate_value(settings, descriptor["settings"]["schema"])
            key = "plugin:%s:service:%s" % (plugin_id, uuid.uuid4())

            def service_stopping():
                return (
                    self._closed
                    or cancelled()
                    or operation.shutdown_deadline is not None
                )

            scope = SimpleNamespace(
                task_id=key,
                plugin_id=plugin_id,
                action_id=service_id,
                command_chain=(plugin_id,),
                package_dir=root,
                descriptor=descriptor,
                action={
                    "uses": service["uses"],
                    "interaction": service.get("interaction", "none"),
                },
                service=service,
                generation=self._generations.get(plugin_id, 0),
                revision=spec["active"],
                workspace=None,
                operation=operation,
                active=True,
                accepting_callbacks=True,
                callbacks=0,
                service_stopping=service_stopping,
                cancel_requested=lambda: service_stopping()
                or operation.cancel_requested,
                settings=settings,
            )
            owner.scope = scope
            self._service_owners[key] = owner
            return scope

    # 注册进程租约后启动当前作用域 worker，并记录同一版本健康状态。
    def start_service_worker(self, scope, register_process):
        try:
            self.permissions.require(
                scope.plugin_id,
                scope.revision,
                scope.descriptor,
                scope.action.get("uses", []),
            )
            handle = self.executor.start(
                scope.plugin_id,
                scope.package_dir,
                scope.descriptor,
                scope.generation,
                register_process=register_process,
                grants=self.permissions.grants(
                    scope.plugin_id, scope.revision, scope.descriptor
                ),
                points=point_specs(),
                features=self._worker_features(scope.descriptor),
            )
        except BaseException as error:
            if not scope.cancel_requested():
                self._mark_worker_failed(scope, type(error).__name__)
            raise
        self._mark_worker_healthy(scope)
        return _AuthorizedServiceHandle(self, scope, handle)

    # 拒绝新回调并等待已登记回调退出，不向调用方暴露锁。
    def drain_service_callbacks(self, scope):
        self.callbacks.stop_accepting(scope)
        self.callbacks.wait_drained(scope)

    # 只有调用方确认租约和工作区清理成功后才能释放版本变更门禁。
    def release_service_scope(self, owner, scope):
        with self._changed:
            if self._service_owners.get(scope.task_id) is not owner:
                raise ValueError("service_owner_mismatch")
            if scope.accepting_callbacks or scope.callbacks:
                raise ValueError("service_callbacks_active")
            scope.settings = None
            self.services.close_path_scope(scope)
            scope.active = False
            self._service_owners.pop(scope.task_id)
            self._changed.notify_all()

    # 安装数据和业务运行分离；准备失败不停止现有版本。
    def install_zip(self, path, source=None, *, cancelled=None):
        return self.installer.install_zip(path, source, cancelled=cancelled)

    # 只有显式用户操作才访问发行源，普通目录查询不进行网络请求。
    def inspect_github(self, repo, ref, plugin_id):
        return self.installer.inspect_github(repo, ref, plugin_id)

    # 只返回官方 Release 的候选元数据。
    def discover_github(self):
        return self.installer.discover_github()

    # 下载/静态验证不变更活动版本；成功后复用同一安装事务与排空门禁。
    def install_github(
        self, repo, ref, plugin_id, asset_name, *, preview=None, cancelled=None
    ):
        return self.installer.install_github(
            repo,
            ref,
            plugin_id,
            asset_name,
            preview=preview,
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

    def settings_read(self, plugin_id):
        # 保持原值投影与需重新选择的旧路径分开，供 HTTP DTO 展示。
        with self._lock:
            _, _, descriptor = self.descriptor(plugin_id)
            schema = descriptor["settings"]["schema"]
            values = self.migrate_settings(plugin_id)
            return {
                "schema": localize_descriptor(
                    descriptor, self.config.get("language", "zh-CN")
                )["settings"]["schema"],
                "values": values,
                "migration_required": self.settings.path_grant_migration_required(
                    plugin_id, schema
                ),
            }

    # 列出能力实例及惰性状态，不把对象存储类型从插件 ID 推导出来。
    def object_stores(self):
        return self.connections.object_stores()

    # 策略写入经服务目录和当前运行代次核验。
    def save_sync_policy(self, plugin_id, service_id, generation, policy):
        return self.connections.save_policy(plugin_id, service_id, generation, policy)

    # 用户明确选择或清空后记录完成意图，旧值不会再次自动覆盖。
    def select_connection(self, reference, *, enabled_only=False):
        return self.connections.select(reference, enabled_only=enabled_only)

    # 旧选择的匹配值和必要参数补丁均来自插件，宿主不认识别名。
    def resolve_connection(self):
        return self.connections.resolve()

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
            self.config.save_patch({"disabled_plugins": sorted(disabled)})
            return self.status(plugin_id)

    # 卸载保留插件数据及已导入图库。
    def uninstall(self, plugin_id):
        return self.installer.uninstall(plugin_id)

    # 从现有不可变版本切换，不接受任意磁盘路径。
    def activate(self, plugin_id, revision):
        return self.installer.activate(plugin_id, revision)

    # 退出由容器先排空协调器，之后关闭通用执行器。
    def shutdown(self):
        with self._changed:
            self._closed = True
            self._changed.notify_all()
        if self.executor is not None:
            self.executor.shutdown()
