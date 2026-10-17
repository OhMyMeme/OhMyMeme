#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <wchar.h>

#define EXIT_USAGE 64
#define EXIT_JOB 65
#define EXIT_SETUP 66
#define EXIT_CREATE 67
#define EXIT_WAIT 68
#define EXIT_CONTROL 130

static HANDLE control_event;

/* 控制回调仅通知主线程，由主线程终止并等待 child。 */
static BOOL WINAPI on_control(DWORD event)
{
    if (event == CTRL_C_EVENT || event == CTRL_BREAK_EVENT ||
        event == CTRL_CLOSE_EVENT || event == CTRL_LOGOFF_EVENT ||
        event == CTRL_SHUTDOWN_EVENT) {
        SetEvent(control_event);
        return TRUE;
    }
    return FALSE;
}

/* 诊断只使用 stderr，不污染 JSONRPC stdout。 */
static int failure(const char *operation, int code)
{
    fprintf(stderr, "ohmymeme launcher: %s (Win32=%lu)\n",
            operation, (unsigned long)GetLastError());
    return code;
}

/* 按 MS CRT 规则总是加引号，双写引号前和尾部的反斜杠。 */
static wchar_t *quote_argument(wchar_t *output, const wchar_t *argument)
{
    size_t slashes;
    *output++ = L'"';
    for (;;) {
        slashes = 0;
        while (*argument == L'\\') {
            ++slashes;
            ++argument;
        }
        if (*argument == L'"' || *argument == L'\0') {
            slashes *= 2;
        }
        while (slashes-- > 0) {
            *output++ = L'\\';
        }
        if (*argument == L'\0') {
            break;
        }
        if (*argument == L'"') {
            *output++ = L'\\';
        }
        *output++ = *argument++;
    }
    *output++ = L'"';
    return output;
}

/* 逐字节读取放行标记，不预读或缓存随后发给 sidecar 的 RPC 字节。 */
static BOOL await_job_release(HANDLE input)
{
    static const char expected[] = "OHMYMEME-LAUNCHER-1\n";
    size_t index;
    DWORD count;
    DWORD available;
    char value;
    BOOL in_job = FALSE;
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits;
    for (index = 0; index < sizeof(expected) - 1; ++index) {
        /* 匿名管道可用 PeekNamedPipe 查询；避免无数据的 ReadFile 阻塞控制退出。 */
        for (;;) {
            if (WaitForSingleObject(control_event, 0) == WAIT_OBJECT_0) {
                SetLastError(ERROR_OPERATION_ABORTED);
                return FALSE;
            }
            if (!PeekNamedPipe(input, NULL, 0, NULL, &available, NULL)) {
                return FALSE;
            }
            if (available > 0) {
                break;
            }
            WaitForSingleObject(control_event, 10);
        }
        if (!ReadFile(input, &value, 1, &count, NULL) || count != 1 ||
            value != expected[index]) {
            SetLastError(ERROR_INVALID_DATA);
            return FALSE;
        }
    }
    ZeroMemory(&limits, sizeof(limits));
    if (!IsProcessInJob(GetCurrentProcess(), NULL, &in_job) || !in_job ||
        !QueryInformationJobObject(NULL, JobObjectExtendedLimitInformation,
                                   &limits, sizeof(limits), NULL)) {
        return FALSE;
    }
    if (!(limits.BasicLimitInformation.LimitFlags & JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE) ||
        (limits.BasicLimitInformation.LimitFlags &
         (JOB_OBJECT_LIMIT_BREAKAWAY_OK | JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK))) {
        SetLastError(ERROR_ACCESS_DENIED);
        return FALSE;
    }
    return TRUE;
}

/* 仅在独立原生进程清 DLL 搜索目录，继承管道并等待 sidecar 退出。 */
int wmain(int argc, wchar_t **argv)
{
    STARTUPINFOW startup;
    PROCESS_INFORMATION child;
    HANDLE handles[2];
    HANDLE child_job;
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits;
    wchar_t *command, *cursor;
    size_t capacity = 1, length;
    DWORD wait_result, exit_code;
    int index;
    if (argc < 3 || wcscmp(argv[1], L"--") != 0) {
        fprintf(stderr, "usage: ohmymeme-runtime-launcher.exe -- <python.exe> [args...]\n");
        return EXIT_USAGE;
    }
    control_event = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (!control_event || !SetConsoleCtrlHandler(on_control, TRUE)) {
        return failure("control handler", EXIT_SETUP);
    }
    ZeroMemory(&startup, sizeof(startup));
    ZeroMemory(&child, sizeof(child));
    startup.cb = sizeof(startup);
    startup.dwFlags = STARTF_USESTDHANDLES;
    startup.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    startup.hStdOutput = GetStdHandle(STD_OUTPUT_HANDLE);
    startup.hStdError = GetStdHandle(STD_ERROR_HANDLE);
    if (!await_job_release(startup.hStdInput)) {
        if (WaitForSingleObject(control_event, 0) == WAIT_OBJECT_0) {
            return EXIT_CONTROL;
        }
        return failure("Job release required", EXIT_JOB);
    }
    if (WaitForSingleObject(control_event, 0) == WAIT_OBJECT_0) {
        return EXIT_CONTROL;
    }
    if (!SetDllDirectoryW(NULL)) {
        return failure("SetDllDirectoryW", EXIT_SETUP);
    }
    /* 嵌套 Job 只管理 sidecar，launcher 控制退出时也能排空其后代。 */
    child_job = CreateJobObjectW(NULL, NULL);
    ZeroMemory(&limits, sizeof(limits));
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    if (!child_job || !SetInformationJobObject(child_job,
            JobObjectExtendedLimitInformation, &limits, sizeof(limits))) {
        return failure("sidecar Job", EXIT_JOB);
    }
    for (index = 2; index < argc; ++index) {
        length = wcslen(argv[index]);
        if (length > 32767 || capacity + length * 2 + 3 > 32767) {
            SetLastError(ERROR_FILENAME_EXCED_RANGE);
            return failure("command length", EXIT_USAGE);
        }
        capacity += length * 2 + 3;
    }
    command = calloc(capacity, sizeof(wchar_t));
    if (!command) {
        SetLastError(ERROR_NOT_ENOUGH_MEMORY);
        return failure("command allocation", EXIT_SETUP);
    }
    cursor = command;
    for (index = 2; index < argc; ++index) {
        if (index != 2) {
            *cursor++ = L' ';
        }
        cursor = quote_argument(cursor, argv[index]);
    }
    *cursor = L'\0';
    /* 不设置 BREAKAWAY；新进程自动继承已确认的非逃逸 Job。 */
    if (!CreateProcessW(argv[2], command, NULL, NULL, TRUE, CREATE_SUSPENDED,
                        NULL, NULL, &startup, &child)) {
        free(command);
        return failure("CreateProcessW", EXIT_CREATE);
    }
    free(command);
    if (!AssignProcessToJobObject(child_job, child.hProcess) ||
        ResumeThread(child.hThread) == (DWORD)-1) {
        failure("sidecar Job assignment/resume", EXIT_JOB);
        TerminateProcess(child.hProcess, EXIT_JOB);
        WaitForSingleObject(child.hProcess, INFINITE);
        CloseHandle(child.hThread);
        CloseHandle(child.hProcess);
        CloseHandle(child_job);
        return EXIT_JOB;
    }
    CloseHandle(child.hThread);
    handles[0] = child.hProcess;
    handles[1] = control_event;
    wait_result = WaitForMultipleObjects(2, handles, FALSE, INFINITE);
    if (wait_result == WAIT_OBJECT_0 + 1) {
        /* Job 终止覆盖 child 的后代；不让控制事件留下无人等待的树。 */
        TerminateJobObject(child_job, EXIT_CONTROL);
        WaitForSingleObject(child.hProcess, INFINITE);
        exit_code = EXIT_CONTROL;
    } else if (wait_result != WAIT_OBJECT_0 ||
               !GetExitCodeProcess(child.hProcess, &exit_code)) {
        failure("wait sidecar", EXIT_WAIT);
        TerminateJobObject(child_job, EXIT_WAIT);
        WaitForSingleObject(child.hProcess, INFINITE);
        exit_code = EXIT_WAIT;
    }
    CloseHandle(child.hProcess);
    CloseHandle(child_job);
    SetConsoleCtrlHandler(on_control, FALSE);
    CloseHandle(control_event);
    ExitProcess(exit_code);
    return EXIT_WAIT;
}
