# OhMyMeme — AI Agent Guide

## 当前改造授权

当前用户已批准实施严格插件化，执行记录见 [宿主零专属插件内容](docs/plugin-neutral-host-implementation.md)。插件专属 UI、配置、动作、任务、协议、依赖、工具与专属测试归插件；宿主只保留通用能力。不得恢复固定品牌白名单、专属 Wizard/Bridge、兼容算法代理或宿主供应插件专属依赖。按批准阶段复核和提交，未满足完成条件不得勾选。

2026-10-18 实施快照：R0–R6 代码迁移已完成，来源、后端及完整 LAN 均归 SDK2 插件，宿主 SDK1/专属接线已移除。Telegram 生产解密导入与未知对象存储往返经真实隔离 worker 假数据原型通过；前端已构建，源码及两个 bundle 的声明派生边界检查通过。R7 代码/CI/文档清理完成并已勾选（许可矩阵与 NOTICE 工具链已移除，安装期依赖物化 D1–D5 已实现），但缺最终 runtime/wheel/payload，发布证据未重建；R8 仅完成静态负向验收与 `Temp/opencode` 内的有限联网联调（真实 wheel 物化通过，tgcrypto 无 cp312 预编译 wheel，已用本机 MSVC Build Tools 在隔离目录构建出 win_amd64 wheel 并验证，linux/macOS 目标仍未做），真实冻结、安装、浏览器与设备验收未授权未执行，不能宣称整轮或发布验收完成。历史有限解耦记录已删除，追溯用 git 历史；现行方案见 [架构重构方案](docs/architecture-redesign-2026-11.md)。

用户允许必要的通用平台、DB/manifest/协议/存储变更，但每项须有消费方、迁移/恢复说明和测试，不因授权而全面重写。当前保留 DB 身份、manifest v4、远端扁平布局和 LAN v1。仅授权 `Temp/opencode` 隔离假数据原型及最小单元；R8 真实冻结、安装、浏览器与设备验收未授权，不执行。源码原型、native 原语、静态库存与 CI 定义都不是发布批准，当前报告 `release_verified: false`。

2026-10-19 补充授权：用户已批准 Windows 源码 GUI 验收方案 G1–G4，允许在临时目录以合成数据运行真实双窗口、Bridge、插件安装与 Windows 原生交互。真实账号、外部设备/服务、系统设置、冻结包与安装器仍不在该授权内；不据此宣称发布验收。`Container(root, worker_runtime_root=...)` 只显式注入独立 sidecar，默认资源定位不变。`plugins/tools/probe.py device --gui` 使用完整对象图，隔离 WebView2 profile，默认仅验收进程开启 CDP，保留 `gui-session.json` 现场；重开须 `--resume`，无调试复核用 `--no-cdp`。

同日真实 GUI 首轮未通过；随后用户授权修复的 >1MiB ZIP 上传损坏、iframe init 的 Vue 对象不可克隆、原生文件框 directory=None 三项已修复并通过定向 GUI 复验。上传只获取一次 request.body，损坏 ZIP 返回 JSON invalid_package；iframe 初始化按 JSON 协议做纯数据快照，不放宽 source/session 校验和 sandbox；原生文件框使用空字符串默认参数。新发现 FTP 保存按钮的原生 form 提交被 allow-scripts 沙箱阻断，另行记录，不能为此给宿主增加 allow-forms。W4 保持未通过；证据与边界见实施记录末尾。设置保存含自启 setter 等系统副作用，目录隔离不等于 OS 沙箱；不得据此宣称系统配置零写入。

## 项目概述
轻量化跨平台表情包管理系统，突破表情包数量限制，支持全局快捷键呼出、搜索复制、FTP/S3/R2 同步、局域网互联。

## 架构
```
系统托盘 (pystray) ↔ 全局快捷键 (keyboard/pynput/轮询)
        ↓ show/hide
WebView 窗口 (pywebview) → Bottle HTTP 服务器 (localhost)
        ↓ JS API 桥 (pywebview.api.method)
通用 JsApi / SettingsApi → 图库应用服务 → SQLite (WAL) + 本地缓存
通用扩展 HTTP / iframe → ExtensionHost / HostServices / ServiceOwner
        ↓ SDK2 action / service / callback（stdio JSON-RPC）
独立 sidecar CPython + SDK（stdlib）+ 当前插件完整 payload
        ↓ workspace 相对产物 / 通用图库及受控配置回调
宿主事务、去重、manifest 与恢复（不将持久路径/DB/Config 交给插件）
```

## 技术栈
- **Python 3.12** + **pywebview** (frameless 窗口) + **Bottle** (静态文件/缩略图路由)
- **SQLite** (WAL, `threading.local()` 连接, `threading.Lock()` 写锁)
- **Vue 3 + Naive UI + Lucide**（两窗口独立 Vite IIFE 入口，共用主题与设计 token；界面图标统一用 `@lucide/vue`）
- **PIL/Pillow** (缩略图, 剪贴板图像)
- **pystray** (托盘, 惰性导入避免 headless CI 崩溃)
- **InnoSetup** (Windows 安装包) / **PyInstaller** (打包)
- **GitHub Actions** (lint+test on Ubuntu, build+installer on Windows/Linux/macOS)

## 开发工具链
- `mise.toml` 与 `mise.lock` 是共享工具链版本的来源；使用 `mise install python node npm --locked` 安装锁定版本
- 使用 `mise run <task>` 执行项目工作流；运行 `mise tasks ls` 查看可用任务
- `mise.local.toml`、`mise.local.lock` 及其他本地 mise 状态不得提交
- 前端类型门禁采用 `tsconfig.json` 的严格配置：主窗口 `app/`/`features/` 的 TS/Vue、`main/shared` TS、设置窗口与 `tests/frontend` TS 纳入根文件；`main/app/main.ts` 与 `main/shared/bridge.ts` 暂不作为根文件，被 import 的 bridge 仍进入依赖检查；`main_window_virtual` 接线测试不再临时排除，类型检查不等于运行时 Bridge 数据验证

## 核心原则

- SDK2 公共契约归 `packages/plugin-sdk`，`app/extension_host.py`、`extension_services.py` 与 `core/plugins/{package_store,settings_store,isolated_runtime}.py` 只实现通用扩展边界；不得新增具体来源分支。独立运行时/payload 缺失必须 fail-closed，不能借宿主 Python/依赖；本机原型不是发布制品证据。
- SDK2 离线构建输入由 `plugins/tools/plugin_payload_build.py` 校验/物化，`packages/plugin-sdk/src/ohmymeme_plugin_sdk/runtime_bundle.py` 负责宿主打包前的通用库存检查；`--worker-runtime` 不代表发布批准。Nuitka 携 runtime 的 onefile/macOS app 未支持，必须明确拒绝而非漏装原生文件。
- SDK2 平台 ZIP 使用 `plugins/tools/plugin_extension_package.py` 从描述符及完整 payload 组装，不能把旧 SDK1 canonical 打包器或源码工厂导入当作依赖交付证明。Telegram 专属测试/夹具归 `plugins/source.telegram/tests`。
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

完整的仓库文件树、目录职责、生成文件标记和依赖方向见 [`docs/project-structure.md`](docs/project-structure.md)；本文档继续作为行为约束和开发规范的权威来源。

```
src/              # 源码根与固定运行时静态资产
  ohmymeme/       # 唯一 Python 业务包
    app/          # CLI 入口、Container、Catalog 与 Settings
      folder_moves.py  # 应用内分组操作 → 文件/目录移动、唯一命名、回滚与旧多对多收敛
      folder_sync.py   # 目录重建器：扫描 cache_dir 对齐 derived 分组与 rel_path
      folder_watch.py  # 文件系统事件去抖/串行/兜底协调器
      manifest_service.py # 兼容导出 core/manifest_format.py，不保留第二份格式实现
      pull_commit_service.py # pull 文件替换、journal v2、完整元数据期望与恢复
      operation_coordinator.py # 任务准入、取消和资源排空
      remote_mutation_coordinator.py # 持久变更 lease 与互斥
      extension_host.py # 描述符、动作/任务、状态、迁移、版本变更门禁与安装期依赖物化/构建确认
      extension_services.py # 图库/配置/存储/对话框/资源等公共 callback
      extension_sessions.py # ServiceOwner/ServiceSession、共享 worker 租约和独立连接
      extension_transfer.py # 受控配置分享投影，不输出完整 Config
    core/         # 纯领域值/规则、Config、Crypto、SQLite、资产、导入和 Manifest
      domain/     # 纯领域模型；import_policy.py 为图片魔数/字节/像素准入门禁的唯一来源
      ports/      # 领域端口（含 fs_watch.py：FsWatcherPort 抽象）
      plugins/    # SDK2 package_store/settings_store/isolated_runtime/github_source
        dependency_materializer.py # 依赖锁/平台标签/归档校验、wheel 获取与原子换入
        dependency_index.py # 镜像探测与逐源下载回退，官方 PyPI 始终最后回退
        dependency_install.py # 安装暂存阶段物化依赖并重算暂存指纹
        dependency_build.py # 受限构建脚本：白名单环境、超时/取消、产物复核，须原生确认
      manifest_format.py # 唯一 manifest 格式解析/投影；格式切换进展见重构方案 §25
      adapters/filesystem/journal.py # JSON 原子发布原语，各恢复阶段机仍归各用例
      ports/atomic_write.py # JSON 原子发布端口，manifest 消费
      recovery.py # 存储切换 marker、文件及空目录迁移/回滚
    application/sync/ # 通用对象存储同步用例；不含插件网络协议
    services/     # 更新与通用生命周期
    integrations/ # 平台能力与通用本地导入，不恢复来源专属代理
      platform/fs_watch.py # watchdog 适配器，实现 FsWatcherPort
    presentation/ # pywebview、Bottle 与前端源码
      desktop/api/legacy.py # 既有 Bridge 业务执行体；窗口模块保留兼容名称
      desktop/api/shared.py # Bridge 与窗口共用的辅助能力和日志状态
      desktop/routes/extensions.py # SDK2 通用管理、动作/任务、设置与 iframe 路由
  ohmymeme/presentation/frontend/ # 两窗口前端源码（Vue 3 + Naive UI）
    shared/      # 两窗口共用主题、token、Markdown 与 extension-state.ts
    main/        # 主窗口（Vite 构建，产物到 src/webui/dist/ohmymeme.js）
      app/       # App.vue provider 壳、MainWindow 启动/生命周期、Vite 入口与主窗口样式
      features/  # memes/collections/tags/sorting/imports/sync/updates/dialogs
      shared/    # 唯一 pywebview bridge、转义/焦点工具、TS 类型与 generated DTO
    settings-vue/ # 设置窗口（Vite 构建，产物到 src/webui/dist/settings-vue.js）
      app/       # App.vue provider 壳与初始化、SettingsShell 导航装配、Vite 入口与布局样式
      features/  # 通用分组与 plugins/ExtensionSlot.vue、ExtensionManager.vue
      shared/    # 设置窗口受控桥接、store 与 markdown；来源表单在插件 iframe
  webui/          # 前端静态文件
    vue.html      # 主窗口唯一入口（Vue）
    vue-settings.html # 设置窗口入口（Vue）
    # 旧 import-frame.js/plugin-ui.json 如仍存在，仅属 R7 过渡，不能用于新 SDK2 包
    dist/         # [generated] Vite 构建产物（gitignored）：ohmymeme.js + settings-vue.js
packages/plugin-sdk/ # 独立纯 stdlib SDK2：descriptor/Registrar/context/worker/object_store/runtime_bundle
plugins/          # 各包自有 plugin.json、schema、UI、依赖/工具与 tests；不以固定数量限制运行时
  source.qqnt/    # QQNT 源插件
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
    plugin_payload_build.py # 显式离线锁 + wheelhouse/runtime artifact 物化
    plugin_extension_package.py # 按 descriptor 与完整平台 payload 组装 SDK2 ZIP
    plugin_inventory.py / plugin_checks.py # 动态枚举、逐插件隔离 QA 与平台 ZIP 聚合
    plugin_stage_windows.py # 开发期本机组装（runtime/依赖锁/依赖 ZIP），产物不入库、不是发布证据
    probe.py      # run/device 子命令：无界面探针与 --gui 完整隔离桌面入口，产物不入库、不是发布证据
scripts/
  build.py        # PyInstaller + InnoSetup 构建脚本 (i18n zh/en)
  launcher.py     # PyInstaller 入口
  hooks/          # 自定义 PyInstaller hooks（Linux GTK: WebKit2/Soup typelib 收集，内置无对应 hook）
    hook-gi.repository.WebKit2.py
    hook-gi.repository.Soup.py
tests/
  test_core.py    # unittest 风格: Version/Config/Crypto/Database
  test_updater.py   # unittest 风格: 非阻塞版本检查缓存机制 (mock check_latest)
  test_startup.py # pytest 风格: 全生命周期集成测试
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
- 两窗口的通用图库/窗口功能仍经受控 Bridge 调用 `JsApi` / `SettingsApi`，参数与结果限 JSON；缩略图走 `/api/thumb/{id}`，不塞入 Bridge JSON。不得为新来源增加专属方法、动态 Bridge 或任意 execute。
- `plugin.json` 是 SDK2 的唯一声明源：`schema_version: 2`、引擎范围、`ohmymeme.plugins.v2` 入口、平台 payload、settings/schema、actions、services、contributes、resources、migrations。`create_plugin()` 返回独立实例并显式 `register(registrar)`；注册集合与声明一致，不按前端传来的名称做任意 `getattr`。
- `ExtensionHost` 负责已安装描述符、资格、动作/任务、配置快照和 generation；`PackageStore` 负责静态安装/活动版本，`PluginSettingsStore` 负责命名空间/归档/加密。新 SDK2 包不依赖旧固定 provider registry、旧 action 矩阵或来源枚举；旧 SDK1 项只列出需升级，不能由新 worker 执行。
- SDK2 HTTP 入口位于 `presentation/desktop/routes/extensions.py`，统一 `/api/extensions` 的目录、安装、连接、设置、invoke、tasks 与 UI 资源。窗口只装配路由；`api/shared.py` 仍是共用日志/辅助状态的唯一归属。旧 SDK1 路由、专属方法及固定投影已移除，不恢复兼容 shim。
- 插件 UI 声明 `imports/settings/menus` 槽位和 `iframe` 包内入口。`ExtensionSlot.vue` 显式打开后加载 `<iframe sandbox="allow-scripts">`；仅接受当前 contentWindow、当前会话的 SDK2 `ready/init/call/task.get/task.cancel`，以 `request_id` 匹配结果、按插件/动作/任务/generation 复核。iframe 不直连 pywebview、不联网、不向宿主 DOM 注入脚本，复杂表单/图标/错误文案归插件。
- 动作分 request/task；长任务使用命名空间 task key 与通用效果/资源组，不新增来源 TaskKind。context 只含本次 `workspace/settings` 及 `call/report/log/cancelled/check_cancelled`；只调用声明的 `uses`。`progress` 通知为 `{task_id,value}`，宿主任务快照的 `progress` 才是插件进度对象；不能通过动作名字后缀推断业务。
- `HostServices` 真实消费 `library.import@1/import_batch`、`library@1` 的 snapshot/export_file/apply_metadata/describe、`config@1`、`storage@1`、`dialog@1`、`resource@1`、`settings.transfer@1`。图库提交仍经 Container 的 sink、DB/资产/manifest/恢复；只传 workspace 相对文件、对象引用与有限投影，不传完整 Config、WebUI、DB、宿主持久缓存根。
- 长寿命服务的 `library.transaction` 表示公共回调内的短事务准入，不得在整个监听/网络等待期间持有 `library.write` 或数据库写锁；通用图库/SQLite 端口归 `core/ports`，不能为某个来源或 LAN 复制一套私有宿主 API。
- `extension_transfer.py::ConfigurationTransfer` 只分享公共基础设置和描述符声明的投影。默认不含密钥；secret export/apply 必须由宿主原生确认授予当前作用域，不接受插件传 `approved` 绕过，不承诺多配置文件全局事务。LAN wire 名称、认证/审批、加密和命令归 LAN 插件，宿主只消费公共图库、受控配置和原生对话框回调。
- settings 的 secret 由 `x-secret` 标注，持久修改显式 `operation: set/clear/keep`，通用 UI 不回显；瞬时密码/Cookie 仅是动作 `x-secret` 参数，不保存到设置或日志。迁移先保留旧原始字节；`legacy-flat-config-v1` 声明字段映射，`legacy-service-selection-v1` 声明旧值精确别名及非 secret partial patch。按 `from` 分流，不对后一类型读取 `rules`；不得在宿主认识品牌或猜旧字段含义。
- 普通同步保存 `sync_connection = {plugin_id, service_id, arguments}`，选择已声明的 `object-store` v1 精确服务，不从插件 ID/顺序猜后端，不在宿主保存后端专属设置。未知、卸载、禁用的旧选择不能静默换成其他连接；已存在的新选择不能被旧归档覆盖，迁移冲突明确失败。
- `ServiceOwner` 持有同一宿主操作的 worker 租约及 workspace，多个 `ServiceSession` 为独立远端连接；SDK `object_store.py` 固定分派 `service.open/call/close`，每连接串行、不同连接可并行，不接受任意实例方法或 socket/LAN 专用 RPC。宿主 `ObjectStoreBackend` 保留 staging、真实布尔检查、列表过滤；diff/hash/排序/pull commit 仍归宿主同步算法。
- 取消只请求停止，不能当作已排空。先登记 worker/临时资源，再允许阻塞；任务、工厂、会话、回调和子进程退出后才释放 lease/workspace。关闭失败保留可回收记录，超时由通用进程树 deadline 兜底，不能清理仍被使用的目录。
- `can_use` 为已安装、有效启用、兼容且 runtime/payload 完整的静态资格，不等于 worker 已启动或网络已通过；`configured_enabled/effective_enabled/pending_restart` 区分意图与本进程状态，`runtime_health` 单列实际启动健康。查询不 import 插件、不启动 worker、不访问远端；前端初始/失败不放行，重试与聚焦/可见刷新通过 `extension-state.ts`，不做状态高频轮询。
- 公开边界与线路细节见 [SDK 文档](packages/plugin-sdk/README.md) 和 [worker 协议](docs/plugin-worker-protocol.md)。旧矩阵 JSON 已删除；其历史兼容证据不替代 SDK2 描述符或实际调用链。

## 插件实现与交付边界

- `plugins/index.json` 为官方发行项目索引，不作为 SDK2 运行时品牌白名单，也不编进宿主。执行身份、动作、服务和 UI 来自活动安装版本的描述符，不扫描宿主环境 entry point。
- 算法、字段/校验、工具/资源、iframe 和专属回归均在各插件。详细实现与依赖见各包 README： [QQNT](plugins/source.qqnt/README.md)、[手机版 QQ](plugins/source.qq-mobile/README.md)、[Telegram](plugins/source.telegram/README.md)、[抖音](plugins/source.douyin/README.md)、[微信](plugins/source.wechat/README.md)、[FTP](plugins/sync.ftp/README.md)、[S3](plugins/sync.s3/README.md)、[R2](plugins/sync.r2/README.md)、[WebDAV](plugins/sync.webdav/README.md)、[LAN](plugins/transport.lan/README.md)。不得在根指南维护第二份专属算法或来源参数矩阵。
- 基础图库不依赖安装任何业务插件。独立 sidecar CPython 保持 stdlib/动态扩展布局，`-I -S -u -B` 启动；只加载 sidecar stdlib/SDK 与当前包已物化 payload。缺 runtime、匹配 payload，或目标环境要求但缺原生 launcher 时必须 fail-closed，不能借宿主冻结 EXE、venv/site-packages、PATH 工具或其他插件依赖补齐。
- `plugins/tools/plugin_payload_build.py` 用显式锁、离线 wheelhouse 和 runtime artifact 构建完整库存；SDK 的 `runtime_bundle.py` 在宿主构建前校验库存，`plugins/tools/plugin_extension_package.py` 生成包含 descriptor/schema/UI 和完整平台 payload 的 SDK2 ZIP。单纯源码目录、工厂 import、旧 editable/SDK1 canonical ZIP 都不是依赖交付证明；运行期不 pip；仅安装阶段可按带哈希锁、仅 wheel、不执行 setup.py 的规则物化依赖（见 [架构重构方案](docs/architecture-redesign-2026-11.md) 的安装期依赖章节），自定义构建脚本须原生确认。安装期物化已实现（D1–D5）：`core/plugins/dependency_materializer.py` 负责锁/标签/归档校验与原子换入，`dependency_index.py` 负责镜像探测与逐源回退（官方 PyPI 最后回退），`dependency_install.py` 在暂存阶段物化并重算指纹，`dependency_build.py` 以受限脚本构建且须原生确认。运行期仍不 pip、不联网；缺 wheel 且无可用来源仍 fail-closed；报告仍为 `release_verified: false`，真实联网下载与真实编译验收未执行。
- `--worker-runtime` 是宿主构建的可选显式输入；缺省不包含可执行扩展环境，但基础图库可用。Nuitka 携 runtime 的 onefile/macOS app 未实现，必须明确拒绝。原生 launcher 当前只有源码及假数据证据、未编译；不保证任意平台 native payload 已实际运行，库存/ZIP 报告不是发布批准。
- 官方包不随应用启动种子或自动安装。SDK2 管理消费完整平台 ZIP；GitHub 入口只接受应用发行仓库的匹配 Release ZIP，第三方仍用本地 ZIP。缺制品明确 `payload_build_required`，不下载源码替代或运行时 pip；安装期仅按前述带哈希锁、仅 wheel 规则物化（D1–D5 已实现；缺 wheel 且无可用来源仍 fail-closed）；匹配 ABI 读取 sidecar 而非宿主 Python。安装来源独立记录，不代表发布/许可批准。卸载不删图库，启用意图与本进程有效状态分离。
- `plugin.json` 的 `runtime.dependencies` 只声明安装期物化输入：`lock`（必需，锁格式 `{schema_version: 1, wheels: [{distribution, version, filename, sha256, tag}]}`）、可选 `wheels` 包内目录与可选 `build` 受限构建声明。宿主设置 `dependency_indexes`/`dependency_probe` 提供自定义镜像与安装时自动测速，只读列表与显式测速走 `/api/extensions/dependency-indexes` 及其 `/probe`，本地 ZIP 以 `install?allow_build=1` 显式请求构建。稳定错误码为 `lock_invalid`、`wheel_missing`、`hash_mismatch`、`tag_mismatch`、`wheel_unsafe`、`network_failed`、`build_required`、`cancelled`、`target_exists`。构建脚本以用户权限运行、无沙箱，只接受通过校验的 wheel；GitHub 安装路由暂未接 `allow_build`；安装为同步调用，取消尚无前端入口。
- 第三方许可矩阵与 NOTICE 打包工具链已移除，仅保留项目根 `LICENSE`（GPL-3.0）。缺失 payload/runtime 仍须 fail-closed，不得以历史证据冒充新发布批准。微信插件内 C++/CMake/offsets 源码不证明外部 helper EXE 可复现。
- 不提供 marketplace、签名背书或不受信任 Python 沙箱。iframe 的 DOM/网络隔离不等于 OS 权限隔离；插件进程仍以用户权限运行。SDK2 以声明发现业务，不新增任意 Bridge、宿主代码反射或脚本/条件 DSL。

## 关键实现细节

### 系统托盘
- `TrayManager` 在 daemon 线程运行
- 惰性导入: `_pystray_ok()` 避免 headless CI (X11 `DisplayNameError`)
- WSL 自动跳过托盘
- macOS 跳过托盘：pystray 在 macOS 需在主线程抢占 NSApplication runloop，与 pywebview 主循环冲突（会导致窗口无法启动或段错误），与 Linux GTK 冲突同理

### 全局快捷键
- 三级降级: `keyboard` → `pynput` → 200ms 轮询 (`keyboard.is_pressed`)
- **运行期失效自愈**：`keyboard` 0.13.5 的 `GenericListener` 处理线程（`processing_thread`）一旦因未捕获异常崩溃即永久失效（进程存活、界面正常但热键无响应，需重启软件才恢复）。`GlobalHotkey` 两道防线：①`_try_keyboard` 用 `make_safe` 把回调包成 `_safe_callback`，吞掉回调异常，防止其杀死 `processing_thread`；②注册后启动 daemon 守护线程（`_start_keyboard_watchdog`，`KEYBOARD_WATCH_INTERVAL`=5s）周期检查 `keyboard._listener` 的 `listening_thread`/`processing_thread` 是否存活，任一死亡即 `_reregister_keyboard`（`remove_hotkey` → 置 `listener.listening=False` → `start_if_necessary()` → 重新 `add_hotkey`）自动重挂；③（Windows）**钩子心跳探针**：WH_KEYBOARD_LL 会被系统静默摘除（睡眠恢复/回调超时/显示切换），此时线程仍在泵消息、存活检查不可见——`_hook_health_check` 每 `KEYBOARD_PROBE_INTERVAL`(30s) 经 `keybd_event` 注入一次无害 F15 探针，`KEYBOARD_PROBE_TIMEOUT`(15s) 内钩子未上报任何键盘事件（`keyboard.hook` 观察者刷新 `_hook_last_seen`，用户自身按键也算）即判定钩子失效，`_restart_keyboard_listener` 以 `PostThreadMessageW(WM_QUIT)` 结束旧监听线程（其钩子随线程退出被系统移除；线程拒不退出则中止重启避免双钩子导致热键触发两次）→ `start_if_necessary()` 重装钩子 → 重挂热键，约 45s 内自愈。**热键事件日志**：`_get_file_logger` 惰性创建独立 logger，把注册/回调异常/线程死亡/自愈重挂等事件追加到 `data_dir/hotkey.log`（`_log_hotkey_event` 同步写文件+控制台，初始化失败降级为常规 logger 不阻塞）。**pytest 下禁用文件日志**（`PYTEST_CURRENT_TEST` 环境变量守卫）——TestHotkeyWatchdog/test_startup 会触发注册/重注册日志，夹具错误（如 inject-fail）曾污染真实 hotkey.log 被误读为运行期自愈失败（真实自愈必先记录「监听/处理线程已退出」，日志中无此行即无真实失效）。**重注册与注销的正确性**：`_reregister_keyboard` 返回 bool 且与 `unregister` 持同一 `_reregister_lock` 串行化——`add_hotkey` 失败时置 `_reregister_pending=True` 并返回 False（不记录成功、守护下轮继续重试），成功才清 pending 并记成功事件；注销已开始（回调已清空或停止事件已置位）时重注册直接返回 False 不重新挂热键。**生命周期代次 token**：`_watchdog_gen` 仅在 `unregister` 递增（`register`/`_try_keyboard` 不递增——同一实例重复 register 时旧 watchdog 仍受 `unregister` 已递增的代次约束），`_start_keyboard_watchdog` 捕获当前代次并由 `_reregister_keyboard(listener, gen)`/`_restart_keyboard_listener(listener, gen)` 在锁内校验 `gen == _watchdog_gen`，旧 watchdog（旧代次）的重注册操作直接返回 False，杜绝注销后立即重新注册时旧线程对新热键的误操作。
- macOS 跳过 `keyboard` 库（darwin 后端需 root 权限，报 `Error 13` 且 root 下会段错误），直接走 `pynput`（CGEventTap，需辅助功能权限）
- WSL 无法捕获全局快捷键
- 配置 `hotkey_show_at_mouse` 默认 `false`；仅 Windows 生效。开启后仅在全局热键将隐藏主面板显示时，按鼠标所在显示器工作区依次尝试 `(cursor_x, cursor_y)`、`(right-width, cursor_y)`、`(cursor_x, bottom-height)`、`(right-width, bottom-height)`，仅使用首个完整容纳窗口的候选位置；出错或没有可用位置时不移动。托盘保持普通切换，热键回调仍为零参数。
- WebUI 维护非持久的快捷键显示会话状态：仅隐藏主窗口被全局快捷键显示后，成功复制或成功原生向外文件拖拽才会自动隐藏；任意 hide、普通/托盘显示、LAN/其他 show、内部排序拖拽及失败交互均不会触发该自动隐藏。

### 窗口
- 主窗口 ~960×640 frameless, 设置窗口 720×560 frameless（每次 `_create_settings_window` 以主窗口当前位置居中创建——`x = 主窗口x + (宽-720)//2`，主窗口坐标不可用时交由系统摆放）
- 设置窗口是独立 webview：`open_settings` 每次销毁重建，`focus_settings_window` 仅做 z-order 提升
- Windows 全局热键显示位置仅在隐藏到显示的转换时计算，使用鼠标所在显示器工作区；不改变托盘激活或其他窗口显示路径
- 自定义 JS 拖拽: 鼠标事件 → `pywebview.api.move_window(dx, dy)`
- 增量回退（Windows/macOS）用 `screenX/screenY`（**勿改 `clientX/clientY`** — clientX 是相对窗口坐标，窗口自身滞后位移会被下一次 mousemove 当作反向增量回传，形成反馈振荡导致高频抖动）；Linux 走合成器原生拖动不经过此路径
- **Linux 拖拽必须走合成器**：`w.move()` 在 Wayland 下无效（合成器不允许客户端自定位），mousedown 时 JS 调 `start_window_drag()` → 后端 `GLib.idle_add(native.begin_move_drag, ...)` 交给合成器交互式拖动；时间戳用 `Gdk.CURRENT_TIME`（GDK 文档允许未知时间时用它，X11 回填最近输入事件时间、Wayland 不参与）
- `#titlebar` 上可拖拽 (排除 `.title-btn` 按钮区域)
- 侧边栏折叠按钮 `.sidebar-toggle` 位于 `#sidebar-header` 左上角、「分组」标题右侧（折叠时按钮居中于 48px 图标条），点击折叠/展开 `#sidebar`；搜索框 `flex:1` 随侧边栏 180px↔48px 动态伸缩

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
- `get_config()`/`get_db()` 仍是兼容入口；生产对象图使用 `Container` 持有的 Config/DB，不应在显式注入路径中混用全局 getter
- `hotkey_show_at_mouse` 默认 `false`，控制 Windows 上全局热键显示隐藏主面板时是否按鼠标位置放置
- `cache_dir` 可自定义：非空配置覆盖默认 `data_dir/cache`；自定义目录不可创建（盘符消失、外接盘未挂载、无权限、路径被文件占用）时 `Config.cache_dir` 回退 `data_dir/cache` 并记 warning，配置原值保留、进程内根稳定，避免存储盘缺席导致启动失败，恢复挂载后重启即回到原目录；`presentation/desktop/window_manager.py` 的 `SettingsApi.apply_storage_dir` 保留路径保护校验，DB/缩略图/manifest 仍在 `data_dir`，未迁移的旧文件不再可见，重置配置保留存储根。切换先取共享 `AssetPaths.storage_switch_lock`、停止并排空 `FolderWatch`，未排空则拒绝；再在单次 mutation lease 与 `_IMPORT_LOCK` 内迁移，Config 持久化成功后由 `Container.rebind_storage(lease)` 原位更新共享 assets，不重新准入，既有 sink/mover/文件仓储跟随新根并清媒体缓存，最后 watcher rebind/start。独立创建的 AssetPaths 或固定 Path 不会自动跟随，新增消费者应复用 Container 工厂。
- 存储目标校验仍拒绝相对路径、相同/互为上下级目录，以及 `data_dir`/`thumbnail_dir` 及其上下级；原图迁移跳过 `thumbnails` 与 marker。未迁移时需保证新根已有目标文件，不能把共享路径 rebind 当作文件复制。
- `core/recovery.py::StorageRecovery` 使用 `data_dir/.ohmymeme-storage-recovery.json` 与 `.ohmymeme-storage-recovery.lock`。文件按相对路径迁移、跨卷副本做哈希校验；marker v1 新增可选 `dirs`，合法空目录也纳入迁移，只回收本事务创建的空目录，旧 marker 无 dirs 仍兼容。阶段为 `prepared → files_copied → metadata_committing → db_committed`：Container 初始化 DB 前同步恢复，未提交阶段回滚，Config 已指向新根时前滚，DB 初始化后补 manifest；不是后台无条件续跑。存在未完成 storage/import marker 时拒绝新切换，避免覆盖恢复现场；不据此承诺断电/真实跨盘场景已验收。

### 同步
- manifest 文件: `meme-index.json`
- SHA-256 差异对比, `push(delete_remote)`/`pull(remove_local)`
- 远端路径: `{root}/memes/`, `{root}/meme-index.json`
- 同步进度：`SyncService` 实例持有 `SyncStatus`，锁内更新并返回深拷贝快照，`get_sync_progress()` 供 JS 轮询；无模块级兼容状态或全局配置/数据库回退。传输线程显式接收同一操作上下文
- `push()`/`pull()` 内循环中更新 files_done/bytes_done/current_file 等字段
- 前端 300ms 轮询 `get_sync_progress()` 显示进度条 + 实时速度
- 设置页 4 个开关控制进度/完成弹窗是否显示
- **同步分层**：`application/sync/service.py` 负责准入、owner/lease 与排空；`push.py`、`pull.py` 是算法主体，`transfer.py` 负责独立连接、push worker 屏障和心跳；`plan.py` 负责计划，`status.py` 管实例进度，`cancellation.py` 管协作取消
- 并发数: 配置项 `sync_threads`（默认 3，范围 1-8），通过 `config.json` 或 `SettingsApi` 修改
- **传输并发与取消**：push 使用显式上下文和独立连接，线程退出后才允许释放租约；pull 经 `PullCommitService` 暂存/提交，不使用旧下载 worker。共享 `CancellationToken` 派生相位预算，只能缩短上层 deadline；它不能强制打断阻塞 I/O，也不代表资源已排空
- **预算与收敛**：同步操作预算 2400s，计划/提交前预算 300s、传输预算 1800s，按单调时钟协作检查。已发生远端上传/删除时，取消后仍尝试收敛确认项清单；持久提交窗口不强制中断。pull 可选本地清理先换出原图，数据库删除失败即恢复；意外进程终止留下的 `.pull-remove-*.bak` 不自动清理，不承诺这段可选清理已具崩溃自动恢复能力
- **后端目录缓存**：通用连接每轮调用 `clear_directory_cache`，不在宿主按协议分支维护缓存；具体建目录/网络去重归相应插件，回归说明见 [WebDAV README](plugins/sync.webdav/README.md)。
- `SyncStatus.increment()` 在实例锁内累加，向当前 operation 上报进度，不存在未绑定全局状态回退
- `_chunk_list(lst, n)` 将文件列表均匀切分给各线程
- **push 动态 manifest 维护**：工作批次返回后按 5s 心跳间隔发布「远端已有 + 本次已确认上传」快照（`transfer.heartbeat_data/publish_heartbeat`），失败只告警；上传失败时也尝试发布该快照。正常结束重建本地索引并保留未删除的远端独有项；快照不会声明尚未确认上传成功的本地文件
- **孤儿清理互斥与结果**：实例删除入口经 `RemoteMutationCoordinator` 获取 mutation lease，与 push/pull 等写操作协调；扫描（delete=False）不申请写 lease。当前删除循环仅返回 orphans/removed/failed 结果，尚未接入独立的 deleting 进度，不能把历史 direction="delete" 文案当作已实现。
- **远端文件名校验**：计划和 manifest 解析拒绝路径穿越、绝对路径与隐藏名；pull 提交服务在暂存与定位时再次检查目录和文件名
- **manifest 与 pull 提交**：`core/manifest_format.py` 唯一实现解析/投影；当前写 5、读 4/5，拒绝 2/3，v5 必须含 `dir` 和唯一 `sort_order`。每个表情带 POSIX 相对目录，同名未收敛时 manifest 防御性只声明最深目录/最小 id 一条。生产 pull 经 `app/pull_commit_service.py` 暂存校验、备份旧位置并替换，再由 `MemeDB.apply_remote_pull_metadata` 单事务提交内容哈希、名称/大小、rel_path、顺序和唯一目录分组；不依赖 watcher 事后补元数据。仅写 v5 不等于完整 W4 的 v5-only 与跨版本验收已完成。
- **pull journal v2**：`.ohmymeme-pull-recovery.json` 记录 cache_root、阶段、文件/原位置备份和完整 metadata 期望；`metadata_committing` 恢复使用 `pull_metadata_matches` 对照，不以“basename 已存在”推断提交成功。当前只接受 journal v2，旧日志保留现场并拒绝自动恢复。远端仍为扁平布局，LAN v1 不变；旧客户端不保证能读取 v5，回滚需恢复备份而非只回退代码。
- **pull 取消边界**：下载异常时回收本次全部暂存文件；提交前可取消且不发布文件，开始替换后完成持久提交或按 journal 恢复，不能把取消请求等同于无变更。`tests/application/test_pull_commit_service.py` 覆盖下载中断清理与发布后取消。
- **后端专属配置**：连接字段、签名、寻址、协议差异与验证只在插件 schema/实现及 README 中维护，不在宿主或根指南复制字段表。

### 更新
- GitHub API 查询: `/releases/latest` → `/releases?per_page=5` 回退
- **仅检查稳定版**：`_parse_release` 跳过 prerelease 与含 `nightly` 的 tag（保证软件更新绝不指向非正式版）；`_parse_version` 跳过非数字段（如 `0.6.0-nightly`）
- **非阻塞检查**：`services/updates.py::check_latest_cached(force=False)` 是唯一入口——**`_ensure_check_started` 先查 `_check_running`（在跑则一律返回 `pending`，含 force 刷新未完成时，绝不命中旧 `_check_result`），再对非 force + 新鲜缓存（`_CHECK_TTL`=24h）直接返回**；无缓存/过期/force 触发单个后台 daemon 线程填缓存（`_check_lock` 保护），立即返回 pending，不阻塞启动。`reset_check_cache()` 推进 `_check_generation`，仅匹配代次的后台结果可回写。`presentation/desktop/window_manager.py` 的 `JsApi.check_update`/`SettingsApi.check_update` 及 `api/main_facade.py`/`settings_facade.py` 支持 `(debug, force)` 透传；`MainWindow.vue` 的启动/24h 检测与设置 `AboutGroup.vue` 首发 force、后续 pending 轮询非 force，避免完成后反复 force 永久 pending。不得退回启动期同步网络检查或取消缓存失效逻辑
- 镜像并发: `_urlopen_mirror` / `_urlretrieve_mirror` 用 `ThreadPoolExecutor` + `as_completed`
- 镜像列表: `github.dpik.top` → `gh.dpik.top` → `gh-proxy.org` → 自建镜像（仅用于版本查询）→ 直连 GitHub
- 下载进度: `start_download()` → 后台线程 → JS 每 500ms 轮询 `get_download_progress()`
- Linux 更新: `_pick_asset_url` 选取 `.AppImage` 资产；`run_installer` Linux 分支 chmod +x 后直接 `Popen`（AppImage 是 ELF 非 shell 脚本），无 `/dev/fuse` 时追加 `--appimage-extract-and-run` 回退（`_needs_appimage_fallback`）；下载默认文件名走 `_default_asset_name()`（Linux 为 `OhMyMeme-v{version}-x86_64.AppImage`）
- macOS 更新: `_pick_asset_url` 按当前架构选取 `.dmg` 资产（arm64/x86_64）；`run_installer` 走 `_install_dmg_macos`（`hdiutil attach` → `ditto` 复制 `.app` 到 `/Applications` → 打开应用程序目录）；`_default_asset_name()` 为 `OhMyMeme-v{version}-{arch}.dmg`

### LAN 插件边界
- 完整 socket/发现、LAN v1 帧/加密、设备审批、命令、配置 wire 映射与 UI 归 [transport.lan](plugins/transport.lan/README.md)，不只迁出字节 I/O。公共图库导入/导出/描述和受控配置分享仍由 HostServices 消费，不向插件交持久图库路径。
- SDK2 的 `serve` 为可取消任务，审批经通用原生 `dialog@1`，秘密分享经 `settings.transfer@1` 当前作用域确认；不能恢复无 UI 自动批准或 LAN 专属 callback。
- 旧宿主 `services/lan`、专属 Bridge/UI/任务/字段均已移除。清单通过公共工作区文件回调传递，不能因 IPC 的 16MiB 限额降低原协议 64MiB 清单容量；入库后真实名称按 ID 查询。不据单元或假数据原型声称手机/真实 socket 已验收。

### 本地 HTTP 安全加固
- Bottle 只绑 `127.0.0.1` 随机端口；`before_request` 校验 `Host` 必须为本机回环（`_host_allowed`），POST 额外校验 `Origin` 同源且 `Sec-Fetch-Site` 非 `cross-site`，拒绝则 403（阻断 DNS rebinding / 跨站注入）
- **多线程服务器**：`bottle.run` 通过 `server_class=_ThreadedWSGIServer`（`ThreadingMixIn + WSGIServer`，`daemon_threads=True`）启用多线程——Bottle 默认 wsgiref 单线程串行处理，慢请求（`/api/contributors` 外网抓取、`/api/thumb` 现场生成缩略图）会阻塞其他路由投递，导致设置页 `settings-vue.js` 等静态资源排队、JS 监听未注册期间窗口可见但拖动/点击全部无效
- `/api/contributors` 结果带 1h TTL 缓存（模块级 `_CONTRIBUTORS_CACHE`，刷新在 `_CONTRIBUTORS_LOCK` 内单飞：**取锁后刷新时间并重查退避期**，等待中的并发请求不再重复抓取；刷新失败一律退避 60s 重试——有旧缓存回退旧缓存，无缓存冷启动失败返回 502，不再每个请求都反复触发 10s 慢抓取），设置页该图片加 `loading="lazy"`（位于默认隐藏的「关于」section，仅切换到该分组时才发起请求）；缩略图生成写盘为先写临时文件再 `os.replace` 原子替换（多线程下并发请求同一未缓存缩略图不再交错写产生永久损坏的缓存文件）
- `presentation/desktop/bottle_app.py` 的 `after_request` 加 `X-Content-Type-Options: nosniff` / `Referrer-Policy: no-referrer`；普通响应 `X-Frame-Options: DENY`，扩展 `/api/extensions/.../ui/...` 资产按专用路由允许 iframe 并设 CSP，`/api/` 路由 `Cache-Control: no-store`。
- 文件名安全：`_safe_serve_filename`（webui）与同步计划的文件名规则拒绝含 `/` `\`、以 `.` `/` `\` `~` `..` 开头的名字；`_find_meme_file` 入口校验，远端 manifest 和 pull 暂存定位再次防御
- 前端 XSS：两窗口共用 `frontend/shared/markdown.ts` 的 `esc()`/`renderMarkdown()`；通过现有 Bridge/Markdown 模块导出，动态文本默认使用 Vue 转义，仅转义后的更新说明允许 `v-html`
- **键盘无障碍（主窗口）**：全局 `:focus-visible` 焦点环（2px `var(--primary)`）；meme 卡/文件夹卡 `role="button" tabindex="0"` + Enter/Space 复制或打开分组（整理模式下卡片 Enter/Space 为勾选切换），标签栏 span 同理（`aria-pressed`）；标题栏图标按钮全部带 `aria-label`；弹窗焦点管理：`frontend/main/shared/bridge.ts` 的 `rememberFocus()`/`restoreFocus()`/`trapTabFocus()`（模块级 `_focusTarget` 记录打开前焦点、关闭归还、Tab 在弹窗内循环），InputDialog/TagEditor 打开聚焦输入框、ConfirmDialog 默认聚焦「取消」（危险操作需显式点「确定」）、CollectionBuilder 聚焦 `#cb-name`；`#meme-grid.sort-enabled .meme-card:focus-visible` 为 2px 实线焦点环
- **键盘无障碍（设置窗口）**：Naive 组件自带焦点样式，设置窗口布局与 `.nav-item.danger`/`.immediate-hint`/`.status-ok`/`.status-error` 等类在 `frontend/settings-vue/app/style.css`；`SettingsShell.vue` 处理全局按键（Esc 关闭设置窗口、弹窗打开时不触发；Ctrl+Enter 保存），弹窗与覆盖层焦点交由 Naive `NModal`；全局提示走 Naive `NMessage`（设置窗口 `store.ts` 的 `showToast` 由 `SettingsShell` 在 `NMessageProvider` 内注册的 `useMessage` 实例驱动；主窗口各组件直接 `useMessage`，`#toast` DOM 已移除）
- **设置窗口 UX**：表单控件改动经 `shared/store.ts` 的 `markDirty()` 置脏；`SettingsShell.vue` 在脏时关闭弹 Naive 确认「有未保存的更改」再关（取消/×/Esc 均触发），`save()`/`reset()` 成功后清脏；宿主真正立即生效的控件（如存储位置「应用更改」）带 `.immediate-hint`「立即生效」标注，插件动作的生效/重启说明归其 iframe；状态色收敛为 token `--success`/`--danger`，用 `.status-ok`/`.status-error` 类切换；复制处理等下拉走 Naive `NSelect`
- **关于页**：设置窗口左侧导航末项由 `frontend/settings-vue/features/about/AboutGroup.vue` 渲染 logo、版本/检查更新、Naive `NModal` 下载进度/重试及贡献者卡片。头像不外部直连：`routes/contributors.py` 注册 `/api/contributors`，宿主抓 SVG 后替换固定白底 rect 并返回 image/svg+xml，窗口负责调用路由注册；`@error` 隐藏图片并显示「贡献者名单加载失败」。
- **色彩体系（H2）**：完全采用 Radix Colors（dark）原生色阶与档位语义（vendor 自 `@radix-ui/colors` 3.0.0、值未修改，单处维护于 `frontend/shared/tokens.ts`，运行时注入 `:root`）；CSS/组件直接使用原生变量（`--gray-*`/`--blue-*`/`--red-*`/`--blue-a3` 等），无自定义语义别名；文字 11/12 档、实心控件 9 档（hover 10）、选中底 5 档或 alpha 3 档、边框 6/7 档。已知取舍：Radix 原生实心 blue-9 配白字为 3.26:1，低于 WCAG AA 4.5（Radix 为 APCA 体系），如恢复 AA 需改用 blue-7/blue-8 档

### 环境检测
- WSL 检测: `/proc/version` 包含 "microsoft"
- WSL 时设置 `MESA_LOADER_DRIVER_OVERRIDE=llvmpipe`, `LIBGL_ALWAYS_SOFTWARE=1` 等软渲染环境变量

### 启动流程 (关键时序)
- **单实例互斥（防多开）**：`main()` 在 logging 配置后、`OhMyMemeApp()` 创建前调 `platform_util.acquire_single_instance()`——Windows 用 `CreateMutexW("OhMyMeme_SingleInstance")`（`GetLastError()==ERROR_ALREADY_EXISTS` 即已有实例，句柄存模块级 `_single_instance_handle` 防 GC，进程退出内核自动释放，崩溃安全），POSIX（Linux/macOS/WSL）对 `tempdir/ohmymeme-<uid>.lock` `fcntl.flock(LOCK_EX|LOCK_NB)`（fd 保持打开）；已有实例运行时 Windows 弹 MessageBoxW「OhMyMeme 已在运行」后 `sys.exit(0)`，其余平台仅日志退出；互斥机制自身异常一律返回 True 不阻塞正常启动。Bottle 端口随机分配不构成冲突防线，故必须显式互斥
- **源码运行自动编译前端**：`app/bootstrap.py` 启动时 `_ensure_vue_frontend()` 检查 `src/webui/dist/ohmymeme.js` 与 `src/webui/dist/settings-vue.js`，按缺失项分别跑 `vite build` 与 `vite build --config vite.settings.config.ts`（冻结运行跳过），失败仅告警不阻断启动；对应产物缺失时页面返回 503 构建提示
- **启动动画**：`MainWindow.vue` 挂载播放 `src/resources/OhMyMeme.mp4`；`presentation/desktop/window_manager.py` 注册 `/resources/<filepath:path>` 并持有 `RESOURCES_DIR`/`_STARTUP_BG_COLOR="#000000"`，保持路径校验及资源路由在兜底前注册。冻结资源目标为 `ohmymeme/resources`。遮罩 6s 兜底或视频 ended 消失，保留 0.4s 淡出；快捷键/托盘只切显隐不重播。`show_startup_animation` 默认开并由 init/settings/reset 透传：开启时 loadInitData 后立即挂视频并并行后台工作；关闭时 dismiss 后延迟 300ms。纯黑背景经 startup_bg_color 应用至遮罩及 html/body，不增加运行时 ffmpeg 采样；点击遮罩或系统减少动态效果可跳过，后者走 300ms 降级路径
- Vue `MainWindow.vue` 挂载后:
  1. 立即: `loadInitData()` → `get_init_data()` 加载数据库数据 → 秒开
  2. `checkUpdateAndPrompt()` 立即执行（与 rescan/同步并行）
  3. **动画开启**：播放期间 `rescan_cache()` → 重取扩展资格与精确同步连接 → 仅所选 object-store 服务 can_use 时 `run_auto_sync()` → 刷新搜索/标签/分组；**动画关闭**：延迟 300ms 后同序。同步不可用不阻止本地重扫；query 失败不能放行 auto_sync。桥接偶发失败保留成功数据并有限重试，init 校验结构/重试后才提示，重扫/同步失败写后端日志
  4. `setInterval` 每 24h 再跑一次更新检测
- **300ms 延时不可移除** — 给 Bottle + pywebview 桥接稳定时间
- **必须先 rescan_cache 再 run_auto_sync** — 确保本地文件与 DB 一致后再对比远端，否则同步产生错误 diff
- **check_update 必须静默** — GitHub API 失败不阻塞启动

### 缓存扫描 (rescan_cache)
- 递归遍历 `cache_dir`（跳过 `thumbnails` 与不安全目录），对每个图片文件:
  1. 按 `(rel_path, filename)` 查 DB (`has_meme_filename`) 跳过已存在
  2. SHA-256 哈希（64KB 分块）
  3. 按哈希查 DB (`get_by_hash`) 跳过重复内容
- **双重去重** — `(rel_path, filename)` 去重防止每次启动重复注册（同目录同名才算重复，不同分组下同名文件互不顶掉），哈希去重防止同图不同名重复。扫描负责登记新文件（含 `rel_path`）；`rescan_cache` 在扫描后追加「收敛旧多对多 → 重建目录派生分组」
- `_do_import`（拖入/导入对话框）同样有哈希去重，且文件重命名为 `{hash[:16]}{ext}`
- **导入去重的当前证据**：`core/imports.py::ImageImportService` 通过共享 `_IMPORT_LOCK`、哈希查询、原子文件仓储和导入 journal 协调写入；`tests/application/test_import_service.py` 有并发同图单条记录用例。DB 仍保留 `perceptual_hash` 列/访问方法，但当前源码没有旧文档所述 `_perceptual_hash`、相似候选回填与 `SimilarImportDialog` 完整交互接线，不把历史 pHash 功能或已不存在的测试文件当作现行保证
- **导入限制**：最长边 2560px / 20MiB 的公共图库准入不能因插件迁移绕过；本地导入、扫描、同步接收和扩展 `library.import@1` 最终仍经宿主校验/去重。插件可以有更窄的来源格式策略，但不替代 sink 校验；跳过超限文件并返回计数/原因。
- **文件夹导入**：`window_manager.py::JsApi.import_folder` 选择目录、递归收集图片后调用 `_do_import`，`make_collection` 时通过 `LibraryService.add_imported_to_collection` 加入同名分组；当前不是旧文档中的 `start_import_job`/`ImportProgressOverlay` 后台进度与取消实现，不能从已移除的名字推断功能。`_do_import` 由 `app/legacy_imports.py::import_paths` 适配到 Container 的导入服务
- **插件分组与导出的证据边界**：来源产物经公共 sink 入库，是否分组/导出以实际请求与消费方为准，不能从品牌名或历史向导推断。文件夹导入可选同名建组不等于所有扩展自动按渠道建组；插件的库内导入与外部导出职责见包内 README。

### 本地备份与恢复 (`app/backup.py`)
- **定位**: 仅 PC 间整库迁移（导出 ZIP → 拷贝 → 恢复），手动触发，不做增量/自动清理/加密包；不碰手机 LAN 端
- **备份** (`create_backup`): 打包 cache_dir 全部原图（跳过 thumbnails，文件名即 hash 前缀跨机稳定）+ memes.db（`MemeDB.backup_to`，sqlite backup API 保证 WAL 一致快照）+ meme-index.json + backup.json 清单（app 版本/导出时间/文件数）；ZIP_STORED 不压缩（图片已是压缩格式）；先写 .tmp 再 os.replace 原子落盘。同名守卫按相对路径去重（目录化后相对路径才是唯一身份，重复视为防御性异常）。包结构：`db/memes.db`、`files/<rel_path>/<filename>`（POSIX 相对路径，保留分组目录结构；根目录文件为 `files/<filename>`）、`meme-index.json`、`backup.json`
- **恢复** (`restore_backup`): 仅允许空库（`has_any_data()`——memes/collections/tags/favorites 任一有数据即非空，含 stego 载体行与空分组；SettingsApi 前置校验，落库前 `restore_from` 锁内复查）；恢复 worker 全程持有 `_IMPORT_LOCK`（与 `_do_import`/同步 pull 同锁），恢复期间导入请求阻塞等待；`create_backup` 与 `apply_storage_dir` 均校验备份目录与 cache_dir 不得相同/互为嵌套（防备份递归自包含）；ZIP 安全限制（成员数 ≤100k 且不得重名、单成员解压 ≤64MB、总解压 ≤20GB、仅 STORED/DEFLATED）；解包到 `data_dir` 下临时 staging，成员名逐段安全校验（`is_safe_dir`+`is_safe_filename`，防路径穿越；旧扁平包 `files/x.png` 的相对目录视为根）+ 文件数与 backup.json 核对（防不完整包）→ **候选库先在隔离连接上 `MemeDB.prepare_restore_source`（integrity_check + 必需表存在性 + `_migrate` 预迁移），通过后才移动缓存文件**（按相对路径落盘并逐级建目录，新建目录失败回滚；记录本次新增文件与目录，`restore_from` 失败即删文件并回收空目录；同名覆盖文件内容一致无需还原）→ `MemeDB.restore_from` 经 backup API 原子替换库内容 + `_migrate` 补齐旧版本缺失列 + 重设 WAL → `build_manifest()`；staging 任一步失败自动清理，不留半成品
- **备份目录**: config `backup_dir`（空=默认 data_dir/backups），设置页选择立即生效（校验可创建/可写）
- **SettingsApi**: `backup_get_info`/`backup_pick_dir`/`backup_create`/`backup_delete`（文件名白名单校验防穿越）/`backup_pick_zip`/`backup_restore`/`backup_progress`；任务经 `OperationCoordinator` 执行（`TaskKind.BACKUP_CREATE/BACKUP_RESTORE`，与 `library` 组互斥），前端 300ms 轮询进度；worker 失败只回传稳定 `error_code`（`invalid_package`/`io_error`/`operation_failed`/`cancelled`）与通用文案，原始异常写日志，恢复成功后自动 build_manifest
- **设置页 UI**: 独立「备份与恢复」导航分组（日志与关于之间）：备份目录选择、立即备份、备份列表（文件名/大小/删除，删除走 showConfirm 危险确认）、从 ZIP 恢复（pick_zip → showConfirm → 恢复）；`backup-progress-overlay` 进度弹窗（运行中不可关闭，完成后"关闭"按钮 + Esc）；列入 _SETTINGS_OVERLAY_IDS 做 Tab 焦点陷阱
- **测试**: TestBackup 覆盖创建/列表/删除（thumbnails 排除、路径穿越拒绝）、恢复元数据保真（tags/收藏/分组）、孤儿保留与同名覆盖、非空库拒绝（零落盘 + staging 清理）、非法包/非 ZIP（BadZipFile 由 worker 转 `invalid_package`）/文件数不符、子目录相对路径往返（落盘结构 + DB `rel_path`）、旧扁平包（`files/x.png`）按根兼容恢复；`tests/application/test_backup_service.py` 覆盖 Container 接线后的往返、备份目录持久化与错误码

### 剪贴板 (GIF/WebP 直接传送)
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
- **GIF 隐写（复制模式 3 + 导入自动解码）** — ①复制输出：`copy_resize_mode=3` 时 `_make_stego_gif` **懒加载** `gif_stego.make_stego_gif` 生成携带无损原图的隐写 GIF（与原图同分辨率）再复制，失败原样复制原图；缓存 `ohmm_stego_<md5>_v1.gif`（不删除，CF_HDROP 需存在）。②导入含 `STG3` 的 GIF 时**无论模式与否**都会自动解码，且**只入库还原的原图**（`_try_decode_stego` 解码到临时文件 → 原图正常入库，`from_stego=1`，载体 GIF 不入库、不进缓存目录）。③隐写缓存：复制原图时通过临时缓存 `ohmm_stego_<md5>_v1.gif` 复用（命中即校验，不再重新编码）；`memes.stego_of_hash` 字段与 `get_by_stego_of` 保留用于兼容旧库中已入库的载体行。④前端展示：隐写载体在查询层隐藏（`search`/`count`/`get_recent` 统一加 `stego_of_hash IS NULL` 过滤，仅对旧库残留载体行生效），网格只显示还原后的原图；原图行 `from_stego=1`（`memes.from_stego` 列），卡片正常渲染图像并叠加琥珀色「隐写导入」徽标。⑤本地生成（复制路径）的隐写文件不写入 DB/不同步。`ohmymeme.core.gif_stego` 支持 `encode`/`decode`/`make_stego_gif`/CLI，`quiet=True` 供应用调用

### 加密降级 (`core/crypto.py`)
- 优先 `cryptography.fernet.Fernet` (AES-128-CBC + HMAC)
- 降级: `hashlib.pbkdf2_hmac` 派生密钥 + XOR + base64（防意外泄露，不防专业破解）
- **不能移除 XOR 降级** — 无 `cryptography` 时系统崩溃

### Sync pull 集合合并
- `_apply_remote_collections` 是兼容/LAN 的并集辅助入口；生产 `_pull_with_commit` 改由 `MemeDB.apply_remote_pull_metadata` 单事务更新本次表情的目录/排序和唯一归属，无关本地表情与分组保留，不再把两条路径混称为同一个提交实现
- 远端 manifest 中的 `collections` 用文件名关联（非 ID），跨设备稳定；每个表情带 `dir`，pull 落盘以此为准，旧 v2/v3 必须先经离线迁移工具转换
- `_apply_remote_order` 按远端 manifest 的 `memes` 顺序重排本地 `sort_order`（`reorder_memes`），确保 pull 后本地显示顺序与云端一致，再次 push 不致覆盖云端排序

### 排序同步闭环
- 排序相关的 `reorder_memes`/`reorder_collections`/`reorder_collection_members` 经 LibraryService 更新 DB 后即调 `build_manifest()`，本地 `meme-index.json` 保持最新。`reorder_memes` 与 `reorder_collection_members` 支持部分 id 置换：保留有效 id 集合在当前全序中的位置集合，按请求顺序回填，并在锁内单事务将整个作用域编号为 `0..N-1`；全局作用于全部 memes，分组仅作用于该分组直接成员。空列表或全部无效 id 不修改数据，重复 id 保留首次出现，更新时间不变；全量有效列表保持原行为。`reorder_collections` 不采用此置换语义。
- push：末尾 `build_manifest()` 按 DB 当前 `sort_order` 重建并上传，云端 manifest 顺序反映本地排序（写 v5，每个表情带 `dir`，同 `filename` 按最深 `rel_path` 只声明一次）
- pull：`_apply_remote_order` 按云端 manifest 顺序回写本地 `sort_order`，实现双向闭环

### Manifest
- `Container` 用实例 `_manifest_lock`（RLock）序列化 build/写入回调；`core.manifest.build(db, assets)` 显式依赖必须成对给出，只有全缺省旧入口才使用全局 getter。写入使用目标目录独占临时文件 + fsync + replace，失败只清本次临时文件；格式实现只在 `core/manifest_format.py`
- `build()` 递归遍历嵌套分组树，空手工分组自动 `delete_collection`；`derived=1` 的空派生分组豁免保留（用户目录不因空而被删）
- 空派生叶子仅豁免 DB 删除，仍跳过 manifest 序列化；本地迁移保留空目录不代表远端同步支持空目录
- manifest 当前写 `version: 5`：每个表情带 `dir`（POSIX 相对路径，根 `""`）和唯一 `sort_order`，同 `filename` 只声明一次（最深 `rel_path`、并列取最小 id）；`parse_data` 当前读 4/5，v5 缺 `dir` 拒绝，未知字段宽容
- 远端 manifest 中的 `collections` 以嵌套格式存储（`name`/`filenames`/`children`）；v2/v3 不在运行期自动转换，非法 `dir` 报 `unsafe_dir` 拒绝整份 manifest。旧客户端不能保证读 v5，不据格式代码声称发布验收完成

### 自定义排序
- `memes.sort_order` 字段存储全局展示顺序；前端可拖拽排序在全部/未分类视图走全局 `sort_order`，正 ID 分组（含子分组）内成员顺序存 `meme_collections.sort_order`（与 `canReorder()` 资格一致：未搜索、未按标签筛选）
- **分页与虚拟化**：后端 `offset`/`limit` 与初始化 200 条保持不变（`frontend/main/features/memes/useMemes.ts`）；`useMemes` 使用每页 200 项、常规最多 2000 项的连续已加载槽位区间 `[lo,hi)`，`slots` 长度为 `total`，区间外为 `undefined`。相邻滚动按页扩展并向视口反方向裁剪，远跳直接接管目标附近窗口；过期响应按查询/窗口代次丢弃，失败保留成功缓存并有限退避重试。MainWindow 使用 `virtua/vue` 的行级 `Virtualizer`，`#grid-wrap` 为唯一滚动容器并关闭 `overflow-anchor`，`#meme-grid` 外层保留；folder-grid 不虚拟化并纳入 `startMargin`，未加载槽位为同尺寸静态骨架。footer 显示共 N 项及加载/失败状态，保留 `aria-live="polite"`；失败按钮经 `retryRange` 在当前查询代次重放分页、首屏、初始化或计数失败，不清选择、不额外 search。`#grid-wrap` 的 `scrollTop` 超过两倍 `clientHeight` 时显示可键盘聚焦的回顶按钮：使用 `VirtualizerHandle.scrollTo(0)` 包含 folder 头块，handle 暂缺或滚动调用异常时仅归零仍挂载的滚动容器；框选/排序 armed/active 与保存期间禁用重试与回顶，按钮避开底部整理工具栏且不参与虚拟布局；无 `.grid-spacer`/顺序追加分支。尺寸硬约束：表情卡等宽等高，列数由 `ResizeObserver` 按容器宽/最小卡宽 112px/间隙 10px 推导并以未变换布局尺寸校准，行距 = 卡高 + 10px；更改卡片/名字/图片尺寸须同步检查虚拟化与槽位数学。
- **模型驱动**：`slots` 与连续 `loadedSlice` 为唯一数据真源；整理拖拽使用全局槽位数学，只从已挂载真卡发起并落到已挂载真卡。边缘自动滚动按需扩展连续窗口，drop 提交扩展后完整窗口顺序给后端位置保持置换；不得把 DOM 局部索引写入 `slots`
- **整理缓存预算**：普通缓存预算 2000 项；活动拖拽扩展 pin 临时保护开始窗口与连续移动路径，可能超过预算；结束后恢复视口预算。不得声称自动滚动手势内缓存恒定 2000 项
- **Pointer Events + 指针捕获**：`pointerdown/pointermove/pointerup`，拖拽/框选激活（位移 >8px）时才 `setPointerCapture`（避免普通点击被捕获重定向）；无 `PointerEvent` 的旧 WebView 由框选回退 mouse 事件（`mousemove`/`mouseup` 挂 document，两套起手不会同时启动），拖拽引擎按窄 `PointerSample` 驱动；`pointercancel`/`blur` 取消并回滚模型 + 重渲染。活动整理拖拽在稳定 `#grid-wrap` 捕获指针，以独立预览保护离屏源卡；rAF 边缘滚动在指针静止时继续运行。相邻加载不取消，查询/布局/`total` 变化、远跳、ESC、blur/`pointercancel` 取消；保存中冻结事件与分页，旧回调不得覆盖新查询
- **网格感知插入点**：MainWindow 采集未变换卡宽/步距与滚动后的内容原点（`originY = wrapTop + clientTop + startMargin - scrollTop`），`frontend/main/features/sorting/gridInteraction.ts` 的纯函数 `gridSlotIndex(geometry,x,y,total)` 直接给出全局绝对槽位；越界、末行空列与非法几何一律 `null`，不做 DOM 卡数钳制（旧 `gridMetrics()`/clamp 已删除）
- **FLIP 让位动画**：写入预览前记录可见真卡的未变换槽位原点，`nextTick` 后仅对更新前后均可见的非拖动真卡做位移归零（`.drag-flip`）；活动拖拽期间动态 `move-class` 禁用行级 `TransitionGroup` 自身 move 动画，避免双 FLIP 叠加，终态回到普通卡 `scale(0.95)` 且不覆盖独立 `rotate`
- 落点持久化：正 ID 分组内调用 `reorder_collection_members(collection_id, id[])` 更新 `meme_collections.sort_order`，全部/未分类走 `reorder_memes(id[])` 维护全局 `sort_order`；API 失败且原会话上下文仍有效时恢复基准顺序、toast 并按数据库重同步（旧代次只清会话，不 search、不 toast）
- `canReorder()`: 搜索或标签筛选时禁用；**全局开关（标题栏「整理」纯图标按钮，激活态蓝色底 + `aria-pressed`）关闭时禁用排序与框选**；仅正 ID 分组（含子分组）、全部（null）与未分类（-4）视图可排序，收藏夹/最近使用等特殊集合（-2/-3）不可排
- **标题栏动作布局**：标题栏可见按钮一律纯图标（整理开关、导入、⋯ 更多、关闭），含义靠 `title`/`aria-label` 与激活态；上传到远端/从远端下载/重新扫描/设置收进「⋯」菜单（菜单项为图标+文字，同步｜维护｜应用三类之间以分割线分隔）
- **整理模式（点选 + 拖拽换位 + 自研框选）**：标题栏单一开关 `sortEnabled`（`toggleSort` 用 `drag.enable()/drag.disable()`，关闭时清空选择）。开启后：单击/回车=勾选切换（`onCardClick` 接管，已激活手势抑制随后 click，避免拖拽换位/框选抬起后的 click 误勾选）、空白拖拽为自研可见区框选（仅命中当前挂载且已加载真卡；以起手选择快照 XOR 命中集合，框内重复项反选，框外/离屏选择保留，空白点击不清空，不使用修饰键；框选滚动即取消，不做跨视口连续框选）、卡片拖拽 >8px=换位（仅 `canReorder()` 视图：正 ID 分组/全部/未分类且未搜索/未按标签筛选；其余视图退化为纯点选）、点击不复制、不显示快捷收藏、禁用原生文件拖拽；底部悬浮工具栏 `#organize-bar`（`role="toolbar"`，absolute 吸附网格区底部居中、不参与布局）：已选 N 项 / 全选（按当前查询全量取 id，不受已加载范围限制）/ 取消选择 / 批量删除 /（可排时）「拖动卡片调整顺序」提示 / 退出整理，活动手势期间三者以 `interactionBusy` 禁用；ESC 顺序：阻塞确认弹窗 → 右键菜单 → 取消活动框选/排序手势（第一次不退出整理）→ 退出整理 → 隐藏窗口；`handleCopy`/`onCardPointerDown`/`onDocPointerMove` 均以 `sortEnabled` 守卫。点选/全选/批量删除按 id Set 工作，不因页淘汰取消选择。注：批量加入分组/打标签/移动到分组当前无前端入口（后端亦无 `batch_*` 接口），如需恢复属独立功能
- **整理模式视觉反馈**：MainWindow 按 `canReorder()` 绑定 `#meme-grid` 的 `sort-enabled`；启用时仅普通 meme 卡（排除 `.folder-card` 和 `.dragging`）最终显示 `scale(0.95)`、3px `var(--gray-7)` 描边及 3px 偏移。稳定卡使用独立 `rotate` 属性作轻微快速晃动，且必须排除 `.drag-active`、`.sort-enter`、`.folder-card` 和 `.dragging`；`prefers-reduced-motion: reduce` 时禁用晃动。不得用 `transform` 实现晃动，避免覆盖拖拽和 FLIP 的变换。独立拖动预览使用最终 `translate(...) scale(0.90)`，真实槽位保持等尺寸占位；FLIP 只作用可见真卡。整理模式选中态：`#meme-grid.select-enabled .meme-card.selected` 为 `2px solid var(--blue-9)` outline（`select-enabled` 随整理模式开启；`sort-enabled` 的可拖视觉规则独立并存）。开启工具栏整理开关时沿用现有入场反馈，只有明确关闭该开关才保留当前卡片播放退场动画。搜索、标签、分组或虚拟分组导致的资格变化均按普通刷新处理，不播放退场动画；文件夹卡不显示排序反馈
- **拖拽到外部应用**：关闭整理模式后 meme 卡**不用 HTML5 拖拽**（WebView2 http 源的 `text/uri-list`/`DownloadURL` 不生成 CF_HDROP，QQ/微信会报"图片拖拽失败"或资源管理器无反应）；改用 **WinForms 原生文件拖拽**（`native_drag.py`）：`pointerdown` 记录起点 → `pointermove` 位移 >8px 时 `JsApi.start_native_drag(id)` → 后端用 `webview.windows[0].native`（主 Form）`Invoke` 在 UI 线程执行 `DoDragDrop`（`DataObject` + `DataFormats.FileDrop` → CF_HDROP）→ 拖到 QQ/微信/桌面是真实本地文件；`DoDragDrop` 返回 `DragDropEffects.None`（拖回取消）时 `start_native_drag` 返回 False，不触发 `schedule_hide`；`native_drag.py` 懒加载 pythonnet/WinForms，非 Windows 或无 .NET 时返回 False，JS 端 toast 提示；**原生拖拽进行中回拖到窗口**用全局 `nativeDragActive` 标志抑制 drop 导入处理器（dragenter/dragover/dragleave/drop 均忽略，视为取消，不弹导入浮层）；`nativeDragActive` 在 `pointermove` 位移 >8px 触发原生拖拽**前**置 true，`start_native_drag` Promise `.then/.catch` 中重置，拖拽期间（后端 `DoDragDrop` 阻塞 UI 线程）保持 true，确保拖回窗口不会误触发导入
- 排序拖拽与原生拖拽共用 `onCardPointerDown`/`onDocPointerMove` pointer 事件：`onCardPointerDown` 按 `sortEnabled && canReorder()` 决定走 `drag.onPointerDown`（排序）还是记录 `nativeDragStart`（原生拖拽），`onDocPointerMove` 按 `drag.dragState.memeId` 是否存在分支，`onDocPointerUp`/`onDocPointerCancel` 对原生拖拽仅清 `nativeDragStart` 跳过排序回滚
- `search()` 带 `collection_id` 时按成员 `sort_order ASC, m.updated_at DESC, m.id ASC` 排序（子查询取该 meme 在目标分组内的 sort_order）；成员排序值并列时先按更新时间倒序，再按 id 升序。
- 拖拽后通过 `ignoreClick` 抑制误触发的 `click`（防止误复制），下一次 `pointerdown` 时重置

### 多级分组（手工 1 层 / 目录派生按磁盘深度）
- `collections.parent_id` 自引用实现嵌套；**手工创建仍限 1 层子分组**，**目录派生分组按磁盘目录深度镜像（允许多层）**
- `create_subcollection(name, parent_id)` 自动检查深度（`get_collection_depth`），超出 2 层拒绝（仅约束手工创建，不约束派生分组）
- 分组名必须能直接作为合法单段目录名（`is_valid_group_name`：非空、无 `/`、≠`thumbnails`、`is_safe_dir` 通过），否则拒绝
- **加入分组 = 物理移动**：`FolderMover.move_meme` 用 `os.replace` 把文件移动到分组目录；目标已存在同名文件时用内容哈希的更长前缀（24/32/全量，仍冲突则追加 `-N`）生成唯一名并同步 DB `filename`；先移动后写 DB，DB 写入失败把文件移回（回滚）。「从分组移出」= 移回根目录（`rel_path=""`），同样移动 + 回滚
- **创建/编辑分组**：`create_collection`/`set_collection_members` 先建目录再逐文件移入（名单内移入、名单外原成员移回根目录），任一失败回滚本次全部移动并清理本次新建的空目录
- **删除分组**：直接成员移回父目录后删除空目录；目录含子目录或非空（`rmdir` 失败）则拒绝并回滚
- **改名分组**：目录原子改名（`rename_dir`）后改分组名并批量更新子树 `rel_path` 前缀（`update_rel_path_prefix`）；目标目录已存在则拒绝，任一步失败回滚。应用内改名即目录改名，两者同步
- **磁盘侧改名/删除由重建器对齐**：新建目录建新组、消失目录的旧组清空保留（不删除分组）；组身份跟随（重命名检测）为后续增强
- **旧多对多一次性收敛**：`converge_memberships` 对旧库中同一表情的多条分组关系按「最早加入」（最小 rowid）保留唯一归属并移动文件，其余关系丢弃（重扫/监控触发重建时执行）
- **分组名自然排序回退**：`MemeDB.get_collections`/`get_child_collections` 仅按 `sort_order ASC` 查询后用 Python `_name_sort_key` 稳定排序——`sort_order` 相同（未拖拽）时数字段按整数（1,2,10 而非 1,10,2）、中文按拼音（`pypinyin` 惰性导入，缺失时退回原名小写码点序），替代原 SQL `ORDER BY name` 的二进制码点序
- 顶层分组在 `#colbar` 渲染为 tab，选中后展开子分组
- `#tagbar`/`#colbar` 横向溢出：细滚动条可见（`scrollbar-width: thin` + 5px webkit 样式），`initHScroll(barId)` 把滚轮竖向增量转成 `scrollLeft`（按 `deltaMode` 归一化），`DOMContentLoaded` 时对两个栏各绑定一次
- 分组内右键空白区域 → 新建子分组
- 右键表情包 → 加入分组 → 弹窗列出当前大分组下的子分组

### 目录分组（文件系统作为分组真源）
- **真源**：`cache_dir` 下的子目录即分组，文件的所在目录即归属分组；`memes.rel_path`（POSIX 相对路径，根 `""`）是唯一归属记录，目录派生分组以 `collections.derived=1` 标记。虚拟分组 -2/-3/-4 不落盘
- **解析入口**：`core/assets.py` 的 `is_safe_dir`（允许多层目录，段长 ≤64、总长 ≤255、拒绝非法字符/点开头绝对路径）、`AssetPaths.resolve/locate`；渲染侧保留「先直连、失败递归」兜底。目录信息只从 DB 取，不从 URL/请求参数取（`_safe_serve_filename`/`_safe_fname`/`_safe_remote_fname` 仍只接受 basename）
- **重建器** `app/folder_sync.py::FolderRebuilder`：扫描 `cache_dir` 目录树（跳过 `thumbnails`/符号链接/非法目录）→ 按 `name+parent` 对齐既有分组（缺则新建 `derived=1`；同名手工分组就地标记为派生）→ 目录层级按深度镜像（不 clamp 3 层）→ 成员 = 磁盘上直接位于该目录的文件（覆盖式；目录为空不删分组）→ `rel_path` 按磁盘实际位置自愈（外部搬家）→ 目录消失时清幽灵成员但保留分组。只读磁盘、只写 DB，幂等，容忍占用/重名（记账 `stale_skipped`）
- **监控** `app/folder_watch.py::FolderWatch` + `core/ports/fs_watch.py::FsWatcherPort` + `integrations/platform/fs_watch.py`（watchdog）：去抖 1.5s 合并事件、单工作线程串行执行、job 运行期事件在本轮结束后补跑一轮；watcher 不可用时按 60s 低频兜底重扫。`WebUI.start/stop` 接线，`rescan_cache`（启动/手动重扫）触发「扫描 → 收敛 → 重建」，**扫描新增数或重建变更任一非零即刷新前端**（同步/远程收到的文件即使落在根目录也会即时显示）
- **收敛** `app/folder_moves.py::converge_memberships`：旧多对多成员一次性按「最早加入」（最小 rowid）收敛为唯一归属并移动文件，其余关系丢弃
- **重名收敛** `app/folder_moves.py::converge_duplicate_names`：不同目录的重复 basename 保留最小 id 的行，其余在磁盘上追加内容哈希后缀改名并同步 DB（只改名不删除）；`FolderSyncService` 在每次重建前先收敛，重建器/manifest 不再按 filename 丢弃重名文件
- **安全边界**：只移动不删除用户文件（删除仅回收空目录，含子目录则拒绝）；所有目标路径经 `is_safe_dir`/`is_safe_filename` 校验并确认位于 `cache_dir` 内；`build_manifest()` 跳过空派生分组

### 主窗口 UI/UX
- **折叠侧边栏分组可辨识**：`CollectionTreeNode.vue` 在折叠态（`collapsed`）以 `.tree-avatar`（26px 圆角块，取分组名首 1-2 字符，`avatarText` computed）替代统一文件夹图标，active 行高亮；展开态保持原图标
- **功能发现性**：meme 卡左上 `.fav-btn` 心形快捷收藏（hover/active/focus-visible 显示，selectMode/sortEnabled 时隐藏，`@click.stop`+`@pointerdown.stop`，调 `JsApi.toggle_favorite` 并本地翻转 `meme.favorited` 后 `refreshCollections`）；侧边栏树行 hover 显示 `.tree-more`「⋯」按钮（展开态，`@click.stop` 发 folder-context 复用右键菜单）
- **空状态**：`#empty` 从 kaomoji 改为 SVG 插画（`.empty-svg`）+「导入表情包」按钮（`showImportMenu`）
- **搜索清除**：搜索框右侧 `.search-clear`「×」按钮（`v-if="state.searchQuery"`，点击 `clearSearch()` 清空并 `search()`），输入框 `padding-right:32px` 防文字被按钮遮挡
- **垂直空间压缩**：titlebar 38px、`#search-wrap` padding 6px 12px、`#search` padding 7px 12px、`#tagbar` padding 4px 12px + max-height 52px、`#breadcrumb` padding 2px 12px、`#grid-wrap` padding 10px、grid-foot padding 12px 0 6px
- **标题栏统一**：主/设置窗口关闭按钮均为 `×`；整理模式图标为上下箭头（非汉堡线）
- **右键菜单为 Naive `NDropdown`**：`ContextMenu.vue` 以 `trigger="manual"` + `:x/:y` 定位，菜单项映射为 `options`（子菜单用 `children`，危险项经 `render-label` 红字，禁用项 `disabled`，越界自动翻转）；打开期间拦截系统右键菜单，选择/点外/键盘关闭统一经 `update:show`/`onClickoutside` 回传 `ctx.hide()`
- **加入分组子菜单随菜单预加载**：表情右键「加入小分组」（正 ID 分组视图内）/文件夹右键「新建子分组」在打开菜单时经 `buildSubgroupItems()` 预取 `get_child_collections(activeCollection)`，作为 NDropdown 选项 `children`（「新建小分组」+ 当前分组子分组）；「添加分组」任意视图可用（走 CollectionBuilder）；`subgroup-*`/`__new-subgroup__` 动作分发不变
- **CollectionBuilder 分组下拉（Naive `NAutoComplete`）**：名称输入框聚焦即展开候选（`:get-show` = 聚焦且候选非空）；输入非空时首项为「名称」创建新分组（`render-label` 显示「创建新分组」提示），其余为顶层正 ID 分组；选择创建项走 `createNew`（保留已输入名称），选择已有分组走 `selectCollection`（加载成员并回填名称）；`selectedName` 与输入框显示值保持一致避免 watch 误判手动改名；`#cb-dropdown`/`.cb-dd-*` 自绘下拉已移除

### 未分类（虚拟分组）
- **`collection_id = -4`** 标识「未分类」虚拟分组：即**根目录文件**（`memes.rel_path = ''`，不在任何分组目录下），**不写入 DB/manifest，动态生成**
- `MemeDB.search()/count()` 的 `uncategorized_only` 参数（`meme_collections` 无记录，`NOT EXISTS`）判定，`search_memes` 中 `collection_id == -4` 路由到该参数，同时过滤隐写载体；目录模型下重建器已把目录归属写入成员关系，`NOT EXISTS` 与「不在任何分组目录」等价
- `get_init_data`/`get_collections` 按配置 `show_uncategorized`（默认开）决定是否追加 `-4` 条目（`get_collections` 中放于 `-2`/`-3` 之后）；设置页「分组显示 → 显示未分类分组」开关（`s-show-uncategorized`），保存到 `save_settings` 的 `show_uncategorized`
- 前端走通用集合渲染路径：计数为 0 时自动隐藏（`MainWindow.vue` 过滤 `count === 0` 的分组）；可拖拽排序（复用全局 `sort_order`，走 `reorder_memes` 持久化，`canReorder()` 对 -4 返回 true）；无特殊右键菜单
- 未分类集合内的删除/加入分组等操作经 `refreshCollections` 后计数自动刷新，全部归类后 `-4` 从标签栏消失

### 最近使用
- `recent_uses` 表：`meme_id` + `used_at`
- `copy_meme` 时自动 `record_use`（`INSERT OR REPLACE`）
- `get_init_data` 中 `collection_id = -3` 标识最近使用，`search_memes` 路由到 `get_recent()`
- 前端复制后自动刷新最近使用列表
- 右键「最近使用」分组 → 「清空最近使用」菜单项（`clear_recent` 清空全表）；右键列表内表情 → 「从最近使用中删除」（`remove_from_recent`）

### 来源插件维护
- 来源流程、账号格式、解密/下载/转换算法、昵称、工具与缓存策略，以及向导/错误码不在宿主指南重复维护；实现和有效回归以各 `plugins/source.*/README.md` 及包内 `tests` 为准，旧细节可从 Git 历史追溯。
- 修改专属行为只改相应插件及确有消费方的公共契约；不得恢复已删除的宿主来源代理、Wizard、专属 Bridge/helper/昵称/ADB callback。不得借旧测试 API 恢复 SDK1 StartThread/ImportRuntime 包装。
- 工具策略归插件，保持原策略的有效校验与取消排空；不要为了平台化凭空添加新的阻断性摘要门槛。显式声明缺少的资源/依赖，不暗用宿主 PATH 或 venv；依赖与工具的正式分发证明另记。
- 运行宿主的专属所有权才是零专属判据。公共剪贴板/原生拖拽中 QQ、微信等应用兼容说明不是插件专属算法，不得机械删掉 CF_HDROP 等必要兼容逻辑。

## 构建 & 测试
```bash
mise install python node npm --locked
mise run setup
mise run run
mise run check
mise exec -- python scripts/build.py  # 文档示例：不携 sidecar 时只提供基础图库
mise exec -- python scripts/build.py --worker-runtime "PATH_TO_LOCKED_RUNTIME"
```
- `mise run package-smoke -- --contract-only` 只校验 Windows x64、AppImage、deb、rpm、macOS arm64/x86_64 的构建/安装/启动/升级/回滚/卸载定义，不执行产物生命周期。
- 离线入口：`plugins/tools/build.py runtime --lock --artifact --sdk-root [--launcher-input] --out` 与 `payload --lock --wheelhouse --out [--payload-root]`；均需显式真实输入，不自动补系统库存。`package --plugin-root --payload-root --target --out` 校验并组装平台 ZIP。参数值及有效锁由构建输入提供，不伪造可复制的发布摘要；这些是开发接口说明，不授权本任务运行构建。
- `runtime_bundle.validate_runtime_bundle` 只做静态库存/锁/目标核对。独立解释器、stdlib、SDK 和原生扩展保留原布局；原生 launcher 仅有源码未编译，所有本轮库存/ZIP 报告保持 `release_verified: false`。Nuitka 携 runtime 只考虑已实现的 standalone 输入，onefile/macOS app 明确 fail-closed。
- **构建自动编译 Vue 前端**: `build.py` 的 `ensure_vue_frontend()` 在打包前检查 `src/webui/dist/ohmymeme.js` 与 `src/webui/dist/settings-vue.js`（被 gitignore，CI 全新检出缺失），缺失时自动 `npm ci`（有 lockfile，否则 `npm install`）→ 分别 `npx vite build` 与 `npx vite build --config vite.settings.config.ts`，失败则中止构建；构建机需 node/npm（GitHub Actions runner 预装），dist 已存在时直接跳过
- **Linux 打包（GTK）**: `--linux` 时 `build.py` 自动传 `--additional-hooks-dir scripts/hooks`（收集 WebKit2/Soup typelib）并 `--collect-all gi`，把 PyGObject/GTK 打进产物，脱离系统 python3-gi 运行；构建机需装 `python3-gi gir1.2-webkit2-4.1 libgirepository1.0-dev libgirepository-2.0-dev gobject-introspection` 并 `pip install PyGObject`（对应 `build.yml`/`nightly.yml` build-linux job）；**PyGObject ≥3.52 硬依赖 girepository-2.0**（Ubuntu 24.04 对应 `libgirepository-2.0-dev`），只装 1.0-dev 会在 meson 元数据阶段报 `Dependency 'girepository-2.0' is required but not found`；deb `Depends: python3-gi, gir1.2-webkit2-4.1 | gir1.2-webkit2-4.0`

**前端架构**：主窗口与设置窗口均为 Vue 3 + Naive UI（`ohmymeme/presentation/frontend/main/` 与 `frontend/settings-vue/`，共用 `frontend/shared/` 的 Naive 主题，分别由 `vite.config.ts`/`vite.settings.config.ts` 构建 IIFE 单文件到 `src/webui/dist/`），每个窗口独立 webview。修改对应窗口前端后需重新构建（`npm run build` 或对应配置）再运行。

`make` 命令仅供参考（`make run`/`make test`/`make lint`/`make format`/`make build`），macOS/Linux 下可能不可用，优先使用原生 Python 命令。

## CI (GitHub Actions)
- 宿主门禁不安装官方插件 editable；专属单元/fixture/QA extra 归包内，CI 动态枚举并为每包创建独立派生环境。ZIP 输入来自完整物化 payload，缺 staging 明确失败，不复用旧固定清单或工厂探针充当交付。`plugins-test` 默认只计划，显式 `--execute` 才安装并运行。
- **check.yml**: Ubuntu，统一运行 lint、类型、单元/契约/浏览器测试、前端构建和发布契约 smoke，push 和 PR 到任意分支均触发；不含插件任务
- **plugins.yml**: 插件侧独立工作流（inventory 矩阵 → 逐插件隔离 QA、`package-plugins` 与 `nightly-plugins` 打包），自行 checkout、装 Python/SDK 与插件依赖，走 `plugins/tools/build.py`
- **build.yml**: Windows + Linux + macOS 三平台，仅在 `check` 通过 main 分支后自动触发，也支持 `workflow_dispatch` 手动触发
  - `build-windows`: InnoSetup 安装包 `dist/OhMyMeme-*-setup.exe`
  - `build-linux`: AppImage/deb/rpm（`--linux`）
  - `build-macos`: `.app` + `.dmg`（`--macos`，PyInstaller `--windowed` + iconutil 生成 icns）；矩阵双架构 `arm64`（macos-latest）+ `x86_64`（macos-15-intel），产物 `OhMyMeme-v*-{arch}.dmg`
- **nightly.yml**: Windows + Linux + macOS 三平台每日定时（UTC 20:00）+ `workflow_dispatch`，从 `dev` 分支构建非正式版（`--nightly`，版本号为 `nightly`）并发布为 `nightly` prerelease；`ohmymeme.services.updates` 的 `_parse_release` 跳过 prerelease 与含 `nightly` 的 tag，**软件更新绝不会指向 nightly**
- 上传 `dist/OhMyMeme-*-setup.exe` / `dist/OhMyMeme-v*-x86_64.AppImage` 等作为 artifact
- SDK2 ZIP 枚举/离线输入接线已实现，但本轮未触发 CI。正式 build artifact 与 nightly prerelease 不是同一发布渠道，artifact 上传不是正式 Release 附件；真实冻结/安装/浏览器/设备验收未授权，不由 CI 定义、旧 smoke 或历史报告代替。

## 版本管理
- 版本号唯一来源: `src/ohmymeme/__init__.py` → `__version__ = "*.*.*"`
- `scripts/build.py` 用正则从该文件提取版本；`--version`/`--nightly` 会临时改写 `__init__.py` 构建，完成后恢复
