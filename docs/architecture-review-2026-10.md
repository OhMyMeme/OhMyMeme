# 架构与依赖评估（2026-10-21）

评估对象：分支 `architecture-optimization`，工作树提交 `5067f924`，版本 `0.6.3`。
本文件是对"模块划分、依赖选择、架构与设计是否符合当前主流优秀实践"的静态评估，
不是发布批准，也不替代 `docs/plugin-neutral-host-implementation.md` 的验收边界。
证据口径：只读源码、配置、测试与文档；未运行 pytest、vitest、Playwright、构建或应用，
因此文中"会卡顿""可能不退出""可被利用"均为代码路径推演，不是运行期观测结论。
工作树中 `AGENTS.md`、`core/config.py`、`app/container.py` 及两个测试文件的未提交改动
（自定义存储目录回退）属于其它工作，不在本次范围内。

## 0. 结论速览

- 总分 3.3 / 5。工程深度明显高于分数，扣分主要来自"重构中间态"：文档承诺与运行实现脱节、
  同一能力存在两套真源、交付链不可复现。
- 分层方向正确：`core/domain`、`core/ports`、`core/adapters`、`app`、`presentation` 的意图清晰，
  但只有"图库读模型"这一条端口-适配器链路真正闭合，其余端口与领域对象尚未被生产代码消费。
- 插件平台是相对最成熟的一块：描述符唯一真源、注册与声明强一致、独立 sidecar、wheel 哈希锁、
  fail-closed 启动，达到主流插件体系的合格线；短板在运行期状态成本、超时回收与能力校验。
- 最严重的问题是功能回归而非设计理念：备份与恢复在设置页仍可进入，但对应 Bridge 方法、
  `TaskKind` 成员与服务装配都不存在，属于发布阻断。
- 表现层安全基座（回环绑定、Host/Origin/Sec-Fetch-Site、契约化 Bridge、iframe 沙箱）扎实，
  但缺少应用层令牌与文档 CSP；同时 `AGENTS.md` 记载的多线程服务器、贡献者缓存、缩略图原子写
  三项加固在当前代码中缺失。
- 交付链是最大短板：Python 依赖四份真源、无锁、无哈希；`pip install .` 因依赖未发布的 SDK 必然失败；
  发布流水线的 action 固定、权限、构建输入与许可声明均不一致。

判定分布：P0 1 项，P1 14 项，P2 18 项。P0 定义为"发布阻断（核心功能不可用、数据丢失或安全边界失效）"，
P1 定义为"结构性风险，进入真实使用后会造成明显故障或维护成本"，P2 为"局部债务与一致性问题"。

## 1. 范围与方法

### 1.1 审查切片

| 切片 | 范围 | 主要问题 |
| --- | --- | --- |
| 领域与持久化 | `core/domain`、`core/ports`、`core/adapters`、`database`、`imports`、`manifest`、`recovery`、`app/library*`、`folder_*`、`pull_commit_service`、`backup` | 端口是否真实收窄、事务与恢复、索引与 N+1 |
| 应用与并发 | `app/container`、`bootstrap`、`operations*`、`remote_mutation_coordinator`、`services/sync`、`services/updates`、`services/lifecycle` | 组合根、锁与租约、关闭顺序、取消语义 |
| 插件平台 | `packages/plugin-sdk`、`app/extension_*`、`core/plugins/**`、插件协议与打包脚本 | 契约、隔离、供应链、生命周期、可观测性 |
| 表现层与安全 | `presentation/desktop/**`、`core/schemas/bridge.py`、HTTP 路由、iframe 资源路由 | 本地威胁模型、CSP、Bridge 边界、路径安全 |
| 前端 | `frontend/main`、`frontend/settings-vue`、`frontend/shared`、Vite/TS 配置、前端测试 | 组件与状态边界、虚拟化、类型、可访问性 |
| 工具链与交付 | `pyproject.toml`、`requirements*`、`setup.py`、`mise`、CI、构建脚本、文档组织 | 依赖锁定、可复现构建、测试分层、发布姿态 |

### 1.2 基准来源

以下页面在本次审查中实际抓取成功，用作判据而非装饰：

- Alistair Cockburn, Hexagonal Architecture — <https://alistair.cockburn.us/hexagonal-architecture/>
- Martin Fowler, Repository / Unit of Work — <https://martinfowler.com/eaaCatalog/repository.html>、<https://martinfowler.com/eaaCatalog/unitOfWork.html>
- Mark Seemann, Composition Root — <https://blog.ploeh.dk/2011/07/28/CompositionRoot/>
- 12-Factor App: Disposability / Concurrency / Logs — <https://12factor.net/disposability>、<https://12factor.net/concurrency>、<https://12factor.net/logs>
- SQLite WAL 与事务 — <https://www.sqlite.org/wal.html>、<https://www.sqlite.org/lang_transaction.html>
- OWASP ASVS 5.0 — <https://owasp.org/www-project-application-security-verification-standard/>
- MDN CSP — <https://developer.mozilla.org/en-US/docs/Web/HTTP/Headers/Content-Security-Policy>
- Vue 3 Style Guide — <https://vuejs.org/style-guide/>
- virtua 文档 — <https://raw.githubusercontent.com/inokawa/virtua/main/README.md>
- WCAG 2.2 SC 2.5.7 / 2.4.11 — <https://www.w3.org/WAI/WCAG22/Understanding/dragging-movements.html>、<https://www.w3.org/WAI/WCAG22/Understanding/focus-not-obscured-minimum.html>
- PyPA, Writing your pyproject.toml — <https://packaging.python.org/en/latest/guides/writing-pyproject-toml/>
- pip, Secure installs — <https://pip.pypa.io/en/stable/topics/secure-installs/>
- GitHub Actions secure use — <https://docs.github.com/en/actions/reference/security/secure-use>
- Semantic Versioning 2.0.0 — <https://semver.org/>
- JSON-RPC 2.0 — <https://www.jsonrpc.org/specification>
- VS Code Extension Manifest — <https://code.visualstudio.com/api/references/extension-manifest>
- Keep a Changelog 1.1.0 — <https://keepachangelog.com/en/1.1.0/>
- Nygard, Documenting Architecture Decisions — <https://cognitect.com/blog/2011/11/15/documenting-architecture-decisions>

## 2. 基线事实

静态计数，参数化用例的实际执行数会更高：

| 项 | 数值 |
| --- | --- |
| 宿主 Python | 115 个文件，20,697 行 |
| 宿主测试 | 84 个文件，962 个 `def test_` |
| SDK | 1,733 行（纯 stdlib） |
| 插件 | 10 个包，46 个 Python 文件，11,524 行（不含 `build/`） |
| 前端 | 43 个 `.vue`/`.ts`，8,415 行 |
| 质量门 | ruff + black、basedpyright（白名单 15 个路径）、pytest、vitest、Playwright、架构/契约测试、产物契约 smoke |
| 运行时依赖 | pydantic、Pillow、pywebview、pystray、pyperclip、bottle、keyboard、pynput、cryptography、pypinyin、watchdog、pyinstaller |
| 前端依赖 | vue 3.5、naive-ui 2.45、virtua 0.53、@lucide/vue 1.55、vite 6、vitest 4、TypeScript 5.9 |

设计文档密度很高（`AGENTS.md` 约 6.3 万字符、`docs/` 16 份计划/协议文档），
这既是资产也是风险：约束写在文档里，但缺少 ADR 与自动漂移检查，重构后容易失真。

## 3. 分层评分

| 维度 | 评分 | 判断 | 依据 |
| --- | --- | --- | --- |
| 分层与依赖方向 | 3.5 | 部分符合 | 目录意图清晰、`core` 不依赖外层有测试守住；但端口/领域对象多数未被生产代码使用，`services` 与 `app` 双向依赖 |
| 持久化与一致性 | 3.5 | 部分符合 | 导入/pull/迁移 journal 达到优秀水准；写事务缺少统一回滚，索引与唯一约束不足 |
| 应用服务与并发 | 3.5 | 部分符合 | 租约、代次、取消语义扎实；两套资源账本、关闭超时与错误折叠是结构性缺口 |
| 插件平台 | 4.0 | 符合主流 | 描述符、隔离、供应链完整性领先；运行期状态成本与强制回收不足 |
| 表现层与本地安全 | 3.0 | 部分符合 | 基础面扎实；缺应用层认证与 CSP，服务器实际为单线程，Bridge 反射面未收口 |
| 前端架构 | 3.5 | 部分符合 | 虚拟化与竞态模型高于平均；上帝组件、模块级单例、设置窗口无类型 |
| 工具链与交付 | 2.5 | 不符合 | 前端锁定合格；Python 无锁、四份真源、安装契约不可用、构建输入未锁 |
| 文档与演化 | 2.5 | 部分符合 | 计划文档丰富；`AGENTS.md` 已出现与代码相反的三处声明，无 ADR，变更日志非标准形态 |

总分 3.3 / 5。该分数是按第 3 节各维度定性判断后的加权印象，不是可复算的算术平均；
它不代表"设计差"，而是代表"设计意图与当前可运行实现之间有一段明显的中间态"。

### 3.1 领域与持久化

做得好的部分：

- 内容寻址 + 临时文件 `flush + fsync + os.replace`，目标已存在时校验哈希
  （`core/adapters/filesystem/atomic_repository.py:29-118`）。
- 导入、pull、存储迁移三套 write-ahead 恢复：阶段机、marker 白名单、非法 marker fail-closed、
  跨卷复制哈希校验（`core/imports.py:231-272`、`app/pull_commit_service.py:113-145`、`core/recovery.py:200-354`）。
- manifest 格式单点实现，读 2/3/4、写 4，拒绝重复 key、非有限数、控制字符、未配对代理与 `unsafe_dir`
  （`core/manifest_format.py:69-212`）。
- 图库读模型的端口-适配器链路真实成立：`core/ports/library.py` → `core/adapters/sqlite/library.py` →
  `app/library.py`，`Container` 单点装配（`app/container.py:68-74`）。

主要缺口：

- 事务边界散落在 30 多个 `execute → commit` 方法里，约 20 处没有 `try/except: rollback`；
  `set_collection_members` 先删后插（`core/database.py:622-635`），失败后的同线程 `commit()`
  会把已删除的成员关系持久化（P1-4）。
- 导入管线每批结束重建整个 manifest（`core/imports.py:269`），而目录扫描逐文件调用该管线
  （`app/folder_sync.py:399-403`），首次扫描 N 个文件等于 N 次全库投影与原子写（P1-6）。
- 首屏与分组树存在 N+1：每行一次 `is_favorite`（`app/library_queries.py:255`），每层重新取分组、
  每组一次 `count()`（`app/library_queries.py:202-218`），manifest 每个分组节点再查全表
  （`core/manifest.py:39,44`）。
- 索引只有 4 条，缺 `meme_collections(collection_id)`、`collections(parent_id)`、
  `collections(name,parent_id)`、`memes(sort_order)`（`core/adapters/sqlite/schema.py:106-111`）。
- 远端元数据有两套语义：`apply_remote_metadata` 做并集追加成员，`apply_remote_pull_metadata`
  以 `dir` 实现唯一归属；扩展回调走前者（`app/container.py:174-185`），与"目录即真源"冲突（P2-4）。
- `core/domain` 的值对象、查询对象、同步计划只被自己的测试引用；生产仍是 dict 行与 TypedDict。
  `core/ports/sqlite.py:6` 反向导入适配器且无人实现（P2-1、P2-2）。

### 3.2 应用服务与并发

做得好的部分：

- mutation 非阻塞准入、代次、worker barrier、transcript（`app/remote_mutation_coordinator.py`）。
- "取消只请求停止"被严格遵守；先登记资源再阻塞，子进程先 terminate 再 kill 并按 deadline 收敛
  （`app/operation_runtime.py`、`app/operation_shutdown.py:61-83`）。
- `LifecycleService` 恰好一次关闭，用 `ExceptionGroup` 汇总失败（`services/lifecycle.py:54-87`）。
- `FolderWatch` 的去抖、串行、补跑、可注入 watcher、排空返回值，是并发协调的好样板
  （`app/folder_watch.py:49-200`）。

主要缺口：

- `ShutdownReport` 只统计 `OperationRecord` 的 lease，看不到 `RemoteMutationCoordinator` 的活动租约；
  桥接线程持有 mutation 时关闭会先关 DB/config 再抛 busy，并把 `_closed` 置真（P1-5）。
- `timed_out` 只记录不阻断；任务线程与 pywebview js_api 线程均非守护，超时后进程可能不退出，
  超时线程还可能访问已关闭连接（P1-5）。
- `LibraryService._persist*` 把 busy/conflict/OSError/sqlite3.Error 全部折叠为 `False` 且不写日志
  （`app/library.py:529-575`），用户与维护者都无法区分"正忙""已删除""磁盘错误"。
- `Container` 同时是装配点、扩展回调实现者与关闭状态机，`close()` 还接受表现层对象并按位置索引取窗口
  （`app/container.py:246-291`）。
- `services/sync/service.py` 1,460 行混合进度、运行时、push、pull、删除、清理六类职责，并保留
  一套不在生产路径的 `_pull_worker`；`services` 与 `app` 双向依赖且没有架构测试约束（P2-10）。

### 3.3 插件平台

做得好的部分：

- 描述符唯一真源且解析严格：拒绝重复键、未知字段、越界相对路径、非有限数（`packages/plugin-sdk/src/ohmymeme_plugin_sdk/descriptor.py:13-51`）。
- 注册与声明强一致：`Registrar.freeze()` 要求集合完全匹配，`dispatch` 从冻结映射取处理器，不做任意 `getattr`
  （`registry.py:23-86`）。
- 独立 sidecar：`-I -S -u -B`、封闭 `sys.path`、拒绝宿主命名空间、入口必须在包 payload 内、缺运行时 fail-closed
  （`bootstrap.py:27-98`、`isolated_runtime.py:145-265`）。
- 供应链：wheel 锁 `sha256`、标签匹配、归档结构校验、原子换入、安装期构建需原生确认
  （`dependency_materializer.py:232-479`、`dependency_build.py:142-232`）。
- 设置命名空间、`x-secret` 显式 set/keep/clear、旧配置原始字节归档与幂等迁移（`settings_store.py:60-380`）。
- 宿主品牌中立有架构测试固化（`tests/architecture/test_plugin_neutral_host.py`）。

主要缺口：

- `status()` 对每个插件整包 payload 逐文件 SHA-256，且 `_start()` 在宿主全局锁内执行该操作
  （`app/extension_host.py:131,208-214`、`core/plugins/isolated_runtime.py:73-92,195`）。
  设置页每次刷新、每次动作准入都重复磁盘 I/O，并串行化所有插件（P1-7）。
- 请求型动作超时后只发取消、不强制回收；worker 调用本身无 deadline，卡死插件会永久 `plugin_busy`，
  连卸载/升级都失败（P1-8）。
- `uses` 只在描述符格式层与调用时校验，安装与 `can_use` 不核对宿主是否提供该服务/版本；
  服务权限只到服务名，`library@1` 同时包含读写，动作启动时注入全部解密设置（P1-9）。
- `context.log` 与 worker stderr 在宿主被静默丢弃（`app/extension_host.py:410-421`），
  错误码在边界退化为 Python 类名（`extension_host.py:334`、`routes/extensions.py:32-37`）（P1-10）。
- 宿主与 SDK 各有一套分帧实现，宿主 `readline` 无上界且内部错误文本回传对端（P2-12）。
- UI 入口父目录约束只在打包器里，安装侧未复用；版本号不要求 SemVer，版本列表按字符串排序（P2-13）。

### 3.4 表现层与本地安全

做得好的部分：

- 只绑 `127.0.0.1` 随机端口，Host 校验带端口一致性与畸形值 fail-closed（`security.py:13-23`）。
- POST 校验 Origin 精确匹配与 `Sec-Fetch-Site != cross-site`；全局 `nosniff`、`Referrer-Policy`、
  普通响应 `X-Frame-Options: DENY`、`/api/` `no-store`（`bottle_app.py:9-36`）。
- Bridge 双端契约严格：`extra="forbid", frozen, strict`、方法白名单、参数个数、输出投影
  （`core/schemas/bridge.py:15-431`），并有契约测试冻结方法清单。
- 外部抓取统一走 `FetchPolicy`：scheme/长度/重定向策略、DNS pinning、HTTPS 禁降级、总超时、
  内容长度与魔数/哈希校验（`core/adapters/fetch_policy.py`）。
- 插件 iframe 用 `sandbox="allow-scripts"`（无 `allow-same-origin`），校验 `event.source`、会话、请求去重、
  动作归属、plugin/generation（`ExtensionSlot.vue:54-128`）；资源路由限定在声明入口目录。
- 上传限制同时校验 `Content-Length` 与真实读取长度、文件数与 base64 合法性（`routes/upload.py:12-55`）。

主要缺口：

- 本地 HTTP 没有应用层凭据，回环即可信。Host/Origin 只约束浏览器，非浏览器客户端可伪造；
  同机任意进程可 POST 安装（含 `allow_build=1`）、invoke、存储切换（P1-1）。
- 两个窗口 HTML 响应没有 CSP，也没有 `frame-ancestors`，仅靠 X-Frame-Options（P1-2）。
- `bottle.run` 未传 `server`/`server_class`，实际是 wsgiref 单线程，与 `AGENTS.md:286` 相反；
  慢请求会阻塞全部路由，半截请求可长期占住唯一线程（P1-3）。
- Bridge 的实际分发由 pywebview 的反射式 `get_nested_attribute` 完成，不过滤下划线；
  页面脚本一旦执行，可绕过项目侧方法表（P2-11）。
- 同源中继远端 SVG 原样返回；作为 `<img>` 安全，但被顶层打开时会成为同源文档（P2-14）。
- `delete_all_local` 只 `iterdir()` 删除根目录文件，目录化后子目录原图会残留并在下次扫描"复活"（P2-15）。
- 异常文本多处直接回传前端，日志缓冲常开 DEBUG 且可被前端字符串注入（P2-16）。

### 3.5 前端

做得好的部分：

- 虚拟化集成与 virtua 文档一致：唯一滚动容器、`overflow-anchor: none`、`startMargin` 吸收头部、
  固定行高、缺失 `ResizeObserver` 时显示不可用提示（`MainWindow.vue:1814-1824,2107-2120`、`style.css:333-342`）。
- 交互数学抽成无 Vue/DOM 依赖的纯函数并有 10 条单测（`features/sorting/gridInteraction.ts`）。
- `useMemes` 用 `lifeGen/pageEpoch/queryGen/rangeGen` + pin 令牌处理异步补页竞态，39 条纯逻辑用例
  覆盖远跳、短页、pin 暂缓、失败重放，超过一般项目投入（`useMemes.ts`、`tests/frontend/meme_cache.test.ts`）。
- 扩展状态 fail-closed，无高频轮询，按 focus/visibility/变更事件刷新（`shared/extension-state.ts`）。
- 无障碍基础较好：焦点环、Enter/Space、`aria-pressed`、图标 `aria-label`、reduced motion、回顶焦点归还。

主要缺口：

- `MainWindow.vue` 2,206 行、115 个顶层函数，同时承担测量、框选、拖拽、右键动作、导入、窗口拖动、
  启动与更新流程（P1-14）。
- `useMemes` 的全部状态在工厂函数外，是模块级单例；`search()` 会把 `disposed` 复位，
  防抖定时器未在卸载时清理，卸载后可被再次触发（`useMemes.ts:53-108,837-842`）（P1-14）。
- `rows` computed 依赖 `total` 与每个 `slot(i)`，每次补页重建全部行对象与 key，数据源本身是 O(total)（P1-14）。
- 设置窗口 Bridge 全部 `any`，与主窗口的生成 DTO + 方法表形成两级类型水位（P2-18）。
- 排序无键盘/单击替代路径（WCAG 2.2 SC 2.5.7）；网格 `role="button"` 内嵌可聚焦按钮、
  分组树缺 `role="tree"` 父级、浮动工具栏遮挡焦点（P2-17）。
- 主色实心按钮 3.26:1 低于 AA，项目已在文档中承认该取舍；交付对外宣称无障碍时仍是实质缺口。
- E2E 仅 Chromium、5 个用例，未覆盖真实 virtua 行卸载/重挂、设置保存链路与键盘路径。

### 3.6 工具链与交付

做得好的部分：

- 前端 `package-lock.json` v3 + integrity，CI 全部 `npm ci`；`mise.lock` 对 Python/Node 逐平台 checksum。
- `check.yml` 的 action 按 40 位 SHA 固定、顶层只读权限；插件测试用动态 inventory 生成矩阵，
  每包独立 venv，`fail-fast: false`。
- nightly 有仓库守卫与 prerelease 标记，更新器明确跳过 prerelease/nightly。
- 更新下载校验资产哈希；产物契约 smoke 用源码断言检查六个产物的文件名/架构/入口点。
- 架构边界与 Bridge 契约被固化为测试，尤其适合当前插件化重构阶段。

主要缺口：

- `pyproject.toml` 没有 `[project]` 与 `[build-system]`，元数据全在 `setup.py`；`setup.py` 依赖未发布的
  `ohmymeme-plugin-sdk`，干净环境 `pip install .` 必然失败，CI 从未验证（P1-11）。
- 依赖四份真源且互相矛盾：`requirements.txt`、`requirements-dev.txt`、`setup.py`、`environment.yml`；
  `uv.lock` 是 52 字节空壳且被忽略；`-e ./packages/plugin-sdk` 使哈希模式不可成立（P1-11）。
- `Pillow>=10.0.0`、`cryptography>=41.0.0` 的下界本身允许已知漏洞版本；项目直接解析不受信任图片（P1-12）。
- `build.yml`/`nightly.yml` 用可变 action tag、无顶层 `permissions`、无 `concurrency`/`timeout`；
  `choco install innosetup` 未锁版本，构建期从 `main` 分支裸下载 `.isl`、无哈希（P1-13）。
- 测试只在 Ubuntu 跑，Windows 专属 ctypes 六个文件既整文件排除类型检查也无测试；
  E2E 只 Chromium，而 Linux/macOS 运行时是 WebKit。
- 无覆盖率、无 `[tool.pytest.ini_options]`、无 `conftest.py`；`HISTORY.md` 非 Keep a Changelog，
  `docs/` 无 ADR，`Makefile` 与 `mise` 双份且已陈旧。
- 分发包不含第三方许可清单，但内含 LGPL-3.0 的 pystray/pynput；需在发布环节给出替代说明。

## 4. 关键发现

### 4.1 P0

#### P0-1 备份与恢复在运行期不可达

- 事实：设置页仍挂载备份分组并调用 `backup_get_info`/`backup_create`/`backup_restore`
  （`presentation/frontend/settings-vue/app/SettingsShell.vue:41,122`、
  `features/backup/BackupGroup.vue:57,84,94`）。
  但 `src/ohmymeme/presentation/desktop` 与 `core/schemas/bridge.py` 中没有任何 `backup` 方法；
  `BackupService` 在 `src/` 内无实例化点（仅 `app/backup.py:208` 定义）；
  其 `start()` 引用 `TaskKind.BACKUP_CREATE/BACKUP_RESTORE`（`app/backup.py:276`），
  而枚举只含 5 个 `SYNC_*`、`UPDATE_*`、`CACHE_RESCAN`（`core/domain/sync.py:15-23`）。
- 影响：设置窗口的 `api()` 在桥方法不存在时直接返回 `null`（`settings-vue/shared/bridge.ts:57-66`），
  因此用户点击"立即备份/恢复"是静默无响应，没有错误提示也没有日志线索；即使补上 Bridge，
  第一次调用也会 `AttributeError`。文档与 README 仍把备份描述为现行能力，属于发布阻断级回归。
- 建议：二选一并写进 ADR——(a) 接线：补 `TaskKind` 成员、`Container` 装配 `BackupService`、
  在 Bridge 方法表/契约中增加三个方法并补回契约测试；(b) 明确下线：移除设置页分组与文档描述，
  保留算法模块但标注未接线。不要保留"UI 在、后端无"的中间态。
  同时增加一条"前端调用名集合 ⊆ Bridge 方法表"的契约测试，防止下一次删方法再次静默失败。
- 工作量：S（下线）或 M（接线）。

### 4.2 P1

#### P1-1 本地 HTTP 没有应用层认证

- 事实：`bottle_app.py:9-21` 只校验 Host/Origin/Sec-Fetch-Site；`window_manager.py:465-470`
  启动服务时无 token/session。HTTP 路由只注册 pages/contributors/extensions/media/upload 五组
  （`window_manager.py:445-461`），其中安装、卸载、invoke、上传均为无鉴权 POST
  （`routes/extensions.py:72-179`、`routes/upload.py:25-67`）。
  `delete_all_*` 与存储切换 `apply_storage_dir` 是 pywebview `js_api` 方法
  （`api/legacy.py:760,966`、`core/schemas/bridge.py:579,629`），只能由页面脚本触达，不走 HTTP。
- 影响：前提是同机代码执行（同机其它用户、被投放的恶意程序、脚本）。非浏览器客户端可打 HTTP 路由，
  以应用用户权限安装带构建脚本的插件、调用插件动作、写入任意上传内容；页面脚本经 Bridge 还可
  切换存储目录、清空元数据。不是远程可利用漏洞，但"回环即可信"不满足 ASVS 5.0 3.5.1/3.5.2
  对敏感功能"确认请求来自应用自身"的要求。
- 建议：进程启动生成一次性随机 token，仅经页面注入交付；所有 `/api/**` 写操作要求
  `X-OhMyMeme-Token` 常量时间比对，缺失即 403。该 header 不在 CORS 安全列表，天然阻断浏览器跨站。
- 工作量：M。

#### P1-2 窗口文档没有 CSP，也没有 frame-ancestors

- 事实：`bottle_app.py:23-36` 只有 nosniff/Referrer-Policy/XFO/no-store；CSP 只出现在插件资源路由
  （`routes/extensions.py:237-242`）；`src/webui/vue.html`、`vue-settings.html` 无 meta CSP。
- 影响：桌面 WebView 内文档与原生 Bridge 同处一个信任域，CSP 是注入类缺陷之后唯一还能阻断原生能力的纵深防御。
  XFO 已被 ASVS 3.4.6 视为过时，应以 `frame-ancestors` 为准。
- 建议：为两个 HTML 响应加 `default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; font-src 'self' data:; base-uri 'none'; object-src 'none'; frame-ancestors 'none'; form-action 'none'`，并补契约测试。
- 工作量：M。

#### P1-3 多线程服务器与两项加固在当前代码中缺失，文档未同步

- 事实：`window_manager.py:463-470` 的 `bottle.run` 未传 `server`/`server_class`，实际是 wsgiref 单线程；
  `rg server_class|ThreadedWSGIServer` 在 `src/` 无命中。`AGENTS.md:286` 声称使用
  `_ThreadedWSGIServer`；历史记录显示该实现曾在 `ede60f2f` 引入、在 `b3d0062c` 移除
  （本次用 `git log -S` 核对，不作为代码内证据）。
  `routes/contributors.py:14` 明确注释"不引入 TTL 或额外缓存"，与 `AGENTS.md:287` 的 1h 单飞缓存相反；
  `presentation/desktop/media.py:61` 直接 `write_bytes`，与同段的"临时文件 + os.replace"相反。
- 影响：慢路由（外网抓取、现场缩略图）阻塞所有静态资源与接口；半截请求可长期占用唯一处理线程。
  三项"已加固"声明不可核查，会误导后续安全审查与回归范围。
- 建议：恢复线程化 WSGI server 并为请求加读超时；缩略图恢复原子写；贡献者接口补 TTL 单飞或修正文档。
  注意线程化会放大现有的 `media.py:35-43` 无上限 `_file_cache` 与无锁缩略图生成，两者必须同批修：
  缓存加 LRU 上限，同一 `(meme_id,size)` 的生成加锁或走"临时文件 + 独占 rename"。
  同时以代码为准修 `AGENTS.md`，并在 PR 模板要求安全改动同步该段。
- 工作量：S。

#### P1-4 写事务缺少统一回滚，"先删后插"可半提交

- 事实：`core/database.py` 中 `delete_memes`（272-284）、`update_meme`（309-314）、
  `create_collection`（440-466）、`set_collection_members`（622-635）、`delete_collection`（687-694）、
  `rename_collection`（696-702）、`record_use`（1199-1219）等均 `execute → commit` 直落；
  `set_collection_members` 先 `DELETE` 再逐条 `INSERT`。调用方 `LibraryService._sync_members`
  （`app/library.py:411-417`）失败后回滚文件时会调用 `db.update_meme`；当本次确实发生过文件移动时，
  其 `commit()` 会提交此前未回滚的删除。更一般地，同线程后续任意写方法的 `commit()` 都会提交悬挂的 `DELETE`。
- 影响：成员关系可能丢失。`FolderRebuilder` 下一轮会按磁盘重建，故可自愈；但同一路径也说明事务边界
  没有一处收口，任何新增写方法都会重复这个风险。
- 建议：为 `MemeDB` 增加统一 `transaction()` 上下文（`BEGIN IMMEDIATE` + 异常回滚 + 提交），
  所有 DML 走它；至少先修 `set_collection_members`/`delete_memes`/`update_meme`，
  并在 `LibraryService` 捕获 `sqlite3.Error` 时显式 rollback。
- 工作量：M。

#### P1-5 关闭契约看不到另一套租约，超时不阻断

- 事实：`ResourceInventory` 的 database/config lease 来自 `OperationRecord`（`app/operation_shutdown.py:86-100`）；
  `RemoteMutationCoordinator` 独立持有写租约（`app/remote_mutation_coordinator.py:110-134`），
  不通知协调器；`Container._drain_close` 只在 `shutdown_blocked` 时阻止关闭，否则先关 DB/config，
  再在 `finally` 关闭 mutation（`app/container.py:261-291`）。
  任务线程 `daemon=False`（`app/operation_coordinator.py:108-113`），超时后只记入 `timed_out`。
- 影响：用户在存储迁移或扩展元数据提交期间关闭窗口，可能在 writer 仍活动时关闭 DB，
  并把 `_closed` 置真、泄漏 data-root 声明（`remote_mutation_coordinator.py:177-188` 的 busy 抛出
  发生在 `_HELD_ROOTS.pop` 之前）。超时任务还可能继续访问已关闭连接；非守护线程存在时进程可能无法退出，
  该点需运行期验证。
- 建议：把 mutation 活动租约纳入 `ShutdownReport`；`close()` 遇 busy 时保持 `_closed=False`；
  顺序固定为"停止准入 → 排空 mutation → 排空任务 → 关 worker → 关 DB/config"；
  `timed_out` 与未排空线程/进程一并视为 blocked，二次超时走显式强制退出并记录证据。
- 工作量：M。

#### P1-6 导入/扫描的 manifest 与读路径 N+1

- 事实：`ImageImportService._import_batch_locked` 每批结束 `_build_manifest()`（`core/imports.py:269`），
  缓存重扫逐文件进入该管线（`app/folder_sync.py:399-403`），而扫描末尾 `_run_pipeline` 还会再发布一次
  （`folder_sync.py:326-328`）；`Container.build_manifest` 每次全库
  `search(limit=999999)` + 每分组一次全量查询 + 每张图 `locate/stat`（`core/manifest.py:136-174`）。
  首屏每行一次 `is_favorite`（`app/library_queries.py:255`），分组树每层重复 `get_collections()` 与 `count()`
  （`app/library_queries.py:202-218`）。
- 影响：缓存重扫 1,000 个文件等于 N 次全库投影与 N 次带 fsync 的 manifest 原子写（批量导入/上传是每批一次，
  但每文件仍有 6 次固定 + 2 次/文件的导入 journal 写入，见 `core/imports.py:238-272`）。
  规模上升后表现为扫描/导入卡顿与磁盘写放大，与"突破表情包数量限制"的产品目标冲突。
- 建议：把 manifest 发布提升到管线层（`FolderSyncService._run_pipeline` 已有 `_manifest_pending`），
  并给 `ImageImportService` 增加"延后发布"参数，仅复用 `_manifest_pending` 不足以消除服务内部发布；
  列表查询用 `favorite_ids(ids)` 或 JOIN；分组树/manifest 复用一次取出的全量行，`count` 改为 `GROUP BY` 聚合；
  补 4 个索引。
- 工作量：M。

#### P1-7 插件状态查询整包哈希，且在全局锁内

- 事实：`ExtensionHost.status()` → `runtime.resolve_descriptor()` → `payload_digest(payload)`
  （`app/extension_host.py:131`、`core/plugins/isolated_runtime.py:195`），后者遍历
  `root.rglob("*")` 并对每个文件 `hashlib.sha256(path.read_bytes())`（`isolated_runtime.py:73-92`）；
  `list_plugins()` 与 `object_stores()` 逐插件调用 `status()`；`_start()` 在 `with self._lock:` 内执行 `_admit()`。
- 影响：设置页每次刷新、每次动作准入都重复磁盘 I/O 与哈希；大 payload（boto3/cryptography 等闭包）
  可达数十 MB，并串行化所有插件准入。
- 建议：把逐文件摘要固定为安装/激活时的一次性产物事实（`PackageStore` 已算 fingerprint，
  `plugin_payload_build` 已写 inventory/lock_sha256），运行期只做 O(文件数) 的 mtime/size 复核；
  完整校验下沉到 commit/activate/Supervisor.start；摘要改流式读取。
- 工作量：M。

#### P1-8 插件动作超时只请求取消，没有强制回收

- 事实：`invoke()` 等 30 秒后调 `cancel_task()` 并抛 `request_timeout`（`extension_host.py:189-200`）；
  `cancel_task` 只置取消标志并发 `task.cancel`（`:443-457`），真正执行仍阻塞在
  `handle.call("action.invoke", ..., timeout=None)`（`:317-328`）；`scope.active` 直到调用返回才置 False，
  `_plugin_busy()` 依据 `scope.active`。
- 影响：卡死插件会让该插件后续所有动作报 `plugin_busy`，连卸载/升级都在 10 秒后失败，用户只能重启应用。
- 建议：为 request/task 增加显式 deadline，超时后 `lease.terminate()` → grace → `lease.kill()`，
  置 `cancelled/failed`；`change()` 等待超时先终止整树再重试一次。
- 工作量：M。

#### P1-9 能力声明没有在安装/资格期校验，权限粒度停在服务名

- 事实：SDK 对 `uses` 只做正则与去重（`descriptor.py:72-76`）；宿主能力表是硬编码 dict
  （`app/extension_services.py:105-122`），只在回调时匹配（`:99-104`）；
  `status()` 的 `can_use` 只检查描述符可解析、runtime 存在、未禁用（`extension_host.py:119-146`）。
  `library@1` 同时包含 snapshot/export/apply_metadata，动作启动时注入全部解密设置
  （`extension_host.py:216-219`、`settings_store.py:145-151`）。
- 影响：声明 `library@2` 或拼错服务名仍可安装并显示可用，直到用户触发动作才报
  `unsupported_service_method`；只读动作也能改写元数据、拿到全部密钥。插件本身以用户权限运行，
  这不是沙箱突破，但能力模型与审计成本不一致。
- 建议：宿主导出 `service@version → methods` 能力清单，在 commit/status 校验 `uses` 子集，
  未知能力使 `can_use=false` 并给稳定 reason；把 `library@1` 拆为方法级 scope，密钥按需读取；
  至少在文档中明确 `resources` 是协调标记而非授权。
- 工作量：M。

#### P1-10 插件日志与错误码在宿主边界丢失

- 事实：SDK `context.log` 发送 `log` 通知（`worker.py:36-37`），Supervisor 放行 `progress` 与 `log`
  （`isolated_runtime.py:542-563`），但 `ExtensionHost.worker_notify` 只处理 `progress`
  （`app/extension_host.py:410-421`），`log` 无落点；`_run` 把 `scope.error` 记为异常类名
  （`:334`），HTTP 层回传 `reason` 或类名（`routes/extensions.py:32-37`）。
- 影响：插件作者按协议写日志，用户与维护者拿不到任何输出；前端只能看到 `RpcError`/`RuntimeError`，
  无法区分参数错误、取消、超时与插件内部失败。
- 建议：`worker_notify` 增加 `log` 分支，写宿主 logger（带 plugin_id/generation/task_id 与来源）；
  保留 `RpcError.code` 的稳定值，`get_task()` 同时返回 `code` 与脱敏 message，路由统一 `{code,message}`。
- 工作量：S。

#### P1-11 Python 依赖没有单一真源、没有锁、安装契约不可用

- 事实：`pyproject.toml` 只有 `[tool.basedpyright]`/`[tool.ruff]`，无 `[project]`/`[build-system]`；
  `setup.py:34-58` 是唯一元数据源，`install_requires` 含未发布的 `ohmymeme-plugin-sdk>=2,<3`
  （PyPI 404），`pynput` 仅 darwin；`requirements.txt:3-24` 含 pyinstaller，`requirements-dev.txt`
  另有一套 pin，`environment.yml` 只是 pip 壳；`uv.lock` 52 字节且被 `.gitignore` 忽略；
  `-e ./packages/plugin-sdk` 使 `--require-hashes` 不可成立。CI 全部走 requirements，从不 `pip install .`。
- 影响：同一提交在不同时间安装出的环境不同；标准工具（build/twine/pip-audit）无法验证元数据；
  任何下游从源码安装都会 `No matching distribution found`。
- 建议：把元数据迁到 `[project]` + `[build-system]`，`setup.py` 退化或删除；SDK 改为可解析的路径依赖
  或发布到索引；用 `uv lock` 或 `pip-compile --generate-hashes` 只保留一套锁；CI 加
  `python -m build --wheel` + `pip install --no-deps dist/*.whl` 冒烟。
- 工作量：M。

#### P1-12 不安全依赖下界

- 事实：`requirements.txt:4` `Pillow>=10.0.0`、`:15` `cryptography>=41.0.0`。OSV 对这两个下界
  返回多条 CRITICAL/HIGH 公告（Pillow 任意代码执行、JPEG 堆溢出；cryptography Bleichenbacher、
  轮子内 OpenSSL）。项目直接解析不受信任图片。
- 影响：默认解析通常取最新，但 constraints、离线镜像、旧索引或"只升必要依赖"都可能落到下界；
  无锁使"实际装了什么"不可审计。
- 建议：把下界抬到当前受支持线（Pillow 13.x、cryptography 50.x 或经 OSV 复核无公告的最近版本），
  写注释说明依据，并配合 P1-11 的锁。
- 工作量：S。

#### P1-13 发布流水线安全姿态不一致，构建输入不可复现

- 事实：`check.yml` 的 action 按 40 位 SHA 固定且有顶层只读权限；`build.yml`/`nightly.yml`
  全部 `@v4`、无顶层 `permissions`、无 `concurrency`、无 `timeout-minutes`。
  `build.yml:34`/`nightly.yml:32` 的 `choco install innosetup` 无版本；`scripts/build.py:317,351`
  从 `main` 分支裸下载 `.isl` 且无哈希/超时；构建期 `pip install -r requirements.txt` 无哈希。
- 影响：发布产物无法与提交一一对应；同一提交可能生成内容不同的安装包；发布 workflow 持有比必要更大的
  token 权限，缺少并发取消与超时兜底。
- 建议：三个 workflow 统一 SHA + Dependabot、顶层 `permissions: contents: read`（发布 job 单独提权）、
  `concurrency` 与按 job `timeout-minutes`；固定 InnoSetup 版本并校验安装包哈希；`.isl` 入库或锁 commit+sha256；
  构建依赖走锁。
- 工作量：M。

#### P1-14 前端单例状态、上帝组件与 O(total) 行模型

- 事实：`MainWindow.vue` 2,206 行、115 个函数；`useMemes.ts` 1,148 行，`state`/`lifeGen`/`pageEpoch`/
  `disposed` 等全部在工厂外（`:53-108`），`search()` 在 `disposed` 时复位（`:837-842`）；
  `MainWindow.vue:1188` 的 `searchTimer` 与 `:1053` 的 `startupAnimTimer` 未在 `onUnmounted` 清理；
  `rows` computed 对 `total` 的每一行调用 `rowKey` 并读取每个 `slot(i)`（`:105-128`）。
- 影响：单窗口单实例下当前不出错，但这是隐式全局 store；卸载前已排队的防抖回调仍会执行，
  并在 `search()` 内复位 `disposed`。2 万条、6 列时每次补页重建约 3,300 个行对象与 key，
  虚拟化的数据源本身是 O(total)。
- 建议：`createMemesStore()` 实例化并 `provide/inject`，`dispose()` 后禁止复活，卸载清理所有定时器；
  把行结构与行锚点拆成两个 computed，key 用按代次惰性分配的 token + 首条 id 缓存；
  `MainWindow` 按现有纯函数边界增量抽出 `useGridLayout/useGridMarquee/useGridDragWiring/useMemeActions/useWindowDrag/useStartupFlow`。
- 工作量：L。

### 4.3 P2

| 编号 | 事实与影响 | 建议 | 工作量 |
| --- | --- | --- | --- |
| P2-1 | `core/ports/sqlite.py:6` 反向导入适配器，`MemeQueryPort` 无实现方 | 删除死端口，或把 DTO 上移为纯数据类 | S |
| P2-2 | `core/domain` 值对象/查询/同步计划只被自身测试引用，生产仍是 dict 行 | 二选一：Repository 返回领域对象，或删除空壳并集中校验 | L |
| P2-3 | 缺 `meme_collections(collection_id)`、`collections(parent_id)`、`collections(name,parent_id)`、`memes(sort_order)` 索引 | 走既有 `INDEXES` 元组追加，无需新迁移框架 | S |
| P2-4 | `collections` 无 `UNIQUE(name,parent_id)`、`memes` 无 `UNIQUE(filename,rel_path)`，去重靠应用层 | 补唯一索引（顶层可用部分索引），把唯一性写进 schema | M |
| P2-5 | 远端元数据两套语义：扩展回调用并集追加，pull 用目录唯一归属 | 抽统一 `apply_metadata(projection, *, move_files)`，扩展回调改走目录语义 | M |
| P2-6 | `timeout=5.0` 被 `PRAGMA busy_timeout=250` 覆盖 | 统一 5s 或显式声明快速失败，收敛重试策略 | S |
| P2-7 | `assets.locate_in` 的 `rglob` 全树兜底出现在请求与 manifest 路径 | 加进程内 filename 索引或限制兜底仅用于渲染 | S |
| P2-8 | `LibraryService._persist*` 把 busy/conflict/IO/SQL 折叠为 `False` 且无日志 | 返回结构化原因或 typed error，至少 `logger.warning(exc_info=True)` | M |
| P2-9 | Windows 目录名允许尾随点/空格与保留设备名，重建器会抖动或失败 | `is_safe_dir`/`is_safe_filename` 收紧，按 `os.name` 或统一从严 | S |
| P2-10 | `services/sync/service.py` 1,460 行、两套 pull 实现、`services↔app` 双向依赖无门禁 | 编排上移 `app/sync`，services 只留规划/适配；删除或隔离 `_pull_worker` | L |
| P2-11 | Bridge 实际分发依赖 pywebview 反射，不过滤下划线，方法表可被绕过 | facade 只挂窄对象，高危动作二次校验，加非法 func_name 回归 | S |
| P2-12 | IPC 分帧双实现：宿主 `readline` 无上界、内部错误文本回传 | 复用 SDK `encode_frame/read_frame`，错误固定文本，统一恶意帧测试 | S |
| P2-13 | 插件 version 非 SemVer、版本列表字典序、activate 不预检 payload | 安装校验 SemVer + `packaging.version` 排序，激活前 `resolve_descriptor` | M |
| P2-14 | 同源中继远端 SVG 原样返回，顶层打开会成为同源文档 | 服务端净化 SVG，或 `Content-Disposition: attachment` + 严格 CSP | S |
| P2-15 | `delete_all_local` 只删根目录文件，目录化后子目录原图残留并"复活" | 改为按 DB 登记相对路径受控递归删除，补目录化回归 | S |
| P2-16 | 异常文本直接回传前端；日志缓冲常开 DEBUG，前端可注入 level/message | 统一稳定错误码；缓冲固定 INFO；level 白名单；导出前脱敏 | S |
| P2-17 | 排序无键盘替代路径；网格/分组树 ARIA 结构不完整；浮动工具栏遮挡焦点；主色对比度 3.26:1 | Alt+Arrow/前移后移；grid/tree 角色与 roving tabindex；`scroll-padding-bottom`；实心主按钮换深色或 blue-11 | M |
| P2-18 | 设置窗口 Bridge 全部 `any`，手写 DTO 与生成 DTO 并存；类型门禁排除 `main.ts`/`bridge.ts` | 抽 `shared/bridge-core.ts`，设置窗口用生成 DTO；把两文件纳入根检查 | M |

此外还有若干低优先级但真实存在的债务：pull 暂存文件未 fsync（`app/pull_commit_service.py:163-171`）、
`_transcript` 无上限（`remote_mutation_coordinator.py:95`）、`MemeDB` 保留未使用的 `threading.local`
（`core/database.py:98`）、启动路径同步执行前端构建且 `TimeoutExpired` 未捕获（`app/bootstrap.py:28-56`）、
固定 `sleep(0.3)` 与端口 TOCTOU（`window_manager.py:531-551,644-650`）、无文件日志与 traceback
（`app/bootstrap.py:186-205`）、更新模块的进程级全局状态与 20MiB 下载上限（`services/updates.py:20-22,137-147`）、
`package.json` 版本 1.0.0 与 `setup.py` 的 `license_expression` 噪声。

### 4.4 已确认做得好的点

以下不是"没发现问题"，而是经过证据核对的优点，应在后续重构中保留：

1. 三套 write-ahead 恢复（导入、pull、存储迁移）的阶段划分、校验与 fail-closed 处理，达到主流以上水准。
2. manifest 格式单点实现与严格的解析防御，旧版本兼容策略清晰。
3. 插件描述符的严格解析、注册与声明强一致、sidecar 环境封闭、缺运行时 fail-closed。
4. wheel 哈希锁、归档预检、原子换入、安装期构建的原生确认与摘要复核。
5. iframe 的 source/session/request/generation 四重校验与 `sandbox="allow-scripts"`。
6. Bridge 的 pydantic 严格契约、方法表与输出投影，以及契约测试对方法清单的冻结。
7. 虚拟化的滚动容器/`startMargin`/`ResizeObserver` 处理，以及交互数学的纯函数化。
8. `useMemes` 的代次与 pin 模型，以及 39 条竞态用例。
9. mutation 租约、取消语义、子进程树排空、FolderWatch 协调。
10. 架构边界、契约、产物契约 smoke 三类静态门禁，正好覆盖插件化重构最易回退的边界。

## 5. 与主流实践对照

| 主题 | 本项目做法 | 主流实践 | 判定 |
| --- | --- | --- | --- |
| 分层架构 | 目录分层 + 部分 ports/adapters；core 不依赖外层有测试 | Hexagonal/Clean：内层不知道外层，端口由生产消费 | 部分符合 |
| 模块化单体 | 单仓、单进程、应用服务 + 插件 sidecar | Modular monolith：明确模块边界与依赖规则 | 基本符合 |
| 组合根 | `Container` 装配，同时承担回调与关闭 | Composition Root 只做装配，生命周期独立 | 部分符合 |
| 持久化 | SQLite WAL、Repository、多种 journal | Unit of Work 收口事务；显式迁移与索引 | 部分符合 |
| 扩展点 | 描述符 + 注册表 + 能力白名单 + 进程隔离 | 清单即真相、能力协商、最小权限、可回收进程 | 基本符合 |
| 进程协议 | Content-Length + JSON-RPC 2.0 子集 | JSON-RPC 2.0 + 明确的超时/取消/错误码 | 部分符合 |
| 本地 Web 安全 | 回环 + Host/Origin + 契约 Bridge | 令牌/会话 + CSP + 最小暴露面 | 部分符合 |
| 前端 | Vue3 + 组合式 + 虚拟化 + 生成 DTO | 组件边界、状态所有权、可访问性、类型贯通 | 部分符合 |
| 依赖治理 | 前端 lock 完整；Python 四份真源无锁 | 单一元数据源 + 锁/哈希 + 可安装性验证 | 不符合 |
| 可复现构建 | mise 锁工具链；构建输入部分未锁 | 所有输入可追溯，产物可重建 | 部分符合 |
| 发布姿态 | check 加固；build/nightly 未加固 | 最小权限、SHA 固定、并发/超时、来源证明 | 部分符合 |
| 文档与决策 | 长篇计划 + 实施记录 | ADR + Keep a Changelog + 文档漂移检查 | 部分符合 |

## 6. 修复路线

按"先恢复可交付，再收口边界，再做性能与体验"排序。每阶段完成后应重新评估，不把本文件当作一次性清单。

### 阶段 0：恢复可交付（1-2 天）

1. 备份与恢复二选一：接线或下线（P0-1）。
2. 恢复线程化 WSGI server、缩略图原子写、贡献者缓存；同步修正 `AGENTS.md`（P1-3）。
3. 为上述三项补回归测试：并发路由不互相阻塞、缩略图 `os.replace`、缓存 TTL/单飞。
4. 验收：设置页备份分组行为与文档一致；`AGENTS.md` 三条声明与代码一致；定向测试通过。

### 阶段 1：安全与生命周期（1 周）

1. 本地 HTTP token + 写操作强制校验（P1-1）。
2. 两个窗口加 CSP 与 `frame-ancestors`，补契约断言（P1-2）。
3. 统一写事务上下文，先修 `set_collection_members` 与 `LibraryService` 回滚路径（P1-4）。
4. 关闭报告纳入 mutation 租约与 `timed_out`，固定关闭顺序（P1-5）。
5. 插件：`log` 落盘、稳定错误码、能力清单与安装/资格期校验、超时强制回收（P1-8/P1-9/P1-10）。
6. 验收：安全负向用例、关闭竞态用例、插件日志与错误码用例通过。

### 阶段 2：结构与性能（2-3 周）

1. manifest 发布提升到管线层；列表/分组树/manifest 消除 N+1；补 4 个索引（P1-6）。
2. 插件 `status` 改为读取安装期摘要，完整校验下沉到激活（P1-7）。
3. 前端：`createMemesStore()`、清理定时器、拆行模型、按边界抽 `MainWindow`（P1-14）。
4. 设置窗口 Bridge 类型化；补 Alt+Arrow 排序替代与 ARIA 结构（P2-17/P2-18）。
5. 验收：1 万条规模下的导入/首屏/滚动基线；现有前端单测与 E2E 全绿。

### 阶段 3：交付与演化（1-2 周）

1. `[project]` + `[build-system]`；SDK 可解析；wheel 构建/安装冒烟（P1-11）。
2. 锁文件与哈希；抬高 Pillow/cryptography 下界（P1-12）。
3. CI 统一 SHA、权限、并发、超时；Windows 单元 job；WebKit E2E project（P1-13）。
4. 固定 InnoSetup 与 `.isl` 输入；构建期生成第三方许可清单（P1-13）。
5. ADR（目录即真源、manifest v4、SDK2 sidecar、插件信任模型）、HISTORY 改 Keep a Changelog、
   删除或改造 Makefile、补覆盖率基线与 pytest 配置。

## 7. 判决

**是否符合当前主流的优秀设计？**

- 分层与依赖方向：方向正确，完成度约六成。目录与架构测试的意图是对的，但只有图库读模型的端口链路真正闭合；
  领域对象与 SQLite 端口仍是空壳，`services` 与 `app` 的边界没有收口。这不是"选错架构"，而是"迁移未完成"。
- 插件体系：是。描述符、注册强一致、独立 sidecar、供应链完整性达到主流合格线，
  与 VS Code/Tauri 的"清单声明 + 能力边界 + 独立进程"同源；差距在运行期状态成本、超时回收与能力协商。
- 持久化：介于"合格"与"优秀"之间。恢复设计是亮点，事务纪律与查询结构是短板。
- 安全：基础面合格，纵深不足。回环绑定与契约 Bridge 做得比同类好，但缺应用层认证、CSP 与
  Bridge 反射面收口；三项文档声明的加固在当前代码中缺失，必须先恢复再谈"安全加固"。
- 前端：架构方向正确，工程深度高；组件与状态边界是主要债务。
- 交付：不符合。Python 依赖无锁、安装契约不可用、构建输入未锁、发布流水线姿态不一致，
  这四点中的任意一项都足以让"可复现发布"不成立。

三个系统性问题比单条缺陷更值得优先处理：

1. **双真源**：文档 vs 代码（三处安全声明）、两套远端元数据路径、`services` 与 `app` 双向依赖、
   两套 pull 实现、四份依赖声明。每增加一处，后续改动就多一个"以哪个为准"的判断。
2. **边界收口不彻底**：`Container`、`legacy.py`、`sync/service.py`、`MainWindow.vue`、
   `useMemes` 都是"能工作但承担过多角色"的节点。它们不是设计错误，是重构中途的过渡形态，
   但如果不继续拆，插件化带来的收益会被这些节点吃掉。
3. **证据与实现脱节**：备份 UI 在、服务不在；`AGENTS.md` 声称的加固不在；`setup.py` 声明的安装契约不可用。
   本仓库文档质量很高，因此这种脱节比"没有文档"更危险——它会让审查者与贡献者相信已经完成。

建议的下一步不是全面重构，而是阶段 0 的三项恢复 + 阶段 1 的安全/事务收口；完成后本文件的评分应重算一次。

## 附录 A：证据索引

- 分层与端口：`src/ohmymeme/core/ports/library.py`、`src/ohmymeme/core/ports/sqlite.py`、
  `src/ohmymeme/core/adapters/sqlite/library.py`、`tests/architecture/test_package_boundaries.py`
- 事务与恢复：`src/ohmymeme/core/database.py:272-314,622-702`、`src/ohmymeme/core/imports.py:231-272`、
  `src/ohmymeme/app/pull_commit_service.py:113-171`、`src/ohmymeme/core/recovery.py:200-354`
- 关闭与租约：`src/ohmymeme/app/operation_shutdown.py:86-121`、`src/ohmymeme/app/container.py:246-291`、
  `src/ohmymeme/app/remote_mutation_coordinator.py:110-188`
- 插件：`src/ohmymeme/app/extension_host.py:101-146,208-219,317-361,410-421`、
  `src/ohmymeme/core/plugins/isolated_runtime.py:73-92,195`、
  `packages/plugin-sdk/src/ohmymeme_plugin_sdk/descriptor.py:72-76`
- 安全：`src/ohmymeme/presentation/desktop/bottle_app.py:9-36`、
  `src/ohmymeme/presentation/desktop/security.py:13-23`、
  `src/ohmymeme/presentation/desktop/routes/extensions.py:72-179,216-243`、
  `src/ohmymeme/presentation/desktop/window_manager.py:463-470`
- 前端：`src/ohmymeme/presentation/frontend/main/app/MainWindow.vue:105-128,1188,2206`、
  `src/ohmymeme/presentation/frontend/main/features/memes/useMemes.ts:53-108,837-842`、
  `src/ohmymeme/presentation/frontend/settings-vue/shared/bridge.ts:5-62`
- 交付：`pyproject.toml`、`setup.py:34-58`、`requirements.txt:3-24`、`requirements-dev.txt`、
  `.github/workflows/check.yml`、`build.yml`、`nightly.yml`、`scripts/build.py:317,351`
- 备份：`src/ohmymeme/app/backup.py:208,276`、`src/ohmymeme/core/domain/sync.py:15-23`、
  `src/ohmymeme/presentation/frontend/settings-vue/features/backup/BackupGroup.vue:57,84,94`

## 附录 B：未验证与不确定项

- 未运行任何测试、构建、应用或真实网络请求；"并发阻塞""进程不退出""端口被抢占"等结论来自代码路径，
  不是实测。
- OSV 查询针对依赖下界版本，不等于当前虚拟环境或发布产物含漏洞；未读取 `.venv` 的实际解析结果。
- `useMemes` 的单例风险在单窗口单实例下不会立即显现；影响随第二个消费者或并行测试出现。
- 前端 Esc 与 `NModal` 的交互、pywebview 反射分发的具体行为依赖本地安装版本，未在运行时验证。
- 插件 payload 的实际体积未测量，P1-7 的成本随 payload 增大而放大；若单插件只有数百 KB，可降为 P2。
- 未审查各插件包自身的依赖锁、LAN 协议细节、微信 helper 可复现性与真实设备验收。
- 三项文档声明的加固（多线程 server、贡献者缓存、缩略图原子写）是"代码与文档不一致"；
  修复方向应以代码恢复为主，而不是只改文档，因为三者都属于真实健壮性改进。
