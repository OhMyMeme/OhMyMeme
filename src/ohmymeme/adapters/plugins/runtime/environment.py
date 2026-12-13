import json
import os
import re
import shutil
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryFile
from threading import Lock
from uuid import uuid4

from ohmymeme_plugin_sdk.descriptor import python_requirements

from . import process_tree

_GATE = (
    "import subprocess, sys; "
    "raise SystemExit(subprocess.call(sys.argv[1:], stdin=subprocess.DEVNULL) "
    "if sys.stdin.buffer.read(1) == b'1' else 1)"
)
_BASE_POINTER_LAYOUT = "per-base-v1"
_PROBE = """
import importlib.metadata as metadata
import json
import platform
import sys
import sysconfig
from pathlib import Path

assert sys.implementation.name == 'cpython'
assert sys.version_info[:2] == tuple(map(int, sys.argv[2].split('.')))
assert Path(sys.prefix).resolve() == Path(sys.argv[3]).resolve()
packages = []
for dist in metadata.distributions():
    source = dist.read_text('direct_url.json')
    packages.append({'name': dist.metadata['Name'], 'version': dist.version,
                     'direct_source': json.loads(source) if source else None})
Path(sys.argv[1]).write_text(json.dumps({
    'abi': sysconfig.get_config_var('SOABI'), 'platform': sysconfig.get_platform(),
    'python': platform.python_version(), 'packages': packages,
}), encoding='utf-8')
"""


def _windows_uptime_ms():
    # 当前启动计时低于旧记录时，可以确认系统已经重启。
    import ctypes

    try:
        ticks = ctypes.windll.kernel32.GetTickCount64
    except (AttributeError, OSError):
        return None
    ticks.argtypes = []
    ticks.restype = ctypes.c_ulonglong
    return ticks()


class EnvironmentError(ValueError):
    # 状态接口使用原因码，安装器日志单独保存。
    def __init__(self, reason, detail=""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason


class InstallerProcessLease:
    # 整棵安装进程树排空后才记录完成。
    def __init__(self, process, mark_drained):
        self._process = process
        self._mark_drained = mark_drained
        self._lock = Lock()
        self._returncode = None
        self._started = False

    def poll(self):
        return self._returncode

    def start(self, cancelled, mark_pending):
        with self._lock:
            if self._returncode is not None or cancelled():
                raise EnvironmentError("cancelled")
            if os.name == "nt" and not process_tree.has_worker_job(self._process):
                raise EnvironmentError("worker_job_required")
            mark_pending()
            self._started = True
            self._process.stdin.write(b"1")
            self._process.stdin.close()

    def terminate(self):
        with self._lock:
            if self._returncode is None:
                if os.name == "nt" and not (
                    process_tree.has_worker_job(self._process)
                    or process_tree.worker_job_drained(self._process)
                ):
                    if self._started:
                        raise EnvironmentError("environment_cleanup_failed")
                    if self._process.poll() is None:
                        self._process.kill()
                        self._process.wait(timeout=2.0)
                else:
                    process_tree.kill_tree(self._process, timeout=2.0)
                code = self._process.poll()
                if code is None:
                    raise EnvironmentError("environment_cleanup_failed")
                self._mark_drained()
                self._returncode = code

    kill = terminate

    def wait(self, timeout):
        if self._returncode is None:
            raise subprocess.TimeoutExpired("installer-process-lease", timeout)
        return self._returncode


class PythonEnvironments:
    # 每包版本的活动指针独立发布；venv 从创建起位于最终路径。
    def __init__(
        self,
        root,
        python=None,
        uv=None,
        revision="",
        python_version="",
        env=None,
        options=(),
        base=None,
    ):
        self.root = Path(root).resolve()
        self.python = python
        self.uv = uv
        self.identity = f"{revision}:{python_version}"
        self.python_version = python_version
        self.env = env
        self.options = options
        self._base = base or (lambda *_: None)

    # 包 ID 与版本键都来自通过校验的描述符和安装库存。
    def slot(self, plugin_id, revision):
        if not all(
            re.fullmatch(r"[A-Za-z0-9._+-]+", item) and ".." not in item and item != "."
            for item in (plugin_id, revision)
        ):
            raise EnvironmentError("environment_identity_invalid")
        path = self.root / plugin_id / revision
        if path.resolve() != path:
            raise EnvironmentError("environment_identity_invalid")
        return path

    # Windows 的 venv 解释器是重定向器，保留命令中的实际 venv 路径。
    def executable(self, path):
        return path / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

    # 只读活动状态和候选探测记录，不运行解释器。
    def active(self, plugin_id, revision):
        slot = self.slot(plugin_id, revision)
        try:
            pointer = self._pointer(slot)
            return self._generation(slot, pointer["generation"])
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise EnvironmentError("environment_not_ready") from error

    # 单一包提交发布首代。只在仍属于该首代时采用后续环境指针。
    def _pointer(self, slot):
        base = self._base(slot.parent.name, slot.name)
        if base is None:
            return {}
        path = self._pointer_file(slot, base)
        legacy = path.parent == slot
        first = {"base": base, "generation": base, "previous": None}
        try:
            pointer = json.loads(path.read_text("utf-8"))
        except FileNotFoundError:
            if not legacy:
                raise
            return first
        if not isinstance(pointer, dict) or any(
            not isinstance(pointer.get(key), str)
            or not re.fullmatch("[0-9a-f]{32}", pointer[key])
            for key in ("base", "generation")
        ):
            raise EnvironmentError("environment_pointer_invalid")
        if pointer.get("base") != base:
            if not legacy:
                raise EnvironmentError("environment_pointer_invalid")
            return first
        return pointer

    # 新首代持有独立指针，由包库存原子选中，旧格式按原路径读取。
    def _base_pointer(self, slot, base):
        if not isinstance(base, str) or not re.fullmatch("[0-9a-f]{32}", base):
            raise EnvironmentError("environment_pointer_invalid")
        path = slot / base / ".environment" / "active.json"
        if path.resolve() != path:
            raise EnvironmentError("environment_pointer_invalid")
        return path

    def _pointer_file(self, slot, base):
        scoped = self._base_pointer(slot, base)
        record = self._read_resolution(slot / base)
        if "pointer_layout" not in record:
            return slot / "active.json"
        if record["pointer_layout"] != _BASE_POINTER_LAYOUT:
            raise EnvironmentError("environment_pointer_invalid")
        return scoped

    def _read_resolution(self, path):
        record = json.loads((path / "resolved.json").read_text("utf-8"))
        if not isinstance(record, dict):
            raise EnvironmentError("environment_not_ready")
        return record

    # 候选完整性以探测记录、运行时身份和解释器是否存在为准。
    def _generation(self, slot, generation):
        if not isinstance(generation, str) or not re.fullmatch(
            "[0-9a-f]{32}", generation
        ):
            raise EnvironmentError("environment_not_ready")
        path = slot / generation
        if path.resolve() != path or not self.executable(path).is_file():
            raise EnvironmentError("environment_not_ready")
        record = self._read_resolution(path)
        if record.get("runtime") != self.identity:
            raise EnvironmentError("environment_not_ready")
        return path, record

    @contextmanager
    def candidate(
        self,
        plugin_id,
        revision,
        package,
        requirements,
        cancelled,
        operation=None,
        progress=None,
        *,
        initial=False,
    ):
        # uv 的安装器、构建后端和探测均纳入同一整树回收策略。
        requirements = python_requirements(requirements)
        slot = self.slot(plugin_id, revision)
        slot.mkdir(parents=True, exist_ok=True)
        path = slot / uuid4().hex
        source = self._build_root(path) / "source"
        executable = self.executable(path)
        resolved = path / "resolved.json"
        commands = [
            (
                "creating",
                [
                    self.uv,
                    "--no-config",
                    "--no-python-downloads",
                    "venv",
                    "--python",
                    self.python,
                    path,
                ],
            ),
        ]
        if requirements:
            commands.append(
                (
                    "installing",
                    [
                        self.uv,
                        "--no-config",
                        "--no-python-downloads",
                        "pip",
                        "install",
                        "--python",
                        executable,
                        "--link-mode",
                        "copy",
                        *self.options,
                        "--",
                        *requirements,
                    ],
                )
            )
        commands.append(
            (
                "probing",
                [
                    executable,
                    "-I",
                    "-B",
                    "-c",
                    _PROBE,
                    resolved,
                    self.python_version,
                    path,
                ],
            )
        )
        cleaned = True
        try:
            shutil.copytree(package, source)
            if initial:
                (source.parent / "initial").touch()
            deadline = time.monotonic() + 600
            for phase, argv in commands:
                if progress is not None:
                    progress({"phase": phase})
                try:
                    self._run(argv, source, path, cancelled, operation, deadline)
                except EnvironmentError as error:
                    cleaned = error.reason != "environment_cleanup_failed"
                    raise
            record = json.loads(resolved.read_text("utf-8"))
            record.update(runtime=self.identity, requirements=requirements)
            if initial:
                record["pointer_layout"] = _BASE_POINTER_LAYOUT
                pointer = self._base_pointer(slot, path.name)
                pointer.parent.mkdir()
                self._write_pointer(
                    pointer,
                    json.dumps(
                        dict(base=path.name, generation=path.name, previous=None)
                    ),
                )
            self._write_pointer(resolved, json.dumps(record))
            yield path, record
        finally:
            # 已发布候选留给 worker，未排空的失败现场留供回收。
            if cleaned:
                self._discard_candidate(path)

    # 相对本地需求以该副本为根，未排空时保留整个安装现场。
    def _build_root(self, path):
        return path.with_name(f".build-{path.name}")

    # 发布的 venv 保持原路径，源码副本只在安装器整树排空后回收。
    def _discard_candidate(self, path):
        source = self._build_root(path)
        if path.resolve() != path or source.resolve() != source:
            raise EnvironmentError("environment_identity_invalid")
        if path.is_dir() and not self._is_published(path.parent, path):
            shutil.rmtree(path)
        if source.is_dir():
            shutil.rmtree(source)

    # 恢复从未放行或已确认整树退出的构建。无法确认的目录留到下次检查。
    def recover_candidates(self, plugin_id=None):
        root = self.root if plugin_id is None else self.root / plugin_id
        pattern = "*/*/.build-*" if plugin_id is None else "*/.build-*"
        for build in root.glob(pattern):
            generation = build.name.removeprefix(".build-")
            if not re.fullmatch("[0-9a-f]{32}", generation):
                continue
            path = build.with_name(generation)
            try:
                if self.slot(path.parent.parent.name, path.parent.name) != path.parent:
                    continue
                if build.resolve() != build or not build.is_dir():
                    continue
                marker = build / "process.json"
                if marker.is_symlink():
                    continue
                if marker.exists():
                    if not self.candidate_process_drained(path):
                        continue
                elif (path / "cleanup.pending").exists():
                    continue
                self._discard_candidate(path)
            except (OSError, EnvironmentError):
                continue

    # 活动指针损坏时保留现场，以免删除可能仍被使用的环境。
    def _is_published(self, slot, path):
        try:
            if (self._build_root(path) / "initial").is_file():
                return path.name == self._base(slot.parent.name, slot.name)
            pointer = self._pointer(slot)
            return path.name in (
                pointer.get("base"),
                pointer.get("generation"),
                pointer.get("previous"),
            )
        except (OSError, ValueError, TypeError, KeyError):
            return True

    # 发布后保留上一代供回滚，更早代次在调用方排空 worker 后回收。
    def publish(self, path, *, rollback=False):
        old = self._pointer(path.parent)
        pointer = self._pointer_file(path.parent, old["base"])
        generation = {
            "base": old.get("base"),
            "generation": path.name,
            "previous": old.get("generation"),
        }
        self._write_pointer(pointer, json.dumps(generation))
        if not rollback:
            previous = old.get("previous")
            if (
                isinstance(previous, str)
                and previous != old.get("base")
                and re.fullmatch("[0-9a-f]{32}", previous)
            ):
                retired = path.parent / previous
                if retired.resolve() == retired and retired != path:
                    shutil.rmtree(retired, ignore_errors=True)

    # 指针先写同目录临时文件，完整写入后原子替换。
    def _write_pointer(self, pointer, content):
        temporary = pointer.with_name(f".{uuid4().hex}.tmp")
        try:
            with temporary.open("x", encoding="utf-8") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, pointer)
        finally:
            temporary.unlink(missing_ok=True)

    # 回滚复用同一原子发布，调用方须先完成排空。
    def rollback(self, plugin_id, revision):
        slot = self.slot(plugin_id, revision)
        pointer = self._pointer(slot)
        path, record = self._generation(slot, pointer.get("previous"))
        self.publish(path, rollback=True)
        return path, record

    def candidate_process_drained(self, path):
        # 重启后只接受已记录的排空、进程组消失或确认系统已重启。
        try:
            marker = self._build_root(path) / "process.json"
            if marker.is_symlink():
                return False
            record = json.loads(marker.read_text("utf-8"))
            if (
                not isinstance(record, dict)
                or type(record.get("version")) is not int
                or record["version"] != 1
                or record.get("platform") != os.name
                or type(record.get("pid")) is not int
                or record["pid"] <= 1
            ):
                return False
            if record.get("state") == "drained":
                return True
            if record.get("state") != "pending":
                return False
            if os.name == "posix":
                try:
                    os.killpg(record["pid"], 0)
                except ProcessLookupError:
                    return True
            if os.name == "nt":
                previous = record.get("windows_uptime_ms")
                current = _windows_uptime_ms()
                return (
                    type(previous) is int
                    and type(current) is int
                    and 0 <= current < previous
                )
        except (OSError, ValueError, OverflowError):
            pass
        return False

    # 每个安装阶段持有整树租约并写入恢复记录后才放行。
    def _run(self, argv, package, path, cancelled, operation, deadline):
        if cancelled():
            raise EnvironmentError("cancelled")
        argv = [str(item) for item in (self.python, "-I", "-S", "-c", _GATE, *argv)]
        with TemporaryFile() as log:
            process = process_tree.spawn_worker(argv, self.env, cwd=package, output=log)
            returncode = None
            marker = path / "cleanup.pending"
            process_marker = self._build_root(path) / "process.json"
            record = dict(version=1, platform=os.name, pid=process.pid, state="pending")
            pending_written = False

            def mark_pending():
                nonlocal pending_written
                if os.name == "nt":
                    record["windows_uptime_ms"] = _windows_uptime_ms()
                self._write_pointer(process_marker, json.dumps(record))
                pending_written = True

            def mark_drained():
                if pending_written:
                    self._write_pointer(
                        process_marker, json.dumps(dict(record, state="drained"))
                    )

            lease = InstallerProcessLease(process, mark_drained)

            def recover():
                lease.terminate()
                self._discard_candidate(path)

            try:
                if operation is not None:
                    operation.register_process(lease)
                lease.start(cancelled, mark_pending)
                while returncode is None:
                    if cancelled():
                        raise EnvironmentError("cancelled")
                    if time.monotonic() >= deadline:
                        raise EnvironmentError("environment_timeout")
                    try:
                        returncode = process.wait(timeout=0.2)
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                try:
                    try:
                        process.stdin.close()
                    finally:
                        lease.terminate()
                except (OSError, EnvironmentError, subprocess.TimeoutExpired) as error:
                    if operation is not None:
                        operation.register_temp(recover)
                    try:
                        path.mkdir(exist_ok=True)
                        marker.touch()
                    except OSError as marker_error:
                        raise EnvironmentError(
                            "environment_cleanup_failed"
                        ) from marker_error
                    raise EnvironmentError("environment_cleanup_failed") from error
            if returncode:
                log.seek(max(0, log.seek(0, os.SEEK_END) - 16384))
                raise EnvironmentError(
                    "environment_install_failed",
                    log.read().decode("utf-8", errors="replace"),
                )
