# OhMyMeme — AI Agent Guide

## 当前改造授权

合并前工作按 [架构方案 §26](docs/architecture-redesign-2026-11.md#26-合并前收尾计划2026-12-12) 记录。源码、合成测试、真实制品和实际安装分别验收；按提交更新未决项。

当前用户已批准实施严格插件化，执行记录见 [宿主零专属插件内容](docs/plugin-neutral-host-implementation.md)。插件专属 UI、配置、动作、任务、协议、依赖、工具与专属测试归插件；宿主只保留通用能力。不得恢复固定品牌白名单、专属 Wizard/Bridge、兼容算法代理或宿主供应插件专属依赖。按批准阶段复核和提交，未满足完成条件不得勾选。

2026-11-10 当前授权：连续完成 W1–W8，按 [架构重构方案 §25](docs/architecture-redesign-2026-11.md#25-w1w8-全量实施2026-11-10) 规划、实施、验证与阶段提交；不推送或发布。目标为 domain/ports/application/adapters/composition/presentation 六层，不能仅搬目录、增加过渡基线或完成局部切片就勾选整阶段。

用户允许必要的公共平台、DB、协议、存储及十包自身实现变更，每项须有实际消费方、恢复说明和测试。当前 SDK3、数据库 schema v6、manifest 运行期 v5/v6。远端扁平布局及 LAN v1 保持。v5 图库走启动确认和写前备份，SDK2 包须升级。

默认只运行合成单元、隔离 QA 和测试 worker 子进程，不启动真实应用、GUI、浏览器、设备或业务服务。2026-12-13 用户单独授权的隔离 Windows WebView2 验收和弹窗处理见 §26.8。历史 GUI 授权与旧验证只作追溯，不沿用为后续运行授权。源码原型、native 原语、静态库存和 CI 定义都不是发布批准，保持 `release_verified: false`。

宿主只做基本隔离与准入，不增加签名市场或 OS 沙箱。iframe 保持 `allow-scripts`，不增加 `allow-forms` 或 `allow-same-origin`。四同步插件的显式 click/Enter 保存与回读已用隔离 WebView2 和测试路径验证，真实远端仍待验收。目录隔离不等于系统副作用隔离。

## 项目概述
轻量化跨平台表情包管理系统，突破表情包数量限制，支持全局快捷键呼出、搜索复制、FTP/S3/R2 同步、局域网互联。

## 架构
```
系统托盘 (pystray) ↔ 全局快捷键 (pynput)
        ↓ show/hide
WebView 窗口 (pywebview) → Bottle HTTP 服务器 (localhost)
        ↓ JS API 桥 (pywebview.api.method)
通用 JsApi → 图库应用服务 → SQLite (WAL) + 本地缓存
通用扩展 HTTP / iframe → ExtensionHost / HostServices / ServiceOwner
        ↓ SDK3 action / service / callback（stdio JSON-RPC）
独立 sidecar CPython + SDK（stdlib）+ 当前插件完整 payload
        ↓ workspace 相对产物 / 通用图库及受控配置回调
宿主事务、去重、manifest 与恢复（不将持久路径/DB/Config 交给插件）
```

## 技术栈
- **Python 3.12** + **pywebview** (frameless 窗口) + **Bottle** (静态文件/缩略图路由)
- **SQLite** (WAL, `threading.local()` 连接, `threading.Lock()` 写锁)
- **Vue 3 + Naive UI + Lucide**（桌面使用一个 Vite IIFE 入口，设置和插件在主窗口弹层内使用共用主题与 token，图标使用 `@lucide/vue`）
- **PIL/Pillow** (缩略图, 剪贴板图像)
- **pystray** (托盘, 惰性导入避免 headless CI 崩溃)
- **InnoSetup** (Windows 安装包) / **PyInstaller** (打包)
- **GitHub Actions** (lint+test on Ubuntu, build+installer on Windows/Linux/macOS)

## 开发工具链
- `mise.toml` 与 `mise.lock` 是共享工具链版本的来源；使用 `mise install python uv node npm --locked` 安装锁定版本
- 使用 `mise run <task>` 执行项目工作流；运行 `mise tasks ls` 查看可用任务
- 根 `.npmrc` 通过 npm 生命周期的 `node-options` 只给 `@openuidev/lang-core` 的 `postinstall` 设置 `OPENUI_TELEMETRY_DISABLED=1`，保留其他依赖的安装脚本。升级该依赖时复核上游退出变量与脚本入口。
- `mise.local.toml`、`mise.local.lock` 及其他本地 mise 状态不得提交
- 前端类型门禁采用 `tsconfig.json` 的严格配置：主窗口 `app/`/`features/` 的 TS/Vue、`main/shared` TS、设置窗口与 `tests/frontend` TS 纳入根文件；`main/app/main.ts` 与 `main/shared/bridge.ts` 暂不作为根文件，被 import 的 bridge 仍进入依赖检查；`main_window_virtual` 接线测试不再临时排除，类型检查不等于运行时 Bridge 数据验证

## 核心原则

- SDK3 公共契约归 `packages/plugin-sdk`，宿主只实现通用扩展边界，不新增来源分支；独立运行时/payload 缺失必须 fail-closed，不能借宿主 Python/依赖。本机原型不是发布制品证据。
- `plugins/tools/build.py` 是离线构建唯一 CLI，实际实现归 `payload/{runtime,wheels,package}.py`；SDK 的 `runtime_bundle.py` 校验宿主构建前库存。`--worker-runtime` 不代表发布批准；不支持的 Nuitka onefile/macOS 携 runtime 模式须明确拒绝。
- SDK3 离线平台 ZIP 必须包含完整 payload。托管环境 ZIP 通过 `runtime.environment` 声明代码根与依赖，由显式交付的完整 CPython 和 uv 构建候选代次。Telegram 专属测试/夹具归 `plugins/source.telegram/tests`。
- 来源算法、iframe、字段迁移、辅助工具与专属测试归 `plugins/source.*`；手机版 QQ 使用 `source.qq-mobile`。微信 C++/CMake 归 `plugins/source.wechat/tools`，偏移归该包资源；不能恢复宿主 helper/昵称/ADB 专用 callback 或为原 ADB 下载功能凭空增加阻断性摘要要求。
- **不做无关重构** — 严格插件化授权内完成必要调用方与迁移，授权外保持现有架构、设计模式和代码组织
- **尽量不创建新文件** — 优先修改现有文件
- **增改同步** — 增加新功能或创建新文件后，同步修改 `README.md` 和 `AGENTS.md` 中对应描述
- **关联文件同步** — 修改后检查是否需要同步更新 `.gitignore`、`pyproject.toml`、`uv.lock`、`mise.toml`、`package.json` 等关联文件
- 使用中文回答用户的问题

## 代码规范
- 无类型标注（`database.py`/`updater.py` 除外可使用 `typing` 基本类型）
- 无非必要注释（除非用户明确要求）
- 每段函数需要有简单功能注释
- 无 emoji（除非用户要求）
- 无文档字符串（只对公开 API 使用极简单行 docstring）
- 无冗余前缀/后缀说明（写完代码即结束，不加总结）

## 格式 & Lint
- `black src/` (line-length 88,  black 26.5.1)
- `ruff check src/` (select F, E, W, I)
- 宿主公共依赖变更只改 `pyproject.toml` 并重锁 `uv.lock`（`requirements*.txt`/`environment.yml`/`setup.py` 已删除，且由 `scripts/repo_lint.py` 禁止重新引入）；插件专属依赖归本包 pyproject、离线锁及 payload 输入，不回填宿主；开发质量依赖归相应开发清单
- **PR 贡献必须确保 `mise run lint && mise run typecheck-python && mise run test-python && mise run typecheck-frontend && mise run test-frontend && mise run test-contracts && mise run build-frontend && mise run e2e && mise run package-smoke` 全部通过**，CI 会检查这些门禁
- 上述为质量门目标，不是自动运行授权；按当前任务执行最小检查。文档验收仅静态复核，不自动执行脚本、全量测试、浏览器或制品生命周期；R7 的插件独立 CI/构建接线仍由对应工作收口。

## 关键目录

主仓 README 的 Windows 主窗口实拍图位于 `resource/gallery-windows.png`。更新截图时使用隔离数据目录与示例图片。

完整的仓库文件树、目录职责、生成文件标记和依赖方向见 [`docs/project-structure.md`](docs/project-structure.md)；本文档继续作为行为约束和开发规范的权威来源。

```
src/              # 源码根与固定运行时静态资产
  ohmymeme/       # 唯一 Python 业务包
    composition/  # 对象图、平台能力与桌面生命周期装配
      container.py # 共享 DB/assets、图库回调、扩展/同步与控制器装配
      app.py      # 桌面启动及生命周期装配
      cli.py      # 参数、日志、单实例与唯一 main 入口
    domain/       # 纯规则、路径、配置默认值、v5 manifest 与图片准入
    ports/        # 图库、文件、pull、备份、插件存储与桌面生命周期能力
    adapters/     # SQLite、配置、文件系统、媒体、平台、网络和密钥实现
      sqlite/events.py # outbox、投递 token、receipt 及恢复的事务存取
      sqlite/triggers.py # 调度定义、退避状态及投递核验；经 ports/triggers.py 注入
      filesystem/journal.py # JSON 原子发布原语；不合并不同用例阶段机
      filesystem/pull_commit.py # journal v2 文件替换、精确恢复及本地删除
      filesystem/backup_archive.py # ZIP、目录探测、列表和恢复落盘
      filesystem/folder_moves.py # 物理移动、目录维护与回滚，经 FolderMoverPort 注入
      filesystem/folder_scan.py # 目录遍历与实际路径检查，经 FolderScanPort 注入
      filesystem/plugin_workspace.py # 插件任务与服务临时工作区，按注入端口创建和回收
      plugins/    # 插件包、设置、权限、路径授权、KV 和隔离运行时适配器
    application/plugin/transfer.py # 受控配置分享投影，不输出完整 Config
    application/plugin/services/host.py # 公共 callback 协调，文件与资源 I/O 经 PluginFilesPort 注入
    application/plugin/host.py # 描述符、准入、动作/任务与版本变更门禁
    application/plugin/sessions.py # ServiceOwner/ServiceSession、共享 worker 租约和独立连接
    application/plugin/callbacks.py # worker 回调执行、排空计数与有界日志
    application/plugin/tasks.py # 已准入任务的 worker、工作区及资源排空
    application/library/ # manifest、共享写门、媒体与删除用例
      service.py  # 图库写入与排序，仅依赖持久化和文件移动端口
      watch.py    # 注入监听器工厂的去抖、串行与兜底重建
      folders.py  # 目录派生分组重建与扫描管线，复用单一写门租约
      folder_convergence.py # 重名处理，不直接执行文件 I/O
    application/backup.py # 备份准入、进度、错误与归档端口协调
    application/sync/ # 通用对象存储同步用例；不含插件网络协议
    application/operations/ # 任务准入、资源清单、协作取消和关闭排空
    application/lifecycle.py # 桌面资源释放；依赖 ports/lifecycle.py
    presentation/ # pywebview、Bottle 与前端源码
      contracts/ # Pydantic Bridge/HTTP 唯一契约真源
      desktop/api/controllers/ # 主 WebView 显式绑定的公共控制器
      desktop/api/windows_file_dialog.py # Windows 打开、保存和目录选择对话框的 STA 实现
      desktop/api/shared.py # Bridge 与窗口共用的辅助能力和日志状态
      desktop/routes/extensions.py # SDK3 通用管理、动作/任务、设置与 iframe 路由
  ohmymeme/presentation/frontend/ # 主窗口及弹层组件（Vue 3 + Naive UI）
    shared/      # 共用主题、token、Markdown 与 extension-state.ts
    main/        # 主窗口（Vite 构建，产物到 src/webui/dist/ohmymeme-desktop.js）
      app/       # App.vue provider 壳、MainWindow 启动/生命周期、Vite 入口与主窗口样式
      features/  # memes/collections/tags/sorting/imports/sync/updates/dialogs
      shared/    # 唯一 pywebview bridge、转义/焦点工具、TS 类型与 generated DTO
    settings-vue/ # 主窗口内的设置和插件弹层，共用主前端产物
      app/       # App.vue provider 壳与初始化、SettingsShell 导航装配、Vite 入口与布局样式
      features/  # 通用分组与 plugins/ExtensionSlot.vue、ExtensionManager.vue
      shared/    # 设置窗口受控桥接、store 与 markdown；来源表单在插件 iframe
  webui/          # 前端静态文件
    vue.html      # 主窗口唯一入口（Vue）
    vue-settings.html # 独立设置预览入口，供前端测试
    # 旧 import-frame.js/plugin-ui.json 不能用于 SDK3 包
    dist/         # [generated] Vite 构建产物（gitignored）：ohmymeme-desktop.js + settings-vue.js
packages/plugin-sdk/ # 独立纯 stdlib SDK3：descriptor/Registrar/context/worker/object_store/runtime_bundle
packages/plugin-openui/ # OpenUI Lang 静态组件和默认主题，构建与检查方法见包内 README
plugins/          # Git 子模块 OhMyMeme/OhMyMeme-Plugins，主仓只跟踪固定提交
  source.qqnt/    # QQNT 源插件，默认目录探测和手动选择规则见包内 README
  source.qq-mobile/ # 手机版 QQ/ADB 导出插件
  source.telegram/ # Telegram 源插件
  source.douyin/  # 抖音源插件
  source.wechat/  # 微信源插件
  sync.ftp/       # FTP 同步插件
  sync.s3/        # S3 同步插件
  sync.r2/        # R2 同步插件
  sync.webdav/    # WebDAV 同步插件
  transport.lan/  # 完整 LAN 协议/发现/审批/命令/UI 插件，不只是 socket 代理
  index.json      # 官方发行项目索引，不打进宿主、不是 runtime 白名单
  mise.toml       # 插件侧 mise 任务（plugins-pack/plugins-inventory/plugins-test）
  tools/          # 插件侧唯一工具入口 build.py 与迁移后的插件构建/探针模块
    build.py      # 子命令 runtime/payload/package/inventory/checks/probe
    payload/      # common/runtime/wheels/package，构建期完整物化与平台 ZIP
    inventory.py / checks.py # 动态枚举、逐插件隔离 QA 与平台 ZIP 聚合
    plugin_stage_windows.py # 开发期完整 payload 组装，产物不入库、不是发布证据
    probe.py      # run/device 子命令：无界面探针与 --gui 完整隔离桌面入口，产物不入库、不是发布证据
scripts/
  build.py        # PyInstaller + InnoSetup 构建脚本 (i18n zh/en)
  worker_runtime_input.py # 构建期锁定 ZIP、摘要、目标架构及解包边界
  launcher.py     # PyInstaller 入口
  hooks/          # 自定义 PyInstaller hooks（Linux GTK: WebKit2/Soup typelib 收集，内置无对应 hook）
    hook-gi.repository.WebKit2.py
    hook-gi.repository.Soup.py
tests/
  test_core.py    # unittest 风格: Version/Config/Crypto/Database
  test_updater.py   # unittest 风格: 非阻塞版本检查缓存机制 (mock check_latest)
  test_startup.py # pytest 风格: 全生命周期集成测试
  core/test_macos_clipboard.py # 假 AppKit 图片表示与失败回传
  sdk/           # 合成插件的公共 action/service/stdio 契约与生命周期单元
  architecture/  # 分层导入方向、包边界、插件中立与质量门禁契约（越界基线只减不增）
  # 各来源/后端/LAN 的专属测试与 fixture 归 plugins/<id>/tests
  application/test_import_service.py # 导入事务、并发哈希去重、补偿与恢复
  application/test_pull_metadata_commit.py # 真实 DB 的 pull 元数据事务与恢复期望
  application/test_storage_rebind.py # 共享资产路径切根与既有消费者
  test_plugin_catalog.py # 无副作用状态、有效启用与依赖缺失
  test_plugin_runtime_lifecycle.py # worker 超时、取消、重载等生命周期
  application/test_folder_{sync,moves,watch}.py # pytest 风格: 目录重建器幂等/移动语义回滚/监控去抖串行兜底
  application/test_manifest_v4.py # pytest 风格: manifest v4 dir 与 deepest 去重
  application/test_backup_dirs.py # pytest 风格: 备份子目录相对路径往返与旧扁平包兼容
  frontend/meme_cache.test.ts # vitest: useMemes 连续缓存模型纯逻辑（分页/裁剪/远跳/代次/重试/pin）
  frontend/main_window_virtual.test.ts # vitest: MainWindow 虚拟网格接线桩（全局槽位/自研 marquee/自动滚动与补页/drop/取消代次/saving/footer 重试/回顶/手势禁用/卸载；mock 手动挂载区间）
  frontend/grid_interaction.test.ts # vitest: gridInteraction 纯函数（框选矩形/XOR/槽位/速度曲线/落点顺序）
  frontend/plugin_state.test.ts # vitest: can_use fail-closed、刷新事件与重启/依赖文案
  fixtures/grid_slot_probe.cjs # Node 全局槽位同源探针（读 gridInteraction.ts）
```

## js_api 桥接规范
- 主 WebView 的图库、窗口和设置经 `JsApi` 的显式 Bridge 调用，参数与结果限 JSON。缩略图走 `/api/thumb/{id}`。不得为新来源增加专属方法、动态 Bridge 或任意 execute。
- `plugin.json` 是 SDK3 唯一声明源：`schema_version: 3`、引擎范围、`ohmymeme.plugins.v3` 入口、完整平台 payload、settings/schema、actions、services、contributes、resources、migrations、permissions、triggers 与版本依赖。`create_plugin()` 返回独立实例并显式 `register(registrar)`；注册集合与声明一致，不按前端传来的名称做任意 `getattr`。
- `ExtensionHost` 负责已安装描述符、资格、动作/任务、配置快照和 generation；`PackageStore` 负责静态安装/活动版本，`PluginSettingsStore` 负责命名空间/归档/加密。SDK3 不依赖旧固定 provider registry、旧 action 矩阵或来源枚举；旧 SDK1/2 项只列出需升级，不能由新 worker 执行。
- SDK3 HTTP 入口位于 `presentation/desktop/routes/extensions.py`，统一 `/api/extensions` 的目录、安装、连接、设置、invoke、tasks 与 UI 资源。窗口只装配路由；`api/shared.py` 仍是共用日志/辅助状态的唯一归属。旧路由、专属方法及固定投影已移除，不恢复兼容 shim。
- 插件 UI 声明扩展点及 `iframe` 包内 entry/assets_root；既有三槽和工具栏均消费宿主稳定点投影，未知/proposed/无资格不渲染。`ExtensionSlot.vue` 显式打开后加载 `<iframe sandbox="allow-scripts">`；仅接受当前 contentWindow、当前会话的 SDK3 `ready/init/call/task.get/task.cancel`，以 `request_id` 匹配结果、按插件/动作/任务/generation 复核。iframe 不直连 pywebview、不联网、不向宿主 DOM 注入脚本，复杂表单/图标/错误文案归插件。
- 可取消 task 可声明 `background: true`。HTTP 启动复用宿主一次原生确认，宿主以 `extension-menu-tasks.ts` 接管。重开立即发送 `init.background_starting/background_tasks`，后续通过 `background.tasks` 推送变更，按当前贡献、插件、动作及 generation 限定身份和状态。关闭 iframe 仍请求取消私有任务，升级与卸载沿用宿主的排空门禁。
- 动作分 request/task；长任务使用命名空间 task key 与通用效果/资源组，不新增来源 TaskKind。context 只含本次 `workspace/settings` 及 `call/report/log/cancelled/check_cancelled`；只调用声明的 `uses`。`progress` 通知为 `{task_id,value}`，宿主任务快照的 `progress` 才是插件进度对象；不能通过动作名字后缀推断业务。
- `HostServices` 真实消费 `library.import@1/import_batch`、`library@1` 的 snapshot/export_file/apply_metadata/describe、`config@1`、`storage@1`、`dialog@1`、`resource@1`、`settings.transfer@1`。图库提交仍经 Container 的 sink、DB/资产/manifest/恢复；只传 workspace 相对文件、对象引用与有限投影，不传完整 Config、WebUI、DB、宿主持久缓存根。
- 长寿命服务的 `library.transaction` 表示公共回调内的短事务准入，不得在整个监听/网络等待期间持有 `library.write` 或数据库写锁；通用图库/SQLite 端口归 `ports`，不能为某个来源或 LAN 复制一套私有宿主 API。
- `application/plugin/transfer.py::ConfigurationTransfer` 只分享公共基础设置和描述符声明的投影。默认不含密钥；secret export/apply 必须由宿主原生确认授予当前作用域，不接受插件传 `approved` 绕过，不承诺多配置文件全局事务。LAN wire 名称、认证/审批、加密和命令归 LAN 插件，宿主只消费公共图库、受控配置和原生对话框回调。
- settings 的 secret 由 `x-secret` 标注，持久修改显式 `operation: set/clear/keep`，通用 UI 不回显；瞬时密码/Cookie 仅是动作 `x-secret` 参数，不保存到设置或日志。迁移先保留旧原始字节；`legacy-flat-config-v1` 声明字段映射，`legacy-service-selection-v1` 声明旧值精确别名及非 secret partial patch。按 `from` 分流，不对后一类型读取 `rules`；不得在宿主认识品牌或猜旧字段含义。
- 同步插件只使用「启用插件」开关，重启生效。手动同步目标来自可用插件声明的 `object-store` v1 服务，上传多选逐个预览，下载单选。`domain/sync_targets.py` 按插件和服务读取 `sync_policies`。旧 `sync_connection` 和列表只用于迁移、参数恢复与旧配置交换，不决定资格。旧策略只归原服务。`shared/plugin-sync.ts` 把设置 iframe 的 `sync.request` 绑定到当前插件、服务和代次，策略保存、传输和孤儿删除均由宿主确认。云端全量删除每次显式选择目标。
- `ServiceOwner` 持有同一宿主操作的 worker 租约及 workspace，多个 `ServiceSession` 为独立远端连接；SDK `object_store.py` 固定分派 `service.open/call/close`，每连接串行、不同连接可并行，不接受任意实例方法或 socket/LAN 专用 RPC。宿主 `ObjectStoreBackend` 保留 staging、真实布尔检查、列表过滤；diff/hash/排序/pull commit 仍归宿主同步算法。
- 取消只请求停止，不能当作已排空。先登记 worker/临时资源，再允许阻塞；任务、工厂、会话、回调和子进程退出后才释放 lease/workspace。关闭失败保留可回收记录，超时由通用进程树 deadline 兜底，不能清理仍被使用的目录。
- `can_use` 为已安装、有效启用、兼容且 runtime/payload 完整的静态资格，不等于 worker 已启动或网络已通过；`configured_enabled/effective_enabled/pending_restart` 区分意图与本进程状态，`runtime_health` 单列实际启动健康。查询不 import 插件、不启动 worker、不访问远端；前端初始/失败不放行，重试与聚焦/可见刷新通过 `extension-state.ts`，不做状态高频轮询。
- 公开边界与线路细节见 [SDK 文档](packages/plugin-sdk/README.md) 和 [worker 协议](docs/plugin-worker-protocol.md)。旧矩阵 JSON 已删除；其历史兼容证据不替代 SDK3 描述符或实际调用链。
- `packages/plugin-ui-sdk` 提供静态 OpenUI Lang、Naive UI 覆盖清单、SDK3 iframe 客户端和两份离线示例。宿主通过 `init.theme` 与 `theme` 消息发送 v1 主题快照。源码和清单入库，SDK 与示例的 `dist` 由构建生成。

## 插件实现与交付边界

- 首次检出及更新主仓后使用 `git submodule update --init --recursive` 取得固定版本。插件源码、包内测试和 `plugins/tools` 在子模块内提交，先把对应提交推送到插件仓库，再在主仓 `git add plugins` 更新引用。不要将子模块文件复制回主仓。宿主 CI 检出固定提交，禁止自动追踪远端最新版本。

- 仓库插件点击「安装」或「升级」后在线检查，成功才打开确认框。跨来源提醒常显，技术详情默认折叠。预期 SHA-256 来自索引，提交使用独立的预览指纹。

- 已安装插件详情的「检查更新」按安装来源强制刷新仓库索引。原来源缺失时由用户选择仓库，不能自动切换到同名插件。离线回退的缓存不能证明已是最新版。升级复用在线预览和确认流程。

- 仓库浏览缓存位于 `data_dir/plugin-index-cache`，按仓库 URL 和凭据区分，认证索引加密保存。15 分钟内复用，网络失败或限流可回退至 7 天内的已校验索引。手动刷新跳过新鲜缓存，预览、安装必须在线复核。`data_dir/github-token.json` 独立加密保存，设置只读配置状态。仅 `api.github.com` 元数据请求和逐跳复核的同源跳转携带认证，附件不得携带。限流使用 `github_rate_limited` 和 Unix 秒 `retry_at`。

- 官方插件修改 `plugins/<id>/ui.openui` 与包内业务脚本，共享组件和主题修改 `packages/plugin-openui`。在该目录运行 `mise exec -- npm run build` 并提交生成的 `index.html`、`style.css`、`theme.js`，用 `mise exec -- npm run check` 核对。宿主在 SDK3 init 提供 `theme.colors`，只接受当前已初始化 iframe 的 `ui.resize` 高度提示。

- 插件管理页用 Naive UI 组件和 Lucide 图标。空列表时合并为单页，「浏览官方插件」仅点击后查询内置仓库索引。来源、管理仓库和唯一的「安装本地 ZIP」按钮常驻工具栏。安装按钮触发隐藏文件选择器。详情优先展示功能入口，诊断与 JSON 编辑收在「高级设置」，禁用与卸载须确认并复核目录状态。`ExtensionSlot` 从点击起计时，10 秒提示慢加载，120 秒结束等待。重新加载立即撤销旧会话，再等待目录刷新并核对资格；已超时、关闭或失效的会话不能继续初始化或发出排队动作。

- 安装权限由宿主的 `confirm_install` 通道确认，Windows 使用 `presentation/desktop/api/permission_dialog.py` 的原生 WPF 窗口。同插件同权限摘要可复用。普通 `interaction: dialog` 直接打开选择器，`native_confirm` 和 HTTP 后台启动保留操作确认。路径选择限当前包修订和字段，读取时隐藏已失效的记录，保留原值供回滚。
- 托盘就绪并支持通知时才绑定通知，桌面窗口创建且文本剪贴板后端可用时才绑定剪贴板，关闭时解除绑定。插件文本不可进入拼接命令的剪贴板回退；模拟测试不代表真实 GUI/设备验收。
- SDK3 iframe 的 HTML 静态约束与样式 CSP 摘要由 `packages/plugin-sdk/src/ohmymeme_plugin_sdk/ui_policy.py` 单处实现，构建器和宿主复用同一原语；不允许 `unsafe-inline`、事件属性或放宽 sandbox，实际 WebView 行为仍需另行授权验证。
- `plugins/index.json` 为官方发行项目索引，不作为运行时品牌白名单，也不编进宿主。执行身份、动作、服务和 UI 来自活动安装版本的描述符，不扫描宿主环境 entry point。
- `/api/extensions/repositories` 使用[公开仓库索引 v1](docs/plugin-repositories.md)。仓库配置独立保存于 `data_dir/plugin-repositories.json`，安装来源随包版本保存。安装复核所选仓库、版本、平台、Release 附件和 ZIP 摘要，再经公共安装器切换活动版本。仓库配置移除后，已安装版本继续可管理。「仓库管理」中的「查找官方插件」显式查询独立插件仓库的最新稳定 Release，索引失败时不自动切换来源。
- 算法、字段/校验、工具/资源、iframe 和专属回归均在各插件。查阅当前检出的 `plugins/<id>/README.md` 或[官方插件目录](https://github.com/OhMyMeme/OhMyMeme-Plugins#ohmymeme-官方插件)。不得在根指南维护第二份专属算法或来源参数矩阵。
- 基础图库可独立运行。离线 worker 以 `-I -S -u -B` 启动，加载 sidecar stdlib、SDK 与当前包 payload。托管 worker 用活动 venv 的解释器，以同一组隔离参数启动，在准备好协议管道后初始化该环境的 `site-packages`。缺必要库存明确失败。激活声明、列表和静态 UI 都不预热业务 worker。
- `plugins/tools/build.py` 消费显式锁、离线 wheelhouse、runtime artifact 和 SDK 输入，在构建期生成库存与平台 ZIP。托管运行时可在锁中追加 uv 证据，再通过 `--uv-input` 纳入库存。SDK 的 `runtime_bundle.py` 在宿主构建前校验库存，报告保持 `release_verified: false`。
- `mise run run` 依赖 `prepare-runtime`，按 `mise.lock` 下载并校验独立 CPython 和 uv，复用插件侧构建器组装 SDK 和 `cache/worker-runtime/`。升级 uv 时同步更新 `scripts/worker_runtime_input.py` 中 `UV_LICENSES` 的上游提交与许可摘要。显式放置的 `src/worker-runtime/` 优先使用，只由用户维护。PyInstaller CLI 默认重新组装，Windows 冻结时用 CMake 编译原生 launcher。`--worker-runtime` 指定预制目录，`--base-only` 仅构建基础图库。Nuitka 携 runtime 的 onefile/macOS app 未实现，必须明确拒绝。库存/ZIP 报告不是发布批准。
- 设置页安装仓库附件前复核发行身份及预览指纹。托管 venv 按插件、包修订和代次放入 `data_dir/plugin-environments`。首代引用与包修订一起提交，后续切换持有同一首代标识并先排空 worker 和回调。候选在独立副本构建包内源码依赖。重启回收已确认排空的候选现场，未确认的现场保留。托管 worker 通过 SDK 的 `python.environment@1` 提交按需安装任务。
- SDK3 描述符拒绝旧 `runtime.dependencies`。离线 wheel 校验与闭包物化归构建工作区。托管模式使用显式配置的 uv 和索引，安装与 PEP 517 构建只在受监管的候选环境任务中运行。
- 第三方许可矩阵与 NOTICE 打包工具链已移除，仅保留项目根 `LICENSE`（GPL-3.0）。缺失 payload/runtime 仍须 fail-closed，不得以历史证据冒充新发布批准。微信插件内 C++/CMake/offsets 源码不证明外部 helper EXE 可复现。
- 不提供 marketplace、签名背书或不受信任 Python 沙箱。iframe 的 DOM/网络隔离不等于 OS 权限隔离；插件进程仍以用户权限运行。SDK3 以声明发现业务，不新增任意 Bridge、宿主代码反射或脚本/条件 DSL。

## 关键实现细节

图片导入用例位于 `application/imports/service.py`，媒体准入与 STG3 还原由 `adapters/media/import_decoder.py` 提供，文件与 journal I/O 由 `adapters/filesystem/import_files.py` 提供，元数据、receipt 和 outbox 的 SQLite 事务由 `adapters/sqlite/imports.py` 提供；组合根显式注入这些能力，journal 阶段机仍由用例协调。

桌面媒体定位使用组合根注入的共享 `AssetPaths.resolve/locate`，保留直连优先和递归回退；桌面隐写解码由媒体适配器注入。Windows WebView2 的核显配置在组合根加载窗口模块前执行。

### 系统托盘
- `TrayManager` 在 daemon 线程运行
- 惰性导入: `_pystray_ok()` 避免 headless CI (X11 `DisplayNameError`)
- WSL 自动跳过托盘
- macOS 跳过托盘：pystray 在 macOS 需在主线程抢占 NSApplication runloop，与 pywebview 主循环冲突（会导致窗口无法启动或段错误），与 Linux GTK 冲突同理

### 全局快捷键
- `pynput` 是唯一监听后端。进程最多持有一个 `Listener`，用 `HotKey` 处理组合键与长按去重，设置改键时替换匹配器。默认组合键为 `Ctrl+Alt+N`。已有绑定时输入框右侧显示清除按钮，点击按钮或录键时按 Esc 将草稿设为字符串 `none`，保存后禁用匹配，禁用状态启动不创建监听器。
- 主页面通过 `set_modal_open` 同步弹窗状态。网页弹层、原生文件选择器和确认框打开时丢弃待处理的全局热键，最后一层关闭后恢复。托盘和弹窗自己的键盘操作仍可用。
- 改键先校验候选组合，公共配置经 `Config.save_patch()` 原子保存后才更新监听匹配器。保存失败时，其他配置写入也不会带上失败的候选键。
- 全局热键只切换独立悬浮窗，托盘只显示或恢复主图库。换键撤销先前的热键请求，托盘请求仍有效。主窗复制和拖出不再自动隐藏。
- macOS 监听需要系统授权。Linux 支持 X11。Wayland 下的 XWayland 监听只能收到 XWayland 应用的部分事件。监听不可用时图库仍可启动，诊断信息见 `data_dir/hotkey.log`。
- `presentation/desktop/floating_window.py` 按需创建并复用 `/?window=floating`，独立 `FloatingApi` 绑定 `main/features/floating/FloatingPanel.vue`。图库查询和媒体操作共用宿主服务。`floating_layout.py` 管理位置、尺寸、原生预览和外部点击。图钉阻止自动收起，热键仍可收起。
- `floating_focus.py` 在 Windows 记录外部前台窗口和焦点控件，搜索激活后仅恢复本次目标。复制、拖拽按会话复核。默认粘贴，发送另按 Enter，无法核对目标时仅复制。按键入队不能证明接收应用已处理图片。
- 悬浮窗底栏单行展示三个固定视图图标和当前层分组名称，带 `>` 表示可进入下层。`picker_groups` 只投影 ID、名称和父 ID。`floating_groups.counts` 按顶层 ID 累计该树内成功用图次数，固定顶层优先，同频及子组保留图库顺序。
- 悬浮窗 `useFloatingGrid.ts` 按可用宽度和 `floating_size` 计算列数、格宽和行距，虚拟分页、重排锚点和键盘导航共用同一列数。动图默认 `always`，减少动态效果时显示缩略图。旧配置的 `hover` 一次性迁移，后续显式选择 `hover` 用本机 `floating_animation_explicit` 记住。

### 窗口
- Windows 源码入口在任何对话框和托盘之前请求 PerMonitorV2，PyInstaller EXE 由应用清单声明。WebView2 沿用自动缩放。窗口位置按系统 DPI 保存和恢复，尺寸按窗口 DPI 换算。跨屏时优先保留 WinForms 已调整的尺寸，未调整时才补算。模拟测试不代表真机清晰度验收。
- 主窗口初始 960×640，支持从右下角拖动调整尺寸，下限 200×100。GTK 优先用合成器原生缩放，回退按屏幕指针增量提交绝对尺寸。 Windows 首次可见后校正无边框尺寸，未校正或最小化时不覆盖可信尺寸。
- 设置和插件从「更多」菜单在主 WebView 弹出，均有关闭按钮，点击遮罩保持打开。`open_settings` 只向主页面分派 `openSettingsPanel`。GitHub 项目页由双击标志触发，宿主从 `__repository__` 构建固定地址。
- Windows 全局热键显示位置仅在隐藏到显示的转换时计算，使用鼠标所在显示器工作区；不改变托盘激活或其他窗口显示路径
- Windows 在 `before_show` 绑定 WebView2 非客户区支持，顶栏空白区由 `-webkit-app-region: drag` 原生拖动，搜索、标志和按钮使用 `no-drag`。仅页面实际收到按下时才调用 `start_window_drag`，在 WinForms 窗体线程复核前台窗口和主键状态后发送 `WM_NCLBUTTONDOWN / HTCAPTION`。仅明确返回 `false` 才允许页面移动，响应丢失或新一次按下不能重放旧位移。
- 原生拖动不可用时，用 `screenX/screenY` 计算增量并串行调用 `move_window`，请求期间合并到最新位置。不得用相对窗口的 `clientX/clientY`。松键、失焦、页面隐藏或卸载后，迟到的探测结果不能重新启动拖动。
- **Linux 拖拽必须走合成器**：`w.move()` 在 Wayland 下无效（合成器不允许客户端自定位），mousedown 时 JS 调 `start_window_drag()` → 后端 `GLib.idle_add(native.begin_move_drag, ...)` 交给合成器交互式拖动；时间戳用 `Gdk.CURRENT_TIME`（GDK 文档允许未知时间时用它，X11 回填最近输入事件时间、Wayland 不参与）
- `#titlebar` 支持拖拽窗口，搜索区和动作按钮可独立交互。
- 侧边栏圆形按钮 `.sidebar-toggle` 的圆心位于面板右侧分隔线上，分隔线和圆心随侧栏宽度一起移动。侧边栏由 180px 收到 0，分组树保持固定宽度，由外层裁切并在收起时设为 `inert`。窗口左缘只露出右向箭头的半圆按钮。系统减少动态效果时直接切换宽度。

### 数据库
- 7 表: `memes`, `tags`, `meme_tags`, `collections`, `meme_collections`, `favorites`, `recent_uses`
  - `tags`/`meme_tags`：DB 层方法（`get_all_tags`/`set_meme_tags`/`get_meme_tags`/`search` 标签筛选），已启用；右键表情「打标签」弹出标签编辑器（`showTagEditor`：点选已有标签/搜索过滤/输入新建，回车添加），`_set_tags` 覆盖式写入；`_prune_orphan_tags` 在 `_set_tags` 与 `delete_meme` 中清理无任何表情使用的孤儿标签（tagbar 不残留幽灵标签）
- `PRAGMA journal_mode=WAL`, `PRAGMA foreign_keys=ON`
- `MemeDB.search()`: 动态 WHERE, 多标签交集用 `HAVING COUNT = len(tags)`；keyword 除 `filename`/`original_name` LIKE 外同时匹配标签名（`meme_tags` JOIN `tags` 子查询 LIKE），`count()` 同步该逻辑
- `MemeDB.add_tags_to_memes(meme_ids, tags)`: 批量合并追加标签（get-or-create + `INSERT OR IGNORE`，不清空各表情已有标签），返回实际存在的表情数；先过滤出实际存在的 meme id（外键开启时对缺失 id 写 `meme_tags` 会整批失败），批量写包 try/rollback/re-raise；供 JsApi `batch_add_tags` 使用
- `MemeDB.add_memes_to_collection(meme_ids, collection_id)` / `MemeDB.move_memes_to_collection(meme_ids, from_ids, to_id)`: 批量加组/移动的单事务实现（先校验表情 id 与目标分组存在，写入失败 rollback 后抛出）；按 `INSERT OR IGNORE` 实际新增关联计数（重复加入目标不计）；move 仅纳入实际属于 `from_ids` 子树的成员（非成员不受删除或移动影响），从子树删除后再加入目标，提交前级联清理源子树内变空的分组（迭代删除无成员且无子分组的叶子空组直到不动点，支持子组先空父组后空；仅限 from_ids 范围，子树外空分组保留；两处 FK 均 ON DELETE CASCADE，故只删叶子防波及）；供 JsApi `batch_add_to_collection`/`batch_move_to_collection` 使用（JsApi 负责目标解析/创建与「不能移入源分组自身或其子分组」校验——`create_collection` 会复用同名顶层分组，故该校验在目标解析后统一执行；move 成功后无条件重建 manifest——`moved==0` 时成员关系仍可能变化，如成员已在目标、仅从源移除）
- `memes.sort_order`: 自定义排序（拖拽更新），默认 0，查询 `ORDER BY sort_order ASC, updated_at DESC, id ASC`
- `memes.rel_path`: 相对 `cache_dir` 的 POSIX 目录串，`''` 表示根目录（即「未分类」）。目录即分组的归属真源：解析/渲染/同步/备份均以 `rel_path` 为准，`(rel_path, filename)` 语义唯一（旧库重复 basename 由重建器按磁盘实测对齐）
- `collections.derived`: `1` 表示目录派生分组。用途：豁免 `build_manifest()` 对空分组的删除（空派生分组保留，空手工分组仍删）；`mark_collection_derived`/`derived_collection_ids` 供重建器维护
- `collections.parent_id`: 嵌套分组，`NULL` 为顶层分组；手工创建限 1 层子分组，目录派生分组按磁盘目录深度镜像（允许多层）
- `meme_collections.sort_order`: 分组内成员自定义排序
- `recent_uses`: `meme_id` + `used_at`，复制时 `INSERT OR REPLACE`，按 `used_at DESC` 取最近使用

### 配置
- `%APPDATA%/OhMyMeme/config.json` (Win), JSON 格式
- 插件密钥按各 settings schema 的 `x-secret` 在 `plugin-data/<id>/settings.json` 中加密存储；旧平铺字段只从原始归档按声明迁移，不能恢复到宿主 DEFAULTS/SECRET_KEYS
- 配置与数据库均不提供全局 getter，生产对象图显式注入 `Container` 持有的 Config/DB；配置默认值归 `domain/config_defaults.py`，持久化归 `adapters/config_store.py`。
- `floating_position` 默认 `cursor`，旧 `hotkey_show_at_mouse=false` 迁至 `remember`。悬浮窗坐标、尺寸和 `floating_groups` 由本机配置保存，不通过随机端口的 localStorage 跨重启恢复。
- `cache_dir` 可自定义：非空配置覆盖默认 `data_dir/cache`；自定义目录不可创建（盘符消失、外接盘未挂载、无权限、路径被文件占用）时 `Config.cache_dir` 回退 `data_dir/cache` 并记 warning，配置原值保留、进程内根稳定，避免存储盘缺席导致启动失败，恢复挂载后重启即回到原目录；`presentation/desktop/window_manager.py` 的 `SettingsApi.apply_storage_dir` 保留路径保护校验，DB/缩略图/manifest 仍在 `data_dir`，未迁移的旧文件不再可见，重置配置保留存储根。切换先取共享 `AssetPaths.storage_switch_lock`、停止并排空 `FolderWatch`，未排空则拒绝；再在单次 mutation lease 与 `_IMPORT_LOCK` 内迁移，Config 持久化成功后由 `Container.rebind_storage(lease)` 原位更新共享 assets，不重新准入，既有 sink/mover/文件仓储跟随新根并清媒体缓存，最后 watcher rebind/start。独立创建的 AssetPaths 或固定 Path 不会自动跟随，新增消费者应复用 Container 工厂。
- 存储目标校验仍拒绝相对路径、相同/互为上下级目录，以及 `data_dir`/`thumbnail_dir` 及其上下级；原图迁移跳过 `thumbnails` 与 marker。未迁移时需保证新根已有目标文件，不能把共享路径 rebind 当作文件复制。
- `adapters/filesystem/storage_recovery.py::StorageRecovery` 使用 `data_dir/.ohmymeme-storage-recovery.json` 与 `.ohmymeme-storage-recovery.lock`。文件按相对路径迁移、跨卷副本做哈希校验；marker v1 新增可选 `dirs`，合法空目录也纳入迁移，只回收本事务创建的空目录，旧 marker 无 dirs 仍兼容。阶段为 `prepared → files_copied → metadata_committing → db_committed`：Container 初始化 DB 前同步恢复，未提交阶段回滚，Config 已指向新根时前滚，DB 初始化后补 manifest；不是后台无条件续跑。存在未完成 storage/import marker 时拒绝新切换，避免覆盖恢复现场；不据此承诺断电/真实跨盘场景已验收。

### 同步
- manifest 文件: `meme-index.json`
- SHA-256 差异对比, `push(delete_remote)`/`pull(remove_local)`
- 远端路径: `{root}/memes/`, `{root}/meme-index.json`
- 同步进度：`SyncService` 实例持有 `SyncStatus`，锁内更新并返回深拷贝快照，`get_sync_progress()` 供 JS 轮询；无模块级兼容状态或全局配置/数据库回退。传输线程显式接收同一操作上下文
- `push()`/`pull()` 内循环中更新 files_done/bytes_done/current_file 等字段
- 前端通过 `shared/useSyncRun.ts` 发起同步。展开进度时每 300ms 轮询 `get_sync_progress()`，显示当前文件、百分比与速度。「更多 → 同步面板」统一承载上传、下载、进度或最近一次结果和连接重试。`menu.item` 在「更多 → 扩展工具」按插件 ID 合并为一个「插件名面板」，单一 iframe 可直达，动作仍按贡献身份分派。
- 手动同步预览绑定方向、清理选项、连接、缓存根和清单。启用删除或存在已知覆盖时需要用户确认。执行在写租约内复核计划，发现变化要求重新预览。四个设置项控制进度和完成弹窗是否主动显示。`sync_auto_remove_local` 独立控制启动下载的本地清理，旧配置默认保留本地独有文件。「检查文件名差异」只读，不保存设置草稿。
- **同步分层**：`application/sync/service.py` 负责准入、owner/lease 与排空；`push.py`、`pull.py` 是算法主体，`transfer.py` 负责独立连接、push worker 屏障和心跳；`plan.py` 负责计划，`status.py` 管实例进度，`cancellation.py` 管协作取消
- `sync_threads` 为每个服务的上传并发数（默认 3，范围 1–8）。六项策略经 `/api/extensions/connections/policy` 保存，四项进度与完成提示由基础设置保存。
- **传输并发与取消**：push 使用显式上下文和独立连接，线程退出后才允许释放租约；pull 经 `PullCommitService` 暂存/提交，不使用旧下载 worker。共享 `CancellationToken` 派生相位预算，只能缩短上层 deadline；它不能强制打断阻塞 I/O，也不代表资源已排空
- **预算与收敛**：同步操作预算 2400s，计划/提交前预算 300s、传输预算 1800s，按单调时钟协作检查。已发生远端上传/删除时，取消后仍尝试收敛确认项清单；持久提交窗口不强制中断。pull 可选本地清理经 `PullCommitService.remove_local` 写 journal 后换出原图，按数据库记录身份前滚删除或回滚原图，恢复失败保留现场。部分成功结果区分 `committed/partial/cancelled/final_manifest_committed`，不得把取消请求或部分提交当作全部成功。
- **后端目录缓存**：通用连接每轮调用 `clear_directory_cache`，不在宿主按协议分支维护缓存；具体建目录/网络去重归相应插件，回归说明见 [WebDAV README](plugins/sync.webdav/README.md)。
- `SyncStatus.increment()` 在实例锁内累加，向当前 operation 上报进度，不存在未绑定全局状态回退
- `_chunk_list(lst, n)` 将文件列表均匀切分给各线程
- **push 动态 manifest 维护**：工作批次返回后按 5s 心跳间隔发布「远端已有 + 本次已确认上传」快照（`transfer.heartbeat_data/publish_heartbeat`），失败只告警；上传失败时也尝试发布该快照。正常结束重建本地索引并保留未删除的远端独有项；快照不会声明尚未确认上传成功的本地文件
- **孤儿清理互斥与结果**：扫描不申请写租约。设置窗口列出连接与待删对象，执行时在 `RemoteMutationCoordinator` 的写租约内复核连接和完整清单。界面显示已删除和失败数。对象存储协议的外部并发写入不受本机租约控制。
- **远端文件名校验**：计划和 manifest 解析拒绝路径穿越、绝对路径与隐藏名；pull 提交服务在暂存与定位时再次检查目录和文件名
- **manifest 与 pull 提交**。`domain/manifest.py` 解析 v5/v6。生产 pull 消费 `ports/pull_commit.py`，由 Container 注入的 `adapters/filesystem/pull_commit.py` 暂存校验、备份旧位置并替换。`MemeDB.apply_remote_pull_metadata` 单事务提交内容哈希、名称、大小、目录、顺序和成员。恢复时核对全部成员及各组顺序。合成单元证据不替代真实远端或发布验收。
- **pull journal v2**：`.ohmymeme-pull-recovery.json` 记录 cache_root、阶段、文件/原位置备份和完整 metadata 期望；`metadata_committing` 恢复使用 `pull_metadata_matches` 对照，不以“basename 已存在”推断提交成功。当前只接受 journal v2，旧日志保留现场并拒绝自动恢复。远端仍为扁平布局，LAN v1 不变；旧客户端不保证能读取 v5，回滚需恢复备份而非只回退代码。
- **pull 取消边界**：下载异常时回收本次全部暂存文件；提交前可取消且不发布文件，开始替换后完成持久提交或按 journal 恢复，不能把取消请求等同于无变更。`tests/application/test_pull_commit_service.py` 覆盖下载中断清理与发布后取消。
- **后端专属配置**：连接字段、签名、寻址、协议差异与验证只在插件 schema/实现及 README 中维护，不在宿主或根指南复制字段表。

### 更新
- GitHub API 查询: `/releases/latest` → `/releases?per_page=5` 回退
- **仅检查稳定版**：`_parse_release` 跳过 prerelease 与含 `nightly` 的 tag（保证软件更新绝不指向非正式版）；`_parse_version` 跳过非数字段（如 `0.6.0-nightly`）
- **非阻塞检查**：两窗口共享 Container 注入的 `application/update/service.py::UpdateService`，版本规则归 `domain/update.py`、网络归 `adapters/network/releases.py`、安装器归平台适配器。检查正在运行时一律返回 `pending`，含 force 刷新；非 force 新鲜缓存 TTL 为 24h。无缓存/过期/force 只触发单后台检查，立即返回 pending，不阻塞启动；重置缓存推进代次，旧结果不能回写。Bridge 保留 `(debug, force)`，关于页只首发 force、pending 轮询不用 force；关闭请求取消并等待实际线程排空。不得恢复模块级更新服务或启动期同步联网。
- 镜像并发: `_urlopen_mirror` / `_urlretrieve_mirror` 用 `ThreadPoolExecutor` + `as_completed`
- 镜像列表: `github.dpik.top` → `gh.dpik.top` → `gh-proxy.org` → 自建镜像（仅用于版本查询）→ 直连 GitHub
- 下载进度: `start_download()` → 后台线程 → JS 每 500ms 轮询 `get_download_progress()`
- Linux 更新: `_pick_asset_url` 选取 `.AppImage` 资产；`run_installer` Linux 分支 chmod +x 后直接 `Popen`（AppImage 是 ELF 非 shell 脚本），无 `/dev/fuse` 时追加 `--appimage-extract-and-run` 回退（`_needs_appimage_fallback`）；下载默认文件名走 `_default_asset_name()`（Linux 为 `OhMyMeme-v{version}-x86_64.AppImage`）
- macOS 更新: `_pick_asset_url` 按当前架构选取 `.dmg` 资产（arm64/x86_64）；`run_installer` 走 `_install_dmg_macos`（`hdiutil attach` → `ditto` 复制 `.app` 到 `/Applications` → 打开应用程序目录）；`_default_asset_name()` 为 `OhMyMeme-v{version}-{arch}.dmg`

### LAN 插件边界
- 完整 socket/发现、LAN v1 帧/加密、设备审批、命令、配置 wire 映射与 UI 归 [transport.lan](plugins/transport.lan/README.md)，不只迁出字节 I/O。公共图库导入/导出/描述和受控配置分享仍由 HostServices 消费，不向插件交持久图库路径。
- LAN 的 `serve` 动作仍是可取消任务，审批经通用原生 `dialog@1`，秘密分享经 `settings.transfer@1` 当前作用域确认；不等于支持 SDK3 service 的 `mode: serve`（当前明确拒绝），不能恢复无 UI 自动批准或 LAN 专属 callback。
- 旧宿主 `services/lan`、专属 Bridge/UI/任务/字段均已移除。清单通过公共工作区文件回调传递，不能因 IPC 的 16MiB 限额降低原协议 64MiB 清单容量；入库后真实名称按 ID 查询。不据单元或假数据原型声称手机/真实 socket 已验收。

### 本地 HTTP 安全加固
- Bottle 只绑 `127.0.0.1` 随机端口；`before_request` 校验 `Host` 必须为本机回环（`_host_allowed`），POST 额外校验 `Origin` 同源且 `Sec-Fetch-Site` 非 `cross-site`，拒绝则 403（阻断 DNS rebinding / 跨站注入）
- **多线程服务器**：`bottle.run` 通过 `server_class=_ThreadedWSGIServer`（`ThreadingMixIn + WSGIServer`，`daemon_threads=True`）启用多线程——Bottle 默认 wsgiref 单线程串行处理，慢请求（`/api/contributors` 外网抓取、`/api/thumb` 现场生成缩略图）会阻塞其他路由投递，导致设置页 `settings-vue.js` 等静态资源排队、JS 监听未注册期间窗口可见但拖动/点击全部无效
- `/api/contributors` 结果带 1h TTL 缓存（模块级 `_CONTRIBUTORS_CACHE`，刷新在 `_CONTRIBUTORS_LOCK` 内单飞：**取锁后刷新时间并重查退避期**，等待中的并发请求不再重复抓取；刷新失败一律退避 60s 重试——有旧缓存回退旧缓存，无缓存冷启动失败返回 502，不再每个请求都反复触发 10s 慢抓取），设置页该图片加 `loading="lazy"`（位于默认隐藏的「关于」section，仅切换到该分组时才发起请求）；缩略图生成写盘为先写临时文件再 `os.replace` 原子替换（多线程下并发请求同一未缓存缩略图不再交错写产生永久损坏的缓存文件）
- `presentation/desktop/bottle_app.py` 的 `after_request` 加 `X-Content-Type-Options: nosniff` / `Referrer-Policy: no-referrer`；普通响应 `X-Frame-Options: DENY`，扩展 `/api/extensions/.../ui/...` 资产按专用路由允许 iframe 并设 CSP，`/api/` 路由 `Cache-Control: no-store`。
- 文件名安全：`_safe_serve_filename`（webui）与同步计划的文件名规则拒绝含 `/` `\`、以 `.` `/` `\` `~` `..` 开头的名字；`_find_meme_file` 入口校验，远端 manifest 和 pull 暂存定位再次防御
- 前端 XSS：两窗口共用 `frontend/shared/markdown.ts` 的 `esc()`/`renderMarkdown()`；通过现有 Bridge/Markdown 模块导出，动态文本默认使用 Vue 转义，仅转义后的更新说明允许 `v-html`
- **键盘无障碍（主窗口）**：全局 `:focus-visible` 焦点环（2px `var(--primary)`）；meme 卡/文件夹卡 `role="button" tabindex="0"` + Enter/Space 复制或打开分组（整理模式下卡片 Enter/Space 为勾选切换），标签栏 span 同理（`aria-pressed`）；标题栏图标按钮全部带 `aria-label`；弹窗焦点管理：`frontend/main/shared/bridge.ts` 的 `rememberFocus()`/`restoreFocus()`/`trapTabFocus()`（模块级 `_focusTarget` 记录打开前焦点、关闭归还、Tab 在弹窗内循环），InputDialog/TagEditor 打开聚焦输入框、ConfirmDialog 默认聚焦「取消」（危险操作需显式点「确定」）、CollectionBuilder 聚焦 `#cb-name`；`#meme-grid.sort-enabled .meme-card:focus-visible` 为 2px 实线焦点环
- **弹层键盘与保存**：`WorkspacePanels.vue` 使用 Naive `NModal` 管理焦点与 Escape，设置页支持 Ctrl+Enter 保存。表单经 `markDirty()` 标记，关闭时有未保存改动会弹确认。只有当前打开的设置或插件页面可以处理对应关闭事件。
- **关于页**：设置窗口左侧导航末项由 `frontend/settings-vue/features/about/AboutGroup.vue` 渲染 logo、版本/检查更新、Naive `NModal` 下载进度/重试及贡献者卡片。头像不外部直连：`routes/contributors.py` 注册 `/api/contributors`，宿主抓 SVG 后替换固定白底 rect 并返回 image/svg+xml，窗口负责调用路由注册；`@error` 隐藏图片并显示「贡献者名单加载失败」。
- **色彩体系（H2）**：采用 Radix Colors（dark）原生色阶（`@radix-ui/colors` 3.0.0），单处维护于 `frontend/shared/tokens.ts` 并注入 `:root`，组件直接使用原生变量。普通文字用 11/12 档，选中底用 5 档或 alpha 3 档，边框用 6/7 档。宿主和官方插件的主按钮使用 `gray-1` 文字。默认和焦点态配 `blue-9`，计算对比度为 5.78:1。悬停和按下态配 `blue-10`，计算对比度为 6.76:1。`shared/theme.css` 提供独立的键盘焦点环。

### 环境检测
- WSL 检测: `/proc/version` 包含 "microsoft"
- WSL 时设置 `MESA_LOADER_DRIVER_OVERRIDE=llvmpipe`, `LIBGL_ALWAYS_SOFTWARE=1` 等软渲染环境变量

### 启动流程 (关键时序)
- 启动器在装配图库前检查数据库身份。已识别的旧图库必须由用户确认，才会备份并迁移；取消时直接退出。数据库迁移原语位于 `adapters/sqlite/legacy_migration.py`，旧插件配置与密钥转换仍走离线工具。
- **单实例互斥（防多开）**：`main()` 在 logging 配置后、`OhMyMemeApp()` 创建前调 `platform_util.acquire_single_instance()`——Windows 用 `CreateMutexW("OhMyMeme_SingleInstance")`（`GetLastError()==ERROR_ALREADY_EXISTS` 即已有实例，句柄存模块级 `_single_instance_handle` 防 GC，进程退出内核自动释放，崩溃安全），POSIX（Linux/macOS/WSL）对 `tempdir/ohmymeme-<uid>.lock` `fcntl.flock(LOCK_EX|LOCK_NB)`（fd 保持打开）；已有实例运行时 Windows 弹 MessageBoxW「OhMyMeme 已在运行」后 `sys.exit(0)`，其余平台仅日志退出；互斥机制自身异常一律返回 True 不阻塞正常启动。Bottle 端口随机分配不构成冲突防线，故必须显式互斥
- **源码运行自动编译前端**：`composition/app.py` 注入 `adapters/platform/vite_build.py::ensure_vue_frontend()`，缺少 `src/webui/dist/ohmymeme-desktop.js` 时运行 `vite build`。冻结运行跳过。构建失败时记录告警，主页面在产物缺失时返回 503 构建提示。唯一 CLI 入口为 `composition/cli.py`。
- **启动动画**：`MainWindow.vue` 在 `loadInitData` 后并行启动后台工作和 `StartupOverlay.vue`。轻量版 lottie-web 通过 `/resources/OhMyMeme.json` 加载 `src/resources/OhMyMeme.json`，使用 SVG 等比居中和子帧插值。资源路由在 `presentation/desktop/routes/media.py` 注册，冻结资源目标为 `ohmymeme/resources`。播放结束、加载失败或达到 6s 兜底时，遮罩淡出 0.4s 后销毁播放器。点击遮罩立即跳过，淡出期间也生效。快捷键和托盘只切换显隐。纯黑背景经 `startup_bg_color` 应用至遮罩及 html/body。`show_startup_animation` 默认开，由 init/settings/reset 透传。关闭动画或系统减少动态效果时跳过播放，延迟 300ms 执行后台工作。
- Vue `MainWindow.vue` 挂载后:
  1. 立即: `loadInitData()` → `get_init_data()` 加载数据库数据 → 秒开
  2. `checkUpdateAndPrompt()` 立即执行（与 rescan/同步并行）
  3. **动画开启**时播放期间重扫，关闭时延迟 300ms。`rescan_cache()` 成功后重取扩展资格和服务策略，有可用服务开启启动任务时调用 `run_auto_sync()`，最后刷新搜索、标签和分组。按插件和服务 ID 串行执行，失败逐目标记录。多个可用自动下载目标禁止自动删除本地独有文件。自动下载遇到内容冲突跳过该目标。
  4. `setInterval` 每 24h 再跑一次更新检测
- **300ms 延时不可移除** — 给 Bottle + pywebview 桥接稳定时间
- **必须先 rescan_cache 再 run_auto_sync** — 确保本地文件与 DB 一致后再对比远端，否则同步产生错误 diff
- **check_update 必须静默** — GitHub API 失败不阻塞启动

### 缓存扫描 (rescan_cache)
- 主窗口「更多 → 重新扫描」调用既有 `rescan_cache` Bridge，成功后刷新当前查询、分组和标签。正在扫描时防止重复触发，失败后可重试。
- 递归遍历 `cache_dir`（跳过 `thumbnails` 与不安全目录），对每个图片文件:
  1. 按 `(rel_path, filename)` 查 DB (`has_meme_filename`) 跳过已存在
  2. SHA-256 哈希（64KB 分块）
  3. 按哈希查 DB (`get_by_hash`) 跳过重复内容
- **双重去重** — `(rel_path, filename)` 已登记文件跳过。`register_existing_path` 对未登记候选复用准入结果，重复副本须核对已登记原图实际路径和 SHA-256 后由 `ImportFiles.quarantine` 移至 `data_dir/scan-quarantine/duplicates`，可识别的超尺寸或超字节上限图片移至 `oversized`。不同盘时使用图库同级的 `<图库文件夹名>-scan-quarantine`，只做同盘改名。保留相对目录并避让重名，普通外部导入不移动源文件。扫描后继续收敛旧多对多并重建目录派生分组。
- `_do_import`（拖入/导入对话框）同样有哈希去重，且文件重命名为 `{hash[:16]}{ext}`
- **导入去重的当前证据**：`application/imports/service.py::ImageImportService` 通过共享 `LibraryWriteGate` 租约、哈希查询、原子文件仓储和导入 journal 协调写入；`tests/application/test_import_service.py` 有并发同图单条记录用例。DB 仍保留 `perceptual_hash` 列/访问方法，但当前源码没有旧文档所述 `_perceptual_hash`、相似候选回填与 `SimilarImportDialog` 完整交互接线，不把历史 pHash 功能或已不存在的测试文件当作现行保证。
- **导入限制**：最长边 2560px / 20MiB 的公共图库准入不能因插件迁移绕过；本地导入、扫描、同步接收和扩展 `library.import@1` 最终仍经宿主校验/去重。插件可以有更窄的来源格式策略，但不替代 sink 校验；跳过超限文件并返回计数/原因。
- **浏览器拖放导入**：主窗口收到远程图片链接时，`ImportActions.original_image` 直接经受控下载适配器取图，再提交图库准入。设置页无独立开关或网络预检，旧 `try_original_image` 配置在保存时清除。
- **文件夹导入**：受控 facade 经 `ImportController` 和 `application/imports/desktop.py` 选择目录并收集图片；桌面 `_do_import` 经 `presentation/desktop/imports.py::import_paths` 适配到当前 Container 的 sink，按需通过图库用例加入同名分组。不是旧文档中的 `start_import_job`/`ImportProgressOverlay` 后台进度与取消实现，不能从已移除的名字推断功能。
- **插件分组与导出的证据边界**：来源产物经公共 sink 入库，是否分组/导出以实际请求与消费方为准，不能从品牌名或历史向导推断。文件夹导入可选同名建组不等于所有扩展自动按渠道建组；插件的库内导入与外部导出职责见包内 README。

### 本地备份与恢复
- **分层**：`application/backup.py` 负责任务、进度、共享写门与错误码；`adapters/filesystem/backup_archive.py` 负责归档和目录 I/O，通过 `ports/backup.py` 注入。
- **定位**: 仅 PC 间整库迁移（导出 ZIP → 拷贝 → 恢复），手动触发，不做增量/自动清理/加密包；不碰手机 LAN 端
- **备份** (`create_backup`): 打包 cache_dir 全部原图（跳过 thumbnails，文件名即 hash 前缀跨机稳定）+ memes.db（`MemeDB.backup_to`，sqlite backup API 保证 WAL 一致快照）+ meme-index.json + backup.json 清单（app 版本/导出时间/文件数）；ZIP_STORED 不压缩（图片已是压缩格式）；先写 .tmp 再 os.replace 原子落盘。同名守卫按相对路径去重（目录化后相对路径才是唯一身份，重复视为防御性异常）。包结构：`db/memes.db`、`files/<rel_path>/<filename>`（POSIX 相对路径，保留分组目录结构；根目录文件为 `files/<filename>`）、`meme-index.json`、`backup.json`
- **恢复** (`restore_backup`): 仅允许空库（`has_any_data()`——memes/collections/tags/favorites 任一有数据即非空，含 stego 载体行与空分组；SettingsApi 前置校验，落库前 `restore_from` 锁内复查）；恢复 worker 全程持有共享 `LibraryWriteGate` 租约；`create_backup` 与 `apply_storage_dir` 均校验备份目录与 cache_dir 不得相同/互为嵌套（防备份递归自包含）；ZIP 安全限制（成员数 ≤100k 且不得重名、单成员解压 ≤64MB、总解压 ≤20GB、仅 STORED/DEFLATED）；解包到 `data_dir` 下临时 staging，成员名逐段安全校验（`is_safe_dir`+`is_safe_filename`，防路径穿越；旧扁平包 `files/x.png` 的相对目录视为根）+ 文件数与 backup.json 核对（防不完整包）→ **候选库先在隔离连接上 `MemeDB.prepare_restore_source`（integrity_check + 必需表存在性 + `_migrate` 预迁移），通过后才移动缓存文件**（按相对路径落盘并逐级建目录，新建目录失败回滚；记录本次新增文件与目录，`restore_from` 失败即删文件并回收空目录；同名覆盖文件内容一致无需还原）→ `MemeDB.restore_from` 经 backup API 原子替换库内容 + `_migrate` 补齐旧版本缺失列 + 重设 WAL → `build_manifest()`；staging 任一步失败自动清理，不留半成品
- **备份目录**: config `backup_dir`（空=默认 data_dir/backups），设置页选择立即生效（校验可创建/可写）
- **SettingsApi**: `backup_get_info`/`backup_pick_dir`/`backup_create`/`backup_delete`（文件名白名单校验防穿越）/`backup_pick_zip`/`backup_restore`/`backup_progress`；任务经 `OperationCoordinator` 执行（`TaskKind.BACKUP_CREATE/BACKUP_RESTORE`，与 `library` 组互斥），前端 300ms 轮询进度；worker 失败只回传稳定 `error_code`（`invalid_package`/`io_error`/`operation_failed`/`cancelled`）与通用文案，原始异常写日志，恢复成功后自动 build_manifest
- **设置页 UI**：备份列表按文件显示大小、恢复和删除。行内恢复在确认文件名后由宿主从当前备份目录解析；外部 ZIP 使用文件选择器。两条路径均经空库和归档校验，取消不启动任务。
- **测试**: TestBackup 覆盖创建/列表/删除（thumbnails 排除、路径穿越拒绝）、恢复元数据保真（tags/收藏/分组）、孤儿保留与同名覆盖、非空库拒绝（零落盘 + staging 清理）、非法包/非 ZIP（BadZipFile 由 worker 转 `invalid_package`）/文件数不符、子目录相对路径往返（落盘结构 + DB `rel_path`）、旧扁平包（`files/x.png`）按根兼容恢复；`tests/application/test_backup_service.py` 覆盖 Container 接线后的往返、备份目录持久化与错误码

### 剪贴板 (GIF/WebP 直接传送)
- macOS 使用 PyObjC `NSPasteboardItem` 写入首帧 PNG/TIFF，按文件内容识别 GIF 并附原始动画。表示准备或原生写入失败返回 False，不能用路径文本冒充图片。
- `_copy_gif_windows` 同时写入三个剪贴板格式:
  - **CF_DIB** — BMP 首帧（去掉 14 字节 BMP 头），旧应用兼容
  - **CF_HDROP** — `DROPFILES` 结构体 + 文件 UTF-16 路径，QQ/微信需要此格式才能粘贴动图
  - **自定义 "GIF"** — 原始 GIF 字节，注册 `RegisterClipboardFormatW("GIF")`
- `_copy_webp_windows` 直接传送 WebP 原文件（不再转 GIF）:
  - **CF_HDROP** — 指向 `.webp` 文件路径，QQ/微信原生解码 WebP（含动画+透明）
  - **自定义 "WebP"** — 原始 WebP 字节，注册 `RegisterClipboardFormatW("WebP")`
  - **CF_DIB** — 首帧 BMP 静态回退
- `_copy_png_windows` — 带透明的 PNG 走此路径保留 alpha（CF_HDROP 指向 `.png` 文件 + 自定义 `"PNG"` 格式 + CF_DIB 回退）；不透明 PNG/JPG 仍走 CF_DIB（BMP）路径
- **移除 CF_HDROP 会导致 QQ/微信粘贴 GIF 变静态图**
- **复制处理模式** — config `copy_resize_mode`（0不处理；1webp缩放，默认；2转gif；3转gif隐写原图），仅设置页「复制处理」下拉选择（无主窗口开关）。复制超过 `copy_resize_max`（默认 200px）的静态图时按模式处理（动图 GIF/动画 WebP 不受影响）：`convert_image_mode_1` → `_resize_static_to_webp` 转 WebP 并**缩放到限制内**（唯一缩放原图的模式）；`convert_image_mode_2` → `_static_to_gif` 按**原分辨率**转普通 GIF（不隐写、不缩放）；`convert_image_mode_3` → `_make_stego_gif` 按原分辨率转隐写 GIF（失败原样复制原图，不回退缩放）。处理结果存系统临时目录（**不删除**，CF_HDROP 需在 QQ 粘贴时仍可读取）：`ohmm_resize_<md5>_<max>_q<质量>_v<版本>.webp` / `ohmm_gif_<md5>_v<版本>.gif` / `ohmm_stego_<md5>_v1.gif`；缓存键含编码参数与版本号，改编码逻辑后旧缓存自动失效，命中时校验完整性，同一表情重复复制复用。旧配置迁移：`experimental_stego=true` → mode 3，`copy_resize_enabled=false` → mode 0（仅当旧配置无 `copy_resize_mode` 键时）
- **GIF 隐写（复制模式 3 + 导入自动解码）** — ①复制输出：`copy_resize_mode=3` 时 `_make_stego_gif` **懒加载** `gif_stego.make_stego_gif` 生成携带无损原图的隐写 GIF（与原图同分辨率）再复制，失败原样复制原图；缓存 `ohmm_stego_<md5>_v1.gif`（不删除，CF_HDROP 需存在）。②导入含 `STG3` 的 GIF 时**无论模式与否**都会自动解码，且**只入库还原的原图**（`_try_decode_stego` 解码到临时文件 → 原图正常入库，`from_stego=1`，载体 GIF 不入库、不进缓存目录）。③隐写缓存：复制原图时通过临时缓存 `ohmm_stego_<md5>_v1.gif` 复用（命中即校验，不再重新编码）；`memes.stego_of_hash` 字段与 `get_by_stego_of` 保留用于兼容旧库中已入库的载体行。④前端展示：隐写载体在查询层隐藏（`search`/`count`/`get_recent` 统一加 `stego_of_hash IS NULL` 过滤，仅对旧库残留载体行生效），网格只显示还原后的原图；原图行 `from_stego=1`（`memes.from_stego` 列），卡片正常渲染图像并叠加琥珀色「隐写导入」徽标。⑤本地生成（复制路径）的隐写文件不写入 DB/不同步。`ohmymeme.adapters.media.gif_stego` 支持 `encode`/`decode`/`make_stego_gif`/CLI，`quiet=True` 供应用调用

### 密钥存储 (`adapters/security/secret_box.py`)
- 运行期只使用必需依赖 `cryptography.fernet.Fernet`；不再写入或读取 XOR 降级密文。
- 合法旧密文要求运行独立离线迁移工具；工具先备份，再解旧数据并重加密，运行期不保留兼容算法。
- 缺少必需加密依赖明确失败，不静默转为无认证加密；这不是 OS 沙箱或插件信任背书。

### Sync pull 集合合并
- 扩展元数据回调使用 `MemeDB.apply_remote_metadata` 合并分组与顺序。本地存在跨目录引用时拒绝旧端 v5 写回。生产 pull 使用 `MemeDB.apply_remote_pull_metadata` 替换本次图片的成员关系，无关图片保持原样。
- 远端 manifest 中的 `collections` 用文件名关联（非 ID），跨设备稳定。每个表情带 `dir`，pull 落盘以此为准。旧 v2/v3 可通过手动上传预览确认后迁移。
- `_apply_remote_order` 按远端 manifest 的 `memes` 顺序重排本地 `sort_order`（`reorder_memes`），确保 pull 后本地显示顺序与云端一致，再次 push 不致覆盖云端排序

### 排序同步闭环
- 排序相关的 `reorder_memes`/`reorder_collections`/`reorder_collection_members` 经 LibraryService 更新 DB 后即调 `build_manifest()`，本地 `meme-index.json` 保持最新。`reorder_memes` 与 `reorder_collection_members` 支持部分 id 置换：保留有效 id 集合在当前全序中的位置集合，按请求顺序回填，并在锁内单事务将整个作用域编号为 `0..N-1`；全局作用于全部 memes，分组仅作用于该分组直接成员。空列表或全部无效 id 不修改数据，重复 id 保留首次出现，更新时间不变；全量有效列表保持原行为。`reorder_collections` 不采用此置换语义。
- push：末尾 `build_manifest()` 按 DB 当前 `sort_order` 重建并上传，云端 manifest 顺序反映本地排序（写 v5，每个表情带 `dir`，同 `filename` 按最深 `rel_path` 只声明一次）
- pull：`_apply_remote_order` 按云端 manifest 顺序回写本地 `sort_order`，实现双向闭环

### Manifest
- `Container` 用实例 `_manifest_lock`（RLock）序列化数据库投影与发布；`application/library/manifest.py` 消费显式注入的图库和 `ports/manifest.py` 文件能力，`adapters/filesystem/manifest_store.py` 接收原子写实现。写入使用目标目录独占临时文件 + fsync + replace，失败只清本次临时文件；格式实现位于 `domain/manifest.py`。
- `build()` 递归遍历嵌套分组树，空手工分组自动 `delete_collection`；`derived=1` 的空派生分组豁免保留（用户目录不因空而被删）
- 空派生叶子仅豁免 DB 删除，仍跳过 manifest 序列化；本地迁移保留空目录不代表远端同步支持空目录
- 清单要求 `dir` 与唯一 `sort_order`，每份原图在 `memes` 中仅声明一次。普通目录归属写 v5，存在跨目录成员时写 v6。v6 的 `collections[].filenames` 独立记录每组直接成员和手排。手动 push 升级远端 v2 至 v5 时，预览绑定目标版本与原始字节摘要，写前备份到 `data_dir/sync-index-backups/`。回退见 README。
- 远端 manifest 中的 `collections` 以嵌套格式存储（`name`/`filenames`/`children`）；v2/v3 不在运行期自动转换，非法 `dir` 报 `unsafe_dir` 拒绝整份 manifest。旧客户端不能保证读 v5，不据格式代码声称发布验收完成

### 自定义排序
- [图库排序与筛选](docs/gallery-sort-filter.md) 由 `GalleryControls.vue` 调整，`gallery_sort` 仅存本机。SQLite 在分页前应用规则，筛选和特殊排序暂停手排。`AnimationIndex` 按需分批识别旧图片，未知值不参与动静筛选。不要把浏览优先级写回手排或同步清单。
- 整理模式下，在可排序视图勾选一枚表情，可通过卡片右键菜单的「前移一位」「后移一位」或网格内的 Alt+↑、Alt+↓ 调整顺序。相邻槽位按需加载，提交两个表情的原位互换。保存成功后保留选择并播报新位置，旧查询结果不得覆盖新视图。
- `memes.sort_order` 字段存储全局展示顺序；前端可拖拽排序在全部/未分类视图走全局 `sort_order`，正 ID 分组（含子分组）内成员顺序存 `meme_collections.sort_order`（与 `canReorder()` 资格一致：未搜索、未按标签筛选）
- **分页与虚拟化**：后端 `offset`/`limit` 与初始化 200 条保持不变（`frontend/main/features/memes/useMemes.ts`）；`useMemes` 使用每页 200 项、常规最多 2000 项的连续已加载槽位区间 `[lo,hi)`，`slots` 长度为 `total`，区间外为 `undefined`。相邻滚动按页扩展并向视口反方向裁剪，远跳直接接管目标附近窗口；过期响应按查询/窗口代次丢弃，失败保留成功缓存并有限退避重试。MainWindow 使用 `virtua/vue` 的行级 `Virtualizer`，`#grid-wrap` 为唯一滚动容器并关闭 `overflow-anchor`，`#meme-grid` 外层保留；folder-grid 不虚拟化并纳入 `startMargin`，未加载槽位为同尺寸静态骨架。footer 显示共 N 项及加载/失败状态，保留 `aria-live="polite"`；失败按钮经 `retryRange` 在当前查询代次重放分页、首屏、初始化或计数失败，不清选择、不额外 search。`#grid-wrap` 的 `scrollTop` 超过两倍 `clientHeight` 时显示可键盘聚焦的回顶按钮：使用 `VirtualizerHandle.scrollTo(0)` 包含 folder 头块，handle 暂缺或滚动调用异常时仅归零仍挂载的滚动容器；框选/排序 armed/active 与保存期间禁用重试与回顶，按钮避开底部整理工具栏且不参与虚拟布局；无 `.grid-spacer`/顺序追加分支。尺寸硬约束：表情卡等宽等高，列数由 `ResizeObserver` 按容器宽/最小卡宽 112px/间隙 10px 推导并以未变换布局尺寸校准，行距 = 卡高 + 10px；更改卡片/名字/图片尺寸须同步检查虚拟化与槽位数学。
- **侧边栏与网格尺寸**：`ResizeObserver` 实时跟进文件夹头块与卡片尺寸。过渡期间实时布局使用当前行距，虚拟列表的测量行距与列数等宽度稳定后更新。按首个可见槽位恢复滚动位置，滚动到末尾受限时保留原槽位。用实际 `scrollTop` 与行距计算保留的行并传入 `keepMounted`。
- **模型驱动**：`slots` 与连续 `loadedSlice` 为唯一数据真源；整理拖拽使用全局槽位数学，只从已挂载真卡发起并落到已挂载真卡。拖住已选卡会将起手时的整组选择连续插入落点，保留原相对顺序。若有已选卡在缓存外，先扩展连续窗口补齐，再允许整组提交。边缘自动滚动按需扩页，drop 提交扩展后完整窗口顺序给后端位置保持置换；不得把 DOM 局部索引写入 `slots`
- **整理缓存预算**：普通缓存预算 2000 项；活动拖拽扩展 pin 临时保护开始窗口与连续移动路径，可能超过预算；结束后恢复视口预算。不得声称自动滚动手势内缓存恒定 2000 项
- **Pointer Events + 指针捕获**：`pointerdown/pointermove/pointerup`，拖拽/框选激活（位移 >8px）时才 `setPointerCapture`（避免普通点击被捕获重定向）；无 `PointerEvent` 的旧 WebView 由框选回退 mouse 事件（`mousemove`/`mouseup` 挂 document，两套起手不会同时启动），拖拽引擎按窄 `PointerSample` 驱动；`pointercancel`/`blur` 取消并回滚模型 + 重渲染。活动整理拖拽在稳定 `#grid-wrap` 捕获指针，以独立预览保护离屏源卡；rAF 边缘滚动在指针静止时继续运行。相邻加载不取消，查询/布局/`total` 变化、远跳、ESC、blur/`pointercancel` 取消；保存中冻结事件与分页，旧回调不得覆盖新查询
- **网格感知插入点**：MainWindow 采集未变换卡宽/步距与滚动后的内容原点（`originY = wrapTop + clientTop + startMargin - scrollTop`），`frontend/main/features/sorting/gridInteraction.ts` 的纯函数 `gridSlotIndex(geometry,x,y,total)` 直接给出全局绝对槽位；越界、末行空列与非法几何一律 `null`，不做 DOM 卡数钳制（旧 `gridMetrics()`/clamp 已删除）
- **FLIP 让位动画**：虚拟行以全局槽位起点标识，跨行排序在一次渲染更新内移除旧位置的卡并插入新位置。以表情 ID 匹配前后可见的真卡，用贝塞尔曲线缓动独立 `translate` 及重排尺寸。拖动源卡由独立预览跟随指针，目标槽位只显示占位。切换分类时旧视口淡出、新结果淡入。系统减少动态效果时跳过这些动画。
- 落点持久化：正 ID 分组内调用 `reorder_collection_members(collection_id, id[])` 更新 `meme_collections.sort_order`，全部/未分类走 `reorder_memes(id[])` 维护全局 `sort_order`；API 失败且原会话上下文仍有效时恢复基准顺序、toast 并按数据库重同步（旧代次只清会话，不 search、不 toast）
- `canReorder()` 只决定网格手排。搜索、筛选、收藏夹、最近使用仍允许在整理模式下拖到侧栏正 ID 分组。松手复核目标，撤销网格排序预览后通过 `batch_add_to_collection(meme_ids, collection_id)` 加入已有分组，保留其他归属。
- 加入分组期间底栏显示目标和提交张数。超过 150ms 后串行读取主窗 `collection_add_progress`，仅移动阶段按实际需搬动的原图计数。写入结束或卸载后停止轮询，旧进度不能覆盖新批次或刷新状态。
- **标题栏动作布局**。标题栏提供更多、最小化和隐藏窗口。「−」通过 `minimize_window` 调用 pywebview 原生最小化，保留任务栏入口。「×」沿用 `hide_window`。导入、远端同步、重新扫描及设置入口在「更多」菜单。
- **整理模式**。面包屑行图片总数右侧的「整理」使用 `ListChecks` 和 `aria-pressed`，`sortEnabled` 开关切换点选、拖拽和可见区框选，关闭时清空选择。框选以起手选择快照与命中集合做 XOR，滚动即取消。点选、全选和批量删除按 ID 工作。底部工具栏只显示已选数量、全选、取消选择和批量删除，并在网格外预留高度。ESC 依次处理右键菜单、活动手势、退出整理和隐藏窗口。
- **整理模式视觉反馈**：表情卡沿用浏览时的单层 2px 边框，选中和焦点改变该边框颜色。`sort-enabled` 仅在可排序时启用，普通卡与完整拖动预览均使用 `scale(0.95)`。多选时最多绘制三层卡片，顶层贴住抓取点，后层使用不同的弹簧响应速度，鼠标左上方显示整组张数，贴近窗口边缘时向内翻转。稳定卡的晃动用独立 `rotate` 属性，系统减少动态效果时禁用晃动和卡堆拖尾。
- **拖拽到外部应用**：关闭整理模式后 meme 卡**不用 HTML5 拖拽**（WebView2 http 源的 `text/uri-list`/`DownloadURL` 不生成 CF_HDROP，QQ/微信会报"图片拖拽失败"或资源管理器无反应）；改用 **WinForms 原生文件拖拽**（`native_drag.py`）：`pointerdown` 记录起点 → `pointermove` 位移 >8px 时 `JsApi.start_native_drag(id)` → 后端用 `webview.windows[0].native`（主 Form）`Invoke` 在 UI 线程执行 `DoDragDrop`（`DataObject` + `DataFormats.FileDrop` → CF_HDROP）→ 拖到 QQ/微信/桌面是真实本地文件；`DoDragDrop` 返回 `DragDropEffects.None`（拖回取消）时 `start_native_drag` 返回 False，不触发 `schedule_hide`；`native_drag.py` 懒加载 pythonnet/WinForms，非 Windows 或无 .NET 时返回 False，JS 端 toast 提示；**原生拖拽进行中回拖到窗口**用全局 `nativeDragActive` 标志抑制 drop 导入处理器（dragenter/dragover/dragleave/drop 均忽略，视为取消，不弹导入浮层）；`nativeDragActive` 在 `pointermove` 位移 >8px 触发原生拖拽**前**置 true，`start_native_drag` Promise `.then/.catch` 中重置，拖拽期间（后端 `DoDragDrop` 阻塞 UI 线程）保持 true，确保拖回窗口不会误触发导入
- 整理拖拽与原生拖拽共用 `onCardPointerDown`/`onDocPointerMove` pointer 事件。`onCardPointerDown` 按 `sortEnabled` 决定走 `drag.onPointerDown` 或记录 `nativeDragStart`，`onDocPointerMove` 按 `drag.dragState.memeId` 是否存在分支，`onDocPointerUp`/`onDocPointerCancel` 对原生拖拽仅清 `nativeDragStart` 跳过排序回滚。
- `search()` 带 `collection_id` 时按成员 `sort_order ASC, m.updated_at DESC, m.id ASC` 排序（子查询取该 meme 在目标分组内的 sort_order）；成员排序值并列时先按更新时间倒序，再按 id 升序。
- 拖拽后通过 `ignoreClick` 抑制误触发的 `click`（防止误复制），下一次 `pointerdown` 时重置

### 多级分组（手工 1 层 / 目录派生按磁盘深度）
- `collections.parent_id` 自引用实现嵌套；**手工创建仍限 1 层子分组**，**目录派生分组按磁盘目录深度镜像（允许多层）**
- `create_subcollection(name, parent_id)` 自动检查深度（`get_collection_depth`），超出 2 层拒绝（仅约束手工创建，不约束派生分组）
- 分组名必须能直接作为合法单段目录名（`is_valid_group_name`：非空、无 `/`、≠`thumbnails`、`is_safe_dir` 通过），否则拒绝
- **加入分组**。已有其他归属时增加成员关系，保留原图位置和原组排序。普通未分组图片首次加入时可通过 `FolderMover.move_meme` 移入目标目录。插件复用根目录原图时保留原位置。
- **创建和编辑分组**。`create_collection` 与 `set_collection_members` 只调整目标组的成员。移出物理归属组时，原图优先迁到保留组。没有其他引用时移回根目录。失败时回滚本次移动并清理本次新建的空目录。
- **删除分组**。`preview_collection_delete` 按磁盘统计图片和未入库数量，`confirm_collection_delete` 在共享写门内复核 ID、路径和预览指纹。`adapters/filesystem/collection_files.py` 负责目录快照及已提交暂存的清理。共享原图迁出后，在缓存根内换出剩余目录，SQLite 单事务删媒体和分组，未提交则改名恢复。提交后重建清单，原日志转为独立清理凭据，单线程后台回收，启动时重试。扫描、备份、查找、迁移和监听须排除暂存目录。勾选「仅删除分组」只允许叶组，日志 v2 记录移到父目录的原图及重名避让，未入库图片只移动文件。保留旧日志恢复和普通媒体日志 v1。
- **改名分组**：目录原子改名（`rename_dir`）后改分组名并批量更新子树 `rel_path` 前缀（`update_rel_path_prefix`）；目标目录已存在则拒绝，任一步失败回滚。应用内改名即目录改名，两者同步
- **磁盘侧改名/删除由重建器对齐**：新建目录建新组、消失目录的旧组清空保留（不删除分组）；组身份跟随（重命名检测）为后续增强
- **共享成员**。`meme_collections.source_mask` 用位 1 表示磁盘归属，位 2 表示显式引用。扫描只维护磁盘位，保留显式成员和组内顺序。分组内删除和整树删除使用 v4 日志，预览绑定成员与外部引用。先迁出其他分组仍使用的原图，再提交元数据，清单发布后才清理日志。原根目录图片失去最后一个显式引用后回到未分类。旧 v3 整树日志仍支持恢复。
- **分组名自然排序回退**：`MemeDB.get_collections`/`get_child_collections` 仅按 `sort_order ASC` 查询后用 Python `_name_sort_key` 稳定排序——`sort_order` 相同（未拖拽）时数字段按整数（1,2,10 而非 1,10,2）、中文按拼音（`pypinyin` 惰性导入，缺失时退回原名小写码点序），替代原 SQL `ORDER BY name` 的二进制码点序
- 顶层分组在 `#colbar` 渲染为 tab，选中后展开子分组
- `#tagbar`/`#colbar` 横向溢出：细滚动条可见（`scrollbar-width: thin` + 5px webkit 样式），`initHScroll(barId)` 把滚轮竖向增量转成 `scrollLeft`（按 `deltaMode` 归一化），`DOMContentLoaded` 时对两个栏各绑定一次
- 分组内右键空白区域 → 新建子分组
- 右键表情包 → 加入分组 → 弹窗列出当前大分组下的子分组

### 目录分组（文件系统作为分组真源）
- **真源**。`memes.rel_path`（POSIX 相对路径，根 `""`）定位物理原图。`meme_collections` 记录所有分组成员，目录派生分组以 `collections.derived=1` 标记。虚拟分组 -2/-3/-4 不落盘。
- **解析入口**：`domain/paths.py` 的 `is_safe_dir`（允许多层目录，段长 ≤64、总长 ≤255、拒绝非法字符/点开头绝对路径）、`adapters/filesystem/assets.py` 的 `AssetPaths.resolve/locate`；渲染侧保留「先直连、失败递归」兜底。目录信息只从 DB 取，不从 URL/请求参数取（`_safe_serve_filename`/`_safe_fname`/`_safe_remote_fname` 仍只接受 basename）
- **重建器** `application/library/folders.py::FolderRebuilder`：经 `FolderScanPort` 扫描 `cache_dir`（跳过 `thumbnails`/符号链接/非法目录），按 `name+parent` 对齐分组与完整目录层级，按磁盘直接成员维护 `rel_path`；空目录保留，目录消失清成员不删分组。重建本身只读磁盘、写 DB，幂等，歧义记账 `stale_skipped`。
- **监控** `application/library/watch.py::FolderWatch` 通过 `ports/fs_watch.py::FsWatcherPort` 消费监听器，`Container.create_folder_watch` 注入 `adapters/platform/fs_watch.py` 工厂；去抖 1.5s 合并事件、单工作线程串行执行、运行期事件结束后补跑一轮；不可用时 60s 兜底重扫。`WebUI.start/stop` 接线，重扫按「扫描 → 收敛 → 重建」执行，扫描新增或重建变更任一非零即刷新前端。
- **重名收敛** 同模块 `converge_duplicate_names`：不同目录重复 basename 保留最小 id，其余通过移动端口追加内容哈希后缀并同步 DB（只改名不删除）；每次重建前执行，不按 filename 丢弃文件。
- **安全边界**：只移动不删除用户文件（删除仅回收空目录，含子目录则拒绝）；所有目标路径经 `is_safe_dir`/`is_safe_filename` 校验并确认位于 `cache_dir` 内；`build_manifest()` 跳过空派生分组

### 主窗口 UI/UX
- **功能发现性**：meme 卡左上 `.fav-btn` 心形快捷收藏（hover/active/focus-visible 显示，selectMode/sortEnabled 时隐藏，`@click.stop`+`@pointerdown.stop`，调 `JsApi.toggle_favorite` 并本地翻转 `meme.favorited` 后 `refreshCollections`）；侧边栏树行 hover 显示 `.tree-more`「⋯」按钮（展开态，`@click.stop` 发 folder-context 复用右键菜单）
- **空状态**：`#empty` 从 kaomoji 改为 SVG 插画（`.empty-svg`）+「导入表情包」按钮（`showImportMenu`）
- **标题栏搜索**：常规标题栏高 44px，底部用与侧栏相同的分隔线。搜索框高 34px，宽度最多 520px，相对窗口水平居中，窄窗口时在标题栏内独占第二行。搜索区可聚焦和选中文字，排除在标题栏拖拽区域外。点击右侧清除按钮会清空搜索、立即刷新并归还焦点。
- **侧栏与面包屑**：18px 圆形按钮居中贴合侧栏分隔线。固定分类与普通分组之间有分割线，同层分组统一预留 12px 的展开箭头列。空白区右键可新建顶层目录分组。面包屑常驻，右侧显示数量、加载状态或重试入口。
- **卡片图片**：静态图和动图在固定方形内容区域内按原比例完整显示，使用 `object-fit: scale-down` 避免裁切和放大小图。
- **标题栏统一**。主/设置窗口关闭按钮均为 `×`。
- **右键菜单为 Naive `NDropdown`**：`ContextMenu.vue` 以 `trigger="manual"` + `:x/:y` 定位，菜单项映射为 `options`（子菜单用 `children`，危险项经 `render-label` 红字，禁用项 `disabled`，越界自动翻转）；打开期间拦截系统右键菜单，选择/点外/键盘关闭统一经 `update:show`/`onClickoutside` 回传 `ctx.hide()`
- **加入分组子菜单随菜单预加载**：表情右键「加入小分组」（正 ID 分组视图内）/文件夹右键「新建子分组」在打开菜单时经 `buildSubgroupItems()` 预取 `get_child_collections(activeCollection)`，作为 NDropdown 选项 `children`（「新建小分组」+ 当前分组子分组）；「添加分组」任意视图可用（走 CollectionBuilder）；`subgroup-*`/`__new-subgroup__` 动作分发不变
- **CollectionBuilder 分组下拉（Naive `NAutoComplete`）**：名称输入框聚焦即展开候选（`:get-show` = 聚焦且候选非空）；输入非空时首项为「名称」创建新分组（`render-label` 显示「创建新分组」提示），其余为顶层正 ID 分组；选择创建项走 `createNew`（保留已输入名称），选择已有分组走 `selectCollection`（加载成员并回填名称）；`selectedName` 与输入框显示值保持一致避免 watch 误判手动改名；`#cb-dropdown`/`.cb-dd-*` 自绘下拉已移除

### 未分类（虚拟分组）
- **`collection_id = -4`** 标识「未分类」虚拟分组：即**根目录文件**（`memes.rel_path = ''`，不在任何分组目录下），**不写入 DB/manifest，动态生成**
- `MemeDB.search()/count()` 的 `uncategorized_only` 参数（`meme_collections` 无记录，`NOT EXISTS`）判定，`search_memes` 中 `collection_id == -4` 路由到该参数，同时过滤隐写载体；目录模型下重建器已把目录归属写入成员关系，`NOT EXISTS` 与「不在任何分组目录」等价
- `get_init_data`/`get_collections` 按配置 `show_uncategorized`（默认开）决定是否追加 `-4` 条目（`get_collections` 中放于 `-2`/`-3` 之后）；设置页「分组显示 → 显示未分类分组」开关（`s-show-uncategorized`），保存到 `save_settings` 的 `show_uncategorized`
- 开启「显示未分类分组」时，未分类固定在侧栏最近使用下方，计数为零仍可进入。删除或移入分组后经 `refreshCollections` 更新计数。可拖拽排序并复用全局 `sort_order`。

### 最近使用
- `recent_uses` 表：`meme_id` + `used_at`
- `copy_meme` 时自动 `record_use`（`INSERT OR REPLACE`）
- `get_init_data` 中 `collection_id = -3` 标识最近使用，`search_memes` 路由到 `get_recent()`
- 前端复制后自动刷新最近使用列表
- 右键「最近使用」分组 → 「清空最近使用」菜单项（`clear_recent` 清空全表）；右键列表内表情 → 「从最近使用中删除」（`remove_from_recent`）

### 来源插件维护
- [贴纸导入与图库多分组](docs/telegram-sticker-import.md) 使用公共 `library.import@1/import_grouped_batch` 能力。首批由宿主分配父子组，续批与重试携带 `batch_token`、`collection_token`，缺少能力或身份失效时禁止降级为扁平导入或按名称重建。
- 来源流程、账号格式、解密/下载/转换算法、昵称、工具与缓存策略，以及向导/错误码不在宿主指南重复维护；实现和有效回归以各 `plugins/source.*/README.md` 及包内 `tests` 为准，旧细节可从 Git 历史追溯。
- 修改专属行为只改相应插件及确有消费方的公共契约；不得恢复已删除的宿主来源代理、Wizard、专属 Bridge/helper/昵称/ADB callback。不得借旧测试 API 恢复 SDK1 StartThread/ImportRuntime 包装。
- 工具策略归插件，保持原策略的有效校验与取消排空；不要为了平台化凭空添加新的阻断性摘要门槛。显式声明缺少的资源/依赖，不暗用宿主 PATH 或 venv；依赖与工具的正式分发证明另记。
- 运行宿主的专属所有权才是零专属判据。公共剪贴板/原生拖拽中 QQ、微信等应用兼容说明不是插件专属算法，不得机械删掉 CF_HDROP 等必要兼容逻辑。

## 构建 & 测试

`--version` 在创建应用前退出。手动触发的 Build 在 GitHub 托管运行器内执行 Windows 0.7.2 升级、回滚、新装和卸载测试，Linux 解包和 AppImage 启动检查，以及 macOS DMG 挂载启动检查。只用 `--version` 检查打包入口，桌面交互和用户数据迁移另行验收。Windows 静默安装跳过自动启动，AppImage 的 `AppRun` 使用包内相对链接。
```bash
mise install python uv node npm --locked
mise run setup
mise run run
mise run check
mise exec -- python scripts/build.py  # 默认携带独立插件运行时
mise exec -- python scripts/build.py --worker-runtime "PATH_TO_LOCKED_RUNTIME"
```
- `mise run package-smoke -- --contract-only` 只校验 Windows x64、AppImage、deb、rpm、macOS arm64/x86_64 的构建/安装/启动/升级/回滚/卸载定义，不执行产物生命周期。
- 离线入口：`plugins/tools/build.py runtime --lock --artifact --sdk-root [--launcher-input] --out` 与 `payload --lock --wheelhouse --out [--payload-root]` 使用显式构建输入。`package --plugin-root --target --out` 组装 SDK3 平台 ZIP。完整 payload 模式须传 `--payload-root`；托管模式收集声明的代码根和资源，供公共安装器构建 venv。
- `runtime_bundle.validate_runtime_bundle` 只做静态库存/锁/目标核对。独立解释器、stdlib、SDK 和原生扩展保留原布局；所有本轮库存/ZIP 报告保持 `release_verified: false`。Nuitka 携 runtime 只考虑已实现的 standalone 输入，onefile/macOS app 明确 fail-closed。
- Windows 安装器通过 `scripts/buildlib.py::installer_script` 生成临时脚本。优先使用编译器自带的中文语言文件；缺失时校验上游固定版本和 `cache/inno/`，不写系统安装目录。
- **构建自动编译 Vue 前端**：打包前检查 `src/webui/dist/ohmymeme-desktop.js`。缺失时安装前端依赖并运行 `npx vite build`，失败则中止打包。独立设置入口用于前端预览。
- **Linux 打包（GTK）**: `--linux` 时 `build.py` 自动传 `--additional-hooks-dir scripts/hooks`（收集 WebKit2/Soup typelib）并 `--collect-all gi`，把 PyGObject/GTK 打进产物，脱离系统 python3-gi 运行；构建机需装 `python3-gi gir1.2-webkit2-4.1 libgirepository1.0-dev libgirepository-2.0-dev gobject-introspection` 并 `pip install PyGObject`（对应 `build.yml`/`nightly.yml` build-linux job）；**PyGObject ≥3.52 硬依赖 girepository-2.0**（Ubuntu 24.04 对应 `libgirepository-2.0-dev`），只装 1.0-dev 会在 meson 元数据阶段报 `Dependency 'girepository-2.0' is required but not found`；deb `Depends: python3-gi, gir1.2-webkit2-4.1 | gir1.2-webkit2-4.0`

**前端架构**：主窗口与设置、插件弹层共用主 WebView。桌面启动及打包消费 `vite.config.ts` 输出的 `src/webui/dist/ohmymeme-desktop.js`。`vite.settings.config.ts` 服务独立前端预览与测试。

`make` 命令仅供参考（`make run`/`make test`/`make lint`/`make format`/`make build`），macOS/Linux 下可能不可用，优先使用原生 Python 命令。

## CI (GitHub Actions)
- 宿主门禁不安装官方插件 editable；专属单元/fixture/QA extra 归包内，CI 动态枚举并为每包创建独立派生环境。ZIP 输入来自完整物化 payload，缺 staging 明确失败，不复用旧固定清单或工厂探针充当交付。`plugins-test` 默认只计划，显式 `--execute` 才安装并运行。
- **check.yml**: Ubuntu，统一运行 lint、类型、单元/契约/浏览器测试、前端构建和发布契约 smoke，push 和 PR 到任意分支均触发；不含插件任务
- **plugins.yml**: `inventory` 动态枚举，`checks qa` 按插件创建独立 venv；`checks pack` 校验归档摘要、检出提交、项目/SDK/平台锁后从离线 wheelhouse 生成新 staging 和独立 ZIP。`py3-none-any` 只用于纯 Python 闭包，不能作为解释器目标。CI 输入与回退见 [README](README.md#ci-输入与交付)。
- 宿主 `build.yml`、`nightly.yml` 的 runtime URL 和 SHA-256 需同时配置，均缺省时按项目锁自动组装。PyInstaller 冻结后原样复制并复核库存，macOS 应用内为 `Contents/Resources/worker-runtime`；携运行时的 RPM 打包后须比对包内实际字节。
- **build.yml**: 推送 `release-X.Y.Z` 或 `prerelease-X.Y.Z` 标签时检出事件 SHA 构建，也支持 `workflow_dispatch`。`OHMYMEME_BUILD_TAG` 与 `scripts/build.py --tag` 使用同一版本解析。标签构建要求带 `venv`、SDK3、uv 的独立运行时，自动组装按 `mise.lock` 校验 Python 和 uv。Actions 产物保留 30 天，Release 手动上传。
  - `build-windows`: InnoSetup 安装包 `dist/OhMyMeme-*-setup.exe`
  - `build-linux`: AppImage/deb/rpm（`--linux`）
  - `build-macos`: `.app` + `.dmg`（`--macos`，PyInstaller `--windowed` + iconutil 生成 icns）；矩阵双架构 `arm64`（macos-15）+ `x86_64`（macos-15-intel），产物 `OhMyMeme-v*-{arch}.dmg`
- **nightly.yml**: 每日 UTC 20:00 或手动从 `dev` 分支构建，仅上传 Actions 产物。更新器识别 `release-X.Y.Z`，忽略 `prerelease-` 标签、GitHub 预发布和 nightly。
- 上传 `dist/OhMyMeme-*-setup.exe` / `dist/OhMyMeme-v*-x86_64.AppImage` 等作为 artifact
- SDK3 ZIP 枚举/离线输入接线已实现。Actions 产物和 Release 附件分别验收，本机 Windows 验证记录见 §26。

## 版本管理
- 默认版本取自 `src/ohmymeme/__init__.py` 的 `__version__`。`scripts/build.py` 按 `--tag`、`--version` 或 `--nightly` 临时写入构建版本，完成后按原字节恢复。
