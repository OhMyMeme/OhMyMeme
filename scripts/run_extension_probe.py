import argparse
import json
import os
import tempfile
import threading
from pathlib import Path

from ohmymeme_plugin_sdk import load_descriptor

from ohmymeme.core.plugins.isolated_runtime import IsolatedRuntime, Supervisor


def run_probe(runtime_root, package_root, action, work_root, arguments=None):
    # 仅执行显式临时原型输入，不查询用户图库或真实账号目录。
    work_root = Path(work_root)
    work_root.mkdir(parents=True, exist_ok=True)
    descriptor = load_descriptor(package_root)
    runtime = IsolatedRuntime(runtime_root)
    plan = runtime.resolve_descriptor(descriptor, package_root)
    supervisor = Supervisor(runtime)
    try:
        with tempfile.TemporaryDirectory(
            prefix="extension-probe-", dir=work_root
        ) as workspace:
            handle = supervisor.start(
                descriptor["id"], package_root, descriptor, "local-probe"
            )
            lease = handle.process_lease()
            try:
                result = handle.call(
                    "action.invoke",
                    {
                        "action": action,
                        "task_id": "local-probe",
                        "arguments": arguments or {},
                        "workspace": workspace,
                        "settings": {},
                        "secrets": {},
                    },
                    timeout=60,
                )
            finally:
                lease.release()
            return {
                "kind": "local-isolated-prototype",
                "release_verified": False,
                "runtime_root": str(Path(runtime_root).resolve()),
                "package_root": str(Path(package_root).resolve()),
                "payload_root": str(plan.payloadroot),
                "payload_digest": plan.digest,
                "result": result,
            }
    finally:
        supervisor.shutdown()


def _process_running(pid):
    # 只检查本次探针上报的子进程，PID 不用于终止任意系统进程。
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x00100000, False, pid)
        if not handle:
            if ctypes.get_last_error() == 87:
                return False
            raise OSError(ctypes.get_last_error(), "cannot inspect probe process")
        try:
            return kernel.WaitForSingleObject(handle, 5000) == 258
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def run_lifecycle_probe(runtime_root, package_root, work_root):
    # 仅显式 opt-in 的本机原型；没有冻结、安装或设备验收副作用。
    from ohmymeme.core.plugins.runtime.channel import RpcError

    descriptor = load_descriptor(package_root)
    results = {}
    work_root = Path(work_root)
    work_root.mkdir(parents=True, exist_ok=True)
    for action in ("wait", "blocked"):
        observed, ready = {}, threading.Event()
        outcomes = []

        def notify(plugin_id, generation, method, params):
            # 观察公共进度帧，不从插件外读取进程状态。
            if method == "progress":
                observed.update(params.get("value", {}))
                ready.set()

        supervisor = Supervisor(IsolatedRuntime(runtime_root), on_notification=notify)
        thread = None
        try:
            with tempfile.TemporaryDirectory(
                prefix="lifecycle-", dir=work_root
            ) as workspace:
                handle = supervisor.start(
                    descriptor["id"], package_root, descriptor, "lifecycle"
                )
                lease = handle.process_lease()

                def call():
                    # 主线程仍能请求取消或杀死整树，动作线程记录真实响应。
                    try:
                        handle.call(
                            "action.invoke",
                            {
                                "action": action,
                                "task_id": "lifecycle-task",
                                "arguments": {},
                                "workspace": workspace,
                                "settings": {},
                                "secrets": {},
                            },
                            timeout=30,
                        )
                        outcomes.append("unexpected_success")
                    except RpcError as error:
                        outcomes.append(str(error.code))
                    except (OSError, RuntimeError) as error:
                        outcomes.append(type(error).__name__)

                thread = threading.Thread(target=call)
                thread.start()
                if not ready.wait(15):
                    raise RuntimeError("probe did not reach active state")
                if action == "wait":
                    handle.call("task.cancel", {"task_id": "lifecycle-task"}, timeout=5)
                    thread.join(10)
                    if thread.is_alive() or outcomes != ["task_cancelled"]:
                        raise RuntimeError(
                            "cooperative cancellation failed: " + repr(outcomes)
                        )
                    lease.release()
                else:
                    lease.kill()
                    lease.wait(timeout=10)
                    thread.join(10)
                    if thread.is_alive() or _process_running(observed["child_pid"]):
                        raise RuntimeError("worker process tree did not exit")
                if lease.poll() is None or _process_running(observed["worker_pid"]):
                    raise RuntimeError("worker resource lease not drained")
                results[action] = {
                    "ok": True,
                    "observed": observed,
                    "outcomes": outcomes,
                }
        finally:
            supervisor.shutdown()
            if thread is not None:
                thread.join(10)
    return {
        "kind": "source-isolated-lifecycle-prototype",
        "release_verified": False,
        "checks": results,
    }


def main():
    # 命令行不隐式下载、安装、构建或寻找开发环境依赖。
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime-root", required=True)
    parser.add_argument("--package-root", required=True)
    parser.add_argument("--action")
    parser.add_argument("--lifecycle", action="store_true")
    parser.add_argument("--work-root", required=True)
    parser.add_argument("--report", required=True)
    parser.add_argument("--arguments", default="{}")
    args = parser.parse_args()
    arguments = json.loads(args.arguments)
    if not isinstance(arguments, dict):
        parser.error("arguments must be an object")
    if args.lifecycle:
        report = run_lifecycle_probe(
            args.runtime_root, args.package_root, args.work_root
        )
    else:
        if not args.action:
            parser.error("action is required unless --lifecycle is selected")
        report = run_probe(
            args.runtime_root, args.package_root, args.action, args.work_root, arguments
        )
    output = Path(args.report)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
