# pyright: basic

"""worker 子进程启动、Job Object/进程组与整树回收。"""

import os
import signal
import subprocess
import threading

_JOB_LOCK = threading.Lock()
_JOB_HANDLE = "_ohmymeme_job_handle"


# 只读取显式绑定的句柄，Mock 自动生成的属性不算 Job 所有权。
def _worker_job(process):
    value = vars(process).get(_JOB_HANDLE)
    return value if type(value) is int and value > 0 else None


# 纯查询当前进程对象持有的 Job，不按可能复用的 PID 寻找资源。
def has_worker_job(process):
    with _JOB_LOCK:
        return _worker_job(process) is not None


# 启动 worker 子进程并纳入整树回收范围
def spawn_worker(argv, env, cwd=None):
    kwargs = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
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
        "CloseHandle": ([wintypes.HANDLE], wintypes.BOOL),
    }
    for name, (arguments, result) in signatures.items():
        function = getattr(kernel, name)
        function.argtypes = arguments
        function.restype = result
    return kernel


# 把 Windows 子进程加入 KILL_ON_JOB_CLOSE 的 Job Object
def _assign_job(process):
    if os.name != "nt":
        return
    kernel32 = None
    job = None
    handle = None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = _kernel32()
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return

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
        # JobObjectExtendedLimitInformation = 9
        configured = kernel32.SetInformationJobObject(
            job, 9, ctypes.byref(info), ctypes.sizeof(info)
        )
        if not configured:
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
        # 通用旧调用方可回退；新 SDK2 启动必须另外核验 Job 并拒绝失败。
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
        _terminate_windows(process)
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
            if hasattr(process, "_ohmymeme_pgid"):
                del process._ohmymeme_pgid
    if os.name == "nt" and process.poll() is None:
        try:
            process.kill()
        except OSError:
            pass
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        pass


# Windows 优先 TerminateJobObject，缺失时 taskkill /T
def _terminate_windows(process):
    with _JOB_LOCK:
        state = vars(process)
        job = _worker_job(process)
        if job is not None:
            state[_JOB_HANDLE] = None
            try:
                kernel32 = _kernel32()
                try:
                    kernel32.TerminateJobObject(job, 1)
                except Exception:
                    pass
                if not kernel32.CloseHandle(job):
                    raise OSError("worker Job handle could not be closed")
            except BaseException:
                state[_JOB_HANDLE] = job
                raise
            return
        if _JOB_HANDLE in state and state[_JOB_HANDLE] is None:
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
