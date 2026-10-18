import hashlib
import os
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path

from .dependency_materializer import (
    DependencyError,
    validate_wheel_archive,
    wheel_matches_tag,
)
from .runtime import process_tree

_ENV_KEYS = ("SYSTEMROOT", "WINDIR", "COMSPEC", "LANG", "LC_ALL")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_TAIL_BYTES = 64 * 1024
_STDERR_DETAIL_BYTES = 2 * 1024
_POLL_SECONDS = 0.05


# 计算文件摘要，避免整文件读入内存。
def _digest(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as reader:
        while chunk := reader.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


# 把包内相对脚本路径解析为不越界、非符号链接的 .py 文件。
def _script_path(prepared_dir, relative):
    if not isinstance(relative, str):
        raise DependencyError("build_required", "invalid_script")
    parts = relative.split("/")
    if (
        not relative
        or "\\" in relative
        or ":" in relative
        or relative.startswith("/")
        or any(part in ("", ".", "..") for part in parts)
        or any(ord(char) < 32 for char in relative)
    ):
        raise DependencyError("build_required", "invalid_script")
    root = Path(prepared_dir).resolve()
    path = root.joinpath(*parts)
    if path.is_symlink() or not path.is_file() or path.suffix.lower() != ".py":
        raise DependencyError("build_required", "invalid_script")
    if not path.resolve().is_relative_to(root):
        raise DependencyError("build_required", "invalid_script")
    return path


# 按白名单构造构建环境，临时与用户目录全部指向工作区内。
def _build_env(workspace):
    env = {}
    for key in _ENV_KEYS:
        value = os.environ.get(key)
        if value is not None:
            env[key] = value
    path = os.environ.get("PATH")
    if path is not None:
        env["PATH"] = path
    temporary = workspace / "tmp"
    home = workspace / "home"
    temporary.mkdir()
    home.mkdir()
    env["TEMP"] = str(temporary)
    env["TMP"] = str(temporary)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    return env


# 线程读取子进程输出，只保留尾部定长字节。
def _read_tail(stream, sink):
    try:
        while True:
            chunk = stream.read(1024 * 64)
            if not chunk:
                break
            sink.extend(chunk)
            if len(sink) > _TAIL_BYTES:
                del sink[: len(sink) - _TAIL_BYTES]
    except (OSError, ValueError):
        return


# 把尾部字节安全解码为文本。
def _tail_text(sink, size):
    return bytes(sink[-size:]).decode("utf-8", "replace")


# 校验构建声明与锁行一致后返回期望摘要。
def _expected_digest(build_row, lock_row):
    output = build_row.get("output")
    if not isinstance(output, str) or not output.lower().endswith(".whl"):
        raise DependencyError("build_required", "invalid_build_row")
    if not isinstance(lock_row, dict) or lock_row.get("filename") != output:
        raise DependencyError("lock_invalid", str(output))
    expected = lock_row.get("sha256")
    if not isinstance(expected, str) or _SHA256.fullmatch(expected) is None:
        raise DependencyError("lock_invalid", str(output))
    declared = build_row.get("output_sha256")
    if declared is not None and (
        not isinstance(declared, str) or _SHA256.fullmatch(declared) is None
    ):
        raise DependencyError("lock_invalid", str(output))
    return expected, declared


# 按声明与用户确认在受限工作区运行构建脚本并交付通过校验的 wheel。
def build_wheel(
    prepared_dir,
    build_row,
    lock_row,
    python_executable,
    workspace_parent,
    confirm,
    deliver_dir,
    cancelled=None,
    spawn=None,
    kill=None,
):
    if not isinstance(build_row, dict):
        raise DependencyError("build_required", "invalid_build_row")
    tag = build_row.get("tag")
    script = build_row.get("script")
    timeout = build_row.get("timeout_seconds")
    if (
        not isinstance(tag, str)
        or not tag
        or not isinstance(script, str)
        or type(timeout) is not int
        or timeout <= 0
    ):
        raise DependencyError("build_required", "invalid_build_row")
    expected, declared = _expected_digest(build_row, lock_row)
    path = _script_path(prepared_dir, script)
    info = {
        "plugin_dir": Path(prepared_dir).name,
        "script": script,
        "script_sha256": _digest(path),
        "tag": tag,
        "timeout_seconds": timeout,
        "requires_toolchain": bool(build_row.get("requires_toolchain", False)),
        "output": build_row["output"],
    }
    if not callable(confirm) or confirm(info) is not True:
        raise DependencyError("build_required", "not_confirmed")
    if cancelled is not None and cancelled():
        raise DependencyError("cancelled")
    if _digest(_script_path(prepared_dir, script)) != info["script_sha256"]:
        raise DependencyError("build_required", "script_changed")
    spawn = process_tree.spawn_worker if spawn is None else spawn
    kill = process_tree.kill_tree if kill is None else kill
    Path(workspace_parent).mkdir(parents=True, exist_ok=True)
    workspace = Path(
        tempfile.mkdtemp(prefix="ohmymeme-dependency-build-", dir=workspace_parent)
    )
    process = None
    threads = []
    try:
        out = workspace / "out"
        out.mkdir()
        argv = [
            str(python_executable),
            "-I",
            "-B",
            "-u",
            str(path),
            "--output-dir",
            str(out),
            "--tag",
            tag,
            "--wheel",
            build_row["output"],
        ]
        process = spawn(argv, _build_env(workspace), cwd=str(workspace))
        if process.stdin is not None:
            try:
                process.stdin.close()
            except OSError:
                pass
        stdout = bytearray()
        stderr = bytearray()
        for stream, sink in ((process.stdout, stdout), (process.stderr, stderr)):
            if stream is None:
                continue
            thread = threading.Thread(
                target=_read_tail, args=(stream, sink), daemon=True
            )
            thread.start()
            threads.append(thread)
        deadline = time.monotonic() + timeout
        while True:
            code = process.poll()
            if code is not None:
                break
            if cancelled is not None and cancelled():
                kill(process)
                raise DependencyError("cancelled")
            if time.monotonic() >= deadline:
                kill(process)
                raise DependencyError("build_required", "timeout")
            time.sleep(_POLL_SECONDS)
        for thread in threads:
            thread.join(timeout=5)
        if code != 0:
            detail = _tail_text(stderr, _STDERR_DETAIL_BYTES)
            raise DependencyError("build_required", f"exit {code}: {detail}")
        entries = list(out.iterdir())
        if len(entries) != 1:
            raise DependencyError("build_required", "unexpected output")
        artifact = entries[0]
        if artifact.name != build_row["output"]:
            raise DependencyError("build_required", "unexpected output")
        if artifact.is_symlink() or not artifact.is_file():
            raise DependencyError("build_required", "unexpected output")
        validate_wheel_archive(artifact)
        if not wheel_matches_tag(artifact.name, tag):
            raise DependencyError("tag_mismatch", artifact.name)
        actual = _digest(artifact)
        if actual != expected or (declared is not None and actual != declared):
            raise DependencyError("hash_mismatch", artifact.name)
        destination_dir = Path(deliver_dir)
        destination_dir.mkdir(parents=True, exist_ok=True)
        destination = destination_dir / artifact.name
        shutil.move(str(artifact), str(destination))
        return destination
    finally:
        if process is not None:
            if process.poll() is None:
                kill(process)
            for thread in threads:
                thread.join(timeout=5)
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is None:
                    continue
                try:
                    stream.close()
                except OSError:
                    pass
        shutil.rmtree(workspace, ignore_errors=True)


class BuiltWheelSource:
    # 作为最后一个 wheel 来源，仅在缺 wheel 时按确认构建当前标签产物。
    def __init__(
        self,
        prepared_dir,
        build_rows_by_tag,
        python_executable,
        workspace_parent,
        confirm,
        tag,
    ):
        self.prepared_dir = Path(prepared_dir)
        self.build_rows_by_tag = build_rows_by_tag
        self.python_executable = python_executable
        self.workspace_parent = Path(workspace_parent)
        self.confirm = confirm
        self.tag = tag

    # 仅构建与声明输出同名的 wheel，其余情形保持缺 wheel。
    def fetch(self, filename, sha256, dest_dir, cancelled=None):
        row = self.build_rows_by_tag.get(self.tag)
        if not isinstance(row, dict) or row.get("output") != filename:
            raise DependencyError("wheel_missing", str(filename))
        lock_row = {"filename": filename, "sha256": sha256}
        return build_wheel(
            self.prepared_dir,
            row,
            lock_row,
            self.python_executable,
            self.workspace_parent,
            self.confirm,
            dest_dir,
            cancelled=cancelled,
        )
