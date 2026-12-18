import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from ohmymeme_plugin_sdk.descriptor import HOST_API_VERSION, host_api_matches
from ohmymeme_plugin_sdk.runtime_bundle import runtime_sdk_version

from ohmymeme.domain.plugin_repository import distribution_platform

from .runtime import process_tree
from .runtime.channel import RpcChannel
from .runtime.environment import EnvironmentError, PythonEnvironments

# 源码运行时用完整 CPython 等待 Job 登记。精确读取门闩，保留后续 RPC 字节。
_MANAGED_LAUNCHER = (
    "import os, subprocess, sys; marker = b'OHMYMEME-LAUNCHER-1\\n'; "
    "raise SystemExit(subprocess.call(sys.argv[1:]) "
    "if b''.join(os.read(0, 1) for _ in marker) == marker else 1)"
)


class IsolatedRuntimeError(ValueError):
    # 稳定原因码供无副作用状态查询消费。
    def __init__(self, reason, message=""):
        super().__init__(f"{reason}: {message}")
        self.reason = reason


# 平台选择依据 sidecar 的 CPython 版本，不借宿主解释器版本猜 ABI。
def _target_tags(document):
    version = str(document.get("python_version", ""))
    if not re.fullmatch(r"3\.\d+", version) or int(version.split(".")[1]) < 12:
        raise IsolatedRuntimeError("runtime_invalid", "SDK requires CPython >= 3.12")
    target = distribution_platform(platform.system(), platform.machine())
    if target is None:
        raise IsolatedRuntimeError("runtime_platform_unsupported")
    abi = version.replace(".", "")
    tag = f"cp{abi}-cp{abi}-{target}"
    if document.get("target_tag", tag) != tag:
        raise IsolatedRuntimeError("runtime_invalid", "runtime target mismatch")
    return (tag, "py3-none-any")


# 拒绝符号链接和 Windows 重解析点。
def _reject_redirect(path, metadata):
    if stat.S_ISLNK(metadata.st_mode) or (
        sys.platform == "win32"
        and metadata.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise IsolatedRuntimeError("unsafe_path", str(path))


# 解析封闭根目录内的相对文件路径。
def _inside(root, value, *, check_payload_path=False):
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise IsolatedRuntimeError("unsafe_path", str(value))
    relative = Path(value)
    if relative.is_absolute() or ".." in relative.parts:
        raise IsolatedRuntimeError("unsafe_path", value)
    if check_payload_path:
        path = root
        for part in relative.parts:
            path = path / part
            try:
                metadata = path.lstat()
            except (FileNotFoundError, NotADirectoryError):
                break
            except OSError as error:
                raise IsolatedRuntimeError("unsafe_path", str(path)) from error
            _reject_redirect(path, metadata)
    result = (root / relative).resolve()
    if not result.is_relative_to(root.resolve()):
        raise IsolatedRuntimeError("unsafe_path", value)
    return result


# 读取 JSON 文件并把损坏与缺失投影为明确状态。
def _json(path, reason):
    try:
        value = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError) as error:
        raise IsolatedRuntimeError(reason, str(path)) from error
    if not isinstance(value, dict):
        raise IsolatedRuntimeError(reason, str(path))
    return value


# 只从磁盘枚举路径，不拼接清单提供的名字；拒绝链接和 Windows 重解析点。
def _payload_files(root):
    pending = [(root, "")]
    while pending:
        directory, prefix = pending.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                if (
                    entry.is_symlink()
                    or "\\" in entry.name
                    or ":" in entry.name
                    or (
                        sys.platform == "win32"
                        and entry.stat(follow_symlinks=False).st_file_attributes
                        & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    )
                ):
                    raise IsolatedRuntimeError("unsafe_path", entry.path)
                name = prefix + entry.name
                if entry.is_dir(follow_symlinks=False):
                    pending.append((entry.path, name + "/"))
                elif entry.is_file(follow_symlinks=False):
                    if name != "inventory.json":
                        yield name, entry.path
                else:
                    raise IsolatedRuntimeError("unsafe_path", entry.path)


# 校验实际库存的每个文件，拒绝未声明内容与链接。
def payload_digest(root):
    path = root / "inventory.json"
    try:
        _reject_redirect(root, root.lstat())
        metadata = path.lstat()
    except OSError as error:
        raise IsolatedRuntimeError("payload_inventory_missing", str(path)) from error
    _reject_redirect(path, metadata)
    if not stat.S_ISREG(metadata.st_mode):
        raise IsolatedRuntimeError("payload_inventory_missing", str(path))
    try:
        raw = path.read_bytes()
        inventory = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError) as error:
        raise IsolatedRuntimeError("payload_inventory_missing", str(path)) from error
    if not isinstance(inventory, dict):
        raise IsolatedRuntimeError("payload_inventory_invalid")
    files = inventory.get("files")
    if inventory.get("schema_version") != 1 or not isinstance(files, dict):
        raise IsolatedRuntimeError("payload_inventory_invalid")
    for name, filename in _payload_files(root):
        if name not in files:
            raise IsolatedRuntimeError("payload_inventory_mismatch")
        digest = files.pop(name)
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise IsolatedRuntimeError("payload_inventory_invalid", name)
        with open(filename, "rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual != digest:
            raise IsolatedRuntimeError("payload_hash_mismatch", name)
    if files:
        raise IsolatedRuntimeError("payload_inventory_mismatch")
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class LaunchSpec:
    pythonargv: tuple
    env: dict
    cwd: Path
    payloadroot: Path
    digest: str
    launcher: bool = False


# 可选原生启动器必须位于 runtime 内并匹配显式摘要。
def _windows_launcher(root, document):
    if "launcher" not in document:
        if "launcher_sha256" in document:
            raise IsolatedRuntimeError("launcher_invalid", "launcher path required")
        if getattr(sys, "frozen", False) or "__compiled__" in globals():
            raise IsolatedRuntimeError("frozen_launcher_required")
        return None
    value = document["launcher"]
    path = _inside(root, value)
    digest = document.get("launcher_sha256")
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise IsolatedRuntimeError("launcher_invalid", "launcher SHA-256 required")
    unresolved = root / value
    if any(part.is_symlink() for part in (unresolved, *unresolved.parents)):
        raise IsolatedRuntimeError("unsafe_path", value)
    if path.suffix.lower() != ".exe" or not path.is_file():
        raise IsolatedRuntimeError("launcher_missing")
    try:
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as error:
        raise IsolatedRuntimeError("launcher_missing") from error
    if actual != digest:
        raise IsolatedRuntimeError("launcher_hash_mismatch")
    return path


# Job 登记完成后才放行启动器，避免先创建 sidecar 再分配 Job 的竞态。
def _release_launcher(process):
    if not process_tree.has_worker_job(process):
        raise IsolatedRuntimeError("worker_job_required")
    process.stdin.write(b"OHMYMEME-LAUNCHER-1\n")
    process.stdin.flush()


# 隔离运行时和安装器共享固定的基础环境；不继承 UV/PYTHON 注入项。
def _process_environment():
    allow = {
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "TEMP",
        "TMP",
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "LANG",
        "LC_ALL",
    }
    env = {key: value for key, value in os.environ.items() if key.upper() in allow}
    if os.name == "nt":
        env["PATH"] = str(
            Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32"
        )
    else:
        env["PATH"] = "/usr/bin:/bin"
    return env


class IsolatedRuntime:
    # 不搜索系统 Python、当前解释器或开发虚拟环境。
    def __init__(self, runtime_root, environments_root=None):
        self.root = Path(runtime_root).resolve()
        self.environments_root = environments_root
        self._environment_base = None

    # 首代环境指针由包库存提供，离线 worker 无需读取这一字段。
    def bind_environment_base(self, resolve):
        self._environment_base = resolve

    # 重启清理只读进程记录与包指针，不需要 uv 或基础解释器。
    def recover_environments(self, plugin_id=None):
        if self.environments_root is not None:
            store = PythonEnvironments(
                self.environments_root, base=self._environment_base
            )
            store.recover_candidates(plugin_id)

    # uv 与完整 CPython 由显式运行时库存提供，不能从宿主 PATH 搜索。
    def environments(self):
        document = _json(self.root / "runtime.json", "runtime_missing")
        managed = document.get("managed_environment")
        if self.environments_root is None or managed is None:
            raise IsolatedRuntimeError("environment_runtime_missing")
        if not isinstance(managed, dict) or set(managed) - {
            "python",
            "uv",
            "indexes",
            "wheelhouse",
            "offline",
            "build_path",
        }:
            raise IsolatedRuntimeError("environment_runtime_invalid")
        python = _inside(self.root, managed.get("python"))
        uv = _inside(self.root, managed.get("uv"))
        if not python.is_file() or not uv.is_file():
            raise IsolatedRuntimeError("environment_runtime_missing")
        indexes = managed.get("indexes", [])
        if (
            not isinstance(indexes, list)
            or any(
                not isinstance(url, str) or not url.startswith(("https://", "http://"))
                for url in indexes
            )
            or type(managed.get("offline", False)) is not bool
        ):
            raise IsolatedRuntimeError("environment_runtime_invalid")
        options = [option for url in indexes for option in ("--index", url)]
        if "wheelhouse" in managed:
            wheelhouse = _inside(self.root, managed["wheelhouse"])
            if not wheelhouse.is_dir():
                raise IsolatedRuntimeError("environment_runtime_missing")
            options += ["--find-links", str(wheelhouse)]
        if managed.get("offline", False):
            options += ["--offline", "--no-index"]
        env = _process_environment()
        build_path = managed.get("build_path", [])
        if not isinstance(build_path, list) or any(
            not isinstance(value, str)
            or not Path(value).is_absolute()
            or not Path(value).is_dir()
            for value in build_path
        ):
            raise IsolatedRuntimeError("environment_runtime_invalid")
        env["PATH"] = os.pathsep.join([*build_path, env["PATH"]])
        _target_tags(document)
        return PythonEnvironments(
            self.environments_root,
            python,
            uv,
            document["revision"],
            document["python_version"],
            env,
            options,
            self._environment_base,
        )

    # 卸载只移除该插件的环境目录，排空失败时保留安装指针和现场。
    def environment_removal(self, plugin_id):
        if self.environments_root is None:
            return lambda: None
        if not re.fullmatch(r"[a-z][a-z0-9_-]*(\.[a-z0-9][a-z0-9_-]*)*", plugin_id):
            raise IsolatedRuntimeError("environment_identity_invalid")
        root = Path(self.environments_root).resolve() / plugin_id
        if root.resolve() != root:
            raise IsolatedRuntimeError("environment_identity_invalid")
        self.recover_environments(plugin_id)
        if any(root.glob("*/*/cleanup.pending")) or any(root.glob("*/.build-*")):
            raise IsolatedRuntimeError("environment_cleanup_failed")

        def remove():
            if root.is_dir():
                shutil.rmtree(root)

        return remove

    # 缺运行时只能明确匹配无原生扩展的平台无关包，不回退宿主 Python ABI。
    def target_tags(self):
        if not (self.root / "runtime.json").exists():
            return ("py3-none-any",)
        return _target_tags(_json(self.root / "runtime.json", "runtime_missing"))

    def repository_target_tags(self):
        # 仓库只能用实际存在的独立运行时匹配附件，包括通用 ZIP。
        document, _, _, _ = self._runtime_layout()
        return _target_tags(document)

    def _runtime_layout(self):
        # 只检查独立运行时的文件与清单，不启动任何进程。
        manifest = self.root / "runtime.json"
        if not manifest.is_file():
            raise IsolatedRuntimeError("runtime_missing")
        document = _json(manifest, "runtime_invalid")
        required = {
            "schema_version",
            "executable",
            "sdk_root",
            "python_version",
            "revision",
            "stdlib_paths",
        }
        if not required.issubset(document) or document["schema_version"] != 1:
            raise IsolatedRuntimeError("runtime_invalid")
        launcher = _windows_launcher(self.root, document) if os.name == "nt" else None
        if not isinstance(document["revision"], str) or not document["revision"]:
            raise IsolatedRuntimeError("runtime_invalid", "runtime revision required")
        if not re.fullmatch(r"3\.\d+", str(document["python_version"])):
            raise IsolatedRuntimeError("runtime_invalid", "invalid Python version")
        executable = _inside(self.root, document["executable"])
        sdk = _inside(self.root, document["sdk_root"])
        bootstrap = sdk / "ohmymeme_plugin_sdk" / "bootstrap.py"
        if not executable.is_file() or not bootstrap.is_file():
            raise IsolatedRuntimeError("runtime_missing")
        stdlib = document["stdlib_paths"]
        if not isinstance(stdlib, list) or not stdlib:
            raise IsolatedRuntimeError("runtime_invalid", "stdlib paths required")
        if any(not _inside(self.root, value).exists() for value in stdlib):
            raise IsolatedRuntimeError("runtime_missing", "stdlib missing")
        return document, launcher, executable, bootstrap

    # SDK 随独立解释器交付，插件的引擎范围必须同时覆盖宿主与实际 SDK。
    def _check_sdk(self, document, api):
        try:
            version = runtime_sdk_version(
                self.root,
                document["sdk_root"],
                require_inventory=(
                    document.get("provenance", {}).get("kind")
                    == "locked-runtime-artifact"
                ),
            )
            compatible = host_api_matches(api, version) and host_api_matches(api)
        except (OSError, ValueError, TypeError, AttributeError) as error:
            raise IsolatedRuntimeError("runtime_sdk_invalid", str(error)) from error
        if not compatible:
            raise IsolatedRuntimeError("runtime_sdk_incompatible", version)

    # 纯文件解析，不启动解释器或导入插件。
    def resolve_descriptor(self, descriptor, package_dir):
        if any(
            action.get("task", {}).get("concurrency") == "parallel"
            for action in descriptor.get("actions", [])
        ):
            raise IsolatedRuntimeError("parallel_not_supported")
        document, launcher, executable, bootstrap = self._runtime_layout()
        api = descriptor.get("engines", {}).get("host_api")
        if api is not None:
            self._check_sdk(document, api)
        package = Path(package_dir).resolve()
        tags = _target_tags(document)
        managed = descriptor.get("runtime", {}).get("environment")
        if managed is not None:
            environments = self.environments()
            code = _inside(package, managed["code_root"])
            if not code.is_dir():
                raise IsolatedRuntimeError("environment_code_missing")
            path, _ = environments.active(descriptor["id"], package.name)
            argv = (
                str(environments.executable(path)),
                "-I",
                "-S",
                "-u",
                "-B",
                "-X",
                "utf8",
                str(bootstrap),
                "--runtime-root",
                str(self.root),
                "--environment-root",
                str(path),
                "--package-root",
                str(package),
            )
            if launcher is not None:
                argv = (str(launcher), "--", *argv)
            elif os.name == "nt":
                argv = (
                    str(environments.python),
                    "-I",
                    "-S",
                    "-c",
                    _MANAGED_LAUNCHER,
                    *argv,
                )
            env = _process_environment()
            env["PATH"] = os.pathsep.join(
                [str(environments.executable(path).parent), env["PATH"]]
            )
            env["VIRTUAL_ENV"] = str(path)
            return LaunchSpec(argv, env, code, path, path.name, os.name == "nt")
        rows = descriptor.get("runtime", {}).get("payloads", [])
        selected = next(
            (row for tag in tags for row in rows if row.get("tag") == tag), None
        )
        if selected is None:
            raise IsolatedRuntimeError("payload_incompatible", str(sorted(tags)))
        payload = _inside(package, selected["root"], check_payload_path=True)
        if not (payload / "site-packages").is_dir():
            raise IsolatedRuntimeError("payload_missing")
        digest = payload_digest(payload)
        if selected["tag"] == "py3-none-any" and any(
            path.is_file()
            and (
                path.suffix.lower() in (".pyd", ".dll", ".so", ".dylib", ".exe")
                or ".so." in path.name
            )
            for path in payload.rglob("*")
        ):
            raise IsolatedRuntimeError(
                "payload_tag_mismatch", "native file in portable payload"
            )
        if selected.get("lock_sha256") is not None:
            lock = payload / "dependencies.lock"
            if (
                not lock.is_file()
                or hashlib.sha256(lock.read_bytes()).hexdigest()
                != selected["lock_sha256"]
            ):
                raise IsolatedRuntimeError("payload_lock_mismatch")
        environment = payload / "runtime.env.json"
        if environment.exists():
            values = _json(environment, "payload_environment_invalid")
            if values.get("schema_version") != 1 or set(values) - {
                "schema_version",
                "dll_dirs",
            }:
                raise IsolatedRuntimeError("payload_environment_invalid")
            if not isinstance(values.get("dll_dirs", []), list):
                raise IsolatedRuntimeError("payload_environment_invalid")
            for directory in values.get("dll_dirs", []):
                if not _inside(payload, directory).is_dir():
                    raise IsolatedRuntimeError("payload_environment_invalid")
        env = _process_environment()
        argv = (
            str(executable),
            "-I",
            "-S",
            "-u",
            "-B",
            "-X",
            "utf8",
            str(bootstrap),
            "--runtime-root",
            str(self.root),
            "--payload-root",
            str(payload),
            "--package-root",
            str(package),
        )
        if launcher is not None:
            argv = (str(launcher), "--", *argv)
        return LaunchSpec(argv, env, payload, payload, digest, launcher is not None)

    # 将解析失败映射为管理页可消费的惰性状态。
    def status(self, descriptor, package_dir):
        try:
            spec = self.resolve_descriptor(descriptor, package_dir)
            return {
                "environment_compatible": True,
                "runtime_health": "untested",
                "reason": "",
                "payload_digest": spec.digest,
            }
        except (IsolatedRuntimeError, EnvironmentError) as error:
            return {
                "environment_compatible": False,
                "runtime_health": "untested",
                "reason": error.reason,
            }


class IsolatedWorker:
    # 持有纯传输与进程树，不承载具体插件业务。
    def __init__(
        self, plugin_id, generation, spec, process, channel, supervisor, identity
    ):
        self.plugin_id = plugin_id
        self.generation = str(generation)
        self.spec = spec
        self.process = process
        self.channel = channel
        self._supervisor = supervisor
        self.identity = identity
        self._lease = None
        self._calling = False
        self._stopping = False
        self._disposed = False
        self._initialized = False
        self._dispose_lock = threading.Lock()

    # 代理同步调用；超时后任务须显式取消。
    def call(self, method, params=None, timeout=30.0):
        if method != "action.invoke":
            return self.channel.call(method, params, timeout=timeout)
        with self._supervisor._lock:
            if self._disposed or self._stopping:
                raise IsolatedRuntimeError("worker_stopping")
            if self._lease is None:
                raise IsolatedRuntimeError("process_lease_required")
            if self._calling:
                raise IsolatedRuntimeError("worker_busy")
            self._calling = True
        try:
            return self.channel.call(method, params, timeout=timeout)
        finally:
            with self._supervisor._lock:
                self._calling = False

    # single 模式下租约独占进程树，必须在发起动作前登记。
    def process_lease(self):
        return self._supervisor.process_lease(self)

    @property
    # 显式 single 引用计数，不允许两个 operation 共享一个进程所有权。
    def lease_count(self):
        with self._supervisor._lock:
            return int(self._lease is not None)


class WorkerProcessLease:
    # poll 反映进程树租约是否排空，而非仅根 PID 是否已经退出。
    def __init__(self, supervisor, handle):
        self._supervisor = supervisor
        self._handle = handle
        self._done = threading.Event()
        self._returncode = None

    # 未完成树级回收时始终报告活动，确保协调器执行 terminate。
    def poll(self):
        return self._returncode if self._done.is_set() else None

    # 本租约是唯一所有者，可以协作关闭后回收整树。
    def terminate(self):
        self._supervisor._dispose(self._handle, force=False)

    # 超时强制回收只作用于本租约捕获的旧 worker 对象。
    def kill(self):
        self._supervisor._dispose(self._handle, force=True)

    # 只有树级清理完成才返回；根退出不提前宣告租约完成。
    def wait(self, timeout=None):
        if not self._done.wait(timeout):
            raise subprocess.TimeoutExpired("isolated-worker-lease", timeout)
        return self._returncode

    # 清理回调可重复执行；最后一个租约释放即关闭 single worker。
    def release(self):
        self._supervisor._dispose(self._handle, force=False)

    # 由监管器在树清理成功后统一完成租约。
    def _finish(self, returncode):
        self._returncode = returncode
        self._done.set()


class Supervisor:
    # 注入回调接收 plugin_id/generation，避免旧代次修改新任务。
    def __init__(
        self,
        runtime,
        on_request=None,
        on_notification=None,
        spawn=None,
        channel_factory=None,
    ):
        self.runtime = runtime
        self.on_request = on_request
        self.on_notification = on_notification
        self._spawn = spawn or process_tree.spawn_worker
        self._channel_factory = channel_factory or RpcChannel
        self._workers = {}
        self._lock = threading.RLock()
        self._changed = threading.Condition(self._lock)
        self._start_locks = {}
        self._starting = set()
        self._epochs = {}
        self._closed = False

    # 同插件启动串行化，不占有监管锁等待 RPC 或进程排空。
    def start(
        self,
        plugin_id,
        package_dir,
        descriptor,
        generation,
        register_process=None,
        grants=None,
        points=None,
        features=None,
    ):
        with self._lock:
            if self._closed:
                raise IsolatedRuntimeError("runtime_closed")
            lock = self._start_locks.setdefault(plugin_id, threading.Lock())
            epoch = self._epochs.get(plugin_id, 0)
        with lock:
            with self._changed:
                if self._closed or epoch != self._epochs.get(plugin_id, 0):
                    raise IsolatedRuntimeError("runtime_closed")
                self._starting.add(plugin_id)
            try:
                return self._start(
                    plugin_id,
                    package_dir,
                    descriptor,
                    generation,
                    register_process,
                    grants,
                    points,
                    features,
                    epoch=epoch,
                )
            finally:
                with self._changed:
                    self._starting.discard(plugin_id)
                    self._changed.notify_all()

    # 同身份复用健康进程，变更不得夺走活动租约。
    def _start(
        self,
        plugin_id,
        package_dir,
        descriptor,
        generation,
        register_process=None,
        grants=None,
        points=None,
        features=None,
        *,
        epoch,
    ):
        generation = str(generation)
        if descriptor.get("id") != plugin_id:
            raise IsolatedRuntimeError("identity_mismatch")
        spec = self.runtime.resolve_descriptor(descriptor, package_dir)
        document = _json(self.runtime.root / "runtime.json", "runtime_missing")
        identity = (
            generation,
            document["revision"],
            descriptor.get("version"),
            hashlib.sha256(
                json.dumps(descriptor, ensure_ascii=False, sort_keys=True).encode(
                    "utf-8"
                )
            ).hexdigest(),
            spec.pythonargv,
            spec.digest,
            tuple(sorted(grants or [])),
            json.dumps(points or [], sort_keys=True),
            tuple(sorted(features or [])),
        )
        reusable = None
        with self._lock:
            if self._closed or epoch != self._epochs.get(plugin_id, 0):
                raise IsolatedRuntimeError("runtime_closed")
            existing = self._workers.get(plugin_id)
            if existing is not None:
                alive = existing.process.poll() is None
                healthy = (
                    not existing._stopping
                    and not existing._disposed
                    and existing._initialized
                    and alive
                    and not existing.channel.is_closed()
                )
                if healthy and existing.identity == identity:
                    reusable = existing
                elif alive and (
                    existing._lease is not None
                    or existing._calling
                    or existing._stopping
                ):
                    raise IsolatedRuntimeError("worker_busy")
                if reusable is None:
                    existing._stopping = True
        if reusable is not None:
            if register_process is not None:
                lease = self.process_lease(reusable)
                try:
                    register_process(lease)
                except BaseException:
                    lease.release()
                    raise
            return reusable
        if existing is not None:
            self._dispose(existing, force=not healthy)
        argv = [
            *spec.pythonargv,
            "--plugin-id",
            plugin_id,
            "--generation",
            generation,
        ]
        process = self._spawn(argv, spec.env, cwd=str(spec.cwd))
        channel = None
        handle = None
        try:
            if os.name == "nt" and not process_tree.has_worker_job(process):
                raise IsolatedRuntimeError("worker_job_required")
            channel = self._channel_factory(
                process.stdout,
                process.stdin,
                on_request=lambda method, params: self._worker_request(
                    handle, plugin_id, generation, method, params
                ),
                on_notification=lambda method, params: self._worker_notification(
                    handle, plugin_id, generation, method, params
                ),
                name="isolated-" + plugin_id,
            )
            handle = IsolatedWorker(
                plugin_id, generation, spec, process, channel, self, identity
            )
            with self._lock:
                self._workers[plugin_id] = handle
                if self._closed or epoch != self._epochs.get(plugin_id, 0):
                    raise IsolatedRuntimeError("runtime_closed")
            if register_process is not None:
                register_process(self.process_lease(handle))
            if spec.launcher:
                _release_launcher(process)
            threading.Thread(target=self._stderr, args=(handle,), daemon=True).start()
            channel.start()
            result = handle.call(
                "runtime.initialize",
                {
                    "plugin_id": plugin_id,
                    "generation": generation,
                    "protocol_version": 3,
                    "host": {
                        "host_api": HOST_API_VERSION,
                        "features": list(features or []),
                        "grants": list(grants or []),
                        "points": points or [],
                    },
                },
                timeout=30.0,
            )
            if (
                not isinstance(result, dict)
                or result.get("protocol_version") != 3
                or result.get("plugin_id") != plugin_id
                or str(result.get("generation")) != generation
            ):
                raise IsolatedRuntimeError("handshake_rejected")
            with self._lock:
                if self._closed or handle._stopping or handle._disposed:
                    raise IsolatedRuntimeError("runtime_closed")
                handle._initialized = True
            return handle
        except BaseException:
            if handle is not None:
                self._dispose(handle, force=True)
            else:
                process_tree.kill_tree(process)
                if channel is not None:
                    channel.close("initialize failed")
            raise

    # 显式获取一个进程租约，single 下拒绝第二所有者。
    def process_lease(self, handle):
        with self._lock:
            if (
                self._closed
                or self._workers.get(handle.plugin_id) is not handle
                or handle._stopping
                or handle._disposed
                or handle.process.poll() is not None
                or handle.channel.is_closed()
            ):
                raise IsolatedRuntimeError("worker_unavailable")
            if handle._lease is not None:
                raise IsolatedRuntimeError("worker_busy")
            handle._lease = WorkerProcessLease(self, handle)
            return handle._lease

    # 回调只允许公共 callback.call，宿主仍复核动作 uses 与任务作用域。
    def _request(self, plugin_id, generation, method, params):
        if (
            method not in ("callback.call", "event.ack", "command.invoke")
            or self.on_request is None
        ):
            from .runtime.channel import RpcError

            raise RpcError(-32601, "callback unavailable")
        return self.on_request(plugin_id, generation, method, params)

    def _worker_request(self, handle, plugin_id, generation, method, params):
        # 每个请求与发起它的实际进程通道绑定。
        with self._lock:
            if (
                handle is None
                or self._workers.get(plugin_id) is not handle
                or not handle._initialized
                or handle._stopping
            ):
                raise IsolatedRuntimeError("worker_unavailable")
        return self._request(plugin_id, generation, method, params)

    # 通知保留来源和代次。
    def _notification(self, plugin_id, generation, method, params):
        if (
            method in ("progress", "log", "event.ack")
            and self.on_notification is not None
        ):
            self.on_notification(plugin_id, generation, method, params)

    def _worker_notification(self, handle, plugin_id, generation, method, params):
        # 旧通道即使代次相同也不能代替已重启的新 worker 确认事件。
        with self._lock:
            if handle is None or self._workers.get(plugin_id) is not handle:
                return
        self._notification(plugin_id, generation, method, params)

    def notify_event(self, plugin_id, generation, event):
        # 只向已有活动租约的当前代次投递，不隐式启动 worker。
        with self._lock:
            handle = self._workers.get(plugin_id)
            if (
                handle is None
                or handle.generation != str(generation)
                or handle._disposed
                or handle._stopping
                or handle._lease is None
                or not handle._initialized
                or handle.process.poll() is not None
                or handle.channel.is_closed()
            ):
                return False
        handle.channel.notify("event.deliver", event)
        return True

    # 排空原生/Python stderr，避免日志管道阻塞业务。
    def _stderr(self, handle):
        try:
            for line in iter(lambda: handle.process.stderr.readline(4096), b""):
                self._worker_notification(
                    handle,
                    handle.plugin_id,
                    handle.generation,
                    "log",
                    {
                        "level": "info",
                        "message": line.decode("utf-8", "replace").rstrip(),
                    },
                )
        except (OSError, ValueError):
            pass
        finally:
            if handle.process.stderr is not None:
                handle.process.stderr.close()

    # 停止准入后请求协作关闭，再整树回收。
    def stop(self, plugin_id):
        with self._lock:
            self._epochs[plugin_id] = self._epochs.get(plugin_id, 0) + 1
            handle = self._workers.get(plugin_id)
            if handle is not None:
                handle._stopping = True
        if handle is not None:
            self._dispose(handle, force=False)

    # 回收捕获的 worker，不按 ID 误杀后来启动的新代次。
    def _dispose(self, handle, force):
        with handle._dispose_lock:
            with self._lock:
                if handle._disposed:
                    return
                handle._stopping = True
            if os.name == "nt" and not (
                process_tree.has_worker_job(handle.process)
                or process_tree.worker_job_drained(handle.process)
            ):
                raise IsolatedRuntimeError("worker_job_required")
            drained = False
            try:
                if not force and handle.process.poll() is None:

                    def request_shutdown():
                        try:
                            handle.channel.call("runtime.shutdown", {}, timeout=1.0)
                            # 应答后发送 EOF，让旧 SDK 也能退出读循环。
                            if handle.process.stdin is not None:
                                handle.process.stdin.close()
                        except Exception:
                            pass

                    threading.Thread(target=request_shutdown, daemon=True).start()
                    try:
                        handle.process.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        pass
                process_tree.kill_tree(handle.process)
                returncode = handle.process.poll()
                if returncode is None:
                    raise subprocess.TimeoutExpired("isolated-worker", 5.0)
                drained = True
            finally:
                if drained:
                    handle.channel.close("worker stopped")
            with self._lock:
                handle._disposed = True
                if self._workers.get(handle.plugin_id) is handle:
                    self._workers.pop(handle.plugin_id, None)
                if handle._lease is not None:
                    handle._lease._finish(returncode)
                    handle._lease = None

    # 关闭全部通用 worker。
    def shutdown(self):
        with self._lock:
            self._closed = True
            handles = list(self._workers.values())
        failure = None
        for handle in handles:
            try:
                self._dispose(handle, force=True)
            except Exception as error:
                failure = error
        deadline = time.monotonic() + 10
        with self._changed:
            while self._starting:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise IsolatedRuntimeError("runtime_cleanup_pending")
                self._changed.wait(remaining)
            if self._workers and failure is None:
                failure = IsolatedRuntimeError("runtime_cleanup_pending")
        if failure is not None:
            raise failure
