# 宿主零专属插件内容：实施记录

## Steps
- [x] R0：全文件归属与接口冻结
- [x] R1：SDK v2、配置、动作与任务公共边界
- [x] R2：独立 worker、依赖 payload 与隔离原型
- [ ] R3：Telegram 完整纵向迁移
- [ ] R4：其他来源及手机版 QQ 迁移
- [ ] R5：四同步后端专属内容迁移
- [ ] R6：完整 LAN 功能迁移
- [ ] R7：删除全部过渡路径，重建测试/分发归属
- [ ] R8：终态负向验收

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

宿主专属 Telegram 删除与其余来源共用 Bridge/UI/生成矩阵，工作树中已完成移除；这些共享生成物按 R4 统一收口，避免迁回任何专属 shim。R3 勾选待共享删除提交完成，不把插件侧提交单独冒充全部宿主边界已经发布。

### R4：其余来源插件与工具归属

QQNT、抖音、微信和新增手机版 QQ 均已迁为自有 SDK2 动作、配置、iframe 与测试。QQNT 自持昵称/KV、库内导入及外部导出策略；抖音 Cookie 仅为瞬时参数；微信自持 helper 获取/哈希/偏移/账号/WAL/CDN；手机版 QQ 自持 ADB 获取、帮助、设备等待、图片整理与 ZIP 导出。宿主不再提供这些专属 callback。

微信 CMake/C++/offsets 的新旧内容经 LF 归一化逐字节相等后移除旧副本，保留在插件 tools/resources；不是 EXE 来源或发布许可证明。ADB 帮助保留各厂商与排错内容并改为插件工具说明。ADB 下载恢复为显式用户触发的原能力：有摘要时校验，未提供摘要时明确无发布摘要证明，而不以新增空 SHA 永久禁掉功能；单纯状态查询不联网。微信原有 helper 摘要保护未放宽。

各插件直接 Python 与内存 iframe 单元通过，后续 ADB 下载/取消/归档修订亦用 mock 验证；没有运行实际 ADB、微信 helper、真实账户、网络、设备、浏览器或安装。宿主来源删除、生成物与根测试已在工作树复核；因与 R5 的公共设置/固定投影删除共用文件，R4 勾选待该共享收口提交完成。
