from copy import deepcopy
from functools import wraps

from .contracts import TaskCancelled
from .descriptor import GROUPED_IMPORT, PYTHON_ENVIRONMENT, python_requirements
from .validation import validate_json


class PluginContext:
    # 注入任务作用域回调；不持有宿主配置、图库或传输实现。
    def __init__(
        self, task_id, call, report=None, log=None, cancelled=None, uses=(),
        host=None, command=None,
    ):
        if not isinstance(task_id, str) or not task_id:
            raise ValueError("task_id: expected non-empty string")
        callbacks = (call, report, log, cancelled)
        if not callable(call) or any(
            item is not None and not callable(item) for item in callbacks[1:]
        ):
            raise ValueError("context: expected callbacks")
        if isinstance(uses, str):
            raise ValueError("uses: expected service collection")
        uses = tuple(uses)
        if any(not isinstance(item, str) or not item for item in uses):
            raise ValueError("uses: expected service names")
        self.task_id = task_id
        self._call = call
        self._report = report
        self._log = log
        self._cancelled = cancelled
        self._uses = frozenset(uses)
        if host is not None:
            if type(host) is not dict:
                raise ValueError("host: expected object")
            validate_json(host)
        self._host = deepcopy(host or {})
        self._command = command

    @property
    def host(self):
        return deepcopy(self._host)

    # 仅根据协商快照检查能力，不推测宿主提供的接口。
    def supports(self, feature):
        return isinstance(feature, str) and feature in self._host.get("features", [])

    # 提交候选构建后返回，当前 worker 应结束本次调用以释放旧环境。
    def install_python(self, requirements):
        if not self.supports(PYTHON_ENVIRONMENT):
            raise ValueError("python environment: unsupported")
        return self.call(PYTHON_ENVIRONMENT, "install", {
            "requirements": python_requirements(requirements),
        })

    # 查询独立安装任务结果，可在后续显式操作中使用新环境。
    def python_install_status(self, task_id):
        return self.call(PYTHON_ENVIRONMENT, "status", {"task_id": task_id})

    # 取消本插件的候选构建或待切换任务。
    def cancel_python_install(self, task_id):
        return self.call(PYTHON_ENVIRONMENT, "cancel", {"task_id": task_id})

    # 回滚也是异步代次切换，复用同一任务状态与取消接口。
    def rollback_python_environment(self):
        return self.call(PYTHON_ENVIRONMENT, "rollback", {})

    # 命令必须经过宿主复核依赖、权限和目标状态。
    def command(self, command_id, arguments):
        self.check_cancelled()
        if (not isinstance(command_id, str) or not command_id
                or type(arguments) is not dict):
            raise ValueError("command: invalid arguments")
        validate_json(arguments)
        if self._command is None or not self.supports("x-commands"):
            raise ValueError("command: unsupported")
        result = self._command(command_id, deepcopy(arguments))
        validate_json(result)
        return deepcopy(result)

    # 查询取消标志；取消并不表示宿主已经排空任务。
    def cancelled(self):
        value = False if self._cancelled is None else self._cancelled()
        if type(value) is not bool:
            raise ValueError("cancelled callback: expected boolean")
        return value

    # 在业务阻塞点前检查取消。
    def check_cancelled(self):
        if self.cancelled():
            raise TaskCancelled("task cancelled")

    # 路径引用只能由宿主解析；引用本身不是文件路径。
    def resolve_path(self, grant_id, mode):
        from pathlib import Path, PureWindowsPath

        if type(grant_id) is not str or not grant_id:
            raise ValueError("migration_required")
        if Path(grant_id).is_absolute() or PureWindowsPath(grant_id).is_absolute():
            raise ValueError("migration_required")
        if mode not in ("read", "write", "execute"):
            raise ValueError("invalid_path_mode")
        result = self.call("resource@1", "path.resolve", {
            "grant_id": grant_id, "mode": mode,
        })
        if type(result) is not dict or type(result.get("path")) is not str:
            raise ValueError("invalid_path_grant_result")
        if not Path(result["path"]).is_absolute():
            raise ValueError("invalid_path_grant_result")
        return result["path"]

    # 只调用本动作声明的公共服务，宿主仍须复核作用域和授权。
    def call(self, service, method, arguments, timeout=None):
        self.check_cancelled()
        if service not in self._uses:
            raise ValueError("service: not declared in uses")
        if not isinstance(method, str) or not method:
            raise ValueError("method: expected non-empty string")
        if (service == "library.import@1" and method == "import_grouped_batch"
                and not self.supports(GROUPED_IMPORT)):
            raise ValueError("grouped_import_unsupported: upgrade host")
        if type(arguments) is not dict:
            raise ValueError("arguments: expected object")
        validate_json(arguments)
        if timeout is not None:
            validate_json(timeout)
            if type(timeout) not in (int, float) or timeout <= 0:
                raise ValueError("timeout: expected positive finite number")
        result = self._call(service, method, deepcopy(arguments), timeout=timeout)
        validate_json(result)
        return deepcopy(result)

    # 发送独立 JSON 进度快照，不改变调用方的对象。
    def report(self, progress):
        if type(progress) is not dict:
            raise ValueError("progress: expected object")
        validate_json(progress)
        if self._report is not None:
            self._report(deepcopy(progress))

    # 发送基础日志；脱敏和日志持久化由接收端负责。
    def log(self, level, message):
        if level not in ("debug", "info", "warning", "error"):
            raise ValueError("level: unsupported log level")
        if type(message) is not str:
            raise ValueError("message: expected string")
        if self._log is not None:
            self._log(level, message)


def logged_action(name, handler):
    # 为 action 提供统一生命周期日志，不记录参数、密钥或异常原文。
    @wraps(handler)
    def run(context, arguments):
        context.log("info", "%s 开始" % name)
        try:
            result = handler(context, arguments)
        except Exception as error:
            from .contracts import TaskCancelled

            if isinstance(error, TaskCancelled):
                context.log("info", "%s 已取消" % name)
            else:
                context.log("error", "%s 失败" % name)
            raise
        context.log("info", "%s 完成" % name)
        return result

    return run
