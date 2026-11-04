# 本机探针：run 为显式临时原型，device 默认无界面，--gui 使用完整桌面，均不是发布批准。

import argparse
import json
import logging
import os
import re
import shutil
import socket
import tempfile
import threading
import time
import uuid
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[2]
DEFAULT_STAGE = Path(os.environ.get("TEMP", str(Path.home()))) / "opencode" / "w-stage"
DEFAULT_WORK = Path(os.environ.get("TEMP", str(Path.home()))) / "opencode" / "w-probe"
READONLY_TOKENS = ("check", "env", "environment", "status", "inspect", "get_progress")
FORBIDDEN_USES = ("library.import@1",)
ACTION_TIMEOUT = 30
STAGE_ZIP = re.compile(r"OhMyMeme-extension-(.+)-v[^-]+-deps\.zip")


# 稳定失败原因供 CLI 与测试消费。
class ProbeError(ValueError):
    # 保留短码。
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


# 真实用户数据目录只用于拒绝写入，不读取其中任何文件。
def user_data_roots(environ=None):
    environ = os.environ if environ is None else environ
    roots = []
    for name in ("APPDATA", "LOCALAPPDATA"):
        value = environ.get(name)
        if value:
            roots.append(Path(value) / "OhMyMeme")
    home = environ.get("USERPROFILE") or str(Path.home())
    roots.append(Path(home) / "AppData" / "Roaming" / "OhMyMeme")
    roots.append(Path(home) / "AppData" / "Local" / "OhMyMeme")
    return roots


# work 必须是仓库与真实用户数据之外的独立目录，且删除时不会波及 stage。
def resolve_work(value, stage, environ=None):
    work = Path(value).expanduser().resolve()
    if work.parent == work:
        raise ProbeError("work_root_rejected")
    if work == REPOSITORY or work.is_relative_to(REPOSITORY):
        raise ProbeError("work_inside_repository")
    if REPOSITORY.is_relative_to(work):
        raise ProbeError("work_contains_repository")
    for root in user_data_roots(environ):
        try:
            root = root.resolve()
        except OSError:
            continue
        if work == root or work.is_relative_to(root):
            raise ProbeError("work_inside_user_data")
    stage = Path(stage).expanduser().resolve()
    if work == stage or stage.is_relative_to(work):
        raise ProbeError("work_conflicts_stage")
    return work


# 每次运行前只重建 work 自身，不触碰其他位置。
def clear_work(work):
    work = Path(work)
    if work.exists() or work.is_symlink():
        if work.is_symlink() or work.is_junction():
            raise ProbeError("work_unsafe_path")
        shutil.rmtree(work)
    work.mkdir(parents=True)
    return work


# 在导入宿主模块前把用户目录与临时目录指向 work 内。
def isolate_environment(work, environ=None):
    environ = os.environ if environ is None else environ
    work = Path(work)
    paths = {
        "appdata": work / "appdata",
        "localappdata": work / "localappdata",
        "temp": work / "temp",
    }
    for path in paths.values():
        path.mkdir(parents=True, exist_ok=True)
    environ["APPDATA"] = str(paths["appdata"])
    environ["LOCALAPPDATA"] = str(paths["localappdata"])
    environ["TEMP"] = str(paths["temp"])
    environ["TMP"] = str(paths["temp"])
    tempfile.tempdir = None
    return paths


# 只读语义按动作名匹配，任务型与写入型动作一律不调用。
def select_readonly_actions(descriptor):
    selected = []
    for action in descriptor.get("actions") or []:
        if not isinstance(action, dict):
            continue
        action_id = action.get("id")
        if not isinstance(action_id, str) or not action_id:
            continue
        if action.get("execution") != "request":
            continue
        if not any(
            token in action_id.casefold().replace("-", "_") for token in READONLY_TOKENS
        ):
            continue
        schema = action.get("input_schema")
        if not isinstance(schema, dict):
            continue
        if schema.get("required"):
            continue
        uses = action.get("uses") or []
        if any(
            isinstance(item, str)
            and (item in FORBIDDEN_USES or "network" in item.casefold())
            for item in uses
        ):
            continue
        selected.append(action)
    return selected


# 只传保守参数：可选布尔一律关闭，路径类指向 work 内的空沙箱目录。
def sandbox_arguments(action, sandbox):
    schema = action.get("input_schema")
    if not isinstance(schema, dict):
        return {}
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return {}
    sandbox = str(sandbox)
    arguments = {}
    for name in sorted(properties):
        spec = properties[name]
        if not isinstance(spec, dict):
            continue
        if spec.get("type") == "boolean":
            arguments[name] = False
        elif spec.get("type") == "string" and name.casefold().endswith(
            ("_path", "_root", "_dir")
        ):
            arguments[name] = sandbox
    return arguments


# 稳定错误码优先取异常自带 reason，其次取短文本。
def error_text(error):
    reason = getattr(error, "reason", None)
    if isinstance(reason, str) and reason:
        return reason
    text = str(error).strip()
    if text and "\n" not in text and len(text) <= 200:
        return text
    return type(error).__name__


# 优先读取 W1 的 report.json，缺失时按 ZIP 命名枚举。
def stage_entries(stage, only=None):
    stage = Path(stage)
    entries = []
    report_path = stage / "report.json"
    if report_path.is_file():
        try:
            document = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ProbeError("stage_report_invalid") from error
        for item in document.get("entries") or []:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            value = item.get("zip")
            entries.append(
                {"id": item["id"], "zip": str(value) if isinstance(value, str) else ""}
            )
    else:
        zips = stage / "zips"
        for path in sorted(zips.glob("OhMyMeme-extension-*-deps.zip")):
            match = STAGE_ZIP.fullmatch(path.name)
            if match is not None:
                entries.append({"id": match.group(1), "zip": str(path)})
    if only:
        wanted = [value.strip() for value in only.split(",") if value.strip()]
        known = {entry["id"] for entry in entries}
        entries = [entry for entry in entries if entry["id"] in wanted]
        for value in wanted:
            if value not in known:
                entries.append({"id": value, "zip": ""})
    if not entries:
        raise ProbeError("plugin_not_staged")
    for entry in entries:
        entry["staged"] = bool(entry["zip"]) and Path(entry["zip"]).is_file()
    return entries


# 探针不执行导入，任何写图库回调都明确失败。
class _NoImportSink:
    def import_batch(self, requests, cancelled=None):
        raise RuntimeError("probe_no_import")


def _sink_factory():
    return _NoImportSink()


# 只装配 ExtensionHost 需要的依赖，不构造数据库、托盘、热键与同步。
class ProbeHost:
    def __init__(self, work, stage):
        from ohmymeme.app.extension_host import ExtensionHost
        from ohmymeme.app.operation_coordinator import OperationCoordinator
        from ohmymeme.core.config import Config
        from ohmymeme.core.plugins.isolated_runtime import IsolatedRuntime, Supervisor

        work = Path(work)
        self.config = Config(work / "config.json", work / "data")
        self.config.set("dependency_probe", False)
        self.coordinator = OperationCoordinator()
        self.host = ExtensionHost(self.config, self.coordinator, _sink_factory)
        self.runtime = IsolatedRuntime(Path(stage) / "runtime")
        self.logs = {}

        def on_request(plugin_id, generation, method, params):
            # 通道身份与代次由监管器绑定。
            return self.host.worker_call(
                plugin_id, method, params, generation=generation
            )

        def on_notification(plugin_id, generation, method, params):
            # stderr 保留为探针证据，进度与日志仍交给公共任务状态。
            if method == "log":
                message = params.get("message")
                if isinstance(message, str):
                    lines = self.logs.setdefault(plugin_id, [])
                    lines.append(message[:500])
                    del lines[:-20]
            self.host.worker_notify(plugin_id, method, params, generation=generation)

        self.supervisor = Supervisor(
            self.runtime,
            on_request=on_request,
            on_notification=on_notification,
        )
        self.host.attach_executor(self.supervisor, self.runtime)

    def close(self):
        self.coordinator.shutdown()
        self.host.shutdown()


# 单插件失败只记录错误，不中断其余插件。
def _probe_plugin(target, entry, sandbox):
    plugin_id = entry["id"]
    row = {
        "id": plugin_id,
        "installed": False,
        "dependencies_materialized": False,
        "can_use": False,
        "environment_compatible": False,
        "reason": "",
        "worker_started": False,
        "worker_initialized": False,
        "worker_stopped": True,
        "actions_called": [],
        "payload_digest": "",
        "error": "",
    }
    zip_path = Path(entry.get("zip") or "")
    if not entry.get("staged") or not zip_path.is_file():
        row["error"] = "stage_zip_missing"
        return row
    try:
        spec = target.host.install_zip(zip_path)
        row["installed"] = True
        installed_id = spec.get("id")
        if isinstance(installed_id, str) and installed_id != plugin_id:
            row["id"] = installed_id
            plugin_id = installed_id
    except Exception as error:
        row["error"] = error_text(error)
        return row
    try:
        status = target.host.status(plugin_id)
        dependencies = status.get("dependencies") or {}
        row["dependencies_materialized"] = bool(dependencies.get("materialized"))
        row["environment_compatible"] = bool(status.get("environment_compatible"))
        row["can_use"] = bool(status.get("can_use"))
        row["reason"] = status.get("reason") or ""
        generation = status.get("generation", 0)
    except Exception as error:
        row["error"] = error_text(error)
        return row
    if not row["can_use"]:
        row["error"] = row["reason"] or "not_usable"
        return row

    handle = None
    try:
        spec = target.host.packages.resolve(plugin_id)
        _, root, descriptor = target.host.descriptor(plugin_id)
        handle = target.supervisor.start(
            plugin_id, Path(spec["package_dir"]), descriptor, generation
        )
        row["worker_started"] = True
        row["worker_initialized"] = True
        row["worker_stopped"] = False
        row["payload_digest"] = (
            getattr(getattr(handle, "spec", None), "digest", "") or ""
        )
    except Exception as error:
        row["error"] = error_text(error)
        return row

    try:
        for action in select_readonly_actions(descriptor):
            arguments = sandbox_arguments(action, sandbox)
            started = time.monotonic()
            outcome = {
                "id": action["id"],
                "ok": False,
                "error": "",
                "arguments": arguments,
            }
            try:
                target.host.invoke(
                    plugin_id, action["id"], arguments, timeout=ACTION_TIMEOUT
                )
                outcome["ok"] = True
            except Exception as error:
                outcome["error"] = error_text(error)
            outcome["seconds"] = round(time.monotonic() - started, 2)
            row["actions_called"].append(outcome)
    finally:
        try:
            target.supervisor.stop(plugin_id)
        except Exception as error:
            row["error"] = row["error"] or error_text(error)

    process = getattr(handle, "process", None)
    deadline = time.monotonic() + 5
    while (
        process is not None and process.poll() is None and time.monotonic() < deadline
    ):
        time.sleep(0.05)
    row["worker_stopped"] = process is None or process.poll() is not None
    if not row["worker_stopped"]:
        row["error"] = row["error"] or "worker_not_reclaimed"
    if getattr(handle, "lease_count", 0):
        row["error"] = row["error"] or "lease_not_released"
    return row


# 把本次插件 worker 的 stderr 尾部附加为证据，失败时短暂等待排空。
def probe_plugin(target, entry, sandbox):
    row = _probe_plugin(target, entry, sandbox)
    logs = getattr(target, "logs", None)
    if not isinstance(logs, dict):
        return row
    if row["installed"] and row["can_use"] and not row["worker_started"]:
        deadline = time.monotonic() + 2
        while not logs.get(row["id"]) and time.monotonic() < deadline:
            time.sleep(0.05)
    row["worker_log"] = list(logs.get(row["id"], []))
    return row


# 探针总入口：组装、逐插件探测、汇总报告。
def run(stage, work, only=None, assembler=None):
    stage = Path(stage).resolve()
    work = Path(work).resolve()
    entries = stage_entries(stage, only)
    sandbox = work / "sandbox"
    sandbox.mkdir(parents=True, exist_ok=True)
    report = {
        "schema_version": 1,
        "release_verified": False,
        "runtime_execution": "local-isolated-prototype",
        "stage": str(stage),
        "work": str(work),
        "library_bound": False,
        "dialog_bound": False,
        "entries": [],
    }
    try:
        target = (
            assembler(work, stage) if assembler is not None else ProbeHost(work, stage)
        )
    except Exception as error:
        code = error_text(error)
        report["error"] = code
        for entry in entries:
            report["entries"].append(
                {
                    "id": entry["id"],
                    "installed": False,
                    "dependencies_materialized": False,
                    "can_use": False,
                    "environment_compatible": False,
                    "reason": "",
                    "worker_started": False,
                    "worker_initialized": False,
                    "worker_stopped": True,
                    "actions_called": [],
                    "payload_digest": "",
                    "worker_log": [],
                    "error": "probe_assembly_failed: " + code,
                }
            )
        return report
    try:
        for entry in entries:
            try:
                report["entries"].append(probe_plugin(target, entry, sandbox))
            except Exception as error:
                report["entries"].append(
                    {
                        "id": entry["id"],
                        "installed": False,
                        "dependencies_materialized": False,
                        "can_use": False,
                        "environment_compatible": False,
                        "reason": "",
                        "worker_started": False,
                        "worker_initialized": False,
                        "worker_stopped": True,
                        "actions_called": [],
                        "payload_digest": "",
                        "worker_log": [],
                        "error": "probe_failed: " + error_text(error),
                    }
                )
    finally:
        target.close()
    return report


# 全部安装成功且 worker 启动成功才返回 0。
def exit_code(report):
    entries = report.get("entries") or []
    if not entries or report.get("error"):
        return 1
    if all(entry.get("installed") and entry.get("worker_started") for entry in entries):
        return 0
    return 1


# GUI 独占本轮目录；重启只允许使用带有本工具身份记录的目录。
def gui_work(value, stage, resume=False):
    work = resolve_work(value, stage)
    stage = Path(stage).resolve()
    if work.is_relative_to(stage):
        raise ProbeError("work_conflicts_stage")
    if any(path.is_symlink() or path.is_junction() for path in (work, *work.parents)):
        raise ProbeError("work_unsafe_path")
    if work.exists():
        if not resume:
            raise ProbeError("work_exists")
        try:
            previous = json.loads((work / "gui-session.json").read_text("utf-8"))
        except (OSError, ValueError) as error:
            raise ProbeError("gui_session_missing") from error
        if (
            previous.get("kind") != "isolated-gui-session"
            or previous.get("work") != str(work)
            or previous.get("stage") != str(stage)
        ):
            raise ProbeError("gui_session_mismatch")
    elif resume:
        raise ProbeError("gui_session_missing")
    else:
        work.mkdir(parents=True)
    return work


# CDP 使用已确认空闲的回环端口，零表示由系统分配。
def gui_debug_port(value):
    if type(value) is not int or value != 0 and not 1024 <= value <= 65535:
        raise ProbeError("cdp_port_invalid")
    try:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", value))
            return listener.getsockname()[1]
    except OSError as error:
        raise ProbeError("cdp_port_busy") from error


# 记录真实原生窗口的浏览器目录与版本，所有 .NET 读取回到窗口线程。
def gui_window_info(window):
    from System import Func, String

    native = window.native

    def environment_info():
        # 读取实际 WebView2 环境，不把期望环境变量当作隔离证据。
        environment = native.webview.CoreWebView2.Environment
        return json.dumps(
            {
                "user_data_folder": str(environment.UserDataFolder),
                "webview2_version": str(environment.BrowserVersionString),
                "browser_pid": int(native.webview.CoreWebView2.BrowserProcessId),
            }
        )

    result = json.loads(str(native.Invoke(Func[String](environment_info))))
    result.update(
        uid=window.uid,
        title=window.title,
        url=window.get_current_url(),
        renderer=window.gui.renderer,
    )
    return result


# GUI 新建和重建窗口时追加真实证据，不调用业务接口或替换 Bridge。
def observe_gui(webview, work, document, stopped, lock):
    registered = set()

    def capture(window):
        # 页面加载事件在后台线程执行；失败也保留而不是标为已就绪。
        try:
            info = gui_window_info(window)
            info["profile_isolated"] = (
                Path(info["user_data_folder"]).resolve()
                == (work / "webview2").resolve()
            )
        except Exception as error:
            info = {"uid": window.uid, "error": error_text(error)}
        with lock:
            document["windows"][window.uid] = info
            if info.get("profile_isolated") and document["status"] == "starting":
                document["status"] = "running"
            write_gui_session(work, document)

    while not stopped.wait(0.2):
        for window in tuple(webview.windows):
            if window.uid in registered:
                continue
            registered.add(window.uid)

            def loaded(window=window):
                # 绑定当前窗口实例，设置窗口重建后是新的事件源。
                capture(window)

            window.events.loaded += loaded
            if window.events.loaded.is_set():
                capture(window)


# 原子保留本轮启动与窗口证据，失败现场不自动清理。
def write_gui_session(work, document):
    temporary = work / "gui-session.json.tmp"
    temporary.write_text(
        json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, work / "gui-session.json")


# 在主线程启动完整桌面对象图；只注入数据根和独立 sidecar。
def run_gui(stage, work, cdp_port=0, resume=False, no_cdp=False):
    stage = Path(stage).resolve()
    runtime_root = stage / "runtime"
    if not (runtime_root / "runtime.json").is_file():
        raise ProbeError("runtime_missing")
    port = None if no_cdp else gui_debug_port(cdp_port)
    work = gui_work(work, stage, resume)
    try:
        guard = os.open(work / "gui.lock", os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as error:
        raise ProbeError("gui_session_busy") from error
    stopped = threading.Event()
    lock = threading.RLock()
    observer = None
    app = None
    document = {
        "schema_version": 1,
        "kind": "isolated-gui-session",
        "release_verified": False,
        "work": str(work),
        "stage": str(stage),
        "runtime_root": str(runtime_root),
        "pid": os.getpid(),
        "cdp_port": port,
        "status": "starting",
        "windows": {},
    }
    try:
        isolate_environment(work)
        os.environ["WEBVIEW2_USER_DATA_FOLDER"] = str(work / "webview2")
        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
            "--remote-debugging-address=127.0.0.1"
        )
        import webview

        from ohmymeme.app.bootstrap import OhMyMemeApp
        from ohmymeme.app.container import Container

        webview.settings["REMOTE_DEBUGGING_PORT"] = port
        logging.basicConfig(level=logging.INFO)
        app = OhMyMemeApp(Container(work, worker_runtime_root=runtime_root))
        write_gui_session(work, document)
        observer = threading.Thread(
            target=observe_gui,
            args=(webview, work, document, stopped, lock),
            daemon=True,
        )
        observer.start()
        print(json.dumps(document, ensure_ascii=True), flush=True)
        app.run()
        document["status"] = "closed"
        return 0
    except BaseException as error:
        document.update(status="failed", error=error_text(error))
        raise
    finally:
        if app is not None:
            app.shutdown()
        stopped.set()
        if observer is not None:
            observer.join(timeout=5)
        with lock:
            write_gui_session(work, document)
        os.close(guard)
        (work / "gui.lock").unlink()


# 仅执行显式临时原型输入，不查询用户图库或真实账号目录。
def run_probe(runtime_root, package_root, action, work_root, arguments=None):
    from ohmymeme_plugin_sdk import load_descriptor

    from ohmymeme.core.plugins.isolated_runtime import IsolatedRuntime, Supervisor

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


# 只检查本次探针上报的子进程，PID 不用于终止任意系统进程。
def _process_running(pid):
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


# 仅显式 opt-in 的本机原型；没有冻结、安装或设备验收副作用。
def run_lifecycle_probe(runtime_root, package_root, work_root):
    from ohmymeme_plugin_sdk import load_descriptor

    from ohmymeme.core.plugins.isolated_runtime import IsolatedRuntime, Supervisor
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


# run 子命令不隐式下载、安装、构建或寻找开发环境依赖。
def _run_prototype(parser, arguments):
    values = json.loads(arguments.arguments)
    if not isinstance(values, dict):
        parser.error("arguments must be an object")
    if arguments.lifecycle:
        report = run_lifecycle_probe(
            arguments.runtime_root, arguments.package_root, arguments.work_root
        )
    else:
        if not arguments.action:
            parser.error("action is required unless --lifecycle is selected")
        report = run_probe(
            arguments.runtime_root,
            arguments.package_root,
            arguments.action,
            arguments.work_root,
            values,
        )
    output = Path(arguments.report)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


# device 子命令只接受显式 stage 与安全 work，默认运行后清理 work。
def _run_device(parser, arguments):
    if arguments.gui:
        work = arguments.work or DEFAULT_STAGE.parent / ("g-" + uuid.uuid4().hex[:8])
        try:
            return run_gui(
                arguments.stage,
                work,
                arguments.cdp_port,
                arguments.resume,
                arguments.no_cdp,
            )
        except ProbeError as error:
            parser.exit(2, "gui_failed: " + error.reason + "\n")
    try:
        work = resolve_work(arguments.work or DEFAULT_WORK, arguments.stage)
    except ProbeError as error:
        parser.exit(2, "probe_failed: " + error.reason + "\n")
    clear_work(work)
    isolate_environment(work)
    try:
        report = run(Path(arguments.stage), work, arguments.only or None)
    except ProbeError as error:
        report = {
            "schema_version": 1,
            "release_verified": False,
            "runtime_execution": "local-isolated-prototype",
            "stage": str(Path(arguments.stage).resolve()),
            "work": str(work),
            "error": error.reason,
            "entries": [],
        }
    output = work / "probe-report.json"
    output.write_text(
        json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(report, ensure_ascii=True, indent=2))
    code = exit_code(report)
    if not arguments.keep:
        shutil.rmtree(work, ignore_errors=True)
    return code


# 两个子命令保留原两个探针的 CLI 能力，失败一律非零。
def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Local SDK2 probes (never release approval)"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    prototype = commands.add_parser(
        "run", help="run one action or lifecycle against an explicit package"
    )
    prototype.add_argument("--runtime-root", required=True)
    prototype.add_argument("--package-root", required=True)
    prototype.add_argument("--action")
    prototype.add_argument("--lifecycle", action="store_true")
    prototype.add_argument("--work-root", required=True)
    prototype.add_argument("--report", required=True)
    prototype.add_argument("--arguments", default="{}")
    device = commands.add_parser(
        "device", help="install staged SDK2 ZIPs and probe workers in isolation"
    )
    device.add_argument("--stage", default=str(DEFAULT_STAGE))
    device.add_argument("--work")
    device.add_argument("--only", default="")
    device.add_argument("--keep", action="store_true")
    device.add_argument("--gui", action="store_true")
    device.add_argument("--resume", action="store_true")
    device.add_argument("--cdp-port", type=int, default=0)
    device.add_argument("--no-cdp", action="store_true")
    arguments = parser.parse_args(argv)
    if arguments.command == "run":
        return _run_prototype(parser, arguments)
    return _run_device(parser, arguments)


if __name__ == "__main__":
    raise SystemExit(main())
