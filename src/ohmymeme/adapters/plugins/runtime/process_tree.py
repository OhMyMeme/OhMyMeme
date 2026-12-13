# pyright: basic

"""worker 子进程启动、Job Object/进程组与整树回收。"""

import os
import signal
import subprocess
import threading
import time

_JOB_LOCK = threading.Lock()
_JOB_HANDLE = "_ohmymeme_job_handle"
_JOB_PROCESSES = "_ohmymeme_draining_job_processes"


# 只读取显式绑定的句柄，Mock 自动生成的属性不算 Job 所有权。
def _worker_job(process):
    value = vars(process).get(_JOB_HANDLE)
    return value if type(value) is int and value > 0 else None


# 纯查询当前进程对象持有的 Job，不按可能复用的 PID 寻找资源。
def has_worker_job(process):
    with _JOB_LOCK:
        return _worker_job(process) is not None


# 已确认排空并关闭的 Job 允许继续收尾；丢失句柄没有这项证明。
def worker_job_drained(process):
    return vars(process).get(_JOB_HANDLE, False) is None


# 启动 worker 子进程并纳入整树回收范围
def spawn_worker(argv, env, cwd=None, output=None):
    kwargs = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE if output is None else output,
        "stderr": subprocess.PIPE if output is None else output,
        "env": env,
        "cwd": cwd,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kwargs["start_new_session"] = True
    process = subprocess.Popen(argv, **kwargs)
    if os.name != "nt":
        process._ohmymeme_pgid = process.pid
    _assign_job(process)
    return process


# 为 64 位 Windows 句柄声明正确的 ctypes 参数宽度。
def _kernel32():
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    signatures = {
        "CreateJobObjectW": ([wintypes.LPVOID, wintypes.LPCWSTR], wintypes.HANDLE),
        "SetInformationJobObject": (
            [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD],
            wintypes.BOOL,
        ),
        "OpenProcess": (
            [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD],
            wintypes.HANDLE,
        ),
        "AssignProcessToJobObject": ([wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL),
        "TerminateJobObject": ([wintypes.HANDLE, wintypes.UINT], wintypes.BOOL),
        "QueryInformationJobObject": (
            [
                wintypes.HANDLE,
                ctypes.c_int,
                wintypes.LPVOID,
                wintypes.DWORD,
                wintypes.LPVOID,
            ],
            wintypes.BOOL,
        ),
        "WaitForSingleObject": ([wintypes.HANDLE, wintypes.DWORD], wintypes.DWORD),
        "CloseHandle": ([wintypes.HANDLE], wintypes.BOOL),
    }
    for name, (arguments, result) in signatures.items():
        function = getattr(kernel, name)
        function.argtypes = arguments
        function.restype = result
    return kernel


# 回收前禁止新进程加入，同时保留句柄关闭时的终止保护。
def _set_job_limits(kernel32, job, *, draining=False):
    import ctypes
    from ctypes import wintypes

    class _BasicLimitInformation(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.POINTER(ctypes.c_ulong)),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [("Counter", ctypes.c_uint64) for _ in range(6)]

    class _ExtendedLimitInformation(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimitInformation),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    info = _ExtendedLimitInformation()
    # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    info.BasicLimitInformation.LimitFlags = 0x2000
    if draining:
        # JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x0008，活动上限保持为零。
        info.BasicLimitInformation.LimitFlags |= 0x0008
    # JobObjectExtendedLimitInformation = 9
    return kernel32.SetInformationJobObject(
        job, 9, ctypes.byref(info), ctypes.sizeof(info)
    )


# 把 Windows 子进程加入 KILL_ON_JOB_CLOSE 的 Job Object
def _assign_job(process):
    if os.name != "nt":
        return
    kernel32 = None
    job = None
    handle = None
    try:
        kernel32 = _kernel32()
        job = kernel32.CreateJobObjectW(None, None)
        if not job or not _set_job_limits(kernel32, job):
            return
        # PROCESS_SET_QUOTA | PROCESS_TERMINATE
        handle = kernel32.OpenProcess(0x0100 | 0x0001, False, process.pid)
        if not handle:
            return
        with _JOB_LOCK:
            if _JOB_HANDLE in vars(process):
                return
            if kernel32.AssignProcessToJobObject(job, handle):
                vars(process)[_JOB_HANDLE] = job
                job = None
    except Exception:
        # Worker 与安装门控在放行前核验 Job 归属。
        return
    finally:
        if kernel32 is not None:
            if handle:
                kernel32.CloseHandle(handle)
            if job:
                kernel32.CloseHandle(job)


# 结束 worker 及其后代进程，先温和后强杀
def kill_tree(process, timeout=5.0):
    if os.name == "nt":
        _terminate_windows(process, timeout)
    else:
        _signal_posix(process, signal.SIGTERM)
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        pass
    finally:
        if os.name != "nt":
            # 根进程退出不代表其后代退出，继续回收启动时记录的进程组。
            _signal_posix(process, signal.SIGKILL)
    if os.name == "nt" and process.poll() is None:
        try:
            process.kill()
        except OSError:
            pass
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        pass
    if os.name != "nt" and hasattr(process, "_ohmymeme_pgid"):
        group = process._ohmymeme_pgid
        deadline = time.monotonic() + timeout
        while True:
            try:
                os.killpg(group, 0)
            except ProcessLookupError:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OSError("worker process group did not drain")
            time.sleep(min(0.02, remaining))
        del process._ohmymeme_pgid


# Windows 优先 TerminateJobObject，缺失时 taskkill /T
def _terminate_windows(process, timeout):
    state = vars(process)
    lock = state.setdefault("_ohmymeme_job_termination_lock", threading.Lock())
    with lock:
        job = _worker_job(process)
        if job is not None:
            kernel32 = _kernel32()
            deadline = time.monotonic() + timeout
            if _JOB_PROCESSES not in state:
                if not _set_job_limits(kernel32, job, draining=True):
                    raise OSError("worker Job could not close process admission")
                state[_JOB_PROCESSES] = _windows_job_processes(kernel32, job, deadline)
            try:
                kernel32.TerminateJobObject(job, 1)
            except OSError:
                pass
            for handle in state[_JOB_PROCESSES]:
                remaining = max(0, int((deadline - time.monotonic()) * 1000))
                if kernel32.WaitForSingleObject(handle, remaining) != 0:
                    raise OSError("worker Job process did not exit")
            _wait_windows_job(kernel32.QueryInformationJobObject, job, deadline)
            if not kernel32.CloseHandle(job):
                raise OSError("worker Job handle could not be closed")
            state[_JOB_HANDLE] = None
            for handle in state.pop(_JOB_PROCESSES):
                kernel32.CloseHandle(handle)
            return
        if worker_job_drained(process):
            # 已绑定的 Job 已由另一回收者关闭，不能再用 PID 触发 taskkill。
            return
    if process.poll() is not None:
        # 未登记 Job 时不能对已经退出且可能被复用的 PID 调用 taskkill。
        return
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            capture_output=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


# 保留可等待的进程句柄，直到终止请求实际生效。
def _windows_job_processes(kernel32, job, deadline):
    import ctypes

    handles = []
    try:
        for pid in _windows_job_pids(kernel32, job, deadline):
            handle = kernel32.OpenProcess(0x00100000, False, pid)
            if handle:
                handles.append(handle)
            elif ctypes.get_last_error() != 87:
                # ERROR_INVALID_PARAMETER：该进程已从系统进程表退出。
                raise OSError("worker Job process handle unavailable")
    except BaseException:
        for handle in handles:
            kernel32.CloseHandle(handle)
        raise
    return handles


# 查询已封闭准入的 Job 仍有记录的进程 ID，长度不足时扩展缓冲区。
def _windows_job_pids(kernel32, job, deadline):
    import ctypes
    from ctypes import wintypes

    capacity = 16
    while True:

        class ProcessIds(ctypes.Structure):
            _fields_ = [
                ("assigned", wintypes.DWORD),
                ("count", wintypes.DWORD),
                ("pids", ctypes.c_size_t * capacity),
            ]

        info = ProcessIds()
        if kernel32.QueryInformationJobObject(
            job, 3, ctypes.byref(info), ctypes.sizeof(info), None
        ):
            return info.pids[: info.count]
        if ctypes.get_last_error() != 234 or time.monotonic() >= deadline:
            raise OSError("worker Job process list unavailable")
        capacity = max(capacity * 2, info.assigned)


# TerminateJobObject 请求结束进程，活动计数归零后再关闭 Job。
def _wait_windows_job(query, job, deadline):
    import ctypes
    from ctypes import wintypes

    class Accounting(ctypes.Structure):
        _fields_ = [
            ("total_user_time", ctypes.c_int64),
            ("total_kernel_time", ctypes.c_int64),
            ("period_user_time", ctypes.c_int64),
            ("period_kernel_time", ctypes.c_int64),
            ("page_faults", wintypes.DWORD),
            ("total_processes", wintypes.DWORD),
            ("active_processes", wintypes.DWORD),
            ("terminated_processes", wintypes.DWORD),
        ]

    info = Accounting()
    while True:
        if not query(job, 1, ctypes.byref(info), ctypes.sizeof(info), None):
            raise OSError("worker Job accounting unavailable")
        if info.active_processes == 0:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise OSError("worker Job did not drain")
        time.sleep(min(0.02, remaining))


# POSIX 向进程组发信号，失败回退单进程
def _signal_posix(process, sig):
    group = getattr(process, "_ohmymeme_pgid", None)
    try:
        if group is None:
            if process.poll() is not None:
                return
            group = os.getpgid(process.pid)
        os.killpg(group, sig)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            process.send_signal(sig)
        except (ProcessLookupError, OSError):
            pass
