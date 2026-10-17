# Windows 独立运行时原生启动器

通用启动器不包含插件业务，不链接宿主 Python，不改变多线程宿主的 DLL 搜索目录。
源码与冻结宿主均可选择它；Windows 冻结宿主缺少启动器时必须拒绝执行。
本轮只提供源码与 mock 单测：**没有编译、真实启动或冻结产物验收**。

## 采用依据

PyInstaller 官方文档：
https://pyinstaller.org/en/stable/common-issues-and-pitfalls.html#launching-external-programs-from-the-frozen-application

其中 Windows 小节说明 bootloader 使用 `SetDllDirectoryW`，该设置影响子进程，
启动外部程序前应以 `SetDllDirectoryW(NULL)` 恢复标准搜索顺序；运行时 hook 还可能污染 PATH。
这里在静态 CRT 的独立 launcher 进程内恢复，避免临时更改宿主全局状态与其他线程竞态。
宿主既有窄环境构造把 PATH 限制到 System32，不传宿主 PYTHONPATH 或任意 DLL 环境。
这不是恶意代码沙箱，也不是跨平台 ABI 验证。

## runtime.json

schema 1 增加两个成对字段；没有 launcher 的旧源码运行时仍兼容。
路径是 runtime 根下 POSIX 相对路径，不允许越界、符号链接或系统路径。
摘要必须替换为**物化后实际 launcher.exe 字节**的 64 位小写 SHA-256。
不要将示例占位摘要用于发布。

```json
{
  "schema_version": 1,
  "executable": "python/python.exe",
  "sdk_root": "executor",
  "python_version": "3.12",
  "revision": "windows-runtime-1",
  "stdlib_paths": ["python/python312.zip", "python/DLLs", "python/Lib"],
  "launcher": "launcher/ohmymeme-runtime-launcher.exe",
  "launcher_sha256": "<实际文件的64位小写SHA-256>"
}
```

runtime 与 payload 的既有物化流程负责供应独立 CPython、stdlib、SDK 和平台依赖；
本目录不修改或替代物化工具，不下载输入。声明 launcher 后即使源码运行也严格校验，
缺文件/错摘要不得回退；未声明 launcher 的 Windows 冻结运行返回 `frozen_launcher_required`。

对应 argv 是独立参数序列（不是 shell 命令字符串）：

```text
[<runtime>/launcher/ohmymeme-runtime-launcher.exe,
 --,
 <runtime>/python/python.exe, -I, -S, -u, -B, -X, utf8,
 <runtime>/executor/ohmymeme_plugin_sdk/bootstrap.py,
 --runtime-root, <runtime>, --payload-root, <payload>, --package-root, <package>,
 --plugin-id, <plugin-id>, --generation, <generation>]
```

Unicode 通过 `wmain` / `CreateProcessW` 保留。所有 child argv 按 MS CRT 规则独立加引号，
空参数、空格、双引号、引号前和尾部反斜杠均保留；应用路径显式作为 `lpApplicationName`。
命令长度超过保守的 Windows 上限时拒绝，不截断或经过 shell。

## Job 与管道握手

现有 `spawn_worker` 先 `Popen` 再登记 Job，不能让 launcher 在 Job 分配前创建 child。
因此 `Supervisor` 在 spawn 返回后检查 `process_tree._JOB_HANDLES`，登记失败则整树回收并返回
`launcher_job_required`；登记成功向 stdin 写入并 flush `OHMYMEME-LAUNCHER-1\n`，随后才创建 RPC 通道。
这是启动控制前缀，不属于 JSONRPC。该最小接线没有更改 `process_tree.py`，
依赖其现有私有 Job 表；将来修改表或 spawn 契约时必须同步此门禁。

launcher 逐字节读取标记，不预读任何 RPC 内容，再确认当前 Job 为 KILL_ON_JOB_CLOSE 且
没有 BREAKAWAY_OK / SILENT_BREAKAWAY_OK。stdin EOF 或未收到合法标记时不创建 sidecar。
不提供独立命令行绕过门禁；手工运行不能只按普通外部程序调用。

launcher 使用 `CREATE_SUSPENDED` 创建 child，不设置 CREATE_BREAKAWAY_FROM_JOB；
child 自动继承宿主 Job。再把 child 加入无逃逸许可的嵌套 KILL_ON_JOB_CLOSE Job 后才恢复执行。
嵌套 Job 失败则终止尚未运行的 child 并拒绝。宿主 Job 仍包含 launcher、child 和后代；
嵌套 Job 用于 launcher 控制事件/正常退出时排空 sidecar 遗留后代。
Windows 8+ 支持嵌套 Job；实际支持还取决于宿主所在的外层 Job 限制，失败不降级。

stdin/out/err 通过 `STARTF_USESTDHANDLES` 与继承句柄直通，无中间文本转换或 stdout 日志。
等待 child 后以 `ExitProcess` 传播完整 DWORD exit code。Ctrl-C / Break / Close 等通知主线程，
中断握手读取或终止嵌套 Job，等待 child 退出；Windows 控制台关闭有系统超时，不承诺无限清理时间。
宿主 `CREATE_NO_WINDOW` 路径通常不产生控制台事件，由既有宿主 Job 负责取消/强杀。

启动器自身错误码（可能与 child 自定义错误码重合）：64 参数/命令过长，65 Job/门禁失败，
66 环境/资源初始化失败，67 CreateProcess 失败，68 等待失败，130 控制结束。
诊断只写 stderr。编译器默认系统 DLL 依赖仍需后续产物检查，不能把源码设计当作二进制隔离证明。

## 构建命令（仅文档，未执行）

先通过 mise 选择已经审核的 CMake 与 Windows C 编译工具链；本轮没有安装或构建授权。
在可用的 MSVC 开发者环境中，项目根目录可执行：

```powershell
mise exec -- cmake -S packages/plugin-sdk/launcher -B '<build-dir>' -A x64
mise exec -- cmake --build '<build-dir>' --config Release
Get-FileHash '<build-dir>/Release/ohmymeme-runtime-launcher.exe' -Algorithm SHA256
```

MSVC 配置使用静态 CRT，避免额外第三方 DLL 启动依赖；MinGW 分支使用 `-municode -static`。
架构必须与平台 runtime 输入一致，不能从这些命令推断 arm64/x86 已实际构建或可用。

mock 单测（仅占位文件、假进程和假管道，不运行 launcher/CPython sidecar）：

```powershell
mise exec -- python -m pytest tests/core/test_isolated_launcher.py -q
```

覆盖源码/冻结选择、摘要和路径拒绝、Unicode/空格 argv 保留、Job 登记前不放行、
JSONRPC 创建前消费控制前缀与失败回收。C 引号函数、控制事件、系统 DLL 加载、真实 Job 嵌套、
冻结宿主与透明 JSONRPC 链路仍未实际执行验证。
