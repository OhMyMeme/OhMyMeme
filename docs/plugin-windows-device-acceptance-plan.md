# Windows 设备验收：本机组装与验收规划

## Steps
- [x] W1：Windows 开发期组装脚本（runtime、各插件 payload、依赖锁、平台 ZIP）
- [x] W2：隔离数据目录的源码运行器与验收探针（探针已实现；GUI 运行器留给 W4 人工启动）
- [x] W3：10 个插件的 Windows 静态/原型验收报告（见 R8 记录"Windows 本机原型验收"）
- [ ] W4：设备验收清单与逐项执行（需要用户在场）

## 范围

仅 Windows x64、CPython 3.12、`cp312-cp312-win_amd64`。Linux 与 macOS 不在本轮。所有第三方二进制与构建产物只落在 `%TEMP%\opencode\w-stage`，不入库、不提交；仓库只新增脚本、测试与文档。报告仍为 `release_verified: false`。

## 原则

1. 数据隔离：验收运行把 `APPDATA`、`LOCALAPPDATA` 指到临时目录，绝不读写用户真实 `%APPDATA%\OhMyMeme`、`%LOCALAPPDATA%\OhMyMeme`。
2. 不读取真实账号数据。会读取真实微信、QQ、Telegram、抖音账号的插件，设备验收时由用户在场、明确同意后才运行，且只读。
3. 只用本机已有工具链：mise 的 Python 3.12、已装的 VS 2022 Build Tools、已装的 Node。不全局安装编译器。
4. 缺什么就明确失败，不借宿主 Python、PATH 或其他插件依赖补齐。

## W1 组装脚本

新增 `scripts/plugin_stage_windows.py`（开发期工具，不进宿主运行路径，不联网下载 runtime 本体——runtime 归档由 `--runtime-artifact` 显式给出）：

- `runtime`：从显式的 CPython 3.12 embeddable zip 与 SDK 源目录，调用 `plugin_payload_build.build_runtime` 的逻辑组装 sidecar；可选编译 launcher（MSVC，经 `vcvars64`）并传入。缺 launcher 时源码运行允许，但在报告里标明冻结必须有 launcher。
- `lock`：对一个插件，读取其 `pyproject.toml` 的依赖，经 `pip download --only-binary` + `--platform win_amd64 --abi cp312`（镜像可配）下载到 stage wheelhouse，缺 wheel 的包（如 tgcrypto）改为从 sdist 用 MSVC 构建 wheel；把全部 wheel（含插件自身 wheel，由 `pip wheel --no-deps` 从插件目录构建）写成依赖锁 `{schema_version:1,wheels:[{distribution,version,filename,sha256,tag}]}`。
- `package`：依赖锁 + 自带 wheel + 描述符，调用 `plugin_extension_package.pack_dependency_extension` 生成"锁加 wheel"ZIP；这样验收同时覆盖 D1–D5 的安装期物化路径。
- `all`：按 `plugin_inventory` 枚举的全部插件顺序执行，单个插件失败不阻断其余，最终输出汇总表（插件、依赖数、wheel 总字节、ZIP 路径、失败原因）。
- 平台标签固定 `cp312-cp312-win_amd64`；纯 Python 插件仅声明 `py3-none-any` 的目标需要保持其描述符的 payload tag，不改插件描述符。

## W2 源码运行器与探针

- `scripts/plugin_device_probe.py`：设置隔离的 `APPDATA`/`LOCALAPPDATA`，用 `Container(root)` 装配宿主，经 `ExtensionHost.install_zip` 安装 W1 生成的 ZIP（走真实 prepare_zip、依赖物化、commit），随后对每个插件：读 `status()`、解析 descriptor、启动 worker、调用无副作用动作（若描述符有 `check_env` 类只读动作则调用；否则只验证 worker 能 import 并响应 `runtime.initialize`），输出 JSON 报告。不读取真实账号数据，不联网（对象存储、LAN、抖音不发起外部请求）。
- 可选 `--gui`：以隔离目录启动 `python -m ohmymeme` 供 W4 用户目视验收。

## W3 报告

每个插件一行：安装是否成功、依赖是否物化、`can_use`、worker 是否启动、无副作用动作结果、失败码。汇总写入 `docs/plugin-neutral-host-implementation.md` 的 R8 记录，不勾选"发布验收"。

## W4 设备验收清单（需要用户在场）

以隔离数据目录启动宿主，逐项确认：

1. 窗口启动、托盘与全局快捷键基本可用（宿主本身，非插件）。
2. 设置窗口的"插件"页能列出已安装的 10 个插件，依赖状态为"依赖已就绪"。
3. 依赖镜像小节能读取、测速。
4. 本地 ZIP 安装一个缺依赖的插件，观察失败文案；勾选"允许运行构建脚本"后弹出原生确认框并可拒绝。
5. 只读类动作：QQNT 环境检查、微信环境检查、Telegram tdata 选择器（仅选择路径，不导入）、手机版 QQ 的 ADB 设备检测。
6. 对象存储同步与 LAN：只验证配置表单与连接测试按钮的响应，不连接真实服务，除非用户给出测试服务。
7. 卸载一个插件，确认图库不受影响。

每项由用户确认通过/失败，结果追加到文档。涉及真实账号数据的导入不在本轮自动执行。

## 分工

- 主模型：本规划、W4 清单、各阶段复核与提交、涉及真实账号数据的任何决定。
- 副手模型：W1、W2 脚本与单元测试、W3 汇总。

## 已知风险

- 微信 helper 为外部 EXE 且无法复现，W1 只构建 Python 部分，helper 缺失时微信插件的环境检查应报缺失，验收时如实记录。
- launcher 未编译：源码运行不需要，冻结才需要，本轮不冻结。
- 抖音 `curl_cffi` 原生 wheel、Telegram `tgcrypto` 自建 wheel 已在 R8 验证可行。
