from ohmymeme_plugin_sdk.descriptor import validate_action_result

from ohmymeme.application.plugin.points import point_specs


class PluginTaskRunner:
    # 负责一个已准入任务的 worker、工作区及实际排空。
    def __init__(
        self,
        condition,
        workspaces,
        coordinator,
        permissions,
        callbacks,
        services,
        executor,
        is_obsolete,
        mark_healthy,
        mark_failure,
        features,
    ):
        self._condition = condition
        self._workspaces = workspaces
        self._coordinator = coordinator
        self._permissions = permissions
        self._callbacks = callbacks
        self._services = services
        self._executor = executor
        self._is_obsolete = is_obsolete
        self._mark_healthy = mark_healthy
        self._mark_failure = mark_failure
        self._features = features

    def run(self, scope, operation):
        scope.operation = operation
        leases = []

        def register(lease):
            # 握手阻塞之前登记进程和释放函数。
            operation.register_process(lease)
            operation.register_temp(lease.release)
            leases.append(lease)
            with self._condition:
                scope.process_lease = lease
            if operation.cancel_requested:
                lease.kill()
                raise ValueError("cancelled")

        try:
            workspace = self._workspaces.create("task")

            def cleanup_workspace():
                # 即使其他清理失败，重试时也不能提前删除工作区。
                for lease in leases:
                    lease.release()
                self._callbacks.wait_drained(scope)
                workspace.cleanup()

            operation.register_temp(cleanup_workspace)
            scope.workspace = workspace.path
            with self._condition:
                obsolete = self._is_obsolete(scope)
            if operation.cancel_requested or obsolete:
                self._coordinator.cancel(scope.task_id)
                return
            self._permissions.require(
                scope.plugin_id,
                scope.revision,
                scope.descriptor,
                scope.action.get("uses", []),
            )
            scope.handle = self._executor().start(
                scope.plugin_id,
                scope.package_dir,
                scope.descriptor,
                scope.generation,
                register_process=register,
                grants=self._permissions.grants(
                    scope.plugin_id, scope.revision, scope.descriptor
                ),
                points=point_specs(),
                features=self._features(scope.descriptor),
            )
            if operation.cancel_requested:
                return
            self._mark_healthy(scope)
            result = scope.handle.call(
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
            # 任务快照只发布通过协议校验的结果。
            scope.result = validate_action_result(
                scope.descriptor, scope.action, result, scope.arguments
            )
        except Exception as error:
            if operation.cancel_requested:
                scope.result = None
                return
            failure = getattr(error, "code", None)
            scope.error = {
                "channel_closed": "worker_exited",
                "timeout": "worker_timeout",
            }.get(failure, getattr(error, "reason", type(error).__name__))
            scope.result = None
            startup_or_transport = scope.handle is None or failure in (
                "channel_closed",
                "timeout",
            )
            reason = getattr(error, "reason", None)
            if startup_or_transport and reason not in (
                "worker_busy",
                "runtime_closed",
                "plugin_changing",
            ):
                self._mark_failure(scope, scope.error)
            operation.fail(scope.error)
        finally:
            try:
                with self._condition:
                    if scope.deadline_timer is not None:
                        scope.deadline_timer.cancel()
                    self._callbacks.stop_accepting(scope)
                for lease in leases:
                    lease.release()
            except Exception:
                scope.error = "resource_cleanup_failed"
                scope.result = None
                raise
            finally:
                self._callbacks.wait_drained(scope)
                with self._condition:
                    self._services.close_path_scope(scope)
                    if getattr(scope, "cancel_timer", None) is not None:
                        scope.cancel_timer.cancel()
                    scope.active = False
                    scope.handle = None
                    scope.arguments = None
                    scope.settings = None
                    self._condition.notify_all()
