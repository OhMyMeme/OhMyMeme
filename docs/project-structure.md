# OhMyMeme 项目结构

2026-10-18 静态工作树地图，行为约束以 [AGENTS](../AGENTS.md) 为准，阶段由主会话
[严格插件化记录](plugin-neutral-host-implementation.md) 维护。本图不表示已发布或全计划完成：
R0/R1/R2 已完成，R3 Telegram 真实源码 worker 的 TDF$/TDEF 两图假数据原型通过，
R0–R6 代码迁移已落地，宿主专属来源/同步/LAN 与 SDK1 过渡已删除；
R7 代码/CI/工具已收口，最终发布许可材料仍缺输入。R8 真实冻结/安装/浏览器/设备未授权，不执行。

标记：`[source]` 源码/输入，`[generated]` 构建输出，`[test]` 单元或 fixture，
`[transition]` 仍存在但须清理的旧链，`[local]` 本地状态。以下按职责列关键真实路径，
不将每个历史文件或计划中的拟新增模块列成当前能力。

## 关键目录

```text
OhMyMeme/
├── AGENTS.md                                  通用行为约束与当前改造授权
├── README.md                                  使用、边界与证据说明
├── packages/plugin-sdk/                       [source] 独立 ohmymeme-plugin-sdk v2
│   ├── README.md                              公开契约、会话/迁移与字段 schema 子集
│   ├── src/ohmymeme_plugin_sdk/
│   │   ├── descriptor.py                      plugin.json 读取、引用/分支校验、raw_document
│   │   ├── plugin.schema.json                 描述符权威结构资产
│   │   ├── validation.py                      纯 stdlib 字段 schema/默认值与 JSON 校验
│   │   ├── registry.py                        Registrar 显式 action/service 注册与冻结
│   │   ├── context.py                         uses、取消、进度与 callback.call
│   │   ├── contracts.py                       公共 DTO 与 TaskCancelled
│   │   ├── bootstrap.py                       隔离解释器启动和搜索路径边界
│   │   ├── rpc.py                             Content-Length / JSON-RPC 传输
│   │   ├── worker.py                          通用动作、任务、会话与关闭分派
│   │   ├── object_store.py                    固定对象存储方法、workspace 路径和会话排空
│   │   └── runtime_bundle.py                  显式 sidecar 库存/锁验证与复制
│   ├── launcher/launcher.c                    原生 launcher 源码；本轮未编译
│   └── tests/                                 [test] SDK 描述符/字段/注册/迁移纯单元
├── plugins/                                   [source] 每包独占专属实现和交付输入
│   ├── source.qqnt/                           QQNT 算法、昵称/导出、配置、iframe、tests
│   ├── source.qq-mobile/                      ADB/手机版 QQ、工具策略、帮助、导出、tests
│   ├── source.telegram/                       解密/转换/去重、iframe、tests/独立原型夹具
│   ├── source.douyin/                         协议/签名、配置、iframe 与 tests
│   ├── source.wechat/                         账号/数据库/CDN、helper 策略与 tests
│   │   ├── tools/                             微信 C++/CMake 工具源码，不是已构建 EXE
│   │   └── resources/offsets.json              插件声明的偏移资源，非宿主固定资产
│   ├── sync.ftp/                              FTP/FTPS object-store、设置/UI/依赖/tests
│   ├── sync.s3/                               S3/OSS object-store、设置/UI/依赖/tests
│   ├── sync.r2/                               R2 独立 object-store，不跨包借 S3 实现
│   ├── sync.webdav/                           WebDAV object-store、设置/UI/tests
│   └── transport.lan/                         完整 socket/协议/审批/命令/UI/tests
├── plugins/index.json                         官方发行项目索引；非 runtime 白名单、不随宿主打包
├── plugins/tools/                             插件侧唯一工具入口与构建/探针模块（build.py 分派）
├── plugins/mise.toml                          插件侧 mise 任务（plugins-pack/inventory/test）
├── src/
│   ├── ohmymeme/                              唯一宿主 Python 业务包
│   │   ├── __main__.py / app/bootstrap.py      宿主启动/参数/前端产物检查
│   │   ├── app/
│   │   │   ├── container.py                   共享 DB/assets、图库回调、扩展/同步装配
│   │   │   ├── extension_host.py              安装描述符、资格、任务、迁移、服务角色选择
│   │   │   ├── extension_services.py          公共图库/配置/存储/对话框/资源 callback
│   │   │   ├── extension_sessions.py          ServiceOwner/ServiceSession 与 worker 租约
│   │   │   ├── extension_transfer.py          ConfigurationTransfer 受控分享投影
│   │   │   ├── catalog.py / library_queries.py 图库查询与 Bridge 投影
│   │   │   ├── library.py                     图库写入、排序、物理目录操作
│   │   │   ├── legacy_imports.py              通用本地导入适配，不是来源插件 shim
│   │   │   ├── folder_moves.py                分组移动、唯一命名、补偿与旧归属收敛
│   │   │   ├── folder_sync.py                 磁盘真源到分组/rel_path 的重建
│   │   │   ├── folder_watch.py                去抖、串行与兜底扫描
│   │   │   ├── backup.py                      整库 ZIP 备份/空库恢复
│   │   │   ├── manifest_service.py            兼容导出唯一 core 格式，不复制实现
│   │   │   ├── pull_commit_service.py         文件替换、journal v2、元数据期望与恢复
│   │   │   ├── operation_coordinator.py       通用任务 key、准入、取消和排空
│   │   │   └── remote_mutation_coordinator.py 持久变更 lease 与互斥
│   │   ├── core/
│   │   │   ├── database.py                    SQLite/WAL 与通用领域数据
│   │   │   ├── assets.py / imports.py         共享存储根、媒体准入与导入事务
│   │   │   ├── manifest.py / manifest_format.py 唯一格式投影，读 2/3/4、写 4
│   │   │   ├── recovery.py                    存储切换 marker、相对文件/空目录恢复
│   │   │   ├── config.py / crypto.py          基础设置与通用加密/降级
│   │   │   ├── gif_stego.py                   通用 GIF 隐写/恢复，不归某一来源
│   │   │   ├── ports/library.py               图库持久化窄端口
│   │   │   ├── ports/sqlite.py                SQLite 窄端口
│   │   │   ├── ports/fs_watch.py              文件监控窄端口
│   │   │   └── plugins/
│   │   │       ├── package_store.py           SDK2 ZIP 安装、活动版本、卸载
│   │   │       ├── settings_store.py          plugin-data/schema/密钥/旧字节归档
│   │   │       ├── dependency_materializer.py 依赖锁/标签/归档校验、wheel 获取与原子换入
│   │   │       ├── dependency_index.py        镜像探测与逐源下载回退，官方 PyPI 最后回退
│   │   │       ├── dependency_install.py      安装暂存阶段物化依赖并重算暂存指纹
│   │   │       ├── dependency_build.py        受限构建脚本、超时/取消与产物复核
│   │   │       ├── isolated_runtime.py        显式 sidecar/payload 库存与 Supervisor
│   │   │       └── runtime/                    纯 channel/protocol/process_tree，不含业务 worker
│   │   ├── integrations/platform/             通用托盘/热键/剪贴板/拖拽/系统/监控
│   │   ├── application/
│   │   │   ├── library_queries.py             图库读用例与 Bridge 投影
│   │   │   ├── settings.py                    设置用例与自启回滚
│   │   │   └── sync/
│   │   │       ├── service.py                 准入、owner/lease、实例上下文与排空
│   │   │       ├── push.py / pull.py          推送与可恢复下载用例
│   │   │       ├── plan.py / transfer.py      计划、独立连接、worker 屏障与心跳
│   │   │       ├── status.py / cancellation.py 实例进度、共享取消与相位预算
│   │   │       └── backends.py / ports.py     通用 object-store 适配与窄端口
│   │   ├── services/
│   │   │   ├── updates.py / lifecycle.py       更新与通用生命周期装配
│   │   │   └── ports.py                       通用停止/保存/原生能力端口
│   │   └── presentation/
│   │       ├── desktop/window_manager.py       窗口与路由装配，不恢复来源逻辑
│   │       ├── desktop/bottle_app.py           本地 HTTP 请求/响应安全钩子
│   │       ├── desktop/media.py / security.py  通用媒体与本地安全边界
│   │       ├── desktop/api/                   主/设置窗口通用 Bridge、facade/shared
│   │       ├── desktop/routes/extensions.py   SDK2 目录/安装/动作/任务/设置/UI
│   │       ├── desktop/routes/ 其他文件        页面、媒体、上传、贡献者
│   │       └── frontend/
│   │           ├── shared/                    theme/tokens/markdown/extension-state.ts
│   │           ├── main/app/MainWindow.vue    主窗口布局、启动、虚拟网格和手势接线
│   │           ├── main/features/             图库/分组/标签/排序/通用导入/同步/更新
│   │           ├── main/shared/               唯一受控 Bridge、类型与 generated DTO
│   │           ├── settings-vue/app/           独立设置窗口壳、导航、保存与脏状态
│   │           ├── settings-vue/features/plugins/ExtensionManager.vue
│   │           ├── settings-vue/features/plugins/ExtensionSlot.vue
│   │           ├── settings-vue/features/plugins/installFailure.ts 安装失败原因中文文案
│   │           └── settings-vue/ 其他分组      基础/备份/日志/关于/通用连接
│   ├── webui/                                 宿主两窗口 HTML 与静态资源
│   │   └── dist/                              [generated] 两个 Vite IIFE JS
│   └── resources/                             启动视频、宿主品牌图标
├── scripts/
│   ├── build.py / buildlib.py / launcher.py   宿主 PyInstaller/安装器输入、共用 helper 与启动
│   ├── nuitka/build.py                        standalone 输入；携 runtime 的 onefile/macOS 拒绝
│   ├── hooks/ / installer/                    GTK hook 与各平台安装器定义
├── tests/                                     [test] 宿主通用应用/恢复/前端/契约与 SDK 桩
│   ├── sdk/                                   通用 action/service/stdio/取消/排空单元
│   ├── core/                                  安装/设置/隔离库存等通用边界
│   │   └── test_dependency_{materializer,index,install,build}.py
│   │                                          依赖锁/镜像回退/暂存物化/受限构建单元
│   ├── app/test_extension_dependencies.py     安装期物化、镜像设置与构建确认接线
│   ├── application/ / recovery/                图库、目录、存储、备份、pull 恢复
│   ├── architecture/                          导入方向/包边界/插件中立/质量门禁契约（含越界基线）
│   └── frontend/                              虚拟网格、手势、主题与扩展容器桩
│       └── extension_dependencies.test.ts     依赖状态、镜像与失败文案
├── .github/workflows/                          宿主 check/build/nightly 与插件侧 plugins.yml 分离 CI
├── docs/                                      架构/协议与明确标为历史的旧计划
│   └── architecture-redesign-2026-11.md      破坏性重构方案：目标分层/阶段/门禁/迁移
├── LICENSE                                   项目自身 GPL-3.0 许可
├── mise.toml / mise.lock                       共享开发工具链与任务
├── pyproject.toml / uv.lock
├── package.json / package-lock.json / tsconfig.json
├── vite.config.ts / vite.settings.config.ts    主/设置窗口独立构建
└── .venv/ / node_modules/ / .pytest_cache/ 等    [local] 不作为插件交付输入
```

## 公共依赖方向

```text
宿主窗口/HTTP/通用 Bridge → 应用服务 → core/DB/assets/manifest/recovery
                                  ↘ ExtensionHost / HostServices
                                     ↘ ServiceOwner / ServiceSession
                                        ↕ SDK2 stdio action/service/callback
独立 sidecar CPython + stdlib SDK + 当前插件 payload → 插件算法/协议/iframe
                                                    ↘ workspace 相对产物
宿主 sink / 公共图库事务 ← library.import@1 / library@1 / settings.transfer@1
```

- SDK 仅 stdlib，不 import 宿主或 Pillow；插件只依赖 SDK、自身依赖和声明的公共服务。
  宿主公共媒体可以使用 Pillow，不因此替插件供应运行依赖。
- `ExtensionHost` 只认识描述符、任务、角色与资源效果；`HostServices` 复核真实作用域/
  uses/generation，再调用 Container 的图库和原生服务。原生弹窗仍归宿主，审批/协议
  策略归消费插件，不恢复 helper/昵称/ADB/LAN 专用 callback。
- 同步只保存 `sync_connection={plugin_id,service_id,arguments}`，选择 object-store v1
  的精确服务。ServiceOwner 持一轮同步的 worker 租约及临时根，各连接独立会话/锁；
  宿主 staging/结果过滤和 diff/hash/manifest/pull 提交不随网络实现迁入插件。
- `ConfigurationTransfer` 分享基础字段及插件描述符映射的投影，不传完整 Config；
  密钥分享需当前作用域的原生确认，各配置文件原子写入不等于跨文件事务。
- Vue 宿主壳仍经两窗口受控 Bridge；插件 iframe 只走 `ready/init/call/task.get/task.cancel`，
  contribution/actions/任务/generation 必须匹配当前 frame。UI 记录不写 Config。
- 来源/后端/LAN 专属代码及旧 SDK1 worker/固定 UI 已从宿主删除，
  不提供永久兼容 shim。零专属判据为运行宿主所有权，不是删掉公共剪贴板
  对 QQ/微信等目标应用的兼容说明或 CF_HDROP 实现。

## 运行时数据与恢复

基础配置仍位于 `%APPDATA%/OhMyMeme/config.json`，Windows data_dir 默认位于
`%LOCALAPPDATA%/OhMyMeme/`；路径选择与已有用户数据合同不因拆插件改变。

- `memes.db`、原图 cache、thumbnails、`meme-index.json` 归宿主。图片的 `rel_path`
  为目录归属真源，cache 子目录即分组，根为未分类；缩略图仍扁平。
- `plugins/installed.json` 与活动版本目录归 PackageStore；配置与 KV 在
  `plugin-data/<id>`，旧配置原始字节由 settings_store 归档保留，未安装插件不丢旧数据。
- `plugin-workspaces/` 下为 task/service 临时根；插件只持本次路径/相对产物。取消请求
  不等于回收完成，callback、线程、连接与子进程排空前不得释放 workspace/lease。
- 存储切换先排空 watcher，在单次 mutation lease 内迁移并持久化，再原位 rebind
  Container 共享 assets，恢复 watcher；独立 Path 不自动跟随。StorageRecovery marker
  v1 可选 dirs 保留空目录，manifest 不序列化空派生叶子，不承诺远端空目录同步。
- 生产 pull 只接受 journal v2，以完整 DB 元数据期望恢复；旧日志保留现场并拒绝自动恢复，
  不以 basename 已存在推断成功。manifest 当前读 v4/v5、写 v5；远端扁平 memes/ 与 LAN v1
  保持，不把源码格式实现描述为跨版本或发布验收通过。

## 依赖交付与证据

离线 builder 消费显式锁、wheelhouse、runtime artifact 和 SDK 输入，不从宿主 venv
补库存；运行期不 pip。runtime_bundle 只验证现有文件/锁/平台，平台 ZIP 包含完整
payload 及 descriptor/schema/UI。`--worker-runtime` 为宿主构建可选输入，缺省仅基础
图库可用；Nuitka 携 runtime 的 onefile/macOS app 明确拒绝。原生 launcher 未编译，
当前报告 `release_verified: false`，声明平台槽位不证明任何平台真实 native 可用。

官方 `plugins/index.json` 为发行索引，不构成 SDK2 runtime 白名单。旧 canonical
ZIP/工厂探针与 editable 不证明新交付。第三方许可矩阵与 NOTICE 打包已移除，只保留根
`LICENSE`；缺失 payload/runtime 仍 fail-closed。

## 阅读与修改入口

1. 公共规则：[AGENTS](../AGENTS.md) → 本图 → 对应宿主应用服务与直接测试。
2. SDK/通用扩展：[SDK README](../packages/plugin-sdk/README.md) → descriptor/context/
   worker/object_store → extension_host/services/sessions/transfer → 通用边界单元。
3. 专属来源、后端、LAN：对应 `plugins/<id>/README.md`、schema、src/UI、tools 与 tests；
   微信工具从 `plugins/source.wechat/tools` 和资源读取，不回旧宿主 helper 路径。
4. UI：宿主布局/网格看 main 与 settings 壳；插件复杂流程看本包 iframe，而非恢复专属 Vue Wizard。
5. 构建：`plugins/tools/plugin_payload_build.py` → `packages/plugin-sdk/src/ohmymeme_plugin_sdk/runtime_bundle.py`
   → `plugins/tools/plugin_extension_package.py` → 宿主 `scripts/build.py` 与 workflow。

原平台/分发/运行时/UI 计划保留历史目标，实际接口以 SDK 和当前源码为准；不改旧计划
checkbox 冒充进度，不以本次静态文档修改宣布 R5/R6/R7/R8 完成。
