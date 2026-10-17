# OhMyMeme 项目结构

本文档是仓库目录和代码职责的快速地图。文件树中的标记含义如下：

- `[source]`：源码或运行时静态资源
- `[test]`：测试、协议样例或测试 fixture
- `[generated]`：由构建命令生成，不应手工维护
- `[legacy]`：保留用于兼容，但不是当前主要入口
- `[local]`：本地工具、缓存或 Agent 工作状态

本次按 2026-10-17 源码及 P4/P5 工作树静态核对，不代表真实 Frozen/GitHub/设备 LAN 已验收。三份插件计划的历史目标/测试记录不能替代当前代码证据；现行实施授权与阶段记录见 `AGENTS.md` 顶部及 `docs/plugin-decoupling-implementation.md`。

## 文件树

```text
OhMyMeme/
├── .github/                                      [source]
│   ├── PR-tg-import.md                            Telegram 导入相关 PR 说明
│   └── workflows/
│       ├── check.yml                              mise 质量门禁、lint、测试和前端构建
│       ├── build.yml                              Windows/Linux/macOS 正式版构建
│       └── nightly.yml                            dev 分支 Nightly 构建和发布
├── config/                                       [source]
│   ├── offsets.json                               微信辅助程序的版本偏移配置
│   └── plugin-manifest.json                       九个官方插件的 canonical 分发清单
├── plugins/                                      [source]
│   ├── source.qqnt/                               QQNT 官方源插件（源码与打包输入）
│   ├── source.telegram/                           Telegram 官方源插件（源码与打包输入）
│   ├── source.douyin/                             抖音官方源插件（源码与打包输入）
│   ├── source.wechat/                             微信官方源插件（源码与打包输入）
│   ├── sync.ftp/                                  FTP 官方同步插件（源码与打包输入）
│   ├── sync.s3/                                   S3 官方同步插件（源码与打包输入）
│   ├── sync.r2/                                   R2 官方同步插件（源码与打包输入）
│   ├── sync.webdav/                               WebDAV 官方同步插件（源码与打包输入）
│   └── transport.lan/                             局域网官方传输插件（源码与打包输入）
├── docs/                                         [source]
│   ├── plugin-decoupling-implementation.md        当前插件解耦阶段执行记录
│   ├── plugin-distribution-plan.md                历史按需分发方案及现行差异（GitHub / 本地 ZIP）
│   ├── plugin-platform-plan.md                    后续完整平台目标（SDK/清单 v2 等未全部实现）
│   ├── plugin-runtime-plan.md                     历史子进程方案/当时记录，顶部校正当前基线
│   ├── plugin-ui-injection-plan.md                插件 UI 注入点规划（声明式 + iframe，已实施）
│   ├── project-structure.md                       本项目结构地图
│   └── wechat_keyfinder_protocol.md               Python 与微信 C++ 辅助程序协议
├── fixtures/                                     [test]
│   └── plugin-parity/                             插件边界与 parity 离线 fixture
│       ├── frozen-staging/                         历史 staging，须按当前分发再生成，不是真实冻结验收
│       ├── inventory-invalid.json                  Todo1 inventory 失效样例
│       ├── settings-ui-baseline.html               历史设置窗口 HTML 基线（仅固定 SVG/文案与历史兼容证据，不参与生产或构建）
│       ├── docs-invalid/                           Todo16 固定文档失效样例
│       └── docs-conflicting-nonfeatures/           Todo16 矛盾非功能声明样例
├── resource/                                     [source]
│   └── picture.gif                                README 展示图片
├── scripts/                                      [source]
│   ├── build.py                                   PyInstaller、前端检查和安装包构建
│   ├── launcher.py                                PyInstaller 启动器
│   ├── merge-dev-to-main.bat                      Windows 分支合并辅助脚本
│   ├── package_lifecycle.py                       构建产物生命周期验证
│   ├── package_smoke.py                           打包布局和发布契约验证
│   ├── plugin_docs_check.py                        固定插件文档/入口/边界离线校验
│   ├── plugin_packaging.py                        九包元数据/ZIP 打包/开发安装与 source/frozen 验证
│   ├── build_notice_bundle.py                     历史 Todo14 许可生成/校验（依赖缺失 .omo 输入）
│   ├── plugin_license_matrix.py                   许可矩阵校验；现行分发范围/哈希待再生成
│   ├── hooks/                                    PyInstaller GTK 自定义 hook
│   │   ├── hook-gi.repository.Soup.py
│   │   └── hook-gi.repository.WebKit2.py
│   ├── installer/                                 平台安装包脚本
│   │   ├── windows.iss                            InnoSetup Windows 安装包模板
│   │   ├── linux/
│   │   │   └── build.sh                           AppImage、deb、rpm 构建
│   │   └── macos/
│   │       └── Info.plist                         macOS App Bundle 元数据
│   └── nuitka/
│       └── build.py                               备用 Nuitka 构建脚本
├── src/                                          [source]
│   ├── adb-help.txt                               ADB 使用说明
│   ├── ohmymeme/                                  唯一正式 Python 业务包
│   │   ├── __init__.py                            版本号和包元信息
│   │   ├── __main__.py                            python -m ohmymeme 入口
│   │   ├── plugin_worker.py                       独立插件 worker 启动入口
│   │   ├── app/                                   应用层和组合根
│   │   │   ├── __init__.py
│   │   │   ├── bootstrap.py                       启动流程、参数和生命周期
│   │   │   ├── catalog.py                         表情、标签、分组查询协调
│   │   │   ├── container.py                        应用对象组装和资源所有权
│   │   │   ├── folder_moves.py                     分组操作的文件/目录移动、唯一命名与回滚
│   │   │   ├── folder_sync.py                      目录重建器：对齐派生分组与 rel_path
│   │   │   ├── folder_watch.py                     文件系统事件去抖/串行/兜底协调器
│   │   │   ├── library.py                          图库写入、排序与物理目录移动编排
│   │   │   ├── backup.py                           本地备份/恢复应用服务
│   │   │   ├── legacy_imports.py                   宿主旧导入调用形状适配，不持有插件算法
│   │   │   ├── runtime_imports.py                  导入 RPC、宿主 sink、昵称和外部导出协调
│   │   │   ├── manifest_service.py                 兼容导出 core/manifest_format.py 的类型/解析器
│   │   │   ├── pull_commit_service.py              pull 文件替换、journal v2、提交期望与恢复
│   │   │   ├── operation_coordinator.py             任务准入、取消、资源排空与关闭
│   │   │   ├── remote_mutation_coordinator.py       持久写入 lease、互斥和修订协调
│   │   │   └── settings.py                         应用设置访问
│   │   ├── cli/                                   独立命令行入口
│   │   │   ├── __init__.py
│   │   │   └── douyin_dl.py                        抖音下载 CLI
│   │   ├── core/                                  核心领域和基础设施
│   │   │   ├── __init__.py
│   │   │   ├── assets.py                           共享资产路径、缓存根原位 rebind 与路径校验
│   │   │   ├── config.py                           JSON 配置、默认值和密钥字段
│   │   │   ├── crypto.py                           Fernet 及降级加密
│   │   │   ├── database.py                         SQLite 表、查询、标签、分组和排序
│   │   │   ├── domain/                             严格类型领域值、纯规则和稳定错误
│   │   │   ├── gif_stego.py                        GIF 隐写编码、解码和原图恢复
│   │   │   ├── imports.py                          图片校验、去重、导入事务
│   │   │   ├── manifest.py                         meme-index.json（v4，含 dir）生成、恢复和投影
│   │   │   ├── manifest_format.py                  唯一格式校验/不可变投影，读 2/3/4、写 4
│   │   │   ├── recovery.py                         存储切换 marker、原图/空目录迁移与恢复
│   │   │   ├── plugins/                            插件清单、契约、策略、注册和运行时边界
│   │   │   │   ├── registry.py                     PluginCatalog 无副作用状态及固定身份 registry
│   │   │   │   ├── import_runtime.py               插件共享导入运行时基础代码（宿主构建收集）
│   │   │   │   └── runtime/                        manager/channel/worker/进程树、安装事务、GitHub 与 UI 声明
│   │   │   └── ports/                              领域端口定义
│   │   │       └── fs_watch.py                     文件系统监听抽象端口（FsWatcherPort）
│   │   ├── integrations/                          平台和第三方软件适配
│   │   │   ├── __init__.py
│   │   │   ├── imports/                            外部表情包导入器
│   │   │   │   ├── __init__.py
│   │   │   │   ├── abogus.py                       兼容代理，算法位于 source.douyin 插件
│   │   │   │   ├── adb_qq.py                       手机 QQ ADB 导入
│   │   │   │   ├── douyin.py                       抖音插件兼容命名代理
│   │   │   │   ├── qqnt.py                         兼容接口与宿主昵称缓存，提取算法在插件
│   │   │   │   ├── telegram.py                     Telegram 插件兼容命名代理
│   │   │   │   └── wechat.py                       宿主 helper 缓存/哈希/offsets 策略与兼容 ABI
│   │   │   └── platform/                           操作系统能力适配
│   │   │       ├── __init__.py
│   │   │       ├── clipboard.py                    剪贴板和 GIF/WebP/PNG 复制
│   │   │       ├── fs_watch.py                     watchdog 文件系统监听适配器
│   │   │       ├── hotkey.py                       全局快捷键及降级方案
│   │   │       ├── native_drag.py                  Windows 原生文件拖拽
│   │   │       ├── system.py                       开机自启和系统路径操作
│   │   │       └── tray.py                         系统托盘
│   │   ├── presentation/                           表现层和 WebView 桥接
│   │   │   ├── __init__.py
│   │   │   ├── desktop/                            pywebview、Bottle 和桌面 API
│   │   │   │   ├── __init__.py
│   │   │   │   ├── bottle_app.py                   localhost 响应/请求钩子与应用创建适配
│   │   │   │   ├── import_workers.py                兼容导出 app/legacy_imports 的宿主适配
│   │   │   │   ├── media.py                         图片和缩略图服务
│   │   │   │   ├── security.py                      Host、Origin 和安全响应头校验
│   │   │   │   ├── window_manager.py                窗口生命周期与装配；兼容重导出旧 API 名称
│   │   │   │   ├── api/                             对外桥接 API
│   │   │   │   │   ├── __init__.py
│   │   │   │   │   ├── legacy.py                    实际 Bridge 执行体，不回指窗口模块
│   │   │   │   │   ├── shared.py                    共享日志缓冲、原生适配和辅助能力
│   │   │   │   │   ├── facade_base.py               公共契约验证与插件资格门控
│   │   │   │   │   ├── main_facade.py               主窗口固定 Bridge 表面
│   │   │   │   │   ├── settings_facade.py           设置窗口固定 Bridge 表面
│   │   │   │   │   ├── facades.py                   兼容导出两窗口 façade
│   │   │   │   │   ├── pywebview_adapter.py         显式原生窗口/对话框边界
│   │   │   │   │   ├── lan.py                       LAN API
│   │   │   │   │   ├── memes.py                     表情、标签、收藏和分组 API
│   │   │   │   │   ├── settings.py                  设置窗口 API
│   │   │   │   │   ├── plugin_dispatch.py           固定导入动作校验/运行时分派
│   │   │   │   │   ├── ui_contributions.py          固定九条宿主 UI 投影校验
│   │   │   │   │   └── sync.py                      同步 API
│   │   │   │   └── routes/                          Bottle HTTP 路由
│   │   │   │       ├── __init__.py
│   │   │   │       ├── contributors.py              贡献者 SVG 路由和固定白底转换辅助
│   │   │   │       ├── media.py                     图片、缩略图和资源路由
│   │   │   │       ├── pages.py                     HTML 入口与静态文件兜底路由
│   │   │   │       ├── plugins.py                   实际注册插件目录/安装/重载/GitHub/UI 等 HTTP 路由
│   │   │   │       └── upload.py                    上传和导入路由
│   │   │   └── frontend/                            前端源码
│   │   │       ├── shared/                          两窗口共用主题/token/文本工具及插件状态实现
│   │   │       │   ├── tokens.ts                    Radix Colors 原生色阶与 CSS 变量注入
│   │   │       │   ├── naive-theme.ts               Naive UI 深色主题覆写（读取 tokens.ts）
│   │   │       │   ├── theme.css                    两窗口共用非颜色变量（圆角/阴影/过渡）
│   │   │       │   ├── plugin-state.ts              各窗口状态实例、can_use 门控、错误重试与事件/聚焦刷新
│   │   │       │   └── markdown.ts                  转义与受控 Markdown 渲染
│   │   │       ├── main/                            Vue 3 + Naive UI 主窗口
│   │   │       │   ├── app/
│   │   │       │   │   ├── App.vue                  NConfigProvider/provider 壳
│   │   │       │   │   ├── MainWindow.vue           主窗口布局、虚拟网格与重试/回顶接线、启动动画与生命周期
│   │   │       │   │   ├── main.ts                  Vite 入口
│   │   │       │   │   └── style.css                主窗口样式（引入 shared/theme.css）
│   │   │       │   ├── features/                    按功能拆分的 Vue 模块
│   │   │       │   │   ├── collections/              分组树和分组编辑
│   │   │       │   │   │   ├── CollectionBuilder.vue
│   │   │       │   │   │   ├── CollectionTreeNode.vue
│   │   │       │   │   │   └── useCollectionBuilder.ts
│   │   │       │   │   ├── dialogs/                  右键菜单和通用弹窗
│   │   │       │   │   │   ├── ConfirmDialog.vue
│   │   │       │   │   │   ├── ContextMenu.vue
│   │   │       │   │   │   ├── InputDialog.vue
│   │   │       │   │   │   └── useContextMenu.ts
│   │   │       │   │   ├── imports/                  导入菜单
│   │   │       │   │   │   └── ImportMenu.vue
│   │   │       │   │   ├── lan/                      LAN 设备确认
│   │   │       │   │   │   └── showLanDeviceConfirm.ts
│   │   │       │   │   ├── memes/                    表情数据和分页
│   │   │       │   │   │   ├── Pager.vue
│   │   │       │   │   │   └── useMemes.ts
│   │   │       │   │   ├── sorting/                  整理模式
│   │   │       │   │   │   ├── gridInteraction.ts    框选矩形/槽位换算/速度曲线/落点顺序纯函数
│   │   │       │   │   │   └── useDragSort.ts        整理拖拽引擎（全局槽位/自动滚动/持久化门禁）
│   │   │       │   │   ├── sync/                     同步进度
│   │   │       │   │   │   └── SyncOverlay.vue
│   │   │       │   │   ├── tags/                     标签编辑
│   │   │       │   │   │   └── TagEditor.vue
│   │   │       │   │   └── updates/                  更新弹窗
│   │   │       │   │       └── UpdateDialog.vue
│   │   │       │   └── shared/                       主窗口桥接与类型
│   │   │       │       ├── bridge.ts                 唯一 pywebview bridge、转义/焦点工具
│   │   │       │       ├── types.ts                  前端领域类型
│   │   │       │       └── generated/
│   │   │       │           └── bridge.ts             [generated] Bridge DTO 类型
│   │   │       └── settings-vue/                     Vue 3 + Naive UI 设置窗口
│   │   │           ├── app/
│   │   │           │   ├── App.vue                   provider 壳与初始化/重试
│   │   │           │   ├── SettingsShell.vue         导航与分组装配
│   │   │           │   ├── main.ts                   Vite 入口
│   │   │           │   └── style.css                 设置窗口布局样式
│   │   │           ├── features/
│   │   │           │   ├── about/AboutGroup.vue
│   │   │           │   ├── backup/BackupGroup.vue
│   │   │           │   ├── base/BaseGroup.vue
│   │   │           │   ├── danger/DangerGroup.vue
│   │   │           │   ├── import/                   导入分组与各来源向导
│   │   │           │   │   ├── DouyinWizard.vue
│   │   │           │   │   ├── ImportGroup.vue
│   │   │           │   │   ├── QqntWizard.vue
│   │   │           │   │   ├── QqWizard.vue
│   │   │           │   │   ├── TelegramWizard.vue
│   │   │           │   │   └── WechatWizard.vue
│   │   │           │   ├── logs/LogsGroup.vue
│   │   │           │   ├── network/NetworkGroup.vue
│   │   │           │   └── plugins/PluginsGroup.vue
│   │   │           └── shared/
│   │   │               ├── bridge.ts                 设置窗口受控桥接与转义
│   │   │               ├── plugin-ui.ts              宿主 UI 投影校验
│   │   │               ├── store.ts                  设置状态、脏标记与保存
│   │   │               └── markdown.ts               导出两窗口共用的受控 Markdown 工具
│   │   └── services/                                业务服务层
│   │       ├── __init__.py
│   │       ├── updates.py                           GitHub Release 更新服务
│   │       ├── lan/                                  局域网服务
│   │       │   ├── __init__.py
│   │       │   ├── commands.py                       LAN 命令处理
│   │       │   ├── protocol.py                       帧、握手和加密协议
│   │       │   └── server.py                         UDP/TCP 服务和设备确认
│   │       └── sync/                                 远程同步服务
│   │           ├── __init__.py
│   │           ├── backends.py                       后端 RPC 适配、宿主 staging 与会话清理
│   │           ├── planning.py                       远端 Manifest 应用计划
│   │           └── service.py                        push/pull、实例进度/锁、pull 提交与远端清理
│   ├── resources/                                   运行时资源
│   │   ├── OhMyMeme.mp4                             启动动画
│   │   ├── icon.ico                                 Windows 图标
│   │   ├── icon.png                                 通用图标
│   │   └── .gitkeep
│   ├── webui/                                       WebView 静态资源
│   │   ├── vue.html                                 主窗口入口（Vue）
│   │   ├── vue-settings.html                        设置窗口入口（Vue）
│   │   ├── import-frame.js                          插件详情页 iframe 协议 SDK 资产
│   │   ├── plugin-ui.json                           宿主固定插件 UI 投影
│   │   └── dist/                                    [generated] Vite 构建目录
│   │       ├── ohmymeme.js                          主窗口 IIFE 构建产物
│   │       └── settings-vue.js                      设置窗口 IIFE 构建产物
│   └── wechat_keyfinder/                            微信 C++ 辅助程序
│       ├── CMakeLists.txt                            CMake 构建配置
│       └── wechat_keyfinder.cpp                     进程内存密钥提取
├── tests/                                          [test]
│   ├── app/
│   │   └── test_container.py                        Container 对象图和生命周期
│   ├── application/
│   │   ├── test_backup_dirs.py                      备份子目录相对路径往返与旧扁平包兼容
│   │   ├── test_folder_moves.py                     分组文件/目录移动、唯一命名与回滚
│   │   ├── test_folder_sync.py                      目录重建器幂等、空派生豁免与 rel_path 自愈
│   │   ├── test_folder_watch.py                     目录监控去抖/串行/兜底
│   │   ├── test_import_service.py                   导入事务、去重和 Manifest 投影
│   │   ├── test_pull_metadata_commit.py             生产 pull 元数据单事务和 journal 提交判据
│   │   ├── test_storage_rebind.py                   共享资产路径切换与既有消费者跟随
│   │   └── test_manifest_v4.py                      manifest v4 dir 与 deepest 去重
│   ├── architecture/
│   │   └── test_package_boundaries.py               包依赖方向和旧入口约束
│   ├── core/
│   │   └── test_assets.py                            资源路径和缓存路径
│   ├── integration/
│   │   └── test_lan_server.py                        LAN 服务集成测试
│   ├── presentation/
│   │   └── test_desktop_bottle_security.py           Bottle 安全边界
│   ├── protocol/
│   │   └── test_lan_v1_protocol.py                   LAN v1 协议 oracle
│   ├── recovery/
│   │   └── test_storage_recovery.py                 存储迁移 marker 阶段与相对路径保真
│   ├── frontend/                                     Vitest 前端契约（jsdom）
│   │   ├── grid_interaction.test.ts                  gridInteraction 纯函数（框选/槽位/速度/落点顺序）
│   │   ├── main_window_virtual.test.ts               MainWindow 虚拟网格拖拽、框选与 footer 重试/回顶/手势禁用/卸载接线桩（mock 手动挂载区间）
│   │   ├── plugin_state.test.ts                      插件 can_use、失败关闭、刷新事件与原因文案
│   │   ├── plugin_ui.test.js                         插件入口、网络门控与管理页直接单测
│   │   └── meme_cache.test.ts                        useMemes 连续缓存模型（分页/裁剪/代次/pin）
│   ├── fixtures/
│   │   ├── grid_slot_probe.cjs                       全局槽位同源探针（读 gridInteraction.ts）
│   │   ├── lan-v1-oracle.json                        LAN v1 基准数据
│   │   └── task-17.bin                               二进制测试数据
│   ├── test_abogus.py                                ABogus、SM3、RC4
│   ├── test_adb_util.py                              ADB 路径、下载和取消
│   ├── test_core.py                                  Version/Config/Crypto/Database
│   ├── test_douyin_dl.py                             抖音下载 CLI
│   ├── test_lan.py                                   LAN 发现、握手、文件和配置
│   ├── test_package_smoke.py                         打包布局和发布契约
│   ├── test_plugin_catalog.py                        安装/配置意图/有效启用/依赖状态
│   ├── test_plugin_runtime_lifecycle.py              超时、取消和版本变更的进程/会话回收
│   ├── test_startup.py                               启动、窗口和前端静态契约
│   ├── test_sync.py                                  同步、Manifest 和失败恢复
│   ├── test_tg_stickers.py                           Telegram 解密、转换和去重
│   ├── test_updater.py                               更新缓存、下载和后台任务
│   └── test_webdav_backend.py                        WebDAV 后端
├── .git/                                            [local] Git 历史、索引和 GitButler 状态
├── .venv/                                           [local] Python 虚拟环境
├── node_modules/                                    [local] npm 依赖
├── .codegraph/                                      [local] 代码索引
├── .pytest_cache/                                   [local] pytest 缓存
├── .ruff_cache/                                     [local] Ruff 缓存
├── __pycache__/                                     [local] Python 字节码缓存
├── AGENTS.md                                       项目开发和 AI 工作规范
├── README.md                                       项目介绍和快速开始
├── HISTORY.md                                      版本历史
├── LICENSE                                         项目许可证
├── NOTICE                                          既有许可/署名索引（保留，现行范围待重核）
├── LICENSES/                                        许可正文和本地 helper 来源映射（保留）
├── THIRD-PARTY-NOTICES/                              既有第三方许可材料/证据（保留，不代表新发布批准）
├── requirements.txt                                宿主与共享插件基础依赖过渡
├── requirements-test-plugins.txt                   旧插件探针测试的显式 editable 依赖
├── .gitignore                                      Git 忽略规则
├── environment.yml                                 Conda 环境依赖
├── mise.toml                                       工具链和项目任务
├── mise.lock                                       工具链锁定信息
├── package.json                                    前端依赖和 npm scripts
├── package-lock.json                               npm 依赖锁定信息
├── tsconfig.json                                   前端严格类型根范围（主窗口 app/features/shared、设置窗口与 TS 测试）
├── vite.config.ts                                  主窗口 Vite 配置（IIFE → ohmymeme.js）
├── vite.settings.config.ts                         设置窗口 Vite 配置（IIFE → settings-vue.js）
├── pyproject.toml                                  Ruff 配置
└── setup.py                                        Python 安装配置
```

## 运行时数据

应用运行时数据不放在仓库目录中：

```text
%APPDATA%/OhMyMeme/                              Windows 配置和密钥
%LOCALAPPDATA%/OhMyMeme/                         数据库、缓存、缩略图和 Manifest
```

数据库保存表情元数据与相对目录 `rel_path`；图片位于 `cache/`，其子目录即分组（根目录为「未分类」），可在文件系统直接整理；缩略图位于 `thumbnails/`（扁平，不随分组目录化）；同步索引为 `meme-index.json`（version 4，每个表情带 `dir`）。

`Container.assets` 由既有导入 sink、FolderMover、原子文件仓储等共享。存储切换先排空 watcher，再在单次 mutation lease 中迁移/持久化并 rebind 同一 assets，最后恢复监听；独立 Path/AssetPaths 不会自动跟随。`StorageRecovery` 的 marker v1 可选 dirs 保留合法空目录，旧 marker 兼容；manifest 仍不序列化空派生叶子，不能将本地空目录迁移误称为远端空目录同步。

生产 pull 使用 `app/pull_commit_service.py` 的 `.ohmymeme-pull-recovery.json` journal v2，记录完整元数据期望和旧文件位置备份；DB 一次提交目录/顺序/唯一分组。旧 v1 的 metadata_committing 模糊窗口保留现场并报错，不因同名行存在就认定成功。当前 DB 身份、manifest v4 与 LAN v1 保持不变。

## 依赖方向

```text
__main__.py
    ↓
app/bootstrap.py
    ↓
app/container.py
    ├── core/                 配置、数据库、文件、导入和 Manifest
    ├── services/             同步、LAN、更新
    ├── integrations/         平台和第三方导入
    └── presentation/         WebView、Bottle、API 和前端
```

主窗口 Vue 代码只能通过 `frontend/main/shared/bridge.ts` 调用 Python API，设置窗口只能通过 `frontend/settings-vue/shared/bridge.ts`；两个入口分别由 `vite.config.ts` 与 `vite.settings.config.ts` 构建为 `src/webui/dist/ohmymeme.js` 和 `src/webui/dist/settings-vue.js`，共用 `frontend/shared/` 的 Naive 主题与设计 token。`src/webui/` 和 `src/resources/` 是运行时静态资源，不是 Python 包。

`Container.build_manifest`/写回调持实例 RLock，显式把 DB/assets 交给 `core/manifest.py`；格式解析只在 `core/manifest_format.py`，应用层兼容导出不再复制实现。`SyncService` 持实例进度及进度锁，旧全局 getter/模块状态仅兼容未绑定入口。`window_manager.py::build_bottle_app` 调用 `routes/plugins.py::register_plugin_routes`，插件 HTTP 实现已移出窗口内联；这不是清空整个 window_manager 的承诺。

## 官方插件重组边界

`config/plugin-manifest.json` 是唯一的 canonical 清单，固定九个 provider 的顺序和 `ohmymeme.plugins.v1` 入口点：`source.qqnt`/`ohmymeme_plugin_qqnt:create_plugin`、`source.telegram`/`ohmymeme_plugin_telegram:create_plugin`、`source.douyin`/`ohmymeme_plugin_douyin:create_plugin`、`source.wechat`/`ohmymeme_plugin_wechat:create_plugin`、`sync.ftp`/`ohmymeme_plugin_sync_ftp:create_plugin`、`sync.s3`/`ohmymeme_plugin_sync_s3:create_plugin`、`sync.r2`/`ohmymeme_plugin_sync_r2:create_plugin`、`sync.webdav`/`ohmymeme_plugin_sync_webdav:create_plugin`、`transport.lan`/`ohmymeme_plugin_lan:create_plugin`。完整可复制的入口点见 [README 的官方插件扩展边界](../README.md#官方插件扩展边界)。

零参数 `create_plugin()` 每次都返回独立状态实例。宿主拥有 SQLite、缓存、manifest、Config、UI、原生能力与 LAN 安全边界；插件仅接收窄配置、限域密钥和 operation 临时目录，不接收持久 Config、缓存或存储路径。`OperationCoordinator 管理 provider 的启动、取消和资源回收`，所以线程、子进程、socket、临时目录、数据库连接和持久写入仍由宿主创建、登记、drain 和关闭。

九包源码位于 `plugins/`，打包器提供源码/元数据检查、ZIP 生成（`--pack-zips`）、开发安装（`--install-dev`）及显式输入的 source/frozen staging 比较。旧 frozen-staging 只作历史 fixture，需按现行交付再生成，不能证明真实冻结启动。`scripts/plugin_docs_check.py` 的历史 inventory/固定断言与本轮事实需单独收口，负例仍保留于 `fixtures/plugin-parity/inventory-invalid.json`、`fixtures/plugin-parity/docs-invalid/README.md` 与 `fixtures/plugin-parity/docs-conflicting-nonfeatures/README.md`。

官方插件不随冻结产物/安装包分发，也不随启动自动种子：设置中从 GitHub 仓库或 ZIP 导入（`github_source.py` + `seeding` 事务），旧 bundled 平铺副本启动清理。`PluginCatalog` 只读状态区分配置意图、有效启用和待重启，`can_use` 还检查依赖/兼容；前端 `shared/plugin-state.ts` 对初始/失败关闭入口，管理页保留候选。可用不代表 worker 已启动；旧同步类型不可用时不清配置。ZIP 由 `--pack-zips` 生成，正式 `build.yml` 仅上传 artifact，nightly 才自动附 prerelease；没有正式 Release 自动附包承诺。

宿主仍供应 boto3/botocore、cryptography、curl_cffi 等基础依赖，`runtime_modules` 是显式过渡契约而非插件私有依赖安装；R2 自持实现不再跨包 import S3，`gmssl` 仍排除于冻结构建，不承诺抖音可用。许可证材料与 `docs/plugin-license-matrix.json` 必须保留；其旧 `.omo/evidence/pluginized-recomposition-parity/` 研究/环境输入当前不可用，矩阵/frozen 范围需再生成，不是当前发布批准。外部微信 helper 及其 CMake/OpenSSL 输入不随制品交付，本地源码映射不构成外部 EXE 来源-二进制证明。

不提供 marketplace 或不受信任插件沙箱。
第三方插件仅支持本地 ZIP 安装、卸载与重启生效的启用管理。UI 侧开放声明式 UI 注入白名单（插件 `ui.json` 只声明导入区行与插件详情面板，字段类型受宿主白名单约束并整条校验），以及插件详情页沙箱 iframe（显式加载、CSP、postMessage 动作 allowlist）；不提供任意 HTML/JS 注入宿主 DOM、动态 provider 发现或动态 Bridge。

## 推荐阅读顺序

```text
README.md
  → mise.toml / package.json
  → src/ohmymeme/__main__.py
  → app/bootstrap.py → app/container.py
  → core/database.py / core/imports.py / core/manifest.py
  → services/ 和 integrations/
  → presentation/desktop/
  → presentation/frontend/
  → tests/
```

按功能修改时：

- 后端：先看 `app` 或 `core`，再看对应 service/integration 和测试。
- 主窗口 UI：先看 `frontend/main/app`，再看对应 `features`、`shared/bridge.ts` 和桌面 API。
- 设置窗口：先看 `frontend/settings-vue/app` 和 `shared/bridge.ts`，再看 `features/`、`shared/plugin-ui.ts` 与桌面 `SettingsApi`。
- 构建：先看 `package.json`、`vite.config.ts`/`vite.settings.config.ts`，再看 `scripts/build.py`、安装器和 workflow。
- 微信辅助程序：按 `config/offsets.json` → `wechat_keyfinder/` → `integrations/imports/wechat.py` → 协议文档阅读。

详细行为约束仍以 `AGENTS.md`、协议文档和各测试文件为准；本文档只负责说明目录结构和职责边界。
