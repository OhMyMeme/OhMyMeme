# 宿主零专属插件内容：实施记录

## Steps
- [x] R0：全文件归属与接口冻结
- [x] R1：SDK v2、配置、动作与任务公共边界
- [x] R2：独立 worker、依赖 payload 与隔离原型
- [x] R3：Telegram 完整纵向迁移
- [x] R4：其他来源及手机版 QQ 迁移
- [x] R5：四同步后端专属内容迁移
- [x] R6：完整 LAN 功能迁移
- [x] R7：删除全部过渡路径，重建测试/分发归属（按代码清理完成勾选；真实 runtime/wheel/payload 发布证据未重建，release_verified 仍为 false）
- [x] R8：终态负向验收（仅静态负向验收与有限联网联调；真实冻结、安装、浏览器、设备验收未授权未执行，release_verified 仍为 false）

## 基线、授权与完成定义

基线为 `68c9dc3a`，受控文件 530 个。用户已批准新严格计划并要求按阶段复核、Git 提交；委派仅使用 `roy/gpt-6.1-sol`，共享热点由主会话统一合入。上轮 P0–P6 仅有限解耦和修复，不视为本轮已完成。

用户额外授权仅为**隔离运行原型**：临时目录真实 worker、依赖物化与原生库假数据路径。不读取真实账号数据；没有取得冻结包/真实安装、浏览器或设备验收授权，不能运行这些验证或标记为通过。

终态：插件专属 UI、算法、配置/校验、动作/任务、依赖、工具与测试全部归插件；宿主只识别公共协议和描述符数据，不再认识具体 provider/字段/包名。隐藏入口、改文件名、在宿主保留专属兼容代理均不算完成。

## 文件/符号归属清单

| 当前区域 | 符号或调用方 | 终态归属和替代 |
| --- | --- | --- |
| core/plugins/manifest.py、registry.py、runtime/seeding.py | CANONICAL_PROVIDERS、CANONICAL_BY_ID、依赖表、官方特判 | 描述符解析仅校验通用契约；ID/入口/依赖来自安装版本的元数据 |
| config/plugin-manifest.json | 固定官方目录，安装/生成器消费 | 插件发行索引；不能编入宿主或控制运行分派 |
| core/config.py、core/plugins/policy.py | 专属 DEFAULTS/SECRET_KEYS/PLUGIN_SETTINGS | 插件自带 schema/迁移描述；宿主通用命名空间与 opaque 旧档保留 |
| core/plugins/network_config.py、services/sync/backends.py | 协议记录、字段投影、provider 分支 | 协议配置移插件；公共 object-store 端口/staging 保留 |
| app/runtime_imports.py、legacy_imports.py | 固定来源、昵称与 helper 回调、输出策略 | 通用任务/宿主服务留本体；来源策略与资源声明移插件 |
| runtime/manager.py、worker.py、protocol.py | helper.wechat、nickname.lookup、专用 LAN RPC | 通用动作、资源、session/stream、生命周期 |
| core/domain/sync.py、app/operations.py、operation_coordinator.py | 来源 TaskKind 枚举、固定互斥表 | 命名空间任务 key 和资源组；来源无需增加 Enum |
| desktop/api/legacy.py、两 facade、plugin_dispatch.py | 专属 Bridge 方法 | 前后端一起切换通用 invoke/config/task；最终删专属方法，不提供永久别名 |
| core/schemas/bridge.py、schemas/bridge、generated/bridge.ts | 来源方法/设置 DTO | 宿主只生成公共 DTO，插件各自生成专属类型 |
| api/ui_contributions.py、webui/plugin-ui.json、settings/shared/plugin-ui.ts | 九项全等 UI 投影 | 通用贡献槽位；标签、图标、UI 入口和动作均插件提供 |
| settings/features/import/*Wizard.vue、ImportGroup.vue | 官方组件与手机版 QQ、SVG、专属流程 | 各插件自有前端工程/产物；宿主只提供公共容器 |
| settings/features/network/NetworkGroup.vue、shared/store.ts | collectSync/validateSync、LAN、专属重置 | 插件设置；宿主公共 schema 表单和保存协议 |
| MainWindow.vue、ImportMenu.vue、shared/plugin-state.ts、main/features/lan | 特定来源菜单、syncProvider、LAN 回调 | 动态贡献/能力选择与公共任务/确认框 |
| app/container.py、bootstrap.py、services/lifecycle.py | 固定 enabled 集合、LanServer、lan_stop、ADB 启动线程 | 扩展管理与通用资源清单 |
| integrations/imports/*、cli/douyin_dl.py | 专属代理、缓存、CLI、ADB 逻辑 | 插件代码/tools/数据迁移；宿主最终无专属 shim |
| src/wechat_keyfinder、config/offsets.json、src/adb-help.txt、core/assets.py | helper/偏移/帮助/专属资源定位 | 相应插件 tools/resources；宿主通用资源服务 |
| services/lan/* | 整个 peer 协议、命令与业务 | LAN 插件；调用公共图库/配置/确认 API |
| requirements/setup/environment/mise/package/Vite | 插件依赖与构建混用 | 宿主仅公共依赖；插件独立构建、锁定并交付 payload/UI |
| scripts/*、.github/workflows | 固定九包生成/收集、旧证据链 | 通用枚举/安装/聚合；专属构建输入归插件 |
| tests、fixtures、schemas、docs、许可材料 | 专属用例/协议/清单与历史记录 | 专属覆盖归插件；通用合成插件测试留根；历史明确归档，许可不丢失/伪造 |
| 其他公共源码、品牌资源、工具配置 | 图库/原生/窗口/备份/更新 | 保留，不以目录重排代替解耦 |

路径清单覆盖 194 个 src、49 个插件文件、100 个 tests、69 个 fixtures、14 个 docs、19 个 scripts、4 个 workflow/PR、4 个 schemas、2 个 config、54 个许可文件和21个其余根文件/资源。关键符号按实际调用链迁移；标准剪贴板等公共能力中的品牌兼容说明不机械当作来源代码。

## 阶段依赖与并行

R0 → R1 → R2 → R3 →（R4 ∥ R5）→ R6 → R7 → R8。描述符/公共协议冻结后，纯 SDK、配置存储、任务协调及 worker/payload 可按明确文件权限分工；Container/Bridge/安装器由主会话统一接入。不同来源包可并行迁移，公共服务缺口不能各自写一份特判。

R2 的独立运行环境未证明前，不宣称 Telegram 纵向迁移完成；R8 未获授权/缺实际产物证据时保持未验收。每个阶段的代码完成、单元结果和实际原型结果分别记录。

## 数据与兼容基线

DB 身份、图库 manifest v4、备份及 LAN 对外 v1 暂保持；SDK/内部 IPC/插件安装/配置格式可升 v2。配置迁移须先备份原始字节，再由通用存储保留未知旧键；具体旧字段含义和 secret 标记由插件迁移描述提供。未安装插件时不丢旧配置，卸载不删图库。旧 SDK v1 条目可惰性列出待升级，不能用新 worker 执行不兼容 ABI。

不使用宿主冻结 EXE 当作普通 Python，不以根 collect-all 专属库或把 wheel ZIP 塞入 sys.path 作为终态。依赖构建期锁定/物化，运行期不 pip；原生库与资源必须落盘并与平台 ABI 匹配。

## R0 冻结的 v2 接口

- 描述符唯一源为 plugin.json：schema_version=2、id/version/display_name、engines.host_api 的 min/max_exclusive 整数区间、runtime.entry_point（group/name/value）、平台 payloads、settings（version/schema）、actions、services、contributes、resources、migrations。SDK 入口 group 为 ohmymeme.plugins.v2；具体名称均为插件数据。SDK1 在最终切换后仅惰性列出需升级，不能执行。
- schema 可内联或引用包内 JSON；纯 stdlib SDK 只支持明确实现的子集。未知关键字和未实现的引用拒绝，不能标称完整 JSON Schema；不自行实现 PEP508 解析或 runtime pip。
- create_plugin() 返回独立实例，通过 register(registrar) 显式绑定声明动作/服务。Registrar 冻结后要求集合匹配；不基于前端输入对实例执行任意 getattr。
- 动作为 request 或 task，记录输入/结果 schema、uses 和资源需求。宿主支持 invoke/start_task/get/cancel；任务 key 为命名空间字符串，动作与显示名为元数据，不新增来源 Enum。取消不是完成，workspace/DB lease 必须等回调与资源退出后回收。
- SDK 任务上下文仅提供通用 call/report/log/cancelled/check_cancelled 及声明资源。callback.call 携带 task_id/service/method/arguments，宿主用当前通道/活动任务绑定身份；不接收任意宿主函数名。
- 首个实际链为声明导入 task → workspace 相对图片 → library.import@1/import_batch → Container.create_import_sink → DB/缓存/manifest；只有注册、Echo 或工厂 import 的测试不能满足 R1/R2。
- 配置存储在 plugin-data/<id>，schema 的 x-secret 描述敏感字段；显式 set/clear/keep 消除空字符串多义。来源旧键映射由插件描述，先保存新值并核对再记录迁移成功，保留旧字节档。
- 公共 UI 只解释 imports/settings/menus 槽位、iframe 资源及动作；不含官方品牌枚举。插件自有字段/错误/工具参数，不因为原生对话框在宿主而把 tdata/INI 校验留下。
- 通用运行时首选锁定的 python-build-standalone 动态扩展发行版，保留原布局；runtime.json 显式定位解释器/stdlib/SDK。-I -S -u -B 启动，路径只含 stdlib/SDK/本 payload；状态查询不启动进程，不使用宿主 find_spec 作为插件依赖证明。
- 源运行与冻结宿主未来使用同一 sidecar/SDK/payload；当前只获本机隔离原型授权，不能以本机已安装 CPython/模块库存冒充锁定发布 runtime/wheel 来源证明。

并行文件权限：SDK 描述符/校验/注册、settings_store、通用任务 key、独立执行器各自成组件；主会话统一接入安装状态、ExtensionHost、Container 与 HTTP/Bridge。旧实现只允许在尚未迁移阶段临时并存，并有明确删除阶段 R7，不能当作零专属交付。

## 最佳实践来源

- [PyPA entry points](https://packaging.python.org/en/latest/specifications/entry-points/)：发现声明不是依赖安装；契约不应硬编码实现清单。
- [PyPA wheel](https://packaging.python.org/en/latest/specifications/binary-distribution-format/)：原生扩展、metadata/data 和平台 ABI 必须完整物化。
- [PyInstaller runtime](https://pyinstaller.org/en/stable/runtime-information.html)：冻结 sys.executable 是 bootloader，独立解释器部署须单独证明。
- [VS Code extension manifest](https://code.visualstudio.com/api/references/extension-manifest.md)：贡献、配置与动作声明属于扩展，不照搬市场机制。
- [CPython command line](https://docs.python.org/3.12/using/cmdline.html)：隔离模式仍需显式 -S，不能借环境变量或 site/.pth 启动依赖。
- [PBS distributions](https://docs.astral.sh/python-build-standalone/distributions/) 与 [运行说明](https://docs.astral.sh/python-build-standalone/running/)：通用运行时须支持第三方动态扩展并锁定目标发行版，不能选择无法加载原生扩展的全静态变体。

## 执行结果

R0：完成基线/归属清单与上述通用接口静态复核，读取 PyPA/CPython/PyInstaller/VS Code 及 PBS 官方资料；选用独立运行时，不把宿主供依赖作为终态。未运行测试/构建/真实原型。R1/R2 实现正在按冻结接口分工；尚未满足的阶段保持未勾选。

### R1：公共边界已接通

独立标准库 SDK2 提供描述符、有限 schema、注册/动作/上下文、协议与独立执行器。PackageStore 与旧安装链共用 installed.json 和状态锁，配置分命名空间保存、显式 set/clear/keep、旧字节归档及幂等迁移。ExtensionHost 通过 OperationCoordinator 准入并在握手前登记进程租约；回调只接受活动任务和绑定通道身份。两窗口通用 Bridge、HTTP 和设置窗口扩展入口消费这些能力。

直接相关 SDK/任务/配置/安装存储/宿主/图库回调/运行时单元组合 301 项通过；窗口装配、路由和 Bridge 相关组合 100 项通过。前端通用扩展 Vitest 14 项、类型检查通过。此处数字为不同选择集，不声称互不重叠或完整门禁。未知合成插件已通过真实 sink 写入隔离 SQLite、图片缓存与 manifest；旧 SDK1 路径只用于尚未迁移的调用方，R7 必删。

### R2：独立执行器、离线交付代码与本机隔离原型

批准的临时目录 `C:/Users/abbey/AppData/Local/Temp/opencode/sdk2-r2-9436` 保存三份原生探针报告及 library-report.json。显式复制本机 mise CPython 3.12.14 的独立解释器/stdlib（不含 site-packages），为每个探针分别选择本地依赖库存；worker 使用 -I -S，不读取 .pth、官方 editable、宿主源码或邻包。Telegram IGE/CTR 固定向量和 PNG/WebP 编解码通过；S3、R2 各自 boto3/botocore 模型及 Stubber 本地路径通过，未访问云服务。模块实际来源均为本探针 payload。未知合成来源还经真实进程和公共 callback 完成隔离 Container 的 SQLite/缓存/manifest 提交。

生命周期原型另验证协作取消收到 task_cancelled，以及不协作 worker 连同真实后代在 Job Object 中整树结束，租约排空后才回收工作目录；结果在 lifecycle-report.json。宿主单元补齐“worker 已返回但导入回调未退出”的 staging 保留、启动前取消、旧配置归档及迁移。首次归档的非重入锁问题已经相关用例发现并修复。

`scripts/plugin_payload_build.py` 从显式离线锁和 wheelhouse 校验平台标签、版本/markers/extras 依赖闭包、摘要及许可材料；构建期调用受控离线 pip 完整 spread，不在用户运行期安装。通用 runtime 从锁定归档物化，受限内部文件链接物化为副本、保留原相对路径，拒绝目录链接等未支持输入。Windows native launcher 源码清除继承 DLL 路径，取得 Job 监管确认后才创建 sidecar；没有合格 launcher 的冻结宿主明确不可用。两个宿主构建入口可显式接收 --worker-runtime，经纯静态库存校验后原布局附带；Nuitka onefile/macOS app 携 runtime 尚不支持并明确拒绝。

离线 builder 与 bundle 装配 mock 组合 122 项通过，launcher mock 17 项通过。R2 勾选仅代表该阶段的实现与已授权本机隔离原型完成，不代表发布批准：本轮未取得或运行发布 runtime/wheel 资产、未编译 launcher、未执行真实冻结/安装/浏览器/其他平台验收；这些仍属于 R8 待授权项。当前执行器只支持 single，parallel 明确拒绝，材料与报告的 release_verified 均为 false。

SDK2 ZIP 由 `scripts/plugin_extension_package.py` 从通用描述符和已物化单平台 payload 组装，核验完整库存、锁、资源、schema 与 UI，拒绝缺负载的源码包冒充可运行包。31 项纯单元及 prepare_zip 临时解析通过；未执行真实安装，不表示许可批准。

### R3：Telegram 纵向切片

Telegram 专属实现、配置与旧键映射、完整 iframe、工具选择、错误翻译、算法和回归均归 `plugins/source.telegram`。插件只依赖 SDK2 与自身库，不再 import 宿主；密码仅为操作参数，ffmpeg 不搜索宿主 PATH。旧有效算法覆盖迁为 32 个 Python、5 个内存 iframe 单元，另有独立编码夹具的 7 项单元，均通过。

真实本机原型使用插件当前生产入口：独立编码的 key_datas/TDF$/TDEF 与两张 WebP 假数据，经独立解释器中原生 IGE/CTR 解密、插件导入、公共 callback、隔离 Container 的 SQLite/缓存/manifest 提交，逐图字节及 SHA-256 一致。`telegram-production-report.json` 记录 imported=2、manifest_count=2；没有读取真实账号，没有执行 ffmpeg、网络或真实安装。

宿主专属 Telegram 删除与其余来源共用 Bridge/UI，已统一收口，旧固定生成矩阵失去最后消费者后移除。R3 勾选以宿主删除、插件完整链和已授权假数据证据为依据，不表示真实 Telegram 账号、冻结包或发布已验收。

### R4：其余来源插件与工具归属

QQNT、抖音、微信和新增手机版 QQ 均已迁为自有 SDK2 动作、配置、iframe 与测试。QQNT 自持昵称/KV、库内导入及外部导出策略；抖音 Cookie 仅为瞬时参数；微信自持 helper 获取/哈希/偏移/账号/WAL/CDN；手机版 QQ 自持 ADB 获取、帮助、设备等待、图片整理与 ZIP 导出。宿主不再提供这些专属 callback。

微信 CMake/C++/offsets 的新旧内容经 LF 归一化逐字节相等后移除旧副本，保留在插件 tools/resources；不是 EXE 来源或发布许可证明。ADB 帮助保留各厂商与排错内容并改为插件工具说明。ADB 下载恢复为显式用户触发的原能力：有摘要时校验，未提供摘要时明确无发布摘要证明，而不以新增空 SHA 永久禁掉功能；单纯状态查询不联网。微信原有 helper 摘要保护未放宽。

各插件直接 Python 与内存 iframe 单元通过，后续 ADB 下载/取消/归档修订亦用 mock 验证；没有运行实际 ADB、微信 helper、真实账户、网络、设备、浏览器或安装。宿主来源删除、生成物与根测试已统一收口；R4 勾选为代码迁移完成，真实来源回归与平台 payload 交付仍待相应输入/授权。

### R5：对象存储服务与公共图库同步

四后端自持连接字段、secret schema、校验、设置 iframe、网络实现及回归；没有宿主/邻包 import。宿主只保留精确 `sync_connection` 引用、公共选项/进度、staging、diff/hash/manifest/pull journal 提交，不再认识协议或拼接 provider ID。SDK `service.open/call/close` 管理独立连接；每轮同步一次准入及一个 worker owner，多连接共享进程租约、各自串行传输，操作结束后统一排空。

旧同步选择由插件 `legacy-service-selection-v1` 描述来源字段、精确别名和非 secret 补丁，先迁旧设置再保存新引用；强选项不因迁移丢失。GET 连接目录只读，选择/迁移有独立 POST；启动仍先本地重扫，再显式迁移和按精确能力放行 auto_sync。

各后端、SDK 会话/别名、宿主同步和前端门控的直接单元通过。新增真实隔离原型位于 `Temp/opencode/sdk2-r5-7834/roundtrip-report.json`：未知文件型远端服务经实际 SDK2 worker/RPC 完成 push=1、pull=1，目标 SQLite/文件字节相等、owner 排空；没有云连接或真实安装。原型发现 SDK 自动关闭会话后重复 close 会掩盖原失败，已按已登记句柄的幂等关闭修正并补单元。

### R6：完整 LAN 及共享回调

发现、socket、v1 握手/加密/审批、命令、设置、iframe 与专属回归全部归 `plugins/transport.lan`。宿主只提供图库 snapshot/export/describe/元数据提交、受控设置投影及原生对话框。STG3 变换后的名称按真实入库 ID 查询，不猜原上传哈希；长驻任务使用 `library.transaction`，短回调有 mutation/DB lease，不整段占住图库锁。

设置传输只导出公共基础项、声明的对象存储及请求者投影，secret 由原生确认授权当前作用域；旧线协议选择字段也由插件声明映射，不在宿主认识别名。未知跨版本配置键维持旧协议的忽略语义，不写入未声明字段。写前全体校验，逐命名空间原子写；I/O 失败可能部分应用并明确报错，不声称多文件全局事务。

64MiB wire 清单不能因 16MiB IPC 降容，故走公共 `snapshot_file/apply_metadata_file` 工作区引用，完整格式仅由宿主 ManifestService 解析；17MiB 假数据单元验证没有跨 IPC 发送大字典。所有协议/服务测试使用 mock，无真实 socket/设备。宿主 LAN/SDK1 专属代码、Bridge、配置、固定 UI/renderer、worker 入口与生成器已删除，七个通用插件 Bridge 保留。

### R7：清理与发布证据边界

运行宿主已无实际插件 ID、包名及旧专属字段，动态元数据派生的静态边界单元通过。根业务插件 editable 和专用依赖/收集项已移除，官方索引不再打进宿主；逐插件 QA 在独立派生环境运行，CI/打包动态枚举实际描述符，缺完整 staging 明确要求构建。GitHub 仅接受应用发行仓库的匹配 SDK2 Release ZIP，第三方仍本地 ZIP；ABI 依据 sidecar 版本，不借宿主 Python。下载验证后才复用安装事务，来源信息独立记录且无发布批准含义。

修正普通聚焦刷新误关原生选择对话框后的 iframe：同 authority 的只读重取保留会话，事务 revoke/实际变更/失败才撤销；等待中的消息不静默丢弃。嵌套/数组 secret 草稿使用显式 keep，配置 patch 返回脱敏结果。进程 Job 绑定进程对象而非可复用 PID，无 Job 的 Windows worker 在工厂前拒绝；PID 复用/并发回收仅 mock 验证。

公共服务/存储/来源/路由选择集 138 项、后续新增定向单元、框架/插件各自直接单元通过；选择集有重叠，不累加为全量。前端类型与两窗口构建通过（仅编译，不启动浏览器），实际生成的两个 bundle 静态查验无声明派生的插件 ID/包名/旧字段；哈希分别为 `0781db2c5efb089faf9cb6d4fe064e67a15b2553f830867e62bdc2f041a9559a` 与 `0b37f152fe8d8914c3c4a826650dddb759b65a533b5124670414741f492bd61b`。构建仅有原有单文件体积提示，未为此额外拆包。

R7 的代码清理已实现并按代码清理完成勾选；许可矩阵与 NOTICE 工具链已按用户决定移除，仅保留根 `LICENSE`。当前仍没有锁定的发布 runtime/payload，发布证据未重建，`release_verified` 保持 false。未运行宿主冻结、真实安装/GitHub 下载、浏览器、设备或完整测试门禁；根历史通用回归仍有旧接口断言，不为其恢复已删 shim，也不宣称根全量通过。

## R8 终态负向验收记录（静态 + 联网拉 wheel，2026-10-19）

授权范围：静态负向验收，以及在 `Temp/opencode` 隔离目录联网下载 wheel；不冻结、不真实安装、不开浏览器、不做设备验收。以下结论仅限该范围，不是发布批准。

静态负向验收：对 `src/ohmymeme`、`packages/plugin-sdk/src`、`scripts`、`.github`、`config`、根依赖与工具清单、`src/webui` 扫描全部插件 ID、简称、entry 包名、专属依赖名及 `ADB`/`tdata`/`wxid`/`ABogus` 字面量，无违规。合法保留项为公共剪贴板/原生拖拽中的 QQ/微信 CF_HDROP 兼容说明、`style.css` 的“S3 拖拽”阶段命名、`config/plugin-manifest.json` 发行索引，以及 `LANCZOS`/`LANG` 的子串误报。`tests/architecture/test_plugin_neutral_host.py` 已固化为 4 个测试：原有身份检查、SDK 仅 stdlib、新增宿主清单与脚本无插件专属依赖（由各插件 `pyproject.toml` 派生）、新增更宽路径与短名检查（显式允许清单，每项带理由）。`"lan.push_file"` 测试键名改为中性的 `"remote.push_file"`。

联网联调（`pip download --only-binary`，win_amd64 + cp312，清华镜像）：`sync.s3`/`sync.r2` 的 boto3 闭包 7 个纯 Python wheel、`source.wechat`/`transport.lan` 的 cryptography 闭包、`source.douyin` 的 curl_cffi/gmssl 闭包均已取得，并用真实 wheel 跑通 `dependency_materializer.materialize`，输出通过 `isolated_runtime.payload_digest`。联调暴露并修复两处缺陷：纯 Python wheel 在原生目标标签下被误拒；`.data/scripts` 被一刀切拒绝导致 jmespath 无法物化。修复后 `tests/core` 487 项通过。

尚未解决：`tgcrypto` 1.2.5 在 PyPI 仅提供 cp37–cp311 的预编译 wheel，没有 cp312，`--only-binary` 下载失败。后续按用户选择走“预编译 wheel”路径：本机已装的 Visual Studio 2022 Build Tools（MSVC 14.44 + Windows SDK）经 `vcvars64.bat` 在 `Temp/opencode` 内从 sdist 构建出 `tgcrypto-1.2.5-cp312-cp312-win_amd64.whl`（未全局安装任何编译器），与 cryptography/Pillow/cffi/pycparser 一起经 `dependency_materializer.materialize` 物化，通过 `payload_digest`，并在 `-I -S` 隔离进程中仅从物化的 `site-packages` 完成 `ige256` 加解密往返。结论：该路径对 win_amd64 可行；linux_x86_64 与 macOS 目标仍需各自平台预编译（PyPI 同样无 cp312 wheel），未做。该 wheel 是本机构建产物，不入库、已清理，不代表发布制品。`gmssl` 3.2.2 的 wheel 只有 `License: BSD`，不含许可正文。各插件的依赖锁文件仍未写入仓库，因下载的第三方二进制不得提交。

不能宣称：真实冻结包、真实安装、浏览器与设备验收均未执行；原生 launcher 未编译；`release_verified` 仍为 false。R8 勾选仅代表静态负向验收和有限联调完成。

### Windows 本机原型验收（W1–W3，2026-10-19）

范围：仅 Windows x64 / CPython 3.12.10 / `cp312-cp312-win_amd64`；产物落在 `%TEMP%\opencode\w-stage`，不入库。运行时用官方 `python-3.12.10-embed-amd64.zip`（sha256 `4acbed6d…a3c3`）经 `build_runtime` 组装，未编译 launcher（源码运行不要求，冻结要求）。数据目录完全隔离到 `%TEMP%\opencode\w-probe`，未读取真实账号数据，未发起任何外部网络请求。

链路：`scripts/plugin_stage_windows.py` 为 10 个插件下载依赖闭包并构建插件 wheel，写依赖锁，打出“锁加 wheel”ZIP（Telegram 的 tgcrypto 用本机 MSVC 从 sdist 构建）；`scripts/plugin_device_probe.py` 经 `ExtensionHost.install_zip` 真实安装（走 prepare_zip、安装期依赖物化、commit），再用 `Supervisor` 启动 sidecar worker。

结果：10/10 插件安装成功、依赖由自带 wheel 物化、`can_use` 为真、worker 启动并初始化、退出后进程与 lease 全部回收。无副作用的 `inspect` 动作在 source.qqnt、source.qq-mobile、source.telegram、source.wechat、transport.lan 上真实调用成功（Telegram/微信仅指向探针沙箱目录）。sync.ftp、sync.s3、sync.r2、sync.webdav 只有 `test`（联网）与 `save-settings` 动作，source.douyin 只有写入型 `import` 任务，均未调用。

联调暴露并修复两处真实缺陷（均为只有真机运行才会发现）：(1) SDK `bootstrap.configure` 覆盖 `sys.path` 丢失 embeddable 的解释器目录，且 `check_module_origins` 误判冻结模块，导致 10 个 worker 全部 `environment_contaminated`；已让解释器目录入 `sys.path` 与允许根、放行 built-in/frozen、仍拒绝其下 `site-packages`/`Scripts`。(2) 安装目录名 `版本-64位指纹` 使 douyin 的 `curl_cffi.libs` DLL 路径达 265 字符超出 Windows 260 限制，加载失败；revision 的指纹截为 16 位十六进制，同一路径降至约 217 字符。

已知局限：Windows 路径预算仍紧，用户名很长或数据目录被移走时原生依赖可能再次超限，需要长路径支持或更短的安装根。非预期异常的回溯此前不落任何位置，已改为写 worker stderr（宿主转发为插件日志），协议响应仍不回传异常内容。以上均非发布批准，`release_verified` 仍为 false；设备验收 W4 需用户在场，尚未执行。

### Windows 真实 GUI 首轮验收（G1–G4，2026-10-19）

用户批准后，补齐 `plugin_device_probe.py --gui`，使用完整 `Container` / `OhMyMemeApp`、真实 Bottle、SQLite、系统 WebView2 和 W1 平台 ZIP；没有替换 `window.pywebview.api`，没有用普通浏览器代替桌面窗口。宿主 Python 3.12.14、pywebview 6.2.1，WebView2 155.0.4283.62；插件 sidecar 仍为独立 CPython 3.12.10。数据和证据位于 `C:\Users\abbey\AppData\Local\Temp\opencode\g-1019a`，实际原生 WebView2 Environment 的 `UserDataFolder` 已核对为该目录下的 `webview2`，主窗口和重建的设置窗口都使用它。

结论：**首轮未通过，W4 保持未勾选，`release_verified: false`。** 之前 10/10 无界面 worker 原型通过不能覆盖本次发现的真实 GUI 缺陷。

| 场景 | 结果 | 实际证据与边界 |
| --- | --- | --- |
| 完整主窗口、真实 Bridge 打开/关闭/重建设置窗口 | 通过 | CDP 附加应用自身目标，界面和 Bridge 就绪，非 mock |
| 实际 WebView2 profile 隔离 | 通过 | `gui-session.json` 记录原生环境路径、版本与 browser PID |
| 从设置页上传小 ZIP | 通过 | sync.ftp、source.qq-mobile、source.qqnt、sync.webdav 真实安装，均显示依赖已就绪 |
| 上传大 ZIP | 失败 | source.douyin 原始 11,445,118 字节 ZIP 的 `testzip()` 通过，UI 上传却导致服务端 `BadZipFile` / HTML 500；其余五个大包受同一路径阻断，未逐一重复上传 |
| 插件 iframe 初始化 | 失败 | FTP 静态 HTML/JS 均 200，但输入框禁用、等待初始化；被动消息观察确认 `postMessage` 抛出对象不可克隆错误 |
| 本地图片导入原生文件框 | 失败 | 点击真实“本地导入”直接提示“导入失败”，没有选择任何文件 |
| 合成无效依赖锁 | 通过 | UI 收到 JSON `lock_invalid` / HTTP 400，显示中文错误，已安装插件不受影响 |
| 卸载与重启保留 | 通过（空图库范围） | 通过真实界面确认卸载 WebDAV；重启后其余三个插件仍在，WebDAV 未恢复，自动测速关闭状态保留；图库原本为空，不能据此宣称有图片时的保真已验收 |
| 全局热键 | 受阻 | 一次 Windows 工具组合键未形成可确认的显隐往返，需要物理按键复核，不能据此直接判产品失效 |
| CDP 监听范围独立核对 | 受阻 | 回环 HTTP/WebSocket 可连接且启动地址参数为 127.0.0.1；本机原生 TCP 枚举未列出该监听，未将“只监听回环”独立核验标为通过 |
| 构建脚本原生确认、镜像测速/自定义镜像、剪贴板/原生拖出、无 CDP 原生复核 | 未执行 | 图片导入或共用插件界面受阻，不绕过失败，不放宽断言 |

三个阻断点已定位但本轮未擅自修复产品逻辑：

1. `presentation/desktop/routes/extensions.py:85` 在每次循环重新访问 `request.body.read(...)`。Bottle 0.13 的 `body` 属性每次访问都会 `seek(0)`，超过 1 MiB 的上传反复读取开头而损坏。`BadZipFile` 也未被通用 JSON 错误包装捕获，导致前端二次报 JSON 解析错误。
2. `frontend/settings-vue/features/plugins/ExtensionSlot.vue:74` 的 init 消息直接带 Vue 响应式插件/设置对象，真实 `postMessage` 无法 structured-clone，iframe 收不到 init。被动观察到的错误为 `Failed to execute 'postMessage' on 'Window': #<Object> could not be cloned.`；未向 Bridge 注入替代对象。
3. `presentation/desktop/api/pywebview_adapter.py:109–116` 把 `directory=None` 传给 `create_file_dialog`；安装的 pywebview 6.2.1 在 `window.py:541` 调用 `os.path.exists(directory)`，TypeError 被适配器捕获后返回 None，因而没有原生文件框。

安全与证据边界：启动时实际执行了应用的正常版本查询，设置页也有自身连通性检查，不宣称全程离线；未读取真实账号或连接真实同步/设备服务。普通设置保存会调用自启 setter（本轮值 false），目录隔离不阻止这种全局副作用，且未保留注册表前后快照，因此“系统配置零写入”不列为通过。默认镜像列表将 PyPI 显示在首位，与“官方始终最后回退”的文案存在不一致，未在本轮扩展为联网源排序验收。

退出与回收：通过本轮进程的原生关闭请求退出，随后用 `--resume` 重启核对持久化，再关闭。最后宿主退出码 0，宿主/记录的 WebView2 browser 进程均已退出，9537 不再可连接，`gui.lock` 已移除；证据和测试目录保留，未按进程名批量结束任何应用。首轮 PowerShell 包装报告退出码 1，但会话记录已关闭；第二轮单独保留子进程退出码确认是 0。

本轮代码改动仅为验收入口和可选 runtime 注入，相关 `tests/core/test_plugin_device_probe.py` 与 `tests/app/test_container.py` 共 22 项通过，定向 Ruff 通过，两窗口前端重建通过（仅已有体积提示）。未把这些单元结果或源码 GUI 结果作为冻结包/安装器/外部设备验收。

证据索引：`g-1019a/evidence/acceptance-summary.json`、`04-iframe-failed.json` / `.png`、`05-local-import-failed.png`、`05-07-results.json`、`08-restart.json` / `.png`、`large-zip-input.json`。修复三个阻断点后再做定向 GUI 复验，G2/G3 未满足的检查不提前勾选。

### 三项阻断修复与定向复验（2026-10-19）

用户明确授权修复后，分项复核并提交：

- `b7d787c8`：上传循环只获取一次 Bottle body 流；`BadZipFile` 转换为 HTTP 400 / `invalid_package` JSON，并提供对应中文提示。回归使用真实 `BaseRequest` 和不同内容的多块数据，避免周期性填充掩盖 seek(0) 重读。
- `758f0046`：init 消息在发送前生成纯 JSON 快照，消除深层 Vue Proxy；成功 postMessage 后才标记 ready。测试桩改用真实 `structuredClone`，不再无条件接收不可克隆对象；窗口来源、会话和动作校验未放宽。
- `13d7ea5f`：原生对话框的默认 directory/save_filename 使用空字符串，不再把 None 传入 pywebview 字符串参数；保留角色选择与文件过滤。打开、保存、目录三种调用补充回归。

定向检查：上传路由 15 项通过，安装错误与依赖前端 18 项通过，贡献协议前端 20 项通过，桥接契约及图库调用 25 项通过；前端类型检查通过，设置窗口重新构建通过。生产 Python 改动和上传路由回归的 Ruff 通过。`test_pywebview_bridge.py` 未改动的原有代码仍有 3 条 import/行长格式诊断，本轮未做无关重排，不宣称全仓 lint 或全量门禁通过。

真实 GUI 使用同一隔离目录和真实 Bridge/Bottle 复验，证据写入 `g-1019a/evidence/recheck`：

| 原阻断 | 复验结果 |
| --- | --- |
| 大包上传 | 六个原先受阻的大包和恢复安装的 WebDAV 共七个 ZIP 均从界面上传，全部 HTTP 200，列表补齐十个已安装插件并显示依赖就绪；未通过后台安装绕过上传路由 |
| 损坏 ZIP 的响应 | 合成 broken.zip 被 HTTP 400 / invalid_package JSON 拒绝，界面显示中文错误，已安装列表保持十项 |
| iframe init | FTP 表单真实显示“准备就绪”，字段已启用，主机字段可编辑；iframe 仍为 sandbox=allow-scripts |
| 本地导入文件框 | 原生 Windows 文件框真实弹出，通过 Windows 控件输入合成 PNG 的完整路径，导入后网格显示一张图；只读 SQLite 核对仅一条记录，缓存文件逐字节等于测试 PNG |

复验另发现独立问题：FTP UI 的“保存设置”为原生 submit 按钮，但 iframe 未声明 allow-forms，浏览器直接拦截表单提交，控制台明确报 `Blocked form submission ... the 'allow-forms' permission is not set.`，状态保持“准备就绪”。这是 init 修复后才可到达的后续流程，不是本轮三项修复未生效。保留失败证据 `04-separate-form-save.json`，未擅自扩大修改范围，更未放宽 sandbox；后续应在插件内改为显式脚本按钮调用。

本轮没有再次执行普通设置保存，也没有读取真实账号或连接同步服务。首次弹出的原生文件框会恢复 Windows 自身的最近目录，故文件框最近目录不属于应用数据目录隔离；只选择了临时目录中的合成图片，不导入最近目录中的其他文件。三个原阻断定向复验通过不代表所有插件动作、设备、热键、拖出、冻结或安装器验收通过；新问题未修，W4 继续保持未通过，release_verified 仍为 false。

退出后会话记录为 closed、宿主退出码 0，本轮宿主及记录的 WebView2 进程均不再存活，gui.lock 已移除；保留测试图片、数据库与证据。

证据：`recheck/summary.json`、`01-uploads.json`、`02-invalid-package.json`、`03-iframe.json` / `03-iframe-ready.png`、`04-separate-form-save.json`、`05-native-import.json` / `.png`。
