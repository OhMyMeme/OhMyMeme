# 插件解耦与架构改造执行记录

历史 P0–P6 有限解耦记录。下列 checkbox 和当时测试数字保持原样，不是当前严格插件化
R0–R8 的完成证明。现行授权与阶段以 [宿主零专属记录](plugin-neutral-host-implementation.md)、
[AGENTS](../AGENTS.md) 和 [SDK2](../packages/plugin-sdk/README.md) 为准；旧固定 UI/Bridge、
宿主供应专属依赖、宿主保留来源 helper 或 LAN 协议等过渡决定不得阻止当前完整迁出。

## Steps
- [x] P0：证据校正与平台、数据演进决策
- [x] P1：功能接线、资源生命周期和内部传输修复
- [x] P2：独立安装与运行依赖闭环
- [x] P3：统一插件状态与业务入口门控
- [x] P4：manifest、容器与同步状态所有权收敛
- [x] P5：表现层职责迁移与扩展调用收敛
- [x] P6：残留清理、文档与交付记录

## 范围与执行规则

基线：`ef6adb9b`。用户授权实施完整计划，允许通用扩展平台、独立插件拆分与增强插件系统，也允许调整 DB 身份模型、manifest、LAN 协议和存储布局；允许不代表必须同时升级全部格式。本轮不整体换栈、不建设市场、不自动联网安装依赖，不降低既有校验。

只使用 `roy/gpt-6.1-sol` 委派子任务。独立文件面可并行编写，主会话负责阶段复核与提交；子任务不自行提交、不覆盖其他任务文件。每阶段只提交已复核的明确文件，不使用全目录暂存。针对性单元测试属于实施检查；真实冻结构建、安装联调、浏览器和 LAN 集成测试未经单独授权不运行。未执行的验证明确记为待验证。

阶段依赖：P0 → P1；P1 后 P2 的导入边界与分发材料可分工；P3 在 P2 元数据/状态契约确定后接入；P4 manifest 可独立编写，合入时与 P2/P3 的容器装配对齐；P5 在这些所有权确定后迁出实现；P6 最后收敛。每阶段分别复核、提交。

## 网络最佳实践参考

- [PyPA entry points](https://packaging.python.org/en/latest/specifications/entry-points/)：入口声明属于安装元数据，发现与加载应分开；项目的版本目录 ZIP 不是已安装的 Python distribution，不能依赖全局 editable 包发现它。
- [PyInstaller hidden imports](https://pyinstaller.org/en/stable/when-things-go-wrong.html#listing-hidden-imports)：动态加载的模块必须显式收集，源码可导入不能证明冻结制品可导入。
- [VS Code contribution points](https://code.visualstudio.com/api/references/contribution-points)：UI 声明、命令实现与启用条件分离；本项目借鉴生命周期与声明方式，不照搬其全部平台。
- [Python 3.12 socket](https://docs.python.org/3.12/library/socket.html)：TCP 是字节流，recv 可能短读，sendall 与关闭语义必须由代理保持；内部 RPC 分块不应改变外部 LAN 协议。
- [SQLite transactions](https://www.sqlite.org/lang_transaction.html)、[backup](https://www.sqlite.org/backup.html)：DB 事务不能替代文件/DB 复合提交，保留 backup API 与显式恢复记录，不在长磁盘 I/O 期间持有写事务。
- [Python 3.12 os.replace](https://docs.python.org/3.12/library/os.html#os.replace)：原子替换只保证单个路径替换，使用同目录唯一临时文件、flush/fsync、replace，不把它宣称为跨文件系统或多文件事务。

## P0 实施边界

复核区分代码事实与制品推断。LAN 允许和拒绝均需修复实例接线；tgcrypto 有回退，不是必然断点；没有实际冻结运行前不得声称已验证 PyInstaller 插件可用。

平台沿用已有子进程、声明式扩展点和插件配置命名空间，补齐统一无副作用的可用状态、依赖声明与实际调用边界，不另造第二套 registry。官方固定 UI 暂作兼容呈现，先做到装载状态一致，再按真实消费方迁移，不引入无消费方的通用机制。

本轮保留现有 DB、manifest v4、备份格式及 LAN v1：当前故障来自调用接线、模块路径、资源所有权和状态不一致，尚不需要改变跨设备身份即可修复。稳定资产身份和路径分离、空目录迁移保真、目录改名身份跟随仍是后续数据演进需求，不以创建未消费的 UUID 列冒充完成。内部 RPC 采用有界字节分块，不改变手机端协议。

运行依赖选择明确的宿主基础集合过渡方案：插件实现仍独立安装，宿主冻结集合显式提供所需第三方模块与 SDK；安装元数据记录所需运行模块，目录查询不导入插件即可报告缺失。暂不建设原生 wheel 解析器/独立 Python 环境。此选择完成运行依赖闭环，不声称插件专属依赖已从宿主安装包全部剥离；gmssl 既有排除策略保持，抖音在不具备依赖的制品上明确不可用。

P3 的状态契约约定：保留 `available`、`enabled` 字段，新增 `configured_enabled`、`effective_enabled`、`pending_restart`、`compatible`、`can_use`、`reason`。统一目录读取安装元数据、启动启用快照和模块可用性，不调用 `ensure`、不执行插件。`can_use` 是业务门控的唯一判断；第三方声明式 UI/action 使用相同判断。保持启停重启生效，不添加没有 drain 支撑的热禁用。

R2 改为自包含实现，不允许借开发环境发现 S3 包；先消除未声明跨插件 import，不为单一代码复用建立依赖安装平台。官方 UI 组件可暂作兼容 renderer，由统一状态控制；现有第三方贡献与动作路径继续作为实际可消费扩展点，不将固定九项身份误认为全部平台能力。

数据调查补充：生产 pull 必须在同一 DB 事务中写入 `rel_path` 与最深唯一分组，恢复判据不能只检查 basename 已存在；P4 一并处理这些真实提交路径。存储切换的旧 sink/mover/watch 路径引用需在 P5 收口，不能仅替换 Container.assets 对象。空目录本地迁移与云端空目录往返是不同承诺，后者本轮不新增。

## 阶段结果

P0：已静态复核平台与数据方案，并读取上述官方资料。选择当前格式不变、统一状态目录、宿主明确基础依赖集合与独立插件实现；未运行实际冻结构建。后续结果记录具体检查范围与未执行项目，不以静态契约替代最终制品运行证据。

P1：确认 Bridge 已连接实际 LanServer 实例；LAN 启动采用代次占位，失败/超时后的晚返回不复活；监听失联触发收尾；禁用/缺失 IP 查询不拉起 worker。worker 心跳不再刷新业务活动，长会话与在途 RPC 保护空闲回收；LAN 内部 RPC 以 4MiB 分块，保持外部字节流。远端索引在创建/连接/关闭失败时清理临时文件，pull 早期失败推进 error 进度。相关 unit/mock 53 passed、4 deselected；未运行真实 socket、worker 进程或冻结制品。

P2：Telegram 校验、QQNT 路径推导走 inspect RPC；微信 helper 的宿主校验不再导入插件。R2 自包含，移除 S3 provider 包依赖。安装元数据保留 API 版本和 runtime_modules；两套冻结构建显式包含 ImportRuntime/boto3/botocore。开发环境显式安装测试源码包，CI 定义不受 editable 影响的隔离 ZIP 验证入口。本地仅执行导入边界单元 23 passed、依赖/打包/可选 crypto 静态与 mock 单元 41 passed；未运行隔离 ZIP 进程、实际构建或安装联调。宿主基础依赖供应为明确过渡方案，gmssl 仍排除。历史 staging-manifest/许可证矩阵尚未重生成，不作为本轮制品可用证明。

P3：Container 的 PluginCatalog 统一目录、当前有效启用态、依赖及加载失败原因；查询无副作用。Facade 在原生对话框前拒绝不可用插件，runtime 在 ensure 前二次接纳；版本变更阻止新调用并先停止旧 worker。两个窗口严格使用 can_use，未加载/状态失败不放行；来源、LAN、同步候选、菜单及自动同步共用状态，保留重启生效语义。前端针对性单测 75 passed、类型检查通过；后端目录/Bridge/变更接纳单元 7 passed，相关安装/导入边界单元合计 46 passed。未运行双窗口浏览器联调。

P4：manifest 格式唯一实现移到 core，app 只兼容导出；Container 显式注入并以实例 RLock 串行发布，使用唯一临时文件和原子替换。同步进度归实例，旧模块 API 仅在边缘保留，移除无消费者 registry 接线。pull 同一 SQL 事务更新目录、排序和唯一归属；journal v2 保存完整元数据期望，恢复核验 hash/目录/排序/成员而非仅 basename。manifest/格式直接单元 57 passed，pull 专项与既有单元 30 passed；整合后 Container/进度/恢复/边界相关单元 38 passed（这些数字存在重叠，不相加作全项目测试数）。旧 v1 journal 若停在无法判明提交结果的 metadata_committing，保留现场报 legacy_metadata_commit_unknown，不能自动判成功；需人工核验。未运行集成/制品测试。

P5：共享 AssetPaths 原位切根，已有 sink/mover 跟随；切换先排空 watcher，再取得 mutation，失败按 Config 提交状态恢复或前滚；本地迁移保留合法空目录。扫描、收敛与清单发布归 FolderSyncService，watcher 失败使用可取消退避重试，未发布清单保留 pending。存储/目录第一组单元 54 passed、恢复 9 passed；扫描收口后相关单元 49 passed。Bridge 的 128 个执行方法迁入 api/legacy.py，日志与公共辅助单一归属 api/shared.py，Facade 直接依赖实现；窗口兼容导出旧名称，删除设置返回后的死代码。全部 HTTP 回调真实迁入 routes 各模块，build_bottle_app 只创建应用、装钩子并按原顺序注册。上传读体/限额唯一实现在 routes.upload，不为满足位置偏好再复制到 security。桥接相关 unit/mock 90 passed、7 deselected；插件路由相关 33 passed，其他路由 18 passed；补充管理错误输入 3 passed、确认回执 3 passed。重复/过期确认明确返回失败，错误回调携带精确 confirm_id。以上组有重叠，不作全项目测试总数；未运行 GUI/HTTP 服务/真实 worker。

P6：删除旧 pull 不可达体与未消费的 QQ HTML/JS 资源；开发 CLI 惰性复用插件唯一算法，并保留有界分页/下载上限，不冒充用户 ZIP 入口。iframe SDK 只把 init 数据交给插件，Telegram 自己处理 tdata 字段。启动清理改为显式 Config 且只删除宿主拥有的临时索引，不通配用户 tmp 或恢复暂存。补齐实际工厂 ABI 版本拒绝、LAN 宿主协议依赖门控和 pull 回滚暂存清理。修正 README/AGENTS/结构地图及历史方案，移除不存在的类型检查目录；旧证据脚本明确其历史输入范围，保留许可证材料，未伪造新矩阵或批准。P6 直接相关单元检查分组为 22 passed、2 passed、SDK 1 passed，另有确认行为检查；静态 Ruff/Black 通过。两个 Vue 入口已构建更新本地产物，仍有单文件体积警告；这不是 GUI 或制品运行验收。

## 交付边界与后续验证

代码阶段已完成，最终复核仅检查 diff/路径/调用关系与提交内容，未启动额外验收脚本。没有运行完整项目门禁、实际冻结制品、隔离安装进程、GitHub 下载/安装、浏览器或设备 LAN 联调；CI 中新增的隔离 ZIP 入口也没有在本机会话中执行。上述项目不能标记已通过。

保留限制：宿主仍供应明确的共享基础依赖；抖音冻结运行受 gmssl 排除限制；旧 v1 模糊 pull 日志需要核验；历史 .omo 研究输入缺失；第三方许可矩阵与 NOTICE 证据链已按后续决策移除，仅保留根 LICENSE。本轮没有构建插件市场、自动依赖安装器或空壳通用平台，也没有为没有消费需求的身份列/格式升级增加迁移。
