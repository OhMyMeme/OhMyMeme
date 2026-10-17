from copy import deepcopy

from .contracts import TaskCancelled
from .validation import validate_json


class PluginContext:
    # 注入任务作用域回调；不持有宿主配置、图库或传输实现。
    def __init__(self, task_id, call, report=None, log=None, cancelled=None, uses=()):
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

    # 只调用本动作声明的公共服务，宿主仍须复核作用域和授权。
    def call(self, service, method, arguments, timeout=None):
        self.check_cancelled()
        if service not in self._uses:
            raise ValueError("service: not declared in uses")
        if not isinstance(method, str) or not method:
            raise ValueError("method: expected non-empty string")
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
