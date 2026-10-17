import os
import subprocess
import sys
import time


class Plugin:
    # 只注册合成插件的生命周期探针，不依赖具体业务来源。
    def register(self, registrar):
        registrar.action("wait", self.wait)
        registrar.action("blocked", self.blocked)

    # 可协作取消的真实 worker 任务。
    def wait(self, context, arguments):
        context.report({"phase": "waiting", "worker_pid": os.getpid()})
        while True:
            context.check_cancelled()
            time.sleep(0.01)

    # 模拟不协作任务，只有整棵进程树回收才能结束后代。
    def blocked(self, context, arguments):
        child = subprocess.Popen(
            [sys.executable, "-I", "-S", "-c", "import time; time.sleep(90)"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        context.report(
            {"phase": "blocked", "worker_pid": os.getpid(), "child_pid": child.pid}
        )
        while True:
            time.sleep(0.05)


def create_plugin():
    # 每次启动返回独立注册实例。
    return Plugin()
