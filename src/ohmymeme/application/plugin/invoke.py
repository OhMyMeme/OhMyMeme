class PluginInvoker:
    # 负责 request 超时及其终态语义，任务执行交给任务协调器。
    def __init__(self, descriptor, start, wait, get_task, cancel):
        self.descriptor = descriptor
        self.start = start
        self.wait = wait
        self.get_task = get_task
        self.cancel = cancel

    def timeout(self, plugin_id, action_id):
        # 声明不可读时仍由准入路径返回具体错误。
        try:
            _, _, descriptor = self.descriptor(plugin_id)
            action = next(
                (row for row in descriptor["actions"] if row["id"] == action_id), None
            )
        except (KeyError, OSError, RuntimeError, ValueError):
            action = None
        value = (action or {}).get("timeout_seconds")
        return value if type(value) is int and value > 0 else 30

    def invoke(
        self, plugin_id, action_id, arguments, timeout=None, *, expected_generation=None
    ):
        # 超时只请求取消，不将取消视为资源已排空。
        if timeout is None:
            timeout = self.timeout(plugin_id, action_id)
        ref = self.start(
            plugin_id,
            action_id,
            arguments,
            "request",
            timeout,
            expected_generation=expected_generation,
        )
        self.wait(ref["task_id"], timeout)
        result = self.get_task(ref["task_id"])
        if result["state"] not in ("completed", "failed", "cancelled"):
            self.cancel(ref["task_id"])
            raise RuntimeError("request_timeout")
        if result["error"]:
            raise RuntimeError(result["error"])
        if result["state"] == "cancelled":
            raise RuntimeError("request_cancelled")
        return result["result"]
