# OhMyMeme 架构重构方案（2026-11，破坏性）

状态：**分阶段实施中，尚未整体验收**。本文件是施工图、决策与实施记录，不构成发布批准；最新执行边界见 §25。
范围：宿主 Python（`src/ohmymeme`）、插件 SDK（`packages/plugin-sdk`）、官方插件包（`plugins/*`）、
前端（`presentation/frontend`）以及交付链（依赖、CI、构建脚本、文档）。

**已决策（2026-11-04）**：允许破坏性升级；旧数据由**独立迁移工具**处理，运行期不读旧格式；
manifest 升 v5；插件 SDK 3.0；`uv` 单一依赖源；前端不换栈。详见 §15。

本方案的目标是"改完之后不残留历史遗留"：每个被替换的旧路径必须在同一阶段删除，每一条文档承诺必须
在代码里成立或在文档里改正。判据不是"分层好看"，而是"十年后还能指着一个测试说这条规则没被破坏"。

---

## 0. 目标、判据与取舍

### 0.1 设计目标

1. **依赖方向单一**：`presentation → application → domain`；`adapters` 只由 `composition` 装配，
   实现 `ports`、可依赖 `domain`；适配器**包内**可互引，**包间**只经端口。
2. **一个事实一个来源**：格式、排序键、路径规则、错误码、依赖清单、DTO 各只有一份实现。
3. **事务与生命周期显式**：写路径有 Unit of Work；长任务有取消令牌与排空契约；关闭顺序可断言。
4. **插件边界可审计**：宿主零品牌分支；插件只依赖 SDK 与自身依赖；声明即权限。
5. **门禁即文档**：可静态判定的规则由 `import-linter` + 少量 AST 门禁守护；需要运行期证据的规则绑在
   对应的运行门禁上，绝不写成"文档说了算"。

### 0.2 非目标

- 不换技术栈（Vue 3 + Naive UI + pywebview + Bottle + SQLite 保留，已决策 D6）。
- 不引入微服务、消息队列、ORM、运行时 DI 框架、连接池。
- 不做 marketplace、签名背书、不受信任 Python 沙箱；iframe/进程隔离的安全边界与今天一致。

### 0.3 明确拒绝的"教科书动作"

上一轮评估的教训是"先建抽象再迁移"：`core/ports/library.py` 逐条镜像了 `MemeDB` 的 30 个方法，
端口零消费者。本方案不重复：

| 拒绝 | 替代 |
|---|---|
| 预建无人调用的端口 | 端口与其第一个消费者同一提交落地；W0 只写 ADR 与签名，不写空实现 |
| 把 `database.py` 拆成 8 个仓库文件 | 单一存储门面 + 分区注释；只抽 `connection`/`schema`/`schema_guard` |
| 把 `operations*.py` 拆到 domain/ports/application 三层 | 整文件迁入 `application/operations/`，只修 `shutdown_blocked` 与顺序 |
| 把 `useMemes.ts` 工厂化 | 保留模块，把 `evict/pin/demand` 纯逻辑抽到 `features/memes/cache.ts` |
| 一次拆 `MainWindow.vue` | 只抽 3 个纯展示块，网格/框选/FLIP 接线留在原位 |
| 拆 `window_manager.py` | 只加 `server_class`、删重导出墙、路由搬走 |
| 自研 journal 抽象 | 三本 journal 共用 `atomic_write`（写+fsync+replace）；阶段机留在各自用例 |

### 0.4 净成本（诚实核算）

| 类别 | 估算 |
|---|---|
| 真正删除的代码（sync legacy、别名、依赖清单、无消费者模型、旧格式分支、冗余脚本） | −1.3k ~ −1.8k 行 |
| "移出运行期"而非删除（`dependency_{materializer,index}`、`plugin_*` 脚本合并） | ±0（计入构建目录） |
| 新增（Envelope + 生成契约、UoW + 连接层、迁移工具、门禁、按用例拆出的 application 模块） | +1.6k ~ +2.4k 行 |

**结论：净增 0.3k ~ 1.1k 行。** 同步重写（约 1.4k 行）是等量替换，不计入净成本。
收益不是行数，而是可判定的边界与更少的故障面；若目标是净减，只做 §16 的三分之一版本。

### 0.5 判据来源（本次实际抓取，含条款定位）

| 判据 | 来源 | 用于本方案的哪一条 |
|---|---|---|
| 依赖规则、跨边界只传简单数据 | Clean Architecture <https://blog.cleancoder.com/uncle-bob/2012/08/13/the-clean-architecture.html> | §2.1 |
| 端口/适配器、按目的划分接口 | Hexagonal <https://alistair.cockburn.us/hexagonal-architecture/> | §2.1 |
| 分层缩小注意力范围 | Fowler <https://martinfowler.com/bliki/PresentationDomainDataLayering.html> | §0.1 |
| 唯一组合根、靠近入口 | Composition Root <https://blog.ploeh.dk/2011/07/28/CompositionRoot/> | §2.1 `composition` |
| 包边界：`forbidden`（含间接）、`exhaustive`、`acyclic_siblings`、`protected`（只拦直接 import） | import-linter <https://import-linter.readthedocs.io/en/stable/contract_types/> 及各契约页 | §7 门禁 1–6 |
| 依赖边界检查（注意：核心只做依赖检查，public API 靠扩展） | Packwerk <https://github.com/Shopify/packwerk> 与 `USAGE.md` | §7 说明 |
| 显式依赖、配置分离、可处置性、日志 | 12-Factor <https://12factor.net/dependencies> <https://12factor.net/config> <https://12factor.net/disposability> <https://12factor.net/logs> | §6/§10，偏离写 ADR |
| `BEGIN IMMEDIATE`、WAL 单写者、checkpoint starvation、`user_version` | SQLite <https://www.sqlite.org/lang_transaction.html> <https://www.sqlite.org/wal.html> <https://www.sqlite.org/pragma.html#pragma_user_version> | §2.3 A / §6 |
| PEP 621 与 pyproject 规范 | <https://packaging.python.org/en/latest/specifications/pyproject-toml/>（写作指南为 `guides/writing-pyproject-toml/`，`gui-scripts` 仅影响 Windows `pythonw`，不作为冻结打包依据） | §5 W0/W5 |
| workspace 共享一把锁；**uv 不保证成员间依赖隔离**；`--locked` 是"锁过期即失败"，`--frozen` 才跳过校验 | uv <https://docs.astral.sh/uv/concepts/projects/workspaces/> <https://docs.astral.sh/uv/concepts/projects/sync/> | §5 W0 |
| workflow 依赖锁（官方说明其**取代** SHA 固定）+ 最小权限 | GitHub <https://docs.github.com/en/actions/reference/security/secure-use> <https://docs.github.com/en/actions/concepts/security/workflow-dependency-lockfiles> | §5 W8 |
| 插件清单形态（`engines`/`activationEvents`）；`localResourceRoots` 属 webview 选项而非 manifest | VS Code <https://code.visualstudio.com/api/references/extension-manifest> <https://code.visualstudio.com/api/extension-guides/webview> | §2.3 E |
| CSP：`style-src` 拦 `<style>`/`style=` 但不拦 CSSOM；沙箱 iframe 不继承父文档 CSP | MDN <https://developer.mozilla.org/en-US/docs/Web/HTTP/Headers/Content-Security-Policy/style-src> | §2.3 E |
| ADR 最小结构：Context / Considered Options / Decision Outcome（Status 在 front matter） | MADR <https://adr.github.io/madr/>、Nygard <https://cognitect.com/blog/2011/11/15/documenting-architecture-decisions> | §14 |

---

## 1. 现状事实（驱动本方案，逐条可复核）

| # | 事实 | 证据 |
|---|---|---|
| 1 | `services/sync` 反向 import `app.*` | `services/sync/service.py:20-32`、`planning.py:8`、`sync/__init__.py:3` |
| 2 | 端口反向 import 适配器；`MemeQueryPort` 全仓零消费者 | `core/ports/sqlite.py:6` |
| 3 | 业务模块直接实例化具体适配器 | `app/folder_watch.py:9` |
| 4 | lease 在回调排空之前释放 | `app/extension_host.py`（`lease.release()` 早于 `while scope.callbacks`） |
| 5 | 关闭阻断只看 DB/配置租约，任务超时不阻断 | `app/operation_shutdown.py:119` |
| 6 | AGENTS 声称多线程 HTTP、缩略图原子写、贡献者缓存，代码均无 | `window_manager.py:465`（无 `server_class`）、`media.py:61`（`write_bytes`）、`routes/contributors.py:16` |
| 7 | AGENTS 声称单实例互斥，**src 无实现**（`acquire_single_instance`/`CreateMutexW` 0 命中），但测试已先写 | `tests/test_review_regressions.py:330,343`（当前必红） |
| 8 | **没有 `PRAGMA user_version`/`application_id`**；旧库识别靠 `_migrate` 加列，无版本号 | `core/database.py:106`，全仓两者 0 命中 |
| 9 | 写事务缺回滚（commit 31 处 / rollback 8 处） | `core/database.py` |
| 10 | 桥接层承担删文件、哈希判重、集合差、存储切换状态机 | `presentation/desktop/api/legacy.py` |
| 11 | 插件平台：请求超时硬编码 30s、任务永不回收、`log` 通知丢弃、UI 路由按 entry 父目录整树放行 | `extension_host.py`、`routes/extensions.py:224-242` |
| 12 | Python 依赖四份真源、无锁；`uv.lock` 是空壳且被 `.gitignore` 忽略；`build.yml`/`nightly.yml` 用可变 tag | 根配置与 `.github/workflows` |
| 13 | 测试规模：85 个 Python 测试文件 / 974 个 `def test_`；前端 13 个文件 / 149 个用例；合计 1123 个用例 | `tests/` 实测 |
| 14 | 宿主 115 个 `.py`，约 2.14 万非空行（物理行约 2.43 万） | 实测 |

上述 7、8 两条是文档与代码相反的例子，也正是"门禁缺位"的后果：没有测试，承诺会自己漂走。

### 1.1 代码审计额外发现（本轮，必须在重构中一并修复）

这些不是分层问题，而是会在真实使用中造成数据错误、功能失效或供应链风险的具体缺陷。它们进入 W-1 / W2 / W3，不能只靠"结构重写"顺带解决。

| 严重度 | 位置 | 问题 | 影响 | 落点 |
|---|---|---|---|---|
| 极高 | `core/adapters/fetch_policy.py` + `services/updates.py` | 下载沿用 20MiB `max_bytes`，安装包必然超限 | 自动更新永久失败，进度 0→100 跳变 | W-1 |
| 极高 | `presentation/desktop/media.py` + `api/legacy.py`（复制/删除/拖拽/取原图） | 入口拿到 `meme_id` 后又丢弃 `rel_path`，用 basename 重查 `get_by_filename`（无 `rel_path` 时 `LIMIT 1`） | 同名不同组时删/复制错图 | W-1（先按 id 解析），W2 补契约 |
| 高 | `desktop/api/legacy.py`（清空本地） | 只删根目录文件，且**先删 DB 元数据再删文件** | 子目录文件复活；中途失败时 DB 已空、文件还在 | W-1 |
| 高 | `core/plugins/isolated_runtime.py`（超时分支） | `poll()` 未退出即抛错，早于 `_disposed`/pop/`_finish`；上层未捕获 | 插件永久 `worker_busy`；关闭抛错（触发需 kill 两轮 5s 仍不退出） | W-1 |
| 高 | `desktop/api/legacy.py`（删文件） | 文件删除异常被吞，仍 `return True` 并删 DB 行 | 孤儿文件，rescan 复活 | W-1 |
| 高 | `.github/workflows/build.yml` | `workflow_run` 未校验 `event==push` / `head_repository`，却 checkout `head_sha` 后构建；权限取决于仓库默认 | 不可信代码可能进入构建上下文 | W8 |
| 高 | `core/assets.py`、`package_store.py`、`dependency_materializer.py`、`backup.py` | 四套文件名规则：`is_safe_filename` 允许 `:`/`CON`/尾随点，`is_safe_dir` 拒 `:`；`collections.name` 为 NOCASE 而 `folder_sync` 用 Python 字典精确匹配 | Windows ADS/保留名失败；大小写变体在 SQL 侧合并、在扫描侧分裂 | W2 |
| 高 | `core/gif_stego.py`（`lzma.decompress`）与 webp 分支 | 无 `max_length`；`Image.open(blob[9:])` 无像素上限 | 高压缩比 STG3 可解压到 GB 级，OOM | W3 |
| 高 | `routes/media.py`（`/api/original/<meme_id>/<filename>`） | 路由完全忽略 `meme_id`，只用 filename 定位 | 任意 id 可换出他人图片，缓存错位 | W-1 |
| 高 | `core/adapters/sqlite/schema.py` + `database.py` | 无 `UNIQUE(filename, rel_path)`；`get_by_filename` 静默取第一行，pull 却抛 `ambiguous_pull_filename` | 同一状态一处静默、一处永久失败 | W2 |
| 高 | `services/sync/planning.py` | `_safe_remote_fname` 复用 `is_safe_filename`，`a:b.png` 在 Windows 写成 ADS | 远端内容落到备用数据流 | W2 |
| 高 | `core/database.py`（`get_db()` 内） | 裸 `MemeDB()` 只在 `get_db()` 里出现一次（`database.py:1251`）；测试的 19 处构造都传了显式 path | 删 `get_config()` 只需改这一处 + 调用方，影响面比想象小 | W2 |
| 安全 | `plugins/transport.lan`（空 secret） | 空密钥派生全零密钥且跳过 proof（设备审批仍在） | 默认不安全配置被固化 | W6 |
| 中 | `core/adapters/sqlite/repository.py` | `PRAGMA busy_timeout=250` 覆盖 `connect(timeout=5.0)` | 并发写 `database is locked` | W2 |
| 中 | 连接生命周期 | 连接是 thread-local，`close()` 只关当前线程 | 工作线程连接残留（WAL/句柄），Windows 迁移失败 | W2 |
| 中 | `desktop/media.py`（缩略图） | 缓存键 `{id}_{size}.png`，pull 覆盖原图不失效 | 远端更新后长期显示旧图 | W3 |
| 中 | `integrations/platform/clipboard.py` | 临时图片无 TTL/上限 | 磁盘与隐私累积 | W3 |
| 中 | `app/bootstrap.py` | 自动构建只捕 `OSError`，且窗口显示前同步执行 | `TimeoutExpired` 直接退出启动 | W-1 |
| 中 | `services/updates.py` | 镜像线程非 daemon、成功即清理其它 `.part`；摘要取自同源镜像 JSON | 临时文件竞态；镜像投毒可 RCE | W-1 |
| 中 | `app/extension_host.py` + `operation_coordinator.py` | 任务 key 含 uuid4，记录永不删 | 长会话准入与关闭变慢 | W6 |
| 中 | `services/sync/backends.py` | 会话关闭异常未置状态、未删 staging | 掩盖原始错误、残留临时目录 | W4 |
| 中 | `app/settings.py` | 先改自启再校验/持久化，失败不回滚 | UI 与注册表不一致 | W-1 |
| 中 | `routes/media.py` | `int(meme_id)` 未捕获 | 非数字路径 500 | W7 |

**重复实现**（单一归属见 §3）：图片魔数 8 份、路径安全 4 份、插件 HTTP 策略 1 份重写（300 行）、sync 插件 `config.py` 4 份、构建脚本 helper 7 个（含 `scripts/nuitka/build.py`）、文件哈希 3 份、`STG3` 全文件扫描 2 处。

**死代码**（可 W1 删除）：`api/{memes,settings,sync}.py`（零引用，`api/__init__` 只导 `facades`）、`system.is_wsl`、`runtime/protocol.message_result`、`clipboard.copy_text`、`updates.reset_check_cache`、`system.frozen` 恒等分支。

---

## 2. 目标架构

### 2.1 依赖规则（裁决版）

```text
presentation/   Bottle 路由、pywebview Bridge、Vue
     │  只依赖 application 用例签名 + domain 值对象/DTO
     ▼
application/    用例、事务边界、任务协调、插件用例、关闭顺序
     │  只依赖 domain + ports
     ▼
domain/         纯规则（路径、排序键、导入准入、manifest 模型、错误/任务值对象）
     ▲
     │  implements ports
ports/          Protocol + DTO（只 import domain）
     ▲
adapters/       SQLite、文件系统、平台 OS、插件进程、网络、归档、媒体
     │  可 import ports + domain；包间不互引（包内可互引）
composition/    唯一装配层：可 import 全部；任何层不得 import 它；不含业务分支
```

| 争议点 | 裁决 |
|---|---|
| `adapters` 用 `domain/reorder` 纯函数 | 允许。适配器可以依赖领域与端口 |
| `adapters` 互调 | **包内可以**（`adapters/filesystem/journal` 与 `media_store`），**包间不行**（`adapters/plugin` 不得 import `adapters/filesystem`）；跨包需求走端口 |
| `presentation` 用 `domain` | 允许值对象/DTO；业务计算必须留给 application |
| Bridge 对象归谁 | 协议在 `ports/desktop.py`，实现在 `adapters/desktop`，由 composition 以对象注入 |
| `domain/paths.py` 能否查文件 | 不能。只做字符串与 `PurePosixPath` 校验；`rglob` 兜底归 `adapters/filesystem/media_locator.py` |
| 端口放哪 | 独立 `ports/`，只 import `domain`；不放 application 内部 |
| `composition` 的约束 | 唯一且靠近入口；任何层 import composition 即违规（直接导入用 `protected`，间接由 layers 顶层层序兜住） |

| 禁止 | 原因 |
|---|---|
| `domain` import 其它层、第三方、做 IO | 纯规则可无环境单测 |
| `ports` import `adapters`/`application` | 端口定义在被调用方 |
| `application` import `presentation`/`adapters`/`pywebview`/`bottle`/`PIL` | 用例不绑框架 |
| `adapters` import `application`/`presentation`；`adapters/plugin` 等跨包互引 | 依赖倒置只走端口 |
| `presentation` 出现 `os.remove`/`hashlib`/`sqlite3`/`os.walk(cache_dir)`/排序 | 表现层只做投影 |
| 任何层 import `composition` | 组合根只被入口调用 |
| `plugins/*` import `ohmymeme.*` 或邻包；SDK import 宿主/第三方 | 插件隔离 |

### 2.2 目录终局

```text
src/ohmymeme/
├── domain/
│   ├── paths.py / collation.py / manifest.py / import_policy.py / config_defaults.py
│   ├── reorder.py / pull_plan.py / operations.py / errors.py / extension_points.py
├── ports/
│   ├── unit_of_work.py / library.py / media.py / atomic_write.py
│   ├── operations.py / plugins.py / capabilities.py / sync.py / desktop.py
├── application/
│   ├── library/{commands,queries,folders,transactions}.py
│   ├── imports/{service,url,clipboard,stego,paths}.py
│   ├── media/locate.py / manifest/build.py
│   ├── sync/{plan,transfer,push,pull_commit,status,registry}.py
│   ├── storage/switch.py / backup/{create,restore}.py / pull/commit.py
│   ├── operations/{coordinator,runtime,shutdown}.py      ← 原 app/operations*.py 整体迁入
│   ├── plugin/{catalog,invoke,tasks,callbacks,lifecycle,install,connections,sessions,events,permissions,commands,quota,settings/transfer.py,services/}
│   ├── settings/apply.py / update/{check,install}.py / lifecycle/{close,presence}.py
├── adapters/
│   ├── sqlite/{connection,schema,schema_guard,store}.py   ← 单存储门面，内部分区
│   ├── filesystem/{media_store,media_tree,media_locator,thumbnail_cache,archive,journal,
│   │               recovery_marker,media_mover,manifest_store}.py
│   ├── security/{machine_key,secret_box}.py / media/{image_decode,gif_stego,thumbnail}.py
│   ├── network/{fetch_policy,download}.py
│   ├── platform/{clipboard,hotkey,tray,native_drag,system,file_lock,paths,fs_watch,vite_build,single_instance}.py
│   ├── plugin/{package_store,settings_store,github,runtime/{supervisor,channel,protocol,process_tree}}.py
│   ├── sync/object_store.py / desktop/{window_host,pywebview,http_server}.py
│   └── observability/{log_buffer,log_file}.py
├── composition/{container,app,resources}.py               ← 只装配，不含迁移
└── presentation/
    ├── desktop/cli.py
    ├── desktop/http/{hooks,access,routes/{pages,media,upload,plugin,contributors}}.py
    ├── desktop/bridge/{dispatch,contract,errors,controllers/{library,imports,sync,settings,system,window}.py}
    └── frontend/  (见 §2.4)
```

`adapters/sqlite/store.py` 刻意保持单文件（约 900 行，按"连接 / 读查询 / 写命令 / 集合算法"分区）：
55 个方法共享一个连接与事务，拆开只会把锁与事务切碎。

**目录规则（防回弹，`repo_lint` 强制）**：

- 一个目录至少 2 个文件；否则合并到上级，不允许"单文件包"。
- 空目录、只有 `__init__.py` 的目录、占位 `.gitkeep` 一律不允许（资源目录除外，且必须在白名单）。
- 同一职责只有一个入口：配置=`pyproject.toml`、任务=`mise`、插件构建=`plugins/tools/build.py`、
  契约生成=`tools/gen_bridge.py`、迁移=`tools/migrate_legacy.py`。
- 生成物不入库：`dist/`、`build/`、`*.egg-info/`、`src/webui/dist/`、`Temp/`；锁文件入库（`uv.lock`、`package-lock.json`）。

### 2.3 跨切面契约

**A. 写路径：UoW + 写门（与存储切换分离）**

```python
with write_gate.admit(scope):     # 普通写：准入 → gate → UoW
    with uow.memes() as tx:       # BEGIN IMMEDIATE，单写者
        tx.upsert(...); tx.reorder(ids)   # 顺序由 domain/reorder 纯函数算好
        tx.commit()                       # 失败自动 rollback
```

- `LibraryWriteGate` 吸收 mutation lease 的代次语义与 `_IMPORT_LOCK`，**不吸收存储切换**：
  存储切换是"模式迁移"，必须先 `drain()` 排空所有写与任务，再独占执行（顺序：排空 → 切换 → rebind）。
  注意：`_IMPORT_LOCK` 定义在 `core/imports.py`，`backup`/`container`/`legacy` 仍直接引用；抽锁必须与
  这三处调用点同批改，否则会出现"两把锁、顺序相反"的新竞态。
- 仓库不自带 `commit()`。锁等待：`connect(timeout=)` 本身就是 busy handler 的设置，`PRAGMA busy_timeout` 会**覆盖**它；
  两者都是 per-connection，读连接也要设。但 busy handler **不保证被调用**：死锁规避、checkpoint 的互斥锁
  都会让它直接返回 `SQLITE_BUSY`，所以"设了 timeout 就一定能等满"是错的。
- WAL 下读事务升级写失败返回 `SQLITE_BUSY_SNAPSHOT`：**同一事务内不可重试**，必须 `ROLLBACK` 后重开；
  busy_timeout 对它也无效（SQLite 开发者论坛答复，非文档条款）。
- `busy_timeout` 只覆盖取锁等待，**不限制读事务时长**；`set_progress_handler` 只在 `step`/`prepare` 的 VM 指令边界触发，
  不能中断等锁。`sqlite3_interrupt` 会波及同一连接上仍在跑的其它语句；**写语句被中断则整个事务自动回滚**。
  因此读 deadline = progress handler + `interrupt`，并把中断视为连接级事件处理。
- 空闲/退出时 `PRAGMA wal_checkpoint(TRUNCATE)`：TRUNCATE=RESTART+成功后截零；RESTART 会经 busy handler 等读者，
  可能返回 `SQLITE_BUSY`（PRAGMA 返回三列，首列 1 = busy）；checkpoint 还要求独占 checkpoint 锁，此时 busy handler 不参与。
  WAL 增长的直接控制是 `wal_autocheckpoint`（默认 1000 页）；`journal_size_limit` 只决定**提交或 WAL reset 时**把文件截到多少，
  未设置就不截断——它不是增长上限。
- 并发读者会让 checkpoint 永远追不上（WAL checkpoint starvation），这是 §13 容量风险的来源；解决办法是缩短读事务
  与在空闲期 checkpoint，而不是调大 timeout。
- SQLite 3.51.3 修复过 WAL-reset bug（3.44.6/3.50.7 有回填）。触发需要"第一个 checkpoint 已完成、第二个 checkpoint
  启动的瞬间另一连接提交并 reset WAL"这一最小同时性窗口，所以"单写者 + 另一连接定期 checkpoint"正是风险形态：
  先核对 `sqlite3.sqlite_version`，不达版本就让 checkpoint 与写共用同一连接串行。

**B. 文件提交：`atomic_write` + 各自阶段机**

三本 journal（import / pull / storage）共用的只有"写临时文件 → fsync → `os.replace`"，
抽成 `ports/atomic_write.py` + `adapters/filesystem/journal.py` 的实现；**阶段枚举与回滚/前滚决策留在各自用例**。
不再假装三者共用一个 `JournalStore` 抽象——那是上一轮"假端口"的同款错误。

**C. 长任务：取消令牌 + 排空契约**

```python
def run(token: CancellationToken) -> None:
    token.raise_if_cancelled()      # 只表示"已请求停止"
# 固定顺序：取消 → 回调归零 → worker 退出 → 释放 workspace → 关 DB → 关窗口
```

`ShutdownReport.timed_out` 非空即 `shutdown_blocked=True`。

**D. 跨边界结果：三态 Envelope**

```ts
type Result<T> =
  | { ok: true;  status: "ok";      data: T }
  | { ok: true;  status: "partial"; data: T; failures: Failure[] }
  | { ok: false; status: "failed";  error: { code: string; message: string; retryable: boolean; details?: unknown } }
```

HTTP 用同一 `code` 映射状态码；前端 `invoke<T>()` 失败抛类型化异常；就绪拆成
`bridge/data/extensions/connection` 四个显式标志。

**E. 插件声明 3.0**

描述符新增/调整（对齐 VS Code manifest 的成熟概念，不照抄）：

| 字段 | 作用 | 现状问题 |
|---|---|---|
| `engines.host_api` | **SemVer 字符串**（`>=3.0,<4`），宿主拒绝不匹配 | 整数区间无法表达同 MAJOR 内新增点 |
| `activation` | `on_startup` / `on_first_use`（惰性启动） | 现在所有启用插件都可能被拉起 |
| `permissions` | 安装期授予的能力（library/filesystem/ui/background/events）；**不叫 `capabilities`**，避免与 VS Code 的 workspace-trust 语义混淆；`declared_endpoints` 只做审计 | 现在靠 `uses` 隐式表达，无法审计 |
| `extension_dependencies` | 插件间依赖（当前只允许官方包，失败即不可用） | 现在只能靠文案提示 |
| `actions[].timeout_seconds` | **单次调用**预算（request 默认 30，task 0=不限） | 现在硬编码 30s，`pick-path` 必超时 |
| `actions[].deadline_seconds` | **任务总时长**上限（与单次调用不同） | 现在没有总时限 |
| `actions[].interaction` | `none` / `dialog` / `native_confirm` | 现在只有 `native_build_confirm` 特例 |
| `services[].mode` | `on_demand` / `serve`；`serve` 不计运行时长配额 | 现在只有隐式 serve |
| `triggers` | `startup` / `interval` / `event`（带配额） | 现在没有声明式触发 |
| `contributes[].point` | 扩展点（由注册表生成枚举），替代写死的 `slot` | 现在 3 个槽写死在 schema 与前端 |
| `contributes[].commands` | 供宿主菜单/其它插件经宿主调用 | 现在没有跨插件命令 |
| `contributes[].view.assets_root` | UI 资源放行根（含 CSS/HTML/图标） | 现在放行 entry 父目录整树 |
| `display_name` + locale 表 | 多语言显示名与设置标题 | 现在显示名硬编码 |

`activation` 只在本项目有意义（我们没有 VS Code 的 contributes 隐式激活），因此保留但限定为
`on_startup` / `on_first_use` 两值。`concurrency` 只允许 `single`，不实现 `parallel` 就不写进 schema。
删除 `runtime.dependencies.build`（安装期不编译、不联网）。

CSP 采用**打包期哈希**而不是 nonce（ZIP 内静态 HTML 无法逐次注入 nonce）：

```text
default-src 'none';
script-src 'self';
style-src 'self' 'sha256-<每个包的内联 style 块>';
img-src 'self'; font-src 'self'; media-src 'self';
base-uri 'none'; object-src 'none'; form-action 'none'; frame-ancestors 'self'
```

要点：
- `default-src 'none'` 会连带禁掉 `img-src`/`font-src`/`media-src`，必须显式列出（4 个包当前无 `<img>`，但不能假定以后没有）。
- 哈希只对 `<style>` 元素生效；`style="…"` 属性需要 `'unsafe-hashes'` 才能放行——现有 4 个包是 0 处内联属性，所以不需要开。
- `style-src` 拦 `setAttribute('style', …)` 与 `el.style.cssText = …`，但**不拦** `el.style.display = …` 这类直接属性赋值；
  `insertRule` 在规范里挂 `'unsafe-eval'`，实际浏览器目前不拦。所以真正的隔离收益来自 `script-src 'self'`。
- 继承规则与 sandbox 无关：只有 **local scheme** 文档（`srcdoc`/`blob:`/`data:`/`about:blank`）继承父文档 CSP；
  走 http 路由的 iframe 只受自身响应头约束。因此每条插件 UI 响应都要自带上述头部。
- `'self'` 按文档自身 origin（含端口）匹配，随机端口本身没问题；改为显式 `http://127.0.0.1:<port>` 的真实理由是 sandbox 下 opaque origin 的判定边界，且该行为需在 WebView2 实测。

### 2.4 前端

```text
frontend/
├── shared/{bridge/{generated.ts,client.ts,errors.ts},focus.ts,tokens.ts,theme.css,naive-theme.ts,markdown.ts,extension-state.ts}
├── main/app/{App.vue,main.ts,MainWindow.vue}        # 网格/手势接线保留原位
├── main/components/{StartupOverlay,ImportMenu,SyncOverlay}.vue
├── main/features/memes/cache.ts                     # 由 useMemes 抽出的纯逻辑
└── settings-vue/{app,features,shared/createSettingsStore.ts}
```

- 只抽 3 个纯展示块；虚拟网格、框选、FLIP 在模板 ref 上强耦合，不搬。
- `rememberFocus/restoreFocus` 从 `main/shared/bridge.ts` 移到 `shared/focus.ts`，**不得随 Bridge 重写一起丢失**；
  `trapTabFocus` 目前只有定义、零调用，W-1 要真正接到 4 个弹窗上（现有键盘无障碍依赖的是前两个，不是它）。
- 两窗口共用 `shared/bridge/client.ts`；设置窗口删除 `any` 解码器与重复 DTO。

---

## 3. 切片处置（含落点阶段）

| 现有 | 目标 | 处置 | 阶段 |
|---|---|---|---|
| `core/database.py`（含既有 `adapters/sqlite/schema.py`） | 新增 `adapters/sqlite/{connection,schema_guard}.py`，`database.py` 改名为 `store.py`，`schema.py` 保留 | 只新增 2 个文件；删 `get_db()`；`commit` 收进 UoW | W2 |
| `core/imports.py` | `application/imports/service.py` + `domain/import_policy.py` + `adapters/filesystem/journal.py` | 拆分；删 journal v1 | W3 |
| `core/manifest.py`/`manifest_format.py` | `domain/manifest.py` + `application/manifest/build.py` + `adapters/filesystem/manifest_store.py` | 单一格式实现，写 v5 | W3 |
| `core/recovery.py` | `application/storage/switch.py` + `adapters/filesystem/recovery_marker.py` + `adapters/platform/file_lock.py` | 拆分 | W3 |
| `core/assets.py` | `domain/paths.py` + `adapters/filesystem/media_locator.py` + `adapters/platform/paths.py` + `composition/resources.py` | 拆分 | W2 |
| `core/config.py`/`crypto.py`/`gif_stego.py` | `domain/config_defaults.py` + `adapters/{platform/paths,security,media}` | 拆分；删全局 `get_config`、CLI `main` | W2 |
| `core/domain/*` | `domain/*` | 只保留有生产消费者的模型（`Task*`）；`SyncPlan` 等仅测试使用的删除 | W1 |
| `core/ports/*` | `ports/*` | 重写为窄端口；删 `MemeQueryPort` | W2 |
| `core/adapters/*` | `adapters/*` | 移动；`fetch_policy` → `adapters/network` | W2 |
| `core/plugins/*` | `adapters/plugin/*` | 移动（本就是适配器） | W6 |
| `core/schemas/bridge.py` | `presentation/desktop/bridge/contract.py` | 移动；契约由生成器产出 | W7 |
| `app/library*.py`/`folder_*.py`/`backup.py` | `application/{library,backup}` | 拆分；文件动作走 `ports/media` | W3 |
| `app/pull_commit_service.py` | `application/sync/pull_commit.py` | 属于同步写路径 | W4 |
| `app/{manifest_service,catalog}.py` | — | 别名删除（`manifest_service` 需先改 sync 导入） | W4 |
| `api/{memes,settings,sync}.py` | — | 零引用，删除（`api/__init__` 只导 `facades`） | W1 |
| `app/container.py` | `composition/container.py` | 装配收口；回调/关闭移 application | W2 |
| `app/bootstrap.py` | `composition/app.py` + `presentation/desktop/cli.py` + `adapters/platform/vite_build.py` | 拆分 | W2 |
| `app/operations*.py` | `application/operations/*` | 整文件迁入；W-1 先在原位修关闭判定，迁移只发生一次 | W2 |
| `app/remote_mutation_*` | `application/library/transactions.py` + `domain/errors.py` | W2 建 WriteGate；W4 把 remote mutation 合并进 gate（唯一调用方是 sync/LAN） | W2 → W4 |
| `app/extension_host.py` | `application/plugin/{catalog,invoke,tasks,callbacks,lifecycle,install,connections,settings}` | 拆分 | W6 |
| `app/extension_services.py` | `application/plugin/services/host.py` + `adapters/plugins/service_files.py` | 分离公共协调与实际文件能力；持久存储另经具名端口注入 | W6 |
| `app/extension_sessions.py` | 同上 + `ports/plugins.py` | 去 `host._*` 私有访问 | W6 |
| `app/extension_transfer.py` | `application/plugin/transfer.py` | 移动 | W6 |
| `app/settings.py`/`app/ports.py`/`services/ports.py` | `application/settings/apply.py` + `ports/desktop.py` | 合并 | W2 |
| `services/sync/*` | `application/sync/*` + `adapters/sync/object_store.py` | 重写；删 legacy 双轨 | W4 |
| `services/updates.py` | `application/update/*` + `adapters/network/download.py` | 拆分；状态进实例 | W3 |
| `services/lifecycle.py` | `application/lifecycle/close.py` | 移动 | W2 |
| `integrations/platform/*` | `adapters/platform/*` | 移动；补 `single_instance.py`（新实现，W-1 先写） | W2 |
| `integrations/imports/`（空包） | — | 删除 | W1 |
| `desktop/api/shared.py` | `adapters/observability/*` + `application/imports/url.py` | 拆分 | W7 |
| `window_manager.py` | 原文件（保留）+ 路由搬走 | `server_class` 在 W-1；重导出与路由在 W7 删 | W7 |
| `desktop/api/*`（93 方法） | `presentation/desktop/bridge/*` | 重写；删 facade 反射 | W7 |
| `desktop/media.py`/`security.py` | `application/media/locate.py` + `adapters/filesystem/thumbnail_cache.py` + `domain/paths.py` | 拆分 | W3 |
| `desktop/bottle_app.py`/`routes/*` | `presentation/desktop/http/*` | 移动/收窄注入 | W7 |
| `MainWindow.vue`/`useMemes.ts` | 原文件 + 3 组件 + `features/memes/cache.ts` | 只抽 3 块与纯函数 | W7 |
| `core/plugins/dependency_{install,build}.py` | — | 删除 | W6 |
| `core/plugins/dependency_{materializer,index}.py` | `plugins/tools/payload/` | 移出运行期；宿主 import 与 W5 **同一提交**切换 | W5 |
| `scripts/plugin_{payload_build,extension_package,stage_windows,runtime_materialize,inventory,checks}.py` + 两个探针 | `plugins/tools/build.py` + `plugins/tools/payload/` + `plugins/tools/probe.py` | 迁移（W-B）后合并（W5） | W-B / W5 |
| `requirements*.txt`/`setup.py`/`environment.yml` | `pyproject.toml` + `uv.lock` | 删除四份真源 | W0 |

---

## 4. 破坏性变更清单

| 类别 | 变更 | 影响面 |
|---|---|---|
| DB | 新基线 schema + 写 `PRAGMA user_version`；删除增量列升级 | 旧库只能经独立工具迁移 |
| 数据 | 停写 `perceptual_hash`、删 `stego_of_hash` 逻辑分支（列保留，不 `DROP`） | 旧库列保留 |
| 清单 | manifest 写 v5、只读 v5 | 旧远端索引经工具转换 |
| Journal | 只支持最新版本 | 旧 journal 由工具转换 |
| 备份 | 只识别目录化 ZIP；扁平包返回 `legacy_package_unsupported` | 旧包需工具重打包 |
| 插件 | 描述符 3.0；删除 `runtime.dependencies.build`；UI 必须外置样式（CSP 收紧） | 10 个包同批重打包 |
| 插件 | 删除 `dependency_indexes` 设置与其 UI（改为构建期输入） | 设置窗口与 Bridge 同步改 |
| 加密 | **运行期保留旧密文读取**（唯一例外），删除 XOR 写入 | 无 `cryptography` 时不产生新密文 |
| Bridge | 全部返回三态 envelope；生成契约取代手工冻结 | 前端同批重写 |
| 交付 | 删 `requirements*.txt`/`setup.py`/`environment.yml`；`uv sync --locked` 唯一路径 | CI 与本机脚本同改 |
| 功能 | 补单实例互斥（文档早已承诺、代码缺失） | 新进程启动即退出并提示 |

**唯一例外**：`adapters/security/secret_box.py` 保留"读旧密文"分支，并在 ADR 中标注保留到哪个版本。
其余任何模块出现旧格式读取分支，都算违规。

---

## 5. 实施阶段

硬规则：
1. 每阶段结束时**旧路径零引用**（门禁断言），不允许"新旧同时被调用"。
2. 每阶段独立可合并、可回滚；需要重写的测试超过约 30 个文件时，再切细。
3. 删除必须排在替换之后，或与替换同一提交。
4. **同一文件可以分阶段修改，但结构迁移只发生一次**：表里的"阶段"指结构归属；
   允许先原位修行为（如 W-1 改 `legacy.py` 的按 id 解析），再在归属阶段搬走，搬走时不再改行为。

### W-C 仓库收敛（与 W0 并行，先做）

目标不是"看起来整齐"，而是**减少入口与重复**：同一件事只有一个文件、一个命令、一份文档。
细表见 §19。

- 删除构建产物与本地残留：`dist/`、`build/`、`Temp/`、`*.egg-info`、`plugins/*/build/`、`src/wechat_keyfinder/`。
- 删除空包与占位：`src/ohmymeme/cli/`、`src/resources/.gitkeep`、`services/lan/`、`frontend/settings/`、`frontend/main/features/lan/`。
- 合并入口：`Makefile` → `mise`；`plugin_*` 六脚本 → `plugin_build`；两个 probe → 一个；`merge-dev-to-main.bat` 删除。
- 合并配置真源：`setup.py`/`requirements*.txt`/`environment.yml` → `pyproject.toml` + `uv.lock`（与 W0 同批）。
- 文档收敛：`docs/` 只保留 5 份（本文件 + 3 份现行 + `plugin-neutral-host`，后者 W8 删），其余 13 份进 git 历史（不建 archive 目录）。
- `HISTORY.md` 编码已损坏（中文乱码），改为 UTF-8 的 `CHANGELOG.md`；内容按 Keep a Changelog 重写。
- 退出：`python scripts/repo_lint.py` 通过（见 §7 #14）；跟踪文件 ≤ 485；跟踪目录 ≤ 120。

### W-B 宿主/插件边界分离（与 W-C 同批，独立性最高）

把"分发"从宿主里彻底拿出去。详细规则见 §20。

- 迁移：`scripts/plugin_*.py` 具名 6 个 + 两个探针 → `plugins/tools/`（**入口在这里创建**）；`config/plugin-manifest.json` → `plugins/index.json`。
- 迁移：`mise.toml` 的 `plugins-*` 任务 → `plugins/mise.toml`；宿主根 `mise run` 不再暴露插件任务。
- 迁移：`build.yml` 的 `package-plugins`、`check.yml` 的逐插件 job、`nightly.yml` 的 `nightly-plugins` → 新 `.github/workflows/plugins.yml`；`publish-nightly` 的 `needs` 重排。
- 宿主测试不再依赖 `plugins/`：品牌 token 改用 `tests/fixtures/plugin_tokens.json`（由 `plugins/index.json` 生成，插件侧反查）。
- 新增产物扫描与首启测试（门禁 #15/#16）。
- 退出：宿主产物扫描命中 0；空插件目录可完成基础闭环；`build.yml`/`check.yml`/**`nightly.yml`** 无 `plugins/` 引用；
  `plugins.yml` 独立跑通 10 包。

### W-1 行为修复与缺失功能（无结构变更）

这一阶段同时消化 §1.1 中"不等结构重写也必须修"的缺陷。**每行都必须点名函数**，否则无法验收。

| 项 | 具体改动 | 断言 |
|---|---|---|
| 更新下载上限 | `FetchPolicy.download_to` 不再走 `fetch_bytes` 的 20MiB 默认；按 `Content-Length` + 硬上限分别校验，可注入 | `test_download_to_accepts_25mib_installer`：25MiB 落盘、progress 单调 |
| 更新供应链 | `_fetch_json`/`_urlopen_mirror`：release 元数据与 digest **只**走 api.github.com；镜像只传二进制 | `test_release_metadata_never_uses_mirror`：伪造镜像 digest 被拒 |
| 更新线程 | `_urlretrieve_mirror` 线程 daemon 化；`.partN` 在所有 future 结束后统一清理 | `test_mirror_pool_joins_and_removes_all_parts`：返回前线程结束、零 `.part*` |
| 按 id 定位 | `media.find_meme_file`/`_rel_path_for`、`legacy.py` 4 处、`routes/media.py:34`、`window_manager` 的 `_find_meme_file`；同时修 `_file_cache` 的 filename 键与 `locate_in` 递归兜底 | `test_delete_uses_rel_path_for_identical_filenames`：同名 A/B 组，删 A 后 B 仍在 |
| 清空本地 | `_delete_all_local`：按 DB `(rel_path, filename)` 递归删，**文件先于元数据**；失败即停 | `test_delete_all_local_removes_nested_and_rescan_empty` |
| worker 超时 | `IsolatedRuntime._dispose`：超时先转 `quarantined` 再抛；强杀失败仍保留可重试记录；关闭路径捕获并汇总 | `test_dispose_timeout_quarantines_and_restart_succeeds`（与现有 `test_isolated_lease_failed_kill_stays_active` 同时绿） |
| 删除失败语义 | `_delete_meme_files`：`os.remove` 失败 → 不删行；**保持 `-> bool` 返回**，错误码留到 W7 的 Envelope | `test_delete_meme_file_in_use_keeps_row` |
| 自启回滚 | `save_settings`：先校验+持久化，再改自启；`set_auto_start` 自身失败也要回滚配置 | `test_autostart_failure_keeps_config_and_ui` |
| 启动构建 | `_ensure_vue_frontend` 捕获 `TimeoutExpired`/`CalledProcessError`（W2 再把它移出启动关键路径） | `test_vue_build_timeout_warns_and_continues` |
| 托盘/焦点 | `trapTabFocus` 接到 ConfirmDialog/InputDialog/TagEditor/CollectionBuilder 4 个弹窗；托盘不改 | `test_dialog_tab_traps_focus`（4 弹窗各一条） |
| 关闭判定 | `operation_shutdown.shutdown_report`：`timed_out` 非空即 `shutdown_blocked=True` | `test_shutdown_report_blocks_on_task_timeout` |
| HTTP/缩略图/贡献者/单实例 | `window_manager.py:465` 的 `bottle.run` 加 `server_class`；`media.thumbnail_path` 改临时文件+`os.replace`；`routes/contributors.py` 加 1h TTL+单飞；`acquire_single_instance` 必须接进 `bootstrap.main` | `test_bottle_run_uses_threaded_server_class`、`test_thumbnail_write_atomic`、`test_contributors_cached_one_hour`、现成的单实例测试 + `test_main_exits_when_lock_held` |

**共同前置**（不做这些，上面的测试无处安放）：
- 新建 `tests/conftest.py` 提供共享 `container`/`tmp_data_dir` 夹具（现在只存在于 `test_review_regressions.py`）。
- CI `check.yml` 只有 `ubuntu-latest`；Windows mutex/热键/托盘只能手工填平台矩阵，需在 PR 附证据。
- W-1 不动任何 `-> bool` 契约；需要新错误码的一律推迟到 W7。

退出：`pytest tests -q` 全绿（不是只跑 `application`/`presentation`）；每项至少 1 条失败→通过记录；平台矩阵填完。

### W0 工程基线

- 写 ADR（§14）：五个契约的**签名只进 ADR 与 `docs/`**，不写空实现（空实现会在 W2 起变成无人调用的死代码）。决策 D1–D7 固化。
- `pyproject.toml` 补 `[project]` 与 `[build-system]`；`uv.lock` 入库（先去掉 `.gitignore` 的 `uv.lock`）；
  `[tool.uv.workspace] members = ["packages/plugin-sdk"]` + `[tool.uv.sources] plugin-sdk = { workspace = true }`；
  注意 workspace 强制单一 `requires-python` 交集，发布校验用 `uv sync --locked --no-editable`。
- 引入 `import-linter`（`[tool.importlinter]`）；`root_packages` 是全局的，插件契约用**第二个配置文件** `--config`。
  W0 只报告不阻塞，W2 起阻塞。
- 旧库识别：新基线写 `application_id` + `user_version` + **库内 `schema_meta` 指纹**（当前代码三者皆无）。
  注意 `user_version` 默认 0、`VACUUM` 是否保留未文档化，因此**指纹是主判据**，版本号只做快速路径。
- **冻结性能基线**（§18.5）：打 tag、固定机器、冷缓存 N=30，写入 `docs/baseline.json`；此后所有"不变差"都用它比对。
- 退出：`uv lock --check` 通过；`import-linter` 在旧代码上给出预期违规清单；`baseline.json` 入库；ADR 归档。

### W1 零引用删除（只删已验证无消费者的东西）

- 删 `docs/plugin-{abi,action,provider}-matrix.json`、`integrations/imports/` 空包、`src/ohmymeme/cli/` 空包、
  `features/lan/` 与 `frontend/settings/` 空壳。
- 删 `api/{memes,settings,sync}.py`（全仓零引用，`api/__init__` 只导 `facades`）、`system.is_wsl`、
  `protocol.message_result`、`clipboard.copy_text`、`updates.reset_check_cache`、`system.frozen` 恒等分支。
- 删 `core/domain` 无消费者模型：`Task*` 改引用 `domain/operations`；`SyncPlan/SyncEntry/SyncOperation` 等仅测试使用，直接删。
- `_write_recovery_marker`：生产零调用，但 `tests/application/test_import_service.py` 仍在调用——
  **连同这两条测试一起改**，不能只删实现。
- **不动**：`api/facades.py`（`window_manager.py:53` 使用，留 W7）、`app/manifest_service.py`（sync 使用，留 W4）。
- 退出：`git grep -nw <符号>` 与 AST import 扫描均为 0；`pytest tests -q` 绿；无 import 断链。

### W2 持久化与写路径

- 新增 `adapters/sqlite/{connection,schema_guard}.py`；`database.py` 改名 `store.py`；`schema.py` 保留。
  写 `application_id` + `user_version` + 指纹；所有写走 UoW；`PRAGMA busy_timeout` 每条连接；
  读事务用 `set_progress_handler` 设 deadline；退出时 `wal_checkpoint(TRUNCATE)` + `journal_size_limit`。
- `_IMPORT_LOCK` 抽成独立模块，与 `WriteGate` **同一提交**替换 `container`/`backup`/`legacy` 三处调用点
  （否则两把锁顺序相反）。W2 的 gate 只接管本地写；`remote_mutation` 的 lease/代次在 W4 并入同一个 gate
  （届时其唯一调用方 sync/LAN 也在重写）。存储切换单独走"排空 → 切换"。
- `domain/{paths,reorder,pull_plan,collation}` 落地；`ports/{unit_of_work,library,media,atomic_write}` 与各自的首个消费者同批落地；
  `collation` 的拼音表由 composition 注入。
- 路径规则统一（Windows 保留名、ADS `:`、尾随点/空格、大小写），DB 唯一性统一 collation。
- `tools/migrate_legacy.py` 骨架（W3 补全）。
- 退出：`adapters/sqlite/*` 内 `.commit()` 计数为 0（**白名单**：`backup_to` 的独立备份连接与迁移工具连接）；
  **只有 UoW 能写**（无 UoW 的连接包装器直接抛）；并发写无 `database is locked`；
  `write_sites.json` 由 AST 生成，且每个站点附测试名；工具连跑两次幂等。

### W3 用例层（图库 / 导入 / 存储 / 备份 / manifest 读取）

- `application/{library,imports,media,manifest,storage,backup,update}` 落地；导入/媒体动作走 `ports/media`。
- 导入解压/解码一律设上限（`lzma.decompress(max_length=…)`、ZIP 成员上限、像素上限），并补恶意样本测试。
- 迁移工具补全：manifest v2/v3/**v4** → v5、journal v1、扁平包、插件配置（§6.2）。
- **W3 的工具只做 dry-run/报告，不落盘 v5**：运行期仍写 v4，避免"本机 v5、旧机 v4"的半发布态；
  v5 落盘与激活都在 W4。
- 删 journal v1 分支、`get_config()`（先改 `get_db()` 内的裸构造与测试）。
- 退出：三本 journal 共用 `atomic_write` 单测；迁移工具在**签入的真实旧数据夹具**上 dry-run/apply 各一次；
  旧路径零引用。

### W4 同步分层（含 pull 提交与 v5 激活）

- `application/sync/{plan,transfer,push,pull_commit,status}` + `adapters/sync/object_store.py`；
  `CancellationToken` 贯穿；每相位 deadline。
- `pull_commit_service` 与 `remote_mutation` 一并迁入（它们是同步写路径，不属于 W3）。
- 删 legacy 双轨、模块级进度状态、`planning.py` 转发壳、`app/manifest_service.py`，并激活 v5。
- 退出：旧模块级进度符号零引用；manifest v5 往返、取消、409 busy、部分成功各一条；
  跨版本场景（旧远端 v4 → push 覆盖）有测试。

W4b 的取消实现以协作停止为边界：Python 的 `Future.cancel()` 不会终止已经运行的线程，
必须由传输代码检查取消信号；退出线程池、连接及 owner 排空之前不能释放 mutation lease。
pull 在发布文件前允许取消，进入可恢复提交窗口后完成提交或保留 journal，不将取消请求解释为零变更。
本切片的实例状态、取消令牌与 push/pull 拆分不代表本节全部 gate、v5-only 或发布验收完成。
参考：[Python futures](https://docs.python.org/3.12/library/concurrent.futures.html)、
[Context Variables](https://docs.python.org/3.12/library/contextvars.html)。

### W5 构建链单一化（与 W6a 同一提交）

- `plugins/tools/build.py`（`runtime|payload|package|inventory|checks` 子命令）+ `plugins/tools/payload/`；
  删除 4 个重叠脚本与 `scripts/nuitka/build.py` 的重复 helper（`scripts/buildlib.py` 只服务宿主）。
- `dependency_{materializer,index}` 移出运行期；宿主 `extension_host/settings` 的 import **同一提交**切换。
- 退出：干净检出可物化 `payloads/`（否则显式声明为 CI-only 并给缓存路径）；`build.py checks` 输出不变；
  `tests/core/test_isolated_runtime.py` 里按路径加载的两处已改。

### W6 插件平台 + SDK 3.0（依赖 W3/W4/W5）

- **W6a 可选字段**：`permissions`/`triggers`/`point`/`commands`/`locales` 进 schema（可选），宿主仍收 2.x；无前置。
- **W6b 拆宿主**：`extension_host` 拆 8 类，`extension_services` 按服务拆，session 去私有访问；依赖 W3/W4。
- **W6c 升 3.0**：`schema_version=3`、删 `runtime.dependencies.build`、10 包重打包、CSP 哈希、
  删 `dependency_indexes`；依赖 W6a/W6b/W5。
- **W6d 能力运行期**：permissions 三处复核、服务注册表 + `initialize` 协商、events（ack + 持久队列）、
  触发器/配额、storage 配额、日志环形缓冲；依赖 W6c；门禁 #18。
- **W6e 扩展点与命令**：`PointSpec` 注册表、3 稳定 + toolbar、`proposed` 点校验、`x-commands`；
  依赖 W6d **与 W7b**（toolbar 渲染器落在主窗口）。
- 退出：10 个 `plugin.json` 均 3.0；`plugins/tools/build.py checks --execute` 逐包 10/10；
  宿主零品牌扫描绿；插件隔离契约绿；#17/#18 绿。

### W7 表现层 Bridge + 前端（W7a 依赖 W3，W7b 依赖 W4/W6）

- W7a：Envelope + 生成器 + 只读控制器（图库/设置/窗口），不动同步。
- W7b：同步控制器、删 `facades`/`facade_base` 反射、`window_manager` 删重导出、路由搬走。
- 前端 `shared/bridge/client.ts` + `invoke<T>` + 四态就绪；`shared/focus.ts` 承接焦点工具；设置窗口类型化。
- 退出：契约三源等值（HTTP 路由表 == 桥方法表 == 前端每个 `invoke(` 站点）+ 参数个数 + 生成器 `--check` 零 diff；
  `npm run typecheck && npm run test` 绿；键盘回归（Tab 陷阱/焦点归还）。

### W8 收口

- 门禁全绿、基线清空；CI 使用 workflow 依赖锁（或钉 SHA）+ 顶层 `contents: read` +
  `persist-credentials: false` + job 级提权 + `workflow_run` 校验 `event`/`head_repository` + CODEOWNERS + Dependabot。
- 文档同步（§11）、历史文档删除（§12）、§19 仓库收敛复查、删除 `build/`/`*.egg-info` 残留。
- 退出：干净检出 `uv sync --locked && mise run check` 全绿；`git grep -l 'requirements.txt\|setup.py\|environment.yml'` 为空。

### 依赖关系

```text
W-C ∥ W-B ∥ W0 ∥ W-1              （仓库收敛、边界分离、工程基线、行为修复互不依赖）
W0 → W1 → W2 → W3 → W4 → W6a → W6b → W6c → W6d → W6e → W8
                          └──→ W7a ──→ W7b ────────────↗
W0 → W5 ──→ W6c（W5 与 W6a 同一提交）
```

W7a 可与 W4 并行；W7b 不能。W6b 不能早于 W3/W4（`extension_services` 依赖图库回调）；
W6e 需要 W7b 的 toolbar 渲染器。

---

## 6. 数据迁移（独立工具）

### 6.1 契约

- 运行期只认最新 schema。启动时检查三件事：DB 内的 `application_id` + `user_version` + **库内 `schema_meta` 表里的 schema 指纹**、
  本地 manifest 版本、三本 journal 的版本。任一为旧 → **fail-closed**，不启动窗口，输出统一指令：
  `legacy_data_requires_migration: 请先运行迁移入口`（若发行则为 `OhMyMeme.exe --migrate`，开发环境为 `python tools/migrate_legacy.py --apply`）。
  指纹必须**存在库里**而不是旁挂文件（旁挂文件在备份恢复/外部替换 DB 后会与库脱钩）。指纹是主判据：
  `user_version` 默认 0，且 `VACUUM`/`VACUUM INTO` 只承诺逻辑内容相同，未承诺保留 header 字段。
  迁移或 VACUUM 之后必须显式重写 `application_id`/`user_version`；0 一律视为"无版本"。
- 工具可 import 标准库 + `domain/`（纯格式与路径规则）+ `adapters/sqlite`；**禁止** import `application`/`presentation`/
  插件运行期/任何写用例。这样格式实现仍只有一份（在 `domain/`），工具不会被迫复制 manifest 解析。
- 默认 **dry-run**，`--apply` 才写；**写前强制备份**到 `<data_dir>/migration-backup-<timestamp>/`，备份失败即中止；幂等；离线。
  另提供 `--restore-backup <目录>`（恢复 DB/原图/config/plugin-data）。
  **单向升级**：不提供 `--downgrade-remote`；迁移后的数据不被旧版本支持。
- 工具同时是测试对象：`tests/migration/` 改为"合成旧数据 → 工具 → 新数据"的往返测试。

### 6.2 转换矩阵

| 输入 | 动作 | 失败语义 |
|---|---|---|
| 旧 DB（指纹不匹配 / 旧列集） | `integrity_check` → 新库 → 逐表逐列搬运 → 行数/外键/唯一约束/`user_version` 校验 → 原子替换 | 保留原库，退出码非零并打印失败阶段 |
| 旧 `config.json`（`version` 是**应用版本串**，不是 schema 版本；`_REMOVED_KEYS` 会直接丢字段） | 按字段映射写入新配置；未知字段进 `archived_settings`，不静默丢弃 | 任一字段无法映射则整份拒绝 |
| `plugin-data/<id>/legacy/config.v1.json`、`config.v1.meta.json`、`migrations.json` | 保留原始字节归档；按描述符迁移声明投影到新命名空间；密钥重新加密 | 缺描述符则保留并报告 |
| 插件平铺配置（旧 `config.json` 品牌字段 → 插件 settings） | 按描述符 `migrations` 逐条投影 | 同上 |
| 旧 `sync_connection`（插件 ID + 服务 ID） | 解析为新连接引用；未知/卸载插件 → 置空并报告 | 不静默换成别的后端 |
| `plugins/installed.json`（SDK 2.x 记录） | 升级为 3.0 记录；活动版本指向新 payload 指纹 | 旧包无 3.0 payload → 标记 `plugin_upgrade_required` |
| 旧 manifest v2/v3/**v4** | 读 → 写 v5 → 覆盖本地（v4 是当前写入版本，必须有） | 单条不安全则整份拒绝 |
| 旧远端 manifest | `--remote-manifest <本地副本>` 转 v5；push 可覆盖远端；pull 遇未知版本告警 | 明确提示"先 push 再 pull" |
| journal v1：`.import-recovery.json`、`.ohmymeme-pull-recovery.json`、`.ohmymeme-storage-recovery.json` | 分别是 import v2/v1、pull v2/v1、storage marker v1，逐个转换 | 拒绝继续并列出路径与阶段 |
| 扁平备份包（`backup.json` 只有 `app_version/created_at/file_count`，没有格式版本号，只能按 `files/` 前缀判形） | 解包 → 按 `rel_path` 重建目录 → 重打包 | 报 `legacy_package_unsupported` + 命令 |
| `dependency_indexes` / `dependency_probe` / `disabled_plugins` 字段 | 不再属于运行期配置；丢弃前打印清单 | 用户可见的镜像列表需人工确认 |
| 旧 XOR 密文 | 读出 → 新算法重写 | 无密钥时 fail-closed |

### 6.3 告知

- 迁移工具在 W3 完成并在夹具上验证，但**随 W4 发布**（v5 落盘与运行期激活同批）；W3 合并不改变运行期行为。

- README 增加"升级到 0.7"一节；首次启动失败文案与错误码 `legacy_data_requires_migration` 固定，
  命令写 `OhMyMeme.exe --migrate`（不是 `python tools/...`）。
- 迁移备份目录不自动删除；工具输出下一步命令。

---

## 7. 门禁与验收

**主工具 `import-linter`**（`[tool.importlinter]`）。三条限制：`root_packages` 是**全局**的（单配置可含多个根，
但根必须可 import，所以插件根通常单开一个配置）；`protected` 只拦**直接** import；`exhaustive` 只对**带 `containers` 的 layers** 生效。

| # | 契约 | 表达方式 | 落点 |
|---|---|---|---|
| 1 | 六层顺序 `composition > presentation > application > adapters > ports > domain` | 一条 `layers`（含 `containers`，官方明确包含间接导入）；`exhaustive = true` + `exhaustive_ignores`（至少含 `__main__.py`、`conftest` 之类非层入口） | W2 |
| 2 | layers 兜不住的非法边 | `forbidden` 逐条列：正向但禁止的 `presentation→adapters`、`presentation→ports`、`application→adapters`；反向的 `domain→ports`、`adapters→application` | W2 |
| 3 | `adapters` 包间独立 | `independence` 枚举 `adapters.*` 子包（它检查任意方向的**间接**依赖）；共享子包用 `ignore_imports` 显式放行 | W2 |
| 4 | 只有 `composition` 能 import 具体适配器 | `protected`（`protected_modules` + `allowed_importers = ["ohmymeme.composition"]`；`as_packages` 默认已允许被保护包的子模块互引） | W2 |
| 5 | `adapters/*` 无循环 | `acyclic_siblings`（`ancestors` + `depth`，默认 10） | W2 |
| 6 | 插件包只依赖 SDK 与自身 | `forbidden`（插件根单独配置） | W6 |

**AST 门禁**（表达 import-linter 表达不了的）：

| # | 规则 | 判定方式 | 落点 |
|---|---|---|---|
| 7 | 组合根只构造，不含业务 | AST 语句白名单（`import`/常量赋值/构造调用/仅依赖 `sys.platform`/`sys.frozen`/`os.environ` 的 `if`）；每文件 ≤200 行、每个构造函数 ≤40 语句 | W2 |
| 8 | `presentation` 无 `os.remove/hashlib/sqlite3/os.walk` 调用点 | 符号禁用表 + 路径白名单 | W7 |
| 9 | Bridge 契约 = 路由表 = 前端调用点 | **三源**等值：`routes/*.py` 的路由表、控制器的 `@bridge_method`、前端每个 `invoke("…")` 字面量；参数个数一致；`tools/gen_bridge.py --check` 零 diff；`len >= 90` 下界 | W7 |
| 10 | 单一依赖真源 | 断言 `requirements*`/`setup.py`/`environment.yml` 不存在；`pyproject` 含 `[project]`；其余 `*.txt/*.yml` 出现 `==` 或 `pip install` 即失败 | W0 |
| 11 | 宿主零品牌 token（URL 除外） | token 由 `tests/fixtures/plugin_tokens.json` 提供（该 fixture 由 `plugins/index.json` 生成，插件侧反查保证不腐化）；`src/ohmymeme/**` 命中 0 | W6 |
| 12 | 关闭顺序 | 桩记录序列（取消→回调→worker→DB→窗口）；W-1 先断言"回调→DB"，W6 再加 worker | W-1 / W6 |
| 13 | 写路径异常必回滚 | 连接 `isolation_level=None` + 线程本地 UoW 令牌；`set_authorizer` 在无令牌时拒绝写（它**只能**当绊线，无法判断"事务内外"）；`write_sites.json` 由 AST 生成且每个站点必须带测试名；逐站点注入"中途抛错"断言无部分状态、`not conn.in_transaction` | W2 |
| 14 | 仓库卫生 | `scripts/repo_lint.py`：根目录白名单、`docs/` 白名单、禁止 `requirements*`/`setup.py`/`environment.yml`、禁止空目录与占位 `__init__.py`、禁止单文件目录、禁止 tracked 构建产物 | W-C |
| 15 | 宿主产物零插件 | 产物 allowlist 扫描（SDK 例外）：官方插件包、`plugin.json`、`payloads/`、`index.json` 命中 0；`build.yml`/`check.yml`/`nightly.yml` 无 `plugins/` 引用 | W-B |
| 16 | 零插件首启 | `tests/packaging/test_zero_plugin_first_run.py`：空插件目录完成导入/搜索/复制/备份/恢复 | W-B |
| 17 | 扩展点注册表 | `plugin.schema.json` 的 `point` 枚举由 `domain/extension_points.py` 生成；未知点忽略并告警；每个 stable 点有 fixture 契约测试 | W6e |
| 18 | 能力强制 | `permission_not_declared`/`permission_denied`/`quota_exceeded`/`plugin_slow`/`unsupported_command` 各一条；授权撤销后立即失效；事件 ack 重放 | W6d |

补充规则：

- **只认 UoW 写**：连接包装器在没有 UoW 时对任何写语句直接抛错，而不是靠"约定"。
- **零引用证据**：`git grep -nw <符号>` 与 AST 的 `Import/ImportFrom/Call.args` 字符串扫描**同时**为空才允许删除。
- **迁移幂等**：第二遍 `--apply` 后 `sqlite3 .dump` 规范化后的 sha256 不变，且行数/FK/唯一约束/`user_version` 一致。
- 需要运行期证据的规则（描述符=注册集合、插件真实 import）放在 `plugins/tools/build.py checks --execute`，不写进静态门禁。

---

## 8. 删除清单（含先决条件）

| 项 | 先决条件 | 阶段 |
|---|---|---|
| `docs/plugin-{abi,action,provider}-matrix.json` | 无消费者（已验证） | W1 |
| `integrations/imports/`、`cli/` 空包、`frontend/settings/`、`features/lan/` 空壳 | 无 | W1 |
| `_write_recovery_marker` | 生产零调用，但 2 条导入恢复测试在调用 → 连同测试一起改 | W1 |
| `core/domain` 无消费者模型、`MemeQueryPort` | `Task/TaskId/TaskState` 被 `app/{backup,operations,operation_coordinator,operation_runtime}` 消费，保留；`SyncPlan/SyncEntry/SyncOperation`、`collections/queries/sorting/values` 无外部消费者，删；`MemeQueryPort` 零消费者，删 | W1 |
| `api/{sync,memes,settings}.py` | 全仓零引用（`api/__init__` 只导 `facades`） | W1 |
| `api/facades.py`、`facade_base._call`、`_last_bridge_error` | Bridge 控制器就位；`_last_bridge_error` 仍被 `tests/contracts/test_plugin_sdk2_bridge.py` 断言，需同批改 | W7 |
| `window_manager` 重导出墙 | 调用点迁移；`tests/application/test_legacy_api_ownership.py` 正断言这组重导出，需同批改 | W7 |
| `window_manager._file_sha256` | 零调用，直接删 | W7 |
| `get_db()` / `get_config()` | 所有调用点改注入；注意 `MemeDB()` 缺省构造也调 `get_config()`，直构点与测试要同批改 | W2 |
| manifest v2/v3/v4 读取、journal v1、扁平包支持 | 迁移工具就绪；**v4 读取删除与 v5 激活同批（W4）**，否则 W3 的运行期读不了自己写的 v4 | W4 |
| `_apply_remote_collections/_apply_remote_order`、`_legacy_pull`、`_run_legacy_mutation` | `_apply_remote_*` 由 `container.py` 的 LAN/扩展元数据路径调用（**不是**生产 pull），与 W4 的 pull 重写同批处理 | W4 |
| `app/manifest_service.py` | sync 改为直接用 domain/application | W4 |
| `core/plugins/dependency_{install,build}.py` | `extension_host.prepare_dependencies` 与 `dependency_install→build` 链已切换；构建链（W5）就绪；`test_plugin_neutral_host.py` 与 `test_dependency_build.py` 同批改 | W6 |
| `dependency_indexes` 设置 + UI | 构建期输入替代；src 15 处/7 文件、测试 1 文件 17 处、前端 8 处（含生成的 `bridge.ts`）同批改 | W6 |
| 宿主侧 `schema_version != 2` 的目录投影分支 | 该分支只产出 `upgrade_required` 原因，不是可执行升级路径；删前确认前端 `extension-state.ts`/`ExtensionManager.vue` 的 `!== 2` 判断同批改；**不动** `package_store.py` 的状态文件版本与 `sdk/bootstrap.py` 的 runtime env 版本 | W6 |
| `requirements*.txt`/`setup.py`/`environment.yml`/空壳 `uv.lock` | uv workspace 就绪；`test_plugin_neutral_host.py`、`test_quality_gates.py`、`test_plugin_inventory.py` 读这些文件，需同批改读 `pyproject` | W0 |
| `plugin_{payload_build,extension_package,stage_windows,runtime_materialize}.py` | `plugin_build.py` 覆盖其能力 | W5 |

**迁移而非删除**：`config/plugin-manifest.json` → `plugins/index.json`（W-B）；宿主测试改读 fixture，不再依赖它。

---

## 9. 测试处置总表

| 类别 | 文件 | 处置 |
|---|---|---|
| 同步 | `tests/test_sync.py` | 重写为实例状态 + 注入 clock/backend |
| 启动 | `tests/test_startup.py` | 规则迁 `application/test_presence.py`，UI 断言删除 |
| 契约 | `tests/contracts/test_pywebview_bridge.py` | 重写，并升级为门禁 #9 本体 |
| 前端 | `tests/frontend/main_window_virtual.test.ts` | 只改夹具（W7 不搬网格接线） |
| 前端 | `tests/frontend/bridge_decoder.test.js` | 随 decoder 删除 |
| 图库桥 | `tests/application/test_library_bridge.py` | 删除，能力拆入 controller 单测 |
| 归属 | `tests/application/test_legacy_api_ownership.py` | 改写成 controller 归属测试（现断言 `window_manager↔legacy↔facade` 是同一对象） |
| 单实例 | `tests/test_review_regressions.py` 中的单实例断言 | 当前必失败，作为 W-1 的验收本体 |
| 表现层 | `tests/presentation/*`（3 文件） | 路由搬移 + `server_class` + 安全钩子；W-1 改路径，W7 断言扩展 |
| 依赖 | `tests/core/test_dependency_*.py`、`test_extension_packaging.py` | `install/build` 随删；`materializer/index` 迁 `tests/scripts/`，不能整体删除 |
| 打包 | `tests/core/test_plugin_{inventory,payload_build,device_probe,stage_windows}.py`、`tests/core/test_worker_bundle.py`、`tests/test_plugin_packaging.py`、`tests/test_package_smoke.py` | 都按脚本路径/文本断言，W5 统一改为调用 `plugin_build.py` |
| 扩展 | `tests/app/test_extension_dependencies.py`、`tests/services/test_extension_sync.py` | W4/W6 随依赖物化与同步重写更新 |
| domain | `tests/domain/*`（5 文件） | 只保留新 `domain` 有消费者的部分；`SyncPlan` 等死模型连同测试删除 |
| 迁移 | `tests/migration/*`（2 文件） | 改为迁移工具往返测试 + 签入真实旧数据夹具；`test_manifest_v4.py`/`test_manifest_service.py` 换 v5 夹具 |
| 核心 | `tests/test_core.py`（88 条） | 拆四块：Config 迁移、DB 7 表/`_migrate`、`journal_mode`、`get_db`；DB 部分随 UoW 重写 |
| 主机回归 | `tests/test_plugin_host_regressions.py` | 名不符实（实测是 sync 临时清理/进度隔离），并入 `test_sync` 重写 |
| 导入 | `tests/application/test_import_service.py` | `_write_recovery_marker` 2 处 + 签名断言，随 §8 同批 |
| SDK | `tests/sdk/*`（3 文件） | worker RPC/services 随 3.0 重写 |
| 契约 | `tests/contracts/test_plugin_sdk2_bridge.py` | `_last_bridge_error` 断言随 W7 改 |
| 前端 | `tests/frontend/extension_*.test.ts`（5 文件） | 断言保存/清空 `dependency_indexes`，随设置项删除改 |
| 抓取 | `tests/adapters/importers/test_fetch_policy.py` | `max_bytes`/oversize 随 W-1 拆分 |
| 恢复 | `tests/application/test_pull_metadata_commit.py`、`tests/recovery/test_storage_recovery.py` | journal v1 / marker v1 分支随 W3/W4 改 |
| e2e | `tests/e2e/*.spec.js`（2） | 门禁 #9 的运行时验证，与 W7 同批更新 |
| 架构 | `tests/architecture/*` | 随层改名重写；`test_quality_gates.py` 的 requirements/environment 断言改为读 `pyproject` |

---

## 10. 非功能与平台对照

| 能力 | 现状 | 计划动作 | 阶段 |
|---|---|---|---|
| 单实例 | 代码无实现，但 `tests/test_review_regressions.py` 已有断言且当前失败 | 实现 `acquire_single_instance`（Win mutex / POSIX flock）并让该测试转绿 | W-1 |
| 托盘 | `bootstrap.py` 已按 `platform.system()` 跳过 Linux/Darwin | 保留；平台矩阵按此填写 | — |
| 全局热键自愈 | 仅 Windows 有钩子探针 | 保留，补日志断言 | W-1 |
| 剪贴板三格式 | CF_DIB/CF_HDROP/自定义格式 | 原样保留（平台兼容不是"专属逻辑"） | — |
| 原生拖拽 | 仅 Windows（WinForms） | 保留；非 Windows 返回明确错误码 | W7 |
| 更新检查镜像 | 4 个镜像 + 直连；摘要取自镜像 JSON | 保留镜像；摘要只走直连（W-1 已修） | W3 |
| 启动动画 | 6s 兜底 + 降低动效 | 保留；抽成 `StartupOverlay` | W7 |
| 日志/诊断 | `export_logs`、`hotkey.log` | 统一到 `adapters/observability`；保留导出入口 | W7 |
| 备份/恢复 | ZIP + 空库校验 | 内容不变，结构迁移 | W3 |
| 存储切换 | 锁 + marker + rebind | 独立"排空→切换"路径 | W3 |
| 性能 | 虚拟网格 + 万级库 manifest 全量 `search` | 保留虚拟化；manifest 改分批查询（W3） | W3 |
| 无障碍 | `trapTabFocus` 只有定义、零调用 | 真正接入弹窗并回归测试；工具迁 `shared/focus.ts` | W-1/W7 |
| i18n | 中文硬编码 + 少量英文 | 不引入 i18n 框架；错误码集中（`domain/errors`） | W7 |

平台矩阵（W-1 与 W8 各填一次）：

| 能力 | Windows | macOS | Linux |
|---|---|---|---|
| 线程化 HTTP | 必测 | 必测 | 必测 |
| 原生拖拽 | 必测 | N/A（明确不可用） | N/A |
| 热键 | 必测（含自愈） | 必测（pynput 权限） | 必测（X11/Wayland 差异） |
| 托盘 | 必测 | 跳过（平台门控） | 跳过（平台门控） |
| 单实例 | mutex | flock | flock |
| 打包 | InnoSetup | dmg（双架构） | AppImage/deb/rpm |

---

## 11. 文档同步清单（重构后必须改，否则就是新的"文档说了算"）

| 文档 | 失效内容 | 动作 |
|---|---|---|
| `AGENTS.md` | 代码规范"无类型标注（database.py 除外）" | 改为"domain/ports/adapters 全类型；其余按模块声明" |
| `AGENTS.md` | manifest 读 2/3/4、写 4 | 改为"只写 v5、只读 v5" |
| `AGENTS.md` | 7 表、journal v2、全局进度兼容态、LAN v1 | 按新 schema/协议重写 |
| `AGENTS.md` | 多线程 HTTP/缩略图原子写/贡献者缓存/单实例 | W-1 后改为"已实现"，并加测试引用 |
| `AGENTS.md` | 核心目录树、模块表 | 按 §2.2 重写 |
| `README.md` | 兼容扁平备份包、setup 安装、tsconfig 断言 | 改为迁移工具、uv、新类型门禁 |
| `docs/project-structure.md` | 整个目录地图 | 重写（不是增量补丁） |
| `packages/plugin-sdk/README.md` | SDK 2.x 契约、payload 结构 | 重写为 3.0 |
| `docs/plugin-worker-protocol.md` | `log` 通知、错误码 | 按 3.0 重写 |
| `plugins/*/README.md` | 依赖声明、设置项（`dependency_indexes`） | 逐包改 |

---

## 12. 历史遗留归档

| 内容 | 处置 |
|---|---|
| `docs/plugin-{platform,runtime,distribution,ui-injection,dependency-install,windows-device-acceptance}-plan.md` | 删除；内容在 git 历史（`git log -- docs/`），不建 archive 目录 |
| `docs/architecture-{review,remediation-plan}-2026-10.md`、`docs/plugin-decoupling-implementation.md` | 删除；本文件继续作为现行方案，追溯用 git 历史 |
| `docs/plugin-neutral-host-implementation.md` | W8 删除；删除前先改掉 `README.md`/`AGENTS.md` 对它的引用，把"当前授权"合并进本文件 |
| `docs/plugin-{abi,action,provider}-matrix.json` | 删除 |
| `docs/plan-{filesystem-grouping,infinite-scroll-rewrite}.md` | 删除（计划已实现或废弃） |
| `Temp/`、`plugins/*/build/`、`packages/plugin-sdk/src/*.egg-info/`、`plugins/*/src/*.egg-info/` | 清理（本地优先；`.gitignore` 已有 `build/`、`*.egg-info/`） |
| `.gitignore` | 去掉 `uv.lock`；补 `Temp/`（`build/`、`*.egg-info/` 已有） |

---

## 13. 风险登记

| 风险 | 概率/影响 | 缓解 |
|---|---|---|
| 拆 `database.py` 破坏锁/事务语义 | 中/高 | W2 先加 UoW 与并发测试，再删旧入口 |
| 迁移工具损坏用户库 | 低/极高 | dry-run、复制、校验、原子替换、保留备份 |
| 用户覆盖安装后无法启动 | 高/中 | 统一错误码 + README + 迁移工具随发行包提供 |
| 插件 3.0 让旧包不可用 | 高/中 | 先加可选字段，再升版本；10 包同批；宿主对旧版本明确报错 |
| 前端回归（虚拟网格/框选/拖拽/无障碍） | 中/高 | 只抽展示块与纯函数；焦点工具单列迁移；夹具同批改 |
| 阶段中途双轨 | 中/高 | 每阶段"旧路径零引用"门禁 + 删除先决条件表 |
| `payloads/` 不入库导致插件阶段不可验证 | 高/中 | W5 先于 W6；干净检出必须能物化 |
| W6 工作量低估（宿主 + 10 包 + 254 测试） | 高/中 | 分三步：可选字段 → schema 升级 → 拆宿主 |
| SQLite WAL 无界增长 | 低/中 | 读事务 deadline + 空闲/退出 checkpoint + `journal_size_limit` |
| 路径同一性错误（同名不同组互相覆盖/误删） | 高/高 | W2 统一路径规则与唯一性 collation；W-1 先修按 id 解析 |
| 更新链路供应链（摘要与包同源镜像） | 中/极高 | 摘要只走直连；安装包校验失败即拒绝 |
| 迁移工具与旧发行版并存期 | 中/中 | 保留上一版本安装包与迁移说明；工具支持 `--restore-backup` |

---

## 14. ADR（MADR 结构）

`docs/adr/NNNN-*.md`，YAML front matter 放 `status/date/decision-makers`；正文含
**Context and Problem Statement / Decision Drivers / Considered Options / Decision Outcome / Consequences / Confirmation**。
`Confirmation` 写成可执行门禁，例如"§7 #1–#6 + `tests/architecture/test_import_linter.py`"。

1. 分层与依赖规则：主链用 `layers`，其余非法边用 N 条 `forbidden`；`adapters` 包内互引的边界
2. 单写者 + `BEGIN IMMEDIATE`（为什么不用 ORM/连接池；`busy_timeout`/读 deadline/checkpoint 策略）
3. `atomic_write` + 各自阶段机（为什么不做统一 `JournalStore`）
4. manifest v5 与"同 filename 最深目录唯一"；v4 是当前写入版本，迁移必须覆盖
5. 三态 Envelope 与错误码表；`partial` 的判定规则
6. 插件描述符 3.0（删除依赖物化、`permissions` 命名、CSP 哈希、`assets_root`）
7. `uv` workspace：SDK 为独立成员、`[tool.uv.sources]`、发布用 `--no-editable` 复核；
   **workspace 不提供依赖隔离**，由 import-linter + `forbidden(include_external_packages)` 补
8. 独立迁移工具 + 运行期 fail-closed；`user_version` 单值不足以识别旧库，指纹为主判据
9. 有意偏离：配置留在 `%APPDATA%` 而非环境变量（12-Factor III）
10. 有意偏离：日志写本地文件而非 stdout 事件流（12-Factor XI）
11. 隔离边界：iframe/进程隔离 ≠ OS 沙箱；沙箱 iframe 不继承父文档 CSP，`'self'` 在随机端口下有争议，
    插件资源改用显式 host 源
12. 不复用 VS Code 的 `capabilities` 语义（那是 workspace trust），本项目叫 `permissions`

---

## 15. 已决策（2026-11-04）

| # | 决策 | 结论 |
|---|---|---|
| D1 | 旧数据迁移 | 独立工具 `tools/migrate_legacy.py`；运行期 fail-closed |
| D2 | manifest | v5，只读 v5（W4 起生效；W3 运行期仍写 v4） |
| D3 | 插件 SDK | 3.0 破坏性升级，10 包同批重打包 |
| D4 | 加密 | 旧密文只在迁移工具里读并重加密；运行期不读旧格式（与 D11 一致） |
| D5 | 包管理 | `uv` workspace + `uv.lock` 入库 |
| D6 | 前端栈 | 保持 Vue 3 + Naive UI + virtua |
| D7 | 前端收敛 | 执行（3 个展示块 + 纯缓存函数） |
| D8 | 升级方向 | **单向升级**：不发 0.6.x 守卫补丁、不提供远端降级；迁移前强制备份，回滚=代码回退 + 恢复备份 |
| D9 | LAN 空密钥 | 拒绝空 secret，首次启用强制生成；老配置需重新配对 |
| D10 | `dependency_indexes` 设置 | 删除；镜像改为构建期输入 |
| D11 | 旧 XOR 密文 | 只在迁移工具里读并重加密；运行期不再兼容 |
| D12 | W7 前端收敛 | 执行（3 个展示块 + 纯缓存函数，不搬网格接线） |
| D13 | 插件工具归属 | `plugins/tools/`；宿主 `scripts/` 只服务宿主 |
| D14 | 发行索引 | `plugins/index.json`，不进宿主产物 |
| D15 | CI 边界 | 宿主 CI 无插件 job；新增 `plugins.yml` |
| D16 | 首批扩展点 | 3 个稳定（`import.dialog`/`settings.section`/`menu.item`）+ `main.toolbar`；`main.panel`/`main.context_menu`/`status.item` 登记但 `proposed` |
| D17 | 事件语义 | 至少一次：宿主持久队列 + `event.ack`；插件按 `event_id` 幂等 |

---

## 16. 三分之一版本（若资源受限）

1. **W-1**（行为修复 + 单实例 + 平台矩阵）。
2. **W0**（ADR + 依赖真源 + 门禁骨架）。
3. **W1**（只删零引用项）。
4. **W2 最小集**：`connection`/`user_version`/指纹/UoW（不拆 store、不并 remote mutation）。
5. **W3 读取侧 + W7a**：图库读用例、Envelope、生成契约、前端 client（同步控制器与写用例不动）。

放弃 W4/W5/W6 与 W7b。依赖关系成立：W3 读取侧只依赖 W2 的 UoW 与 `domain`。
收益是真实缺陷修复 + 净减代码 + 可验证的契约收敛；代价是写事务仍缺完整回滚、同步仍双轨、插件协议仍带旧包袱。

---

## 17. 附录：规模基线

- 宿主：115 个 `.py`，约 2.14 万非空行（物理行约 2.43 万）；最大文件 `services/sync/service.py`（约 1.48k）、
  `core/database.py`（约 1.25k）、`presentation/desktop/api/legacy.py`（约 1.1k）。
- 仓库规模：跟踪文件 **494**、跟踪目录 **128**；清理详见 §19（目标文件 ≤485、目录 ≤120）。
- 测试：85 个 Python 文件 / 974 个 `def test_`；前端 13 个文件 / 149 个用例；合计 1123 个用例、98 个测试文件。
  断言语句：Python 约 3285 个 `assert`，前端约 1185 个 `expect(`。
- 插件：10 个包、约 246 条插件测试、SDK 约 1.8k 非空行；`plugins/*/payloads/` 不入库。
- 已落地门禁（2026-11-04）：`tests/architecture/{test_package_boundaries,test_import_boundaries}.py`
  （相对导入解析 + app/services/ports/插件 4 组契约 + 越界基线棘轮）；W0 后由 `import-linter` 接管。
- **计划新增、当前不存在**的路径：`tools/{migrate_legacy,gen_bridge}.py`、`scripts/{plugin_build,buildlib}.py`、
  `plugins/tools/payload/`、`docs/adr/`、`docs/rollback/`、`docs/errors.md`、`tests/architecture/write_sites.json`、
  `tests/scripts/`。文中引用它们时一律指"本方案要创建的"，不是既有资产。

---

## 18. 交付、回滚与混版本

### 18.1 责任与量级

| 阶段 | 角色 | 受影响 src / 测试文件 | 相对规模 | 可并行 |
|---|---|---|---|---|
| W-C | 全员 | 删除约 30、移动约 10 | S | 与 W0 并行 |
| W-B | 后端 + 构建 | 约 6 / 约 4 | S | 与 W-C 同批 |
| W-1 | 后端 + 桌面 | 约 8 / 约 6 | M | 与 W0 并行 |
| W0 | 后端 | 0 / 约 4 | S | — |
| W1 | 后端 | 约 6 / 约 4 | S | — |
| W2 | 后端 + DB | 约 20 / 约 16 | XL | — |
| W3 | 后端 | 约 15 / 约 25 | XL | — |
| W4 | 后端 + 网络 | 约 8 / 约 10 | L | 与 W5 并行 |
| W5 | 构建 | 约 6 / 约 8 | S | 与 W4 并行 |
| W6 | 后端 + 插件 | 约 15 / 10 包约 250 | XL | — |
| W7 | 前端 + 后端 | 约 25 / 约 30 | XL | W7a 可与 W4 并行 |
| W8 | 全员 | 0 / 约 5 | S | — |

**不设工期**：上表只表达相对规模（S/M/L/XL）与并行关系，用于安排先后；不作为交付承诺，也不用于压缩阶段。

### 18.2 回滚预案

**已决策（D8）：单向升级**。不发 0.6.x 守卫补丁，也不提供远端降级；迁移后的数据不被旧代码支持。
"回滚"只指**代码回退 + 用迁移备份恢复数据**，不指"旧版本继续读新数据"。

每个阶段合并时必须同时更新 `docs/rollback.md` 的对应小节，写明：回滚范围（提交/文件）、数据影响、
备份恢复命令、以及"回退后是否必须恢复备份"。

开发/测试环境没有安装包：回滚 = `git revert` + `python tools/migrate_legacy.py --restore-backup <目录>`。
若将来发行，入口才换成 `OhMyMeme.exe --restore-backup`。

| 阶段 | 不可逆点 | 回滚手段 |
|---|---|---|
| W-1 | "清空本地"改为递归删除 | 只在显式确认后触发；回滚=代码 revert + `--restore-backup`；必须有"删除前干跑/快照"提示 |
| W0 | 依赖真源切换 | 回滚=恢复 `requirements*.txt` 与旧 CI；不涉及用户数据 |
| W1 | 删除别名与死代码 | 纯代码回滚（revert）；不涉及用户数据 |
| W2 | DB 基线 + `user_version` | 迁移工具保留 `migration-backup-*`；回滚=代码 revert + `--restore-backup`（含 config/plugin-data） |
| W3 | 删除 v2/v3 读取（**v4 保留**） | 运行期仍写 v4，回滚后仍可读；数据回滚靠备份 |
| W4 | manifest v5 激活（单向门） | **不支持降级**：远端一旦被写成 v5，旧代码读不了；回滚=代码 revert + 恢复本地备份 + 远端由用户自行用备份重建 |
| W5 | 构建脚本合并 | 回滚=恢复旧脚本；不涉及用户数据 |
| W6 | 10 包重打包 + 插件设置迁移 | 回滚=代码 revert + `--restore-backup`（含 `plugin-data`）；2.x 包只能从旧 tag 重建 |
| W7 | Bridge/前端同版本 | 桥与前端必须同版本；回滚=两端一起 revert |
| W8 | 文档/CI 收口 | 纯配置回滚 |

补充：`--restore-backup` 必须包含"撤销未完成的文件移动"（恢复备份前先读 journal 回滚），
否则 W2/W3 的回滚只恢复 DB、不恢复原图。

### 18.3 混版本矩阵（验收必须覆盖）

| 组合 | 期望 |
|---|---|
| 新宿主 × 旧插件 2.x | `plugin_upgrade_required`，不启动 worker |
| 新宿主 × 旧远端 v4 索引 | push 覆盖为 v5；pull 报 `unsupported_version` 并提示先 push |
| 新宿主 × 旧扁平备份包 | `legacy_package_unsupported` + 重打包命令 |
| 新宿主 × 未完成 journal v1 | 启动 fail-closed，提示 `--apply` |
| 新宿主 × 旧 `config.json` | 启动检查必须覆盖 config 版本，否则 `_REMOVED_KEYS` 会静默丢字段 |
| 新宿主 × 旧 `plugin-data` | `legacy/config.v1.json` 无版本标记，按目录存在判断并走迁移 |
| 新宿主 × 半提交 journal v2 | pull 的 `metadata_committing` 阶段要用 `pull_metadata_matches` 核验，不能按"文件已存在"推断 |
| 旧宿主 × 新插件 3.0 | 旧宿主 `host_api` 校验失败，报版本不兼容（**禁止回退**，仅作事实说明） |
| 旧宿主 × 他机已 push 的 v5 | 旧客户端报 `unsupported_version`（**不**是静默合并；同样禁止回退） |
| 旧宿主 × 新宿主生成的备份包 | 旧宿主不识别目录化 ZIP，报 `legacy_package_unsupported` |
| 旧宿主 × 新 DB | **禁止**：旧代码无版本检查，会直接写坏；只能整包回退 + 恢复备份 |

**已决策（D8）：单向升级，不发守卫**。因此"旧代码 × 新数据"不是需要兼容的组合，而是**明令禁止的操作**：
旧代码没有版本检查，会直接打开新库并写入。约束靠流程而不是靠代码——迁移前强制备份、回滚只能整包回退 + 恢复备份。
`test_downgrade.py` 因此不写"旧版本优雅拒绝"，只写"迁移工具能从备份完整恢复"。

### 18.4 完成定义（DoD）

- 门禁 18 条全绿、**越界基线**文件为空（与 §18.5 的性能 `baseline.json` 是两件事）；基线清空本身有 PR 记录。
- 每个阶段附证据：命令、CI job 名、artifact 名、平台矩阵结果。
- 文档同步清单（§11）全部勾选；历史文档删除（§12）与 §19 清理完成。
- 不宣称 `release_verified`；真实冻结/安装/浏览器/设备验收另行授权。

### 18.5 量化基线（在 W0 冻结，早于任何结构改动）

基线必须在 W0 打 tag、用固定机器、冷缓存、N=30 采样后写入 `docs/baseline.json`；改造中期测出来的数字不算基线。

| 指标 | 目标 |
|---|---|
| 架构违规数 | 基线 N → 0 |
| 万条库 manifest 全量导出 p95 | 不高于 `baseline.json` |
| `-wal` 文件上限 | 空闲 checkpoint 后 ≤ 2000 页（约 8MiB；默认 autocheckpoint 是 1000 页，设 4MiB 会几乎恒真） |
| 启动到可用 | 从进程启动到首屏可交互，不高于基线 +10% |
| 关闭耗时（含排空） | < 3s，超时即 `shutdown_blocked` |
| 迁移耗时 | 1 万条库 ≤ 60s（升级体验的硬指标） |

### 18.6 用户支持面

- `legacy_data_requires_migration` → README「升级」章节 + 工具命令。
- `plugin_upgrade_required` → 插件更新指引（同 Release 的 3.0 ZIP）。
- 每个稳定错误码在 `docs/errors.md` 有一行说明（与 `domain/errors.py` 同批维护）。

### 18.7 需实测清单（验收前不得写成"已解决"）

| 项 | 为什么必须实测 |
|---|---|
| Windows 官方 Python 捆绑的 `sqlite3.sqlite_version` 与 WAL 行为 | 决定 3.51.3 缓解策略是否生效 |
| sandbox iframe 的 opaque origin 与 `'self'`/`frame-ancestors` 在 WebView2 的判定 | 决定 CSP 用 host source 还是 `'self'` |
| `cssText`/`insertRule`/`setAttribute('style')` 是否被 `style-src` 拦截 | MDN 同页表述不一致 |
| import-linter 在 src-layout 下对未安装包的 `root_packages` 解析；六层 + `exhaustive` 是否被接受 | 决定门禁能否真正跑起来 |
| `uv workspace` + PyInstaller 冻结、`requires-python` 交集对 SDK 声明的影响 | 决定发布链是否可用 |
| GitHub workflow 依赖锁（`gh actions-lock`）不覆盖 reusable workflow | 决定 W8 是否仍需逐项钉 SHA |

---

## 19. 仓库清理与目录收敛（W-C）

目标：**减少文件与目录数量、消灭重复入口**，并让"新增一个文件"有成本。清理与重构解耦，
可以独立合并；它的验收只看向量与规则，不看功能。

### 19.1 现状实测

- 跟踪文件 **494**，跟踪目录 **128**。
- 顶层分布：`src` 167、`plugins` 142、`tests` 99、`packages` 22、`scripts` 20、`docs` 18、根 20、`.github` 3、`config` 1、`resource` 1、`schemas` 1（合计 494）。
- `docs/` 18 份里，现行文档只有 4 份，其余 14 份是历史计划/矩阵。
- `scripts/` 20 份里，插件构建相关 6 份、探针 2 份、打包 2 份、构建 2 份，职责重叠。
- 工作树里还有未跟踪的空目录与产物：`build/`、`dist/`、`Temp/`、`plugins/*/build/bdist.win-amd64/`（10 个）、
  `src/wechat_keyfinder/`、`frontend/settings/**`（4 个）、`services/lan/`、`frontend/main/features/lan/`。
- `HISTORY.md` 中文已乱码（历史编码问题），无法直接作为 changelog 使用。

### 19.2 清理清单

| 类别 | 路径 | 动作 | 文件增减 |
|---|---|---|---|
| 根配置 | `setup.py`、`requirements.txt`、`requirements-dev.txt`、`environment.yml` | 删除，合并进 `pyproject.toml` + `uv.lock` | −4 |
| 开发入口 | `Makefile` | 删除；`mise` 是唯一任务入口（`make` 与 mise 重叠且用 pip） | −1 |
| 文档 | `docs/architecture-{review,remediation-plan}-2026-10.md`、`docs/plan-*.md`(2)、`docs/plugin-{decoupling,distribution,platform,runtime,ui-injection,windows-device-acceptance,dependency-install}-*.md`(7)、`docs/plugin-{abi,action,provider}-matrix.json`(3) | 删除；内容在 git 历史里，不再维护第二份 | −14 |
| 脚本 | `plugin_{payload_build,extension_package,stage_windows,runtime_materialize,inventory,checks}.py` | **迁移**到 `plugins/tools/build.py` + `plugins/tools/payload/`（`checks` 变成子命令） | 宿主 −6 |
| 脚本 | `run_extension_probe.py`、`plugin_device_probe.py` | 迁移并合并为 `plugins/tools/probe.py` | 宿主 −2 |
| 脚本 | `merge-dev-to-main.bat` | 删除（git 直接操作） | −1 |
| 分发 | `config/plugin-manifest.json` | 迁移为 `plugins/index.json`（宿主不再持有） | 宿主 −1 |
| 任务入口 | `mise.toml` 的 `plugins-pack/inventory/test` | 迁移到 `plugins/mise.toml` | 0（宿主任务表变短） |
| CI | `build.yml` 的 `package-plugins`、`check.yml` 的逐插件 job、`nightly.yml` 的 `nightly-plugins` | 迁移到新的 `.github/workflows/plugins.yml`；`publish-nightly` 的 `needs` 重排 | workflow +1 |
| 脚本 | `build.py` 与 `nuitka/build.py` 的 7 个重复 helper | 抽 `scripts/buildlib.py`，两个入口保留 | 0（+1 −1 内部） |
| 源码 | `src/ohmymeme/cli/`（仅空 `__init__.py`）、`src/resources/.gitkeep` | 删除 | −2 |
| 文档 | `HISTORY.md` → `CHANGELOG.md` | 重写为 UTF-8、Keep a Changelog 结构 | 0 |
| 测试 | `tests/app/`（2 文件） | 并入 `tests/application/` | 0（−1 目录） |
| 测试 | `tests/test_*.py`（11 个散落根文件） | 按层归入 `tests/{application,domain,services,presentation,packaging}/` | 0（根目录变干净） |
| 未跟踪 | `build/`、`dist/`、`Temp/`、`plugins/*/build/`、`src/wechat_keyfinder/`、`services/lan/`、`frontend/settings/**`、`frontend/main/features/lan/` | 删除；`.gitignore` 补 `Temp/` | −18 目录 |
| 资源 | `resource/picture.gif` | 保留（README 远程图片引用它） | 0 |

净跟踪文件：`494 − 22（删除）− 5（6 个插件脚本合并为 1 个入口）+ 15（新增文档/工具）≈ 482`。表格里的"迁移"行不单独计净减。
W8 重构与删 `plugin-neutral-host-implementation.md` 后再降到约 **450**（拆分模块 +10、删除旧模块 −40 左右）。

**目录账（诚实说明）**：清理会移除 1 个测试目录（`tests/app`）与 2 个空包（`cli` 等），
但分层会新增约 6 个目录（`domain/ports/adapters/composition` 及其子包）。因此目标是
**跟踪目录 128 → ≤120**，不追求更低；真正的收益是"零空目录、零单文件目录、零重复入口"，
而不是数字上的大砍。

### 19.3 文档终局（W8 后 4 + 4；W-C 后暂为 5）

| 保留 | 用途 |
|---|---|
| `docs/architecture-redesign-2026-11.md` | 本方案（唯一现行计划） |
| `docs/project-structure.md` | 结构地图（W8 重写） |
| `docs/plugin-worker-protocol.md` | 插件协议（3.0 重写） |
| `docs/wechat_keyfinder_protocol.md` | 微信 helper 协议（插件包引用） |
| `docs/adr/`（6 份） | 关键决策，MADR 精简版 |
| `docs/rollback.md`（1 份） | 所有阶段的回滚说明，不按阶段拆文件 |
| `docs/errors.md` | 稳定错误码表 |
| `docs/baseline.json` | W0 冻结的性能基线 |

不再新建"某阶段的计划文档"；阶段信息只写进本文件的阶段表。历史文档如需追溯，用 `git log -- docs/`。
`docs/plugin-neutral-host-implementation.md` 在 W8 删除（先改 README/AGENTS 引用，见 §12），所以 docs 最终是 4 份。

### 19.4 脚本终局（宿主 20 → 12，插件工具独立）

| 宿主 `scripts/`（12 项） | 职责 |
|---|---|
| `build.py` | 宿主打包入口（PyInstaller / 安装器） |
| `buildlib.py` | 打包公用（超时、快照、清理、工具定位），新增 |
| `nuitka/build.py` | standalone 打包（复用 buildlib） |
| `launcher.py` | 冻结入口 |
| `package_smoke.py` | 产物契约 smoke |
| `package_lifecycle.py` | 安装/升级/卸载生命周期 |
| `repo_lint.py` | 仓库卫生门禁，新增 |
| `hooks/`（2 文件） | PyInstaller hook |
| `installer/`（3 文件） | 各平台安装器定义 |

| 宿主 `tools/`（2 项） | 职责 |
|---|---|
| `gen_bridge.py` | 契约生成（由 `scripts/` 迁入） |
| `migrate_legacy.py` | 迁移工具 |

| 插件工作区 `plugins/tools/`（4 项） | 职责 |
|---|---|
| `build.py` | `runtime/payload/package/inventory/checks` 子命令 |
| `payload/`（2 文件） | 依赖物化与索引（移出运行期） |
| `probe.py` | 合并后的开发探针 |
| `mise.toml` 所在目录 | 插件任务入口（`pack`/`test`/`probe`） |

宿主 `scripts/` 不再出现任何插件构建/探针/清单脚本，也不再承担契约生成（门禁 #15/#14 检查）。

### 19.5 测试目录终局

```text
tests/
├── architecture/   分层、插件中立、质量门禁、仓库卫生
├── domain/ application/ adapters/ presentation/ services/   ← 与 src 同构
├── contracts/      Bridge / SDK 契约
├── migration/ recovery/    迁移与恢复（含真实旧数据夹具）
├── packaging/      构建与安装契约
├── e2e/            Playwright
└── frontend/       vitest
```

不再有 `tests/app/` 与 `tests/application/` 并存，也不再在 `tests/` 根放测试文件。

### 19.6 防回弹规则（已并入 §7 #14）

- 根目录白名单：`README.md`、`AGENTS.md`、`CHANGELOG.md`、`LICENSE`、`.gitignore`、`.gitattributes`、
  `pyproject.toml`、`uv.lock`、`package.json`、`package-lock.json`、`tsconfig.json`、`vite.config.ts`、
  `vite.settings.config.ts`、`playwright.config.ts`、`mise.toml`、`mise.lock`。其余根文件即失败。
- 目录白名单：`src/`、`tests/`、`plugins/`（分发工作区）、`packages/`、`scripts/`、`schemas/`、`resource/`、
  `docs/`、`.github/`；`config/` 在索引迁走后删除。
- `docs/` 白名单见 §19.3；新增文档必须先进白名单，否则门禁失败。
- 禁止单文件目录、空目录、`__init__.py`-only 目录（资源目录白名单例外）。
- 禁止 tracked 生成物（`dist/`、`build/`、`*.egg-info/`、`src/webui/dist/`）。
- 依赖只允许出现在 `pyproject.toml`（Python）与 `package.json`（前端）；其他文件出现 `==`/`pip install` 即失败。

### 19.7 执行顺序

1. 删未跟踪产物与空目录（不动代码，先让工作树干净）。
2. 删根配置与 `Makefile`，同批接上 `mise`/`uv`（与 W0 合并）。
3. 合并脚本（`plugin_build`、probe、buildlib），更新 CI 与 mise 引用。
4. 文档收敛（删 14 份，重写 `CHANGELOG.md`）。
5. 测试目录收敛（`tests/app` 并入 `application`，根测试文件归位）。
6. 加 `scripts/repo_lint.py` 进 `mise run check`，锁死上述规则。

---

## 20. 零插件宿主（Zero-Plugin Host）

**定义**："本体"指宿主产物（PyInstaller 目录/onefile、安装器、AppImage/deb/rpm、.app/.dmg）与宿主运行期代码。
它**不得包含任何插件的代码、payload、ZIP、示例或发行索引**，也不得在首次启动时自动安装插件。

### 20.1 不变量

| # | 不变量 | 判定方式 |
|---|---|---|
| H1 | 产物内不存在官方插件包、`plugin.json`、`payloads/`、`index.json`；**SDK 除外**（它是宿主运行时依赖） | 构建后扫描产物树（`build.py` 收尾 + 安装包内二次扫描） |
| H2 | 零插件可启动并完成基础图库闭环（导入/搜索/分组/复制/备份/恢复） | `tests/packaging/test_zero_plugin_first_run.py` |
| H3 | 不自动安装、不内置示例、不回落仓库 `plugins/`；运行期只使用 `data_dir/{plugins,plugin-workspaces,plugin-data}` 三个惰性目录 | grep + 启动测试 |
| H4 | 宿主源码不 import 插件包 | 门禁 #6（插件包不依赖宿主，反向由 import-linter 层序保证） |
| H5 | 宿主依赖不含官方插件包；`ohmymeme-plugin-sdk` 允许（它是运行时依赖，不是插件） | 依赖清单断言插件包名白名单 |
| H6 | 发行索引不属于宿主产物 | 索引位于 `plugins/index.json`，只在分发侧使用 |
| H7 | 宿主 CI 不构建插件（含 `nightly.yml`） | `build.yml`/`check.yml`/`nightly.yml` 无插件 job |
| H8 | 插件工具不在宿主 `scripts/` | 插件构建/探针/清单位于 `plugins/tools/` |

### 20.2 现状核查（本轮实测）

| 现状 | 判定 |
|---|---|
| `scripts/build.py` 的 datas 只有 `webui`/`resources`/`LICENSE`/SDK 数据，无插件 | 符合 H1 |
| 产物**必须**包含 `ohmymeme_plugin_sdk`（`--collect-data`），SDK 是运行时依赖 | 符合 H5；扫描规则要排除 SDK |
| 安装器（`windows.iss`/`linux/build.sh`/`Info.plist`）无插件引用 | 符合 H1 |
| `setup.py` 只打包 `ohmymeme*`；`requirements.txt` 是 `-e ./packages/plugin-sdk` | 符合 H5（SDK 依赖） |
| 运行期只出现 `data_dir/plugins`、`plugin-workspaces`、`plugin-data`，无仓库 `plugins/` 路径 | 符合 H3 |
| `package_smoke.py` 只做子串禁用，不是 allowlist；`--contract-only` 不扫产物 | **不足以支撑 H1** |
| `build.yml` 仍有 `package-plugins`；`nightly.yml` 仍有 `nightly-plugins` 且 `publish-nightly` 依赖它 | **违反 H7** |
| `check.yml` 有逐插件 `qa --execute` job | **违反 H7** |
| `mise.toml` 有 `plugins-pack/inventory/test` 任务 | **违反 H8** |
| `config/plugin-manifest.json` 在宿主树，运行期零消费者 | **违反 H6** |
| `scripts/plugin_*.py`（6 个具名 + 2 个探针）在宿主 `scripts/` | **违反 H8** |
| 8 个宿主测试按路径加载 `scripts/plugin_*`；`plugin_inventory.REPOSITORY=parents[1]` 依赖脚本位置 | 迁移必断，需同批改 |
| 宿主测试读 `plugins/*/plugin.json` 生成品牌/依赖 token | 开发期依赖，需改 fixture（三组 token） |

结论：**打包层面已经基本零插件，违规集中在"工具链与 CI 的边界"**。这也是"重复入口"的一部分：
同一套插件构建逻辑既在宿主 `scripts/`，又在宿主 workflow 里，等于宿主承担了分发职责。

### 20.3 目标边界

```text
plugins/                       # 独立分发工作区（插件 CI 的工作目录）
├── mise.toml                  # 插件任务：pack / inventory / test / probe
├── index.json                 # 发行索引（原 config/plugin-manifest.json）
├── tools/
│   ├── build.py               # runtime|payload|package|inventory|checks
│   ├── payload/               # 依赖物化与索引
│   └── probe.py               # 合并后的开发探针
├── source.*/ sync.*/ transport.*/
└── README.md

scripts/                       # 只服务宿主
├── build.py / buildlib.py / launcher.py
├── nuitka/build.py
├── package_smoke.py / package_lifecycle.py
├── generate_bridge_schemas.py
├── repo_lint.py
└── hooks/ installer/

.github/workflows/
├── check.yml                  # 宿主：lint/type/test（无插件 job）
├── build.yml                  # 宿主：三平台产物
├── plugins.yml                # 插件：逐包隔离测试 + 打 ZIP + 校验索引
└── nightly.yml                # 宿主夜间构建
```

`plugins/` 的 mise 任务只在 `plugins/` 目录下可见；从宿主根运行 `mise run` 不会看到插件任务。
这是有意的：**插件工作必须发生在插件工作区**。

### 20.4 验收

- 门禁 #15：**产物 allowlist 扫描**。允许出现的只有 `ohmymeme`、`ohmymeme_plugin_sdk`、`webui`、`resources`、
  `LICENSE`、`worker-runtime`（可选）；其余命中即失败。扫描点固定在 `build.py` 完成 PyInstaller 之后、
  生成安装器之前，并且 `--build-only`、`--installer-only` 与安装包解包后各扫一次。
  `package_smoke.py` 从"子串禁用"改成"allowlist 比对"。
- 门禁 #16：`tests/packaging/test_zero_plugin_first_run.py` —— tmp `data_dir` + 空插件目录启动、导入一张合成图、
  搜索、复制（无显示环境只断言不抛，剪贴板 mock）、备份、恢复；同步/来源入口显示"需要安装插件"而不是报错。
- CI：`build.yml`、`check.yml`、`nightly.yml` 与 `plugins.yml` 互不 `needs`；宿主 workflow 不出现 `plugins/`；
  `plugins.yml` 自行 checkout 并安装 `packages/plugin-sdk`。
- 迁移同批清单：8 个按路径加载 `scripts/plugin_*` 的测试、`plugin_inventory` 的 `REPOSITORY`/SDK 路径、
  `tests/architecture/test_package_boundaries.py` 的 `plugins/*/src` 扫描（否则空转假绿）、
  `test_plugin_neutral_host.py` 的三组 token fixture。
- 文档：README 的"插件"章节明确"本体不含插件，需单独下载"。

### 20.5 无插件时的产品行为

基础图库、搜索、分组、标签、复制、备份/恢复全部可用。零插件下的具体缺口与改法：

| 场景 | 现状 | 改法 |
|---|---|---|
| 同步入口 | `canSync=false` 时整个菜单项消失，无替代文案 | 保留禁用项 + "需要安装同步插件" |
| 设置·联网 | 只显示"尚未配置连接" | 复用"由插件提供"文案，补可点安装指引 |
| 设置·插件 | 空列表无文案、无"打开插件目录" | 补空态与"本体不含插件"说明 |
| 导入来源 | 导入菜单无插件项 | 说明来源由插件提供，不隐藏入口 |
| 首启连接迁移 | 空候选每次启动重扫 | 空候选也记一次 `migration_complete` |

首次启动不扫描仓库目录、不读取 `config/plugin-manifest.json`、不自动下载。

### 20.6 monorepo 还是拆仓

| 方案 | 适用 | 代价 |
|---|---|---|
| A（现在）：同一仓库 + 硬边界 | 官方插件与宿主同版本演进 | 靠门禁防越界；产物已分离 |
| B（以后）：宿主仓库 + 插件仓库 | 出现第三方插件、插件独立发版节奏 | 需要 SDK 契约版本化、跨仓 CI、发布协调 |

拆分触发条件写进 §22：出现第一个非官方插件、或插件发版频率与宿主解耦时再拆。

---

## 21. 插件能力模型与扩展点

目标：插件能独立实现"新的来源、新的同步后端、新的自动化、新的界面流程"，**不需要改宿主核心**；
新增扩展点是"注册一个点"，不是"改 dispatch"。

### 21.1 现状能力（SDK 2.x）

| 能力 | 现状 | 限制 |
|---|---|---|
| 动作 | `request` / `task`，`action.invoke` | 超时硬编码 30s；无 `interaction` 声明；任务无总时限 |
| 服务 | `library.import@1`、`library@1`、`settings.transfer@1`、`config@1`、`storage@1`、`dialog@1`、`resource@1` | 固定集合；新增服务必须改宿主；`storage@1` 无配额 |
| UI | `contributes[].slot ∈ {imports, settings, menus}`，iframe | 槽位写死在 schema 与前端；无 placement/order/when |
| 设置 | `settings.schema` + `x-secret` + 迁移 | 无 i18n、无分组元数据 |
| 资源 | `resources[].{id,path}` + `resource@1` | 只能经 `resource@1`，无 HTTP 映射 |
| 对象存储 | `object_store` 固定方法 | 仅供 sync 使用 |
| 事件 | 仅 `progress` 通知；`log` 被丢弃 | 无宿主→插件事件；无幂等键 |
| 生命周期 | `serve` 任务（LAN） | 无声明式触发（startup/interval/event） |
| 权限 | `uses` + `resources`（部分复核） | 无 capability 清单；无拒绝语义 |
| 隔离 | 独立进程 + workspace | 无内存/磁盘配额；无 syscall 沙箱 |

### 21.2 目标模型（SDK 3.x）

**A. 能力声明与复核**

```jsonc
"permissions": {
  "library": ["read", "write"],
  "filesystem": {"workspace": true, "paths": ["read:~/Documents/QQ"]},
  "declared_endpoints": ["api.example.com"],   // 仅供审计/展示，不承诺强制
  "ui": ["dialog", "notify", "clipboard.write"],
  "background": {"tasks": 1, "runtime_seconds": 3600},
  "events": ["library.changed", "import.completed"]
}
```

- 两层语义必须分清：`permissions` 是**安装期授予**，`uses` 是**调用期声明**；调用必须同时满足两者。
- 错误码分开：`permission_not_declared`（清单缺声明，属打包缺陷）与 `permission_denied:<capability>`（运行期拒绝）。
  `generation` 变化（升级/重新授权）时重算 grants，不复用旧授权。
- 宿主在 `action.invoke`、`service.call`、worker 初始化三处复核；UI 安装页展示权限摘要，权限变更需重新确认。
- **可强制的**：workspace 与 payload 是唯一 cwd/PYTHONPATH；文件只经 workspace 或 `dialog@1` 签发的路径令牌；
  `config@1` 只读声明字段且 secret 不回显；`storage@1` 键前缀；`notify` 限频；`dialog` 需用户手势。
- **不可强制的**：`declared_endpoints` 只做展示与告警，不写成 `permissions.network` 以免造成假安全感。
- 绝对路径配置（如 QQNT 的 `ini_path`、Telegram 的 `tdata_path`）必须改为"对话框返回路径 + 宿主签发 `x-path-grant`"，
  插件后续调用凭 token 校验，避免绕过文件范围。

**B. 服务注册表 + 版本协商**

`initialize` 响应固定字段：

```jsonc
{
  "host_api": "3.0",
  "features": ["events@1", "storage.quota@1", "points@1"],
  "points": [{"name": "main.toolbar", "schema_version": 1, "since": "3.0", "status": "stable"}],
  "limits": {"storage_bytes": 10485760, "event_queue": 1000, "task_concurrency": 1, "task_runtime_seconds": 3600},
  "locale": "zh-CN",
  "grants": ["library.read", "dialog"],
  "diagnostics": []
}
```

- 每个服务 `name@api_version`；插件用 `ctx.supports("events@1")` 探测，不靠猜。
- 未知方法 → `unsupported_method`；未知通知 → 忽略并记 diagnostics（容错读取）。
- 新增服务 = 注册表一项 + handler + SDK helper + 契约测试，不改 dispatch 主干。

**C. 事件总线（宿主 → 插件）**

- 主题收敛为三个有消费方的：`library.changed`、`import.completed`、`sync.finished`。
  `app.lifecycle`/`plugin.enabled`/`settings.changed` 暂不开放（无消费方）。
- 投递：`event.deliver` 通知带 `event_id`、`occurred_at`、`payload`；插件必须回 `event.ack(event_id)`。
  JSON-RPC 通知本身不可确认，所以**至少一次必须由 ack + 宿主持久队列**实现，不能只靠通知。
- `library.changed` 可合并（只保最新状态）；`import.completed` 不可丢（入队重放）。
- 慢插件：每插件独立队列；超过 `limits.event_queue` 或 60s 未 ack → `plugin_slow`，暂停投递但不杀 worker。

**D. 后台任务与触发器**

- `services[].mode: on_demand | serve`；`triggers: [{type: startup|interval|event, ...}]`。
- 配额：并发任务数、单次运行时长；**`serve` 常驻不占总时长配额**（否则 LAN 会被误杀），只有 interval 计额度。
- 崩溃策略：连续失败 N 次禁用，带退避与去重窗口，不无限重启。

**E. UI 扩展点（注册表驱动）**

| 点 | 形态 | v3 状态 |
|---|---|---|
| `import.dialog` | iframe | 稳定（现有 imports 槽） |
| `settings.section` | iframe | 稳定（现有 settings 槽） |
| `menu.item` | 菜单项 | 稳定（现有 menus 槽） |
| `main.toolbar` | 图标按钮 | 稳定（点击调插件动作） |
| `main.panel` | 侧栏/浮层 iframe | 登记但 `status: proposed`，v3.1 渲染 |
| `main.context_menu` | 右键项 | 登记但 `proposed`，v3.1 渲染 |
| `status.item` | 状态栏文本 | 登记但 `proposed`，v3.1 渲染 |

- 声明：`{point, id, label, icon?, order, when?, view|action}`。
- `when` 只支持有限键：`view`（all/uncategorized/collection/recent/favorites）、`has_selection`、
  `selection_count_gt`（整数）、`search_active`、`plugin_enabled`。不引入表达式 DSL。
- `proposed` 点只校验 schema，不渲染；转正需要一条渲染器测试，防止"形状被冻结在错误的地方"。

**F. 命令（跨插件协作，经宿主）**

- `contributes[].commands` + `ctx.command(id, args)`；宿主做权限、依赖与启用状态校验。
- v3 标记 `x-commands` 实验；官方包没有互调需求，转正前不做稳定承诺。
- **禁止插件直接互相 import 或直连 socket**；卸载后命令调用返回 `unsupported_command`。

**G. 通知、剪贴板、i18n（收敛版）**

- `notify@1`：toast/系统通知，限频；无"通知动作按钮"。
- `clipboard@1`：**只写不读**；读剪贴板属隐私面且当前无消费方。
- 不新增 `secrets@1`：`config@1` + `x-secret` 已覆盖；非设置类密钥没有消费方。
- i18n 只覆盖"插件显示名 + 设置项标题"的 locale 表，不做 `ctx.t()` 全量文案系统（UI 文案在 iframe 内自带）。

**H. 配额与可观测性**

- `storage@1`：每插件键数与字节上限（`limits.storage_bytes`），超限 `storage_quota_exceeded`，提供 `usage` 查询。
- 日志：`log` 通知进入宿主环形缓冲（按级别），支持导出；不再静默丢弃。
- 不写 `plugin-stats.json`：任务耗时/失败率由日志与任务快照推导，避免多一份状态。

**I. 后续能力（v3.1 起，先登记需求）**

| 能力 | 用途 | 形态 |
|---|---|---|
| `import.transform` | 去重/缩放/转格式/自动打标签 | 宿主导入后、入库前的钩子（只允许元数据与文件替换） |
| `fs.watch` | QQ/微信/Telegram 目录出现新文件即导入 | 订阅 `permissions.filesystem.paths` 子集，宿主去抖 |
| `export.format` / `export.target` | 导出格式与目标注册 | `contributes` 注册 + 动作引用 |
| `search.filter` | 颜色/相似/标签组合检索 | 只读谓词，不允许自定义 SQL |
| `clipboard.changed` | 截图后粘贴即导入 | 事件，需 `permissions.ui` |\n| 跨插件事件（经授权） | 一个插件完成导入后触发另一个的整理流程 | `event.publish`，宿主鉴权与限频 |\n| 受限 cron | 每日清理/备份 | `triggers.type: cron`（5 段，最小间隔 15 分钟） |


### 21.3 新增扩展点的流程（无需改核心）

1. 在 `domain/extension_points.py` 注册 `PointSpec(name, schema_version, host_handler, ui_renderer, since_api, status, deprecated)`。
   `status ∈ stable|proposed|deprecated`；每个点独立 `schema_version`（对齐 Eclipse 每点独立 schema 的做法）。
2. `plugin.schema.json` 的 `contributes[].point` 枚举由注册表**生成**，不手写。
3. 宿主 handler 与前端渲染器各一处；未知点/未知字段忽略并写 `diagnostics`，不静默。
4. SDK 提供 typed helper；契约测试用 fixture 插件覆盖。
5. `x-` 前缀等价于 VS Code 的 proposed API：**需要显式开启才加载**；转正需要一条渲染器测试与一条拒绝路径测试。

### 21.4 兼容策略

- SDK 3.x **只增不改**：新增可选字段、服务、事件、扩展点；删除/改语义留到 4.0。
- `engines.host_api` 改为 **SemVer 字符串**（如 `>=3.0,<4`），整数区间无法表达"同一 MAJOR 内新增扩展点"。
- `initialize.features[]` 必须包含服务、事件、扩展点、权限键与错误码版本；插件按 `supports()` 分支。
- 宿主忽略未知 manifest 字段与未知通知；插件忽略未知响应字段（tolerant reader）。
- 双版本矩阵：新宿主×旧插件、旧宿主×新插件都必须有明确结果（前者 `plugin_upgrade_required`，后者拒绝加载）。

### 21.5 能力清单（分期）

| 能力 | v3 | v3.1 | 以后 |
|---|---|---|---|
| actions 超时/交互/总时限 | ✅ | — | — |
| permissions + 复核（含 path grant） | ✅ | — | 更细的文件系统 ACL |
| events（3 主题 + ack + 队列） | ✅ | 跨插件事件 | — |
| 后台触发器（startup/interval/event） | ✅ | cron（受限） | — |
| UI 点 | ✅ 3 稳定 + 1 toolbar | panel/context_menu/status 渲染 | 主题/图标贡献 |
| commands | `x-commands` 实验 | 转正（有消费者时） | 依赖图可视化 |
| notify / clipboard 写 / i18n 标签 | ✅ | — | 通知动作按钮 |
| storage 配额 + 日志环形缓冲 | ✅ | 自动清理 | — |
| import.transform / fs.watch / export.format / search.filter / clipboard.changed | ❌ | 需求登记 | 按消费方排期 |
| 内存/CPU 限制 | ❌（已知缺口） | — | POSIX rlimit / Job Object |
| 签名与市场 | ❌ | — | 第三方分发时再定 |

### 21.6 验收

- 每个能力一个 fixture 插件 + 契约测试：允许、`permission_not_declared`、`permission_denied`、`quota_exceeded`、
  未知点（忽略 + diagnostics）、授权撤销。
- 事件：至少一次投递、`event.ack` 重放、队列满 `plugin_slow`、慢插件 60s 不阻塞其他插件。
- 跨插件命令：未授予权限被拒、被依赖插件卸载后 `unsupported_command`。
- 双版本矩阵：新宿主×旧插件、旧宿主×新插件各一条。
- `plugins/tools/build.py checks --execute` 对 10 个官方包逐包通过，且包含"事件→动作→任务→取消"往返。
- 宿主侧：未知扩展点不崩、未知服务方法返回稳定码、`initialize` 协商字段完整。

---

## 22. 插件分发与索引

- `plugins/index.json`（原 `config/plugin-manifest.json`）是**分发索引**：`{id, version, host_api, artifacts[{tag,url,sha256}]}`。
  宿主不打包、不读取、不依赖它。
- 插件 ZIP 命名与校验：`<id>-<version>-<target>.zip` + `sha256`；安装时校验描述符与 payload 标签。
- 升级：`host_api` 不匹配 → `plugin_upgrade_required`；同 id 升版本保留设置与 KV；降级需显式。
- 第三方：暂不提供市场/签名；出现第一个第三方插件时按 §20.6 拆仓，并把 SDK 契约冻结为独立版本线。

---

（决策统一见 §15；本节不再重复。）

---

## 24. 实施进度（2026-11-04）

| 阶段 | 状态 | 提交 | 说明 |
|---|---|---|---|
| W-C 仓库收敛 | 完成 | `680b89cc` | 删除 14 份历史文档、根构建入口与空壳；`CHANGELOG.md` 重写；跟踪文件 494 → 475 |
| W-B 边界分离 | 完成 | `3d44d5cc` | 插件工具/索引/CI 迁入 `plugins/`；宿主三工作流无插件任务；token fixture 解耦 |
| W0 工程基线 | 完成 | `a1b29b7e` | `[project]` + uv workspace/lock；删除 requirements/setup/environment/Makefile；import-linter 配置（报告模式）；`repo_lint`、`tests/conftest.py`、`docs/baseline.json` |
| W-1 行为修复 | 基本完成 | `e557db7a`、`6f4e521c` | 关闭阻断、更新上限、按 id 定位、删除/清空语义、自启回滚、线程化 HTTP、缩略图原子写、贡献者缓存、单实例、构建超时；**未做**前端 `trapTabFocus` 接线与 worker 回收状态机（归 W6） |
| W1 零引用删除 | 部分完成 | `37d32135` | 删除 `api/{memes,settings,sync}.py`、`app/catalog.py`、`MemeQueryPort`、`is_wsl`、`message_result`、恒等 frozen 分支；`core/domain` 死模型与 `_write_recovery_marker` 未动（牵连测试，归 W3） |
| W2a 库身份 | 完成 | `9c8f16b0` | `application_id`/`user_version`/`schema_meta` 指纹；拒绝更新版本 |
| W2b 事务与迁移 | 完成（最小切片） | `695348d1` | `connection.py`（`BEGIN IMMEDIATE`、`busy_timeout=5000`、读截止）、4 个高风险写方法补回滚、`tools/migrate_legacy.py`（dry-run/apply/restore-backup） |
| W2c 写事务 | 完成 | `dfde50a8` | 14 个写方法收进 `_write_transaction`，补回滚测试 |
| W8 收口（部分） | 部分完成 | `1a3860da`、`754afed2` | 宿主三工作流固定 checkout/mise SHA、顶层只读权限、`workflow_run` 防护；插件工作流固定 SHA；`repo_lint` 增加构建产物/单文件目录/空包检查 |
| W3a 导入准入 | 完成 | `2ffb27e3` | `core/domain/import_policy.py` 统一魔数/字节/像素上限；`gif_stego` 解压加 `max_length`+`memlimit`；WebP/图片先查尺寸再解码 |
| W3b 路径与排序 | 完成 | `879ca5af` | `core/domain/{paths,collation}.py`；`assets` 重导出保持调用方不变；新增 `is_portable_filename`/`is_safe_relative_dir`（尚无生产消费者）；`locate_in` 仍暂留 domain，待 W3c 移入 file adapter |
| W3c manifest v5 | 完成 | `2e15e7ee` | 运行期读 v5/v4、写 v5；v2/v3 拒绝；import/pull journal v1 分支删除；迁移工具把旧 manifest 转 v5 并拒绝未完成 v1 journal；`app/{library_queries,settings}.py` 迁入 `application/` |
| W6a 描述符能力 | 部分完成 | `bdfd5abc` | schema 增加 `actions[].timeout_seconds/interaction`、`permissions`、`triggers`、`services[].mode`；宿主按声明使用请求超时；**未做**权限强制、事件总线、扩展点注册表、SDK 3.0 全量 |
| W4a 同步迁层 | 完成 | `2ecfb674` | `services/sync` → `application/sync`；引用与门禁基线同步；算法未改，全局进度状态待 W4b |
| W8 依赖治理 | 部分完成 | `4f7c4ce9` | 新增 `.github/dependabot.yml`（uv/npm/actions 周更分组）；`upload-artifact` SHA 仍未固定 |
| W7a 焦点陷阱 | 完成 | `572b5062` | ConfirmDialog/InputDialog/TagEditor/CollectionBuilder 接入 `trapTabFocus`；新增 jsdom 用例 |
| W5a 构建 helper | 完成 | `5ec066e7` | `scripts/buildlib.py` 收敛两套构建脚本的逐字重复 helper；入口仍走 `scripts/build.py` / `scripts/nuitka/build.py` |
| W4b 同步拆分 | 本切片完成 | `4cbac866`、`a282ab86`、`ddf56152`、`5e31dd99` | 全局进度状态及配置/DB 回退已移除；SyncStatus 实例化；CancellationToken 共享取消及单调时钟相位预算；push/pull/transfer 主体已接线，旧 worker 双轨移除；定向 280 passed、3 subtests passed |
| 完整 W4 其余 gate | 未完成 | — | 本轮不覆盖 WriteGate 合并、pull_commit/remote_mutation 全部迁层、manifest 兼容壳删除、v5-only 及完整跨版本/HTTP 409 验收；不以 W4b 完成替代整轮 W4 验收 |
| W3c–W7 / W8 剩余 | 未开始 | — | 插件运行期能力（W6b–e）、Bridge/前端（W7b）；`upload-artifact` SHA、CODEOWNERS、文档全量重写 |

当前验证口径：`repo_lint` 通过；`ruff check src/` 通过；架构测试 25 条全绿；
按目录运行的测试只保留 `docs/baseline.json` 记录的既有失败（`plugin_payload_build` 缺 pip、pull 元数据 2 条、
legacy 日志 1 条、config 迁移 2 条），另有 2 条并发用例偶发（全量同进程运行时可能挂起，需 W2 的写门收口）。

复核修复（提交 `69fe5cc9`）：三平台构建改为 `uv run --no-sync --locked --group build`；移除指向已删除模块的
import-linter ignore；自启失败改为向上抛错并在设置页提示，不再静默显示“已保存”。

## 25. W1–W8 全量实施（2026-11-10）

用户授权自主完成全部剩余规划，每阶段先规划并复核，再实现、验证、清理和提交。
不启动实际应用、浏览器、真实远端或外部设备；仅运行隔离合成数据单元进程、静态门禁、类型检查和前端构建。
子代理固定 `openai/gpt-6.1-terra`（非 Fast）；不推送、发布、修改真实用户数据或系统设置。
基本安全边界保留：输入/路径校验、声明权限与隔离资源归属；不扩展为签名市场、OS 沙箱或额外安全审计。

### 25.1 顺序、依赖与扩展性规划

| 阶段 | 实施与退出条件 | 依赖及并行边界 |
|---|---|---|
| W1 | 核实零引用后删除旧模型、入口和兼容代码；引用及定向回归通过 | 最先；不删除未核实的本地内容 |
| W2 | 单一写门/UoW、连接生命周期、路径身份规则；所有写站点和失败回滚有证据 | W1 后；不引入 ORM、第二套锁或空端口 |
| W3 | 用例与文件/媒体适配分离；独立离线迁移具备强制备份、锁、校验、换入/恢复与幂等测试 | W2 后；格式实现只有一处，规则为未来新来源共用 |
| W4 | 同步写门合并、提交/恢复迁层、v5-only 和取消/部分成功/busy/跨版本单元；清理恢复有日志依据 | W2/W3 后；已完成 W4b 不重复重写 |
| W5 | 插件构建/依赖物化归插件工具，宿主不安装期联网编译；独立离线输入与构建链验收 | 可与核心工作并行，暂不触碰核心接线；与 W6c 同批切换消费方 |
| W6 | 宿主按真实职责拆分、SDK3/全部官方包、注册/协商/权限、持久事件 ack、触发/配额与扩展点 | 依赖 W3/W4/W5；不用品牌白名单；新增扩展点经注册表与声明发现 |
| W7 | Envelope/Bridge/生成契约/控制器与四态就绪；焦点工具与展示块收敛；构建及前端单元 | 先只读规划；接线依赖 W4/W6，保持 Vue/Naive/virtua 和既有外观 |
| W8 | 清空越界与失败基线、CI依赖固定、文档/目录/开发任务收口；允许范围内质量门禁全绿 | 最后；禁止用跳过/删除有意义测试或放宽门禁冒充完成 |

网络取舍：SQLite 官方事务文档规定单写者、BEGIN IMMEDIATE 与显式回滚；不使用自研数据库池。
JSON-RPC 2.0 通知无确认，因此可靠事件采用有 ID 的队列和显式 ack，不把通知冒充至少一次投递。
uv workspace 共享锁但不保证依赖隔离，保持插件独立环境与静态包边界。
参考：<https://www.sqlite.org/lang_transaction.html>、<https://www.jsonrpc.org/specification>、
<https://docs.astral.sh/uv/concepts/projects/workspaces/>。

### 25.2 实施记录

规划只读复核已完成，按以下条件执行：

- W2/W3 每批迁层同步修改全部实际消费者及测试，过渡记录不得冒充最终依赖门禁；不留永久转发代理。
- W5 并行阶段只准备离线工具；W6c 同一提交切换宿主安装、配置、HTTP、前端与测试，移除运行期物化/镜像。
- W6c 同批切换前端 SDK3 判定与 iframe 协议；W6d → W7b → W6e，避免 toolbar 渲染依赖环。
- sidecar 与当前插件 payload 保持独立，缺失 fail-closed，不借宿主解释器、PATH 或邻包；迁移工具独立入口，不依赖插件运行期。
- 当前运行期已经读 v4/v5、写 v5，不按历史 W3 规划倒退格式；W4 完成 v5-only。发行、冻结和真实设备证据不在本轮范围。

每阶段以实际提交和命令结果更新，不预先勾选。

- W1 首批清理：已核实并移除无生产消费者的分组图、查询对象、排序对象、同步计划与任务模型及其专属测试；保留生产消费的 TaskId/TaskKind/TaskState。主会话复核 domain 与任务契约 103 项通过。旧 import recovery 方法待 W2 同文件收口后核实删除。
- W3 原子写切片规划复核：复用三个 journal 的写入步骤而非合并阶段机；端口只表达 JSON 原子发布，文件适配器以同目录独占临时文件、flush/fsync/replace 实现。manifest、pull、storage 先消费，import 在写门代理收口时切换；失败仅回收本次临时文件，保留旧目标。网络依据为 Python `os.replace` 同文件系统原子替换文档，禁止把这一原语宣称为多文件事务。
- W8 CI 准备已完成网络核对：upload/download-artifact 的 v4 引用通过官方仓库 `git ls-remote` 核实并固定到完整 SHA，默认 CODEOWNER 采用当前仓库已有提交身份 `@Adsicmes`；不操作远端权限或分支保护。质量配置单元 9 项通过，最终收口时统一提交。
- W7 前端机械切片：焦点工具共享化、三个展示块/feature composable、纯缓存函数抽取已接入实际调用者；虚拟网格/手势/FLIP 未迁移，样式和 token 不变。相关 Vitest 83 项、类型检查、双窗口构建和一项动态 Bridge 契约通过；仅静态外观复核，不启动应用或浏览器。Envelope/控制器切换仍在独立实施，不以此切片勾选整个 W7。
- W3 原子发布原语已接入 manifest、storage、pull 与 import journal；原语及直接消费者定向复核 48 项通过，覆盖发布失败保留旧值、仅清理本次临时文件及序列化失败不落盘。此提交先收口公共原语、manifest 与 storage；import/pull 的消费方随各自完整切片提交。
- W6d 规划复核确定图库同事务 outbox、按可信通道绑定的 token ack，以及持久调度状态；不引入外部 MQ。备份恢复保留 event ID 和已确认记录，未确认项作废旧 token 后重投，仍是至少一次；同步中断只报告远端结果未知，不自动重做远端写。SDK/宿主/生产装配尚未全部通过，不标记完成。
- W4 语义切片复核：运行期 v5-only、旧 v4 远端 push 升级、pull 删除 journal 恢复、部分成功结果及 worker 启动失败屏障已实现。主会话直接相关同步/manifest/pull 单元 197 项、3 个子测试通过；代理更宽定向批次 217 项、3 个子测试通过。receipt/事件生产与最终六层迁址仍在其他切片，不据此标记整轮 W4 或发布完成。
- W3 离线迁移及密钥切片：运行期 Fernet-only，旧 XOR 仅由工具解码并重加密。数据库租约、快照摘要/空目录、候选升级、原子换入、持久恢复 marker 和配置/插件转换已接 CLI。主会话 migration 与 secret-box 定向 33 项通过；工具当前消费 schema 常量，不将 v4 数据库、SDK3 全部联调或真实用户恢复预先视为通过。
- W5 离线工具准备复核：统一 `build.py`，职责归 `payload/common.py/runtime.py/wheels.py/package.py` 与 `inventory.py/checks.py`；Windows staging 生成完整 payload ZIP，不生成安装期依赖包。主会话直接相关构建、库存、安装否定回归 193 项通过；已删除无生产消费者的宿主安装期依赖链，安装/HTTP/SDK3 原子联调仍随 W6c 收口。
- 最终分层第一批已迁 `domain/ports`，物理路径定位归 filesystem adapter，manifest 纯格式归 domain；旧聚合路径及 manifest 转发壳已删除，169 项定向测试通过。平台和密钥适配器后续迁址已开始；SQLite、文件系统仓储、应用用例及组合根的剩余迁址未完成，不把目录首批完成视为最终架构验收。
- 单元边界复核发现启动测试会访问默认数据根、注册真实热键和修改剪贴板；已改临时数据根与假平台边界，3 项直接单元通过。后续全量单元验证不得据测试名称默认其无系统副作用。
- 实验命令采用 `experimental_commands: false` 默认关闭；注册表已显式装配，启用状态在 Container 构造时取快照，运行期开启需要重启，关闭须实时拒绝后续调用。只有依赖版本、可信 scope 调用链、原子准入及真实资源忙回归均通过后才完成该切片验收。
- 前端单元全量复核：默认 `npm test` 首轮 157 通过、1 项首次动态组件编译超时，限制 worker 后同一首例仍超时；将真实 Naive UI 预加载至收集阶段、仍逐例重置业务模块后，默认命令 16 文件、158 项全部通过。未调大超时、跳过用例或替换真实组件；该结果不是浏览器验收。
- 离线恢复事件语义已补齐：用户 `--restore-backup` 与恢复中断续跑会在完整快照校验之后作废未确认 token/lease，保留 event ID 与已确认项；纯迁移失败回滚精确保留快照中的状态。增加三种路径的合成负向/往返断言，迁移 CLI 定向 20 项通过；整个恢复过程仍在持久 marker 保护下。
- SDK HTML 静态校验与宿主 CSP 已共用 `ui_policy.validate_ui_html`；打包器对全部声明 UI HTML 执行同一拒绝规则，HTML/打包/路由回归 72 项通过。SDK 新增 PEP 561 标记与 wheel 包含性单元，完整 SDK 236 项通过；不将静态 CSP 校验作为真实 WebView 行为证据。
- 四个同步插件改为显式保存按钮与输入框 Enter，不再依赖沙箱原生 form 提交；保留输入校验、初始化和忙碌门禁，四包各自 Node 内存 DOM 单元通过。未改变布局或 sandbox，未执行浏览器验收。
- 任务协调器、运行上下文、资源排空与契约已迁入 `application/operations`；写门异常归 `application/library/errors.py`，生命周期实现归 `application/lifecycle.py`、能力归 `ports/lifecycle.py`，不保留旧模块转发。同步 SDK3 会话夹具、公开 worker 初始化参数和受授权运输句柄打桩后，任务/生命周期/架构定向 102 项通过；当前默认 Python 类型门禁为零错误，其他图库/扩展与组合根迁层仍未完成。
- 目录监控协调器迁入 `application/library/watch.py`，仍注入监听器工厂；监控与存储切根单元 33 项通过。Manifest 构建、备份归档与 pull 文件阶段机分别通过实际端口注入；旧 `app/manifest_service.py`、`core/manifest.py`、`app/pull_commit_service.py` 不保留转发。pull/locator 代理定向 180 项及 3 子测试、随后切根/架构 58 项通过。
- 首轮非 e2e Python 回归为 1716 通过、37 失败、15 跳过、11 子测试通过。失败组已定位旧 SDK2 fixture、facade 工厂替身、目录 locale 默认值及静态 Bridge 断言；修复包/下载/目录/进程树/Bridge 静态组 85 项通过。图库控制器与日志组 25 项通过，并修复正常单项删除的重复 manifest 发布；最终全量回归仍待后续完整切片稳定后执行，不提前改写为全绿。
- SQL outbox/投递租约/receipt 存取迁至 `adapters/sqlite/events.py`，派发协调保留 `application/plugin/events.py` 并消费注入存储；队列满错误归纯领域异常。不保留旧 EventStore 转发，事件、调度、触发、Container 与离线恢复定向 58 项通过；至少一次及备份恢复语义不变。
- 宿主 ack 的 SQL 已归同一 EventStore，资格与 generation 仍在原数据库事务/宿主锁顺序下复核，真实合成 worker/触发/自动化 27 项通过。触发器持久定义、投递核验、退避状态与线程连接释放归 `adapters/sqlite/triggers.py`，调度器经 `ports/triggers.py` 注入；保留 startup/interval/event 和实际排空后的唯一确认，直接相关 24 项通过。
- 导入用例最终位于 `application/imports/service.py`，桌面动作位于同包 `desktop.py`；媒体、文件/journal 和 SQL 元数据/receipt/outbox 分别通过实际端口注入，旧 `core/imports.py` 删除无转发。代理相关 120 项及事件/架构 23 项通过，补齐 metadata_committing 无 receipt 回滚与有 receipt 前滚。
- 目录移动真实 I/O 经 `FolderMoverPort` 注入，纯名称/records 投影归 domain，收敛编排归 `application/library/folder_convergence.py`。目录重建/扫描管线归 `application/library/folders.py`，文件扫描与持久化错误翻译归适配器；写门和扫描器均显式注入，保留单 lease、切根与待发布 manifest 行为。目录相关及架构 84 项通过；旧 app/folder_moves、folder_sync 均删除，不保留越界基线。
- 插件包、设置、权限、路径授权与 KV 持久化归 `adapters/plugins`，纯授权规则归 `domain/plugin_permissions.py`；`ports/plugin_stores.py` 的具名 Protocol 已由宿主/回调注入边界消费。配置分享与持久设置共用公开 `apply_patch`，不再调用适配器私有方法。代理存储定向 276 项、Container/探针 42 项、具名端口及组件 12 项通过；另一个集合出现一次 Windows 文件锁 flush 的 PermissionError，单项复测通过，保留间歇风险记录，不视为稳定全量证据。
- 公共回调协调迁至 `application/plugin/services/host.py`，实际工作区文件读取、快照、导出及包内资源摘要检查通过 `PluginFilesPort` 注入；适配器归 `adapters/plugins/service_files.py`。配置分享归 `application/plugin/transfer.py`，旧 app 模块删除无转发。主会话直接服务、分享及架构 44 项通过，包含大小失败/导出失败仅清本次文件、相对产物和摘要回归；默认 Python 类型检查零错误。任务工作区、服务会话与组合根最终迁层仍待收口。
- 后续组合根归 `composition/container.py`，唯一启动入口归 `composition/cli.py`；CLI 的平台能力装配不再反向留在表现层。扩展协调与服务 owner 分别归 `application/plugin/host.py`、`sessions.py`，工作区工厂为实际消费的具名端口；合成生命周期/worker 50 项通过，释放失败保留工作区及可重试记录。旧 app/core/integrations/services 的 Python 实现和空壳均删除。
- W8 六层 import-linter 为 `composition → presentation | adapters → application → ports → domain`，表现层和适配器互不依赖；无 ignore 或越界基线。AST 覆盖相对及子模块导入、真实六层与旧业务模块移除。贡献者抓取能力由组合根注入，连接探测归网络适配器；媒体定位与隐写解码、GPU 配置均由组合根提供，不在表现层创建具体适配器。主会话 import-linter 三契约通过，网络/控制器/组合根相关 60 项通过。
- 最新允许范围验证：SDK 237 项、十包 Node 内存 UI 34 项、前端 16 文件 159 项通过，前端类型与双窗口构建通过；保留 IIFE 体积警告，不做无关拆包。非 e2e Python 全量为 1774 通过、1 失败、15 跳过、11 子测试通过；唯一失败为媒体夹具缺少必填定位注入，补齐实际共享 assets 后相关 16 项通过，最终稳定全量仍待任务运行切片后确认。生成契约检查、repo_lint 与 contract-only package smoke 通过；后者必须用 `python -m scripts.package_smoke --contract-only`，直接文件调用不具备 `scripts` 包搜索根，不作为制品失败。
- 任务实际运行由 `application/plugin/tasks.py::PluginTaskRunner` 消费显式能力，宿主直接提交 `runner.run`，原 `_run` 删除，不传整 host 或使用 mixin。worker 注册、工作区、权限复核、取消、回调排空与终态清理保持原顺序；代理 task/service/callback 29 项通过。一次并行检查的真实合成 worker 超时“仍忙”时序断言曾波动，单独复测及主会话最终完整回归均通过，保留此时序风险记录。
- 主会话最终非 e2e Python 全量：**1775 passed、15 skipped、11 subtests passed**；重复 ZIP 成员的否定夹具产生一条预期 UserWarning。SDK、前端及十包 UI 结果沿用上述同一稳定批次，不重复刷数。`mise run lint` 通过；Black 明确 `py312` 目标以保留当前 Python 的 AST 等价检查。独立十包 QA 与提交记录另续，不以此提前宣布发布或完整制品通过。
- 十个官方包通过唯一 `plugins/tools/build.py checks qa --plugin <id> --execute` 创建各自派生环境，独立 QA 合计 **476 Python、34 Node、6 Telegram 子测试**通过，零失败、零跳过；依赖安装访问包索引，测试不访问真实业务服务或设备。`.plugin-qa` 为已忽略的开发环境并保留；期间发现九份插件 LICENSE 仅有行尾变化，未纳入提交，正文未改。源码与合成验证完成不替代真实 runtime/payload 发布制品和安装生命周期验收，保持 `release_verified: false`。

### 25.3 阶段提交与验收边界

`67dfde90` 提交完整耦合实施批次：六层实现、图库/同步事务、单向迁移、SDK3 与十包、公共协议和表现层调用方同批切换。此批有跨阶段真实依赖，不拆成会留下断链的目录搬迁提交；不推送、不发布。

| 阶段 | 当前结果 | 证据与限制 |
|---|---|---|
| W1 | 代码清理完成 | 旧 app/core/integrations/services 实现与转发移除，六层实际文件门禁生效 |
| W2 | 本轮代码及合成验证完成 | 写门、UoW、数据库身份/租约、路径身份规则；全量非 e2e Python 通过 |
| W3 | 本轮代码及合成验证完成 | 导入/媒体/文件/元数据分离；离线迁移强制备份、摘要、候选升级及 marker 恢复；未改真实用户数据 |
| W4 | 本轮代码及合成验证完成 | v5-only、旧远端显式 push 转换、pull 提交与删除恢复、取消和部分成功；无真实远端验收 |
| W5 | 代码、离线工具及隔离 QA 完成 | 完整 payload 只在构建期物化；未生成或验证正式 runtime/payload 制品 |
| W6 | 本轮代码及隔离验证完成 | SDK3、十包、具名端口、命令/权限/事件/触发/扩展点、任务及服务排空；无 OS 沙箱或签名市场 |
| W7 | 本轮代码及定向验证完成 | Envelope、契约、控制器、四态就绪与前端单元/构建通过；历史重导出、死诊断状态与零引用文件摘要已删除；最终定向 170 项通过 |
| W8 | 本轮门禁及记录收口完成 | 三项 import-linter 契约无忽略，AST 无越界基线；目录/根文档/开发任务与实际实现同步 |

所有“完成”均限本轮明确授权的源码与合成/隔离检查，不包括浏览器 e2e、真实 GUI/设备/业务服务、冻结安装生命周期、正式制品和发布批准；`release_verified: false` 不变。旧客户端/旧数据库回退需要恢复迁移前备份并同时回退宿主、SDK 和插件，不仅回退单个代码文件。

`2cb22248` 完成 W7 最终清理，只移除历史符号及更新真实消费者：窗口不再给测试重导出 shared/security/upload helper；保留窗口实际使用的能力，测试从定义归属导入。Facade 不再持有 `_last_bridge_error`，隐私断言直接检查公开 Envelope；显式控制器绑定不退回反射。定向 170 项与类型检查通过，主批 1775 项非 e2e 全量及独立 QA 结果仍按各自执行时的提交边界记录，不将末批定向结果冒充重新全量。

## 26. 合并前收尾计划（2026-12-12）

基线 `0661549`，对照 `origin/dev` 的 `5abe8bb`。逐项以可复查的提交、测试或制品记录为准；未验证保持未勾选。第一轮仅合成单元、隔离 QA 和测试 worker，后续 Windows 本机构建与隔离验证见 §26.3。`release_verified: false`。

- [x] S1 核对 dev 修复。逐项比对 macOS 图片剪贴板、缓存路径与热键竞态、窗口尺寸、DPI/文件框、2000 张图库操作、ZIP 错误和 RPM；按现有分层移植有效修复并跑定向回归。其余差异分清修复、协议变化和独立功能。
- [ ] S2 准备独立运行环境。按目标平台核验 CPython、SDK、原生 launcher、离线锁与 wheelhouse，生成完整 runtime 和各插件 payload；验证缺失、错平台、摘要不符拒绝及隔离 worker 启动。
  - [x] Windows x64 本机构建：嵌入解释器、SDK、原生 launcher、8 个 Windows ZIP 和 2 个通用 ZIP，十包无授权能力握手与关闭。
  - [ ] 将开发库存转换为含来源与许可证据的正式构建输入；补齐 Linux / macOS 的 21 个原生目标。
- [ ] S3 接通交付。宿主正式及 nightly 构建显式消费匹配 runtime；插件工作流获取并校验 staging、生成平台 ZIP，核对 Release 附件命名、预览、下载和安装。分别记录工作流定义、实际 CI 与发布证据。
  - [x] 独立插件发行仓库 `OhMyMeme/OhMyMeme-Plugins` 初始化 `main`（`6b309fc`），仅含发行说明和许可证。
  - [x] Windows 测试批次公开预发布 `v0.1.0-rc.1`，10 个插件 ZIP 和 1 份校验清单，见 §26.4。
  - [ ] 独立稳定版从设置页发现、预览、下载、权限确认及安装全链路；预发布不计入该项。
- [ ] S4 最新代码回归。记录 lint、类型、架构、Python 非 e2e、SDK、前端单元、契约、十包隔离 QA 结果；另列前端构建、浏览器 e2e 和安装包验收，失败须定位后复测。
  - [x] 十包隔离 QA 均已分别通过；Telegram 补装工具链后的复测见 §26.1。
  - [x] 两窗口生产构建、Chromium e2e、Windows x64 冻结与安装器编译。
  - [ ] 真实安装包生命周期验收。
- [ ] S5 真实验收（待授权）。逐包验证五个来源（重点 QQNT、Telegram 目录授权）、四种同步保存与远端往返、LAN 手机审批传输；验证桌面交互、旧库及配置备份迁移恢复、Windows/Linux/macOS 冻结安装、升级、回滚与卸载。记录平台、版本、日志和失败现场。
  - [x] Windows 冻结版经设置页安装十个本地 RC 插件，用户确认原生权限，重启后核对启用状态（§26.6）。
  - [ ] 定位重启后一次关闭异常；继续验收插件界面及获授权的业务流程。
- [ ] S6 更新 README、AGENTS 与交付记录，核对六层状态、SDK3 完整包、表单修复与验证范围；合并前复查未决差异与门禁。新增授权仅限独立插件仓库初始化及 Windows 测试包公开预发布，不推送宿主或发布正式版。

回退：按阶段撤销对应提交；制品回到上一套匹配的宿主、runtime、SDK 与插件，隔离失败库存。涉及旧数据时停写并恢复迁移前备份，不以代码降级替代数据回滚。

### 26.1 源码与验证记录

下表记录第一轮回归和工具链补装时的状态。后续 Windows 本地制品、浏览器和桌面验证以 §26.3 为准。

| 项目 | 本轮证据 | 后续条件 |
|---|---|---|
| S1 桌面 | `6506f07` 对照 `5abe8bb` 用原生图片表示复制；`8b4c7cb` 对照 `4911b7d`、`0d4c311`、`bfa1b61` 恢复两窗口尺寸、补齐 DPI 与文件框和路径/热键测试；`07e8d8d` 修正任务栏恢复 | 在实际 Windows 上检查不同缩放、静默启动、断开显示器后的位置和无边框设置窗口调整大小入口；macOS 验证动图粘贴 |
| S1 图库、导出 | `244ccce`、`07e8d8d` 对照 `834b94d` 补齐 WebP 递归命中复用与旧路径回退，分页 SQL、批量清理已有对应实现；`b9254d5`、`8a25d66` 对照 `626df89` 覆盖临时文件创建、写入、关闭和替换失败 | 实测 2000 张图库翻页、收藏、删除延迟，合成回归不作耗时结论 |
| S1/S3 安装器 | `6506f07`、`aebf3ce` 对照 `d97ec65` 只选择唯一主 RPM；`3f26bb4`、`744a422` 清理同目标旧库存，保护运行时并复核 RPM 内字节和执行位 | 脚本语法、合成选择与内容比对、六目标 contract-only 通过；实际 rpmbuild、安装、升级待验 |
| S2/S3 插件 | `124b3b6`、`9f28940` 支持通用纯 Python 锁；`64b9c94`、`20a053a` 从锁定归档构造新库存。合成归档→离线 wheel 安装→平台 ZIP→宿主解包通过；Release 列表、预览变更、下载校验另有模拟 HTTP 测试 | 十包共 31 个声明目标：Windows x64 8、Linux x64 7、macOS 双架构各 7、通用 2。需按实际检出 SHA 提供归档和独立摘要；Linux ARM64 宿主不代表存在对应原生插件 |
| S2/S3 宿主 | `d57b74d` 正式和 nightly 按平台接入可选 HTTPS ZIP 与 SHA-256；冻结后复制并复验库存，Windows 升级清理旧运行时，macOS 应用保留资源布局 | 待提供锁定解释器、SDK、已编译 launcher、真实离线锁和 wheelhouse。未运行真实 CI，未配置远端变量，未上传 Release 附件；[输入约定](../README.md#ci-输入与交付) |
| S4 门禁 | `ecc7aad` 排除隔离环境空目录误报；`1c36f51` 修复 Windows npm 解析；`363bca5` 修复合成测试依赖本机 MSVC。宿主非 e2e 全量复跑 1862 通过、15 跳过、11 子测试通过，重复 ZIP 成员负例产生一条预期警告；SDK 237、前端 160 通过。lint、repo-lint、双方类型检查、三条导入契约通过 | 全量后 `07e8d8d` 桌面、图库与启动定向 70 项通过，Python 类型检查通过；安装器末批按合成脚本与静态契约复核。前端生产构建和浏览器未执行 |
| S4 插件 | 十包隔离 QA 分批通过。QQNT 首次并行构建 SDK 失败后独立复跑通过；手机版 QQ 最后单独复测 51 项通过。补装 MSVC 14.44 和 Windows SDK 10.0.26100 后，在 `8f6b42d` 的全新隔离环境执行 `mise exec -- python plugins/tools/build.py checks qa --plugin source.telegram --execute`，从源码编译 `tgcrypto` 1.2.5（CPython 3.12、Windows x64），41 项 Python、6 个子测试及 6 项 Node 内存 UI 测试通过 | 本机编译阻塞已解除。QA 生成的 wheel 不替代正式锁定输入，也不代表真实账号或设备验收 |
| S5/S6 | 已更新 README、AGENTS、目录图、`save_filename` 公共协议与手机版 QQ 导出说明 | 实际验收、合并前复审和发布审批未完成 |

末批复核：`815bddc` 处理系统恢复回调晚于隐藏操作的情况；`69f0ce4` 将两套工作流和生命周期契约的 ARM 构建机切换为 [GitHub 仍列出的 macOS 15](https://github.com/actions/runner-images#available-images)，RPM 要求解释器支持普通用户执行。窗口、启动、打包契约及生命周期定义定向 110 项通过，Bash 语法、模拟权限 0755/0700/0644、宿主 lint 和 Python 类型检查通过。

### 26.2 分支差异与下一步

基线与 `origin/dev` 各有 379 / 77 个独有提交，S1 对照的是上表列明的修复，未整体合并 dev。上传删除远端开关与热键恢复已有当前实现。旧版混合提交（如 `10c8740`、`55bed3b`、`dd4933b`、`56c9cc8`）仍须按用户路径核对重复定位、检索、排序、远端和窗口体验。标签/收藏的远端表示及 USB 互联涉及协议决策，不能直接套用旧宿主实现；云端直接使用、浅色主题、首次向导及 MSI/MSIX 属独立功能，需另定范围。合并前再次获取最新 dev 并复核新增差异。

继续顺序：补齐正式构建输入，再验证两套 CI 的每个平台输出和 Release 附件身份；按授权逐项执行 S5，记录结果并完成 S6 复审。缺输入或未授权时保留未勾选项。

### 26.3 Windows x64 本机构建与隔离验证

- 基于 `5db75de`，独立宿主构建环境指定 Python 3.12.14、`uv sync --locked --group build --no-dev`、PyInstaller 6.22.3。插件构建器另建带 pip 的 3.12.14 环境。MSVC 14.44、Windows SDK 10.0.26100、CMake 4.5.1 编译 x64 Release launcher，SHA-256 `694cb313944e3f4f98b21c504cefa87ffebe0e1bad9ab39fb07b67b9aff94f83`。
- Python 官网 `python-3.12.10-embed-amd64.zip`（SHA-256 `4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3`）经 `plugins/tools/build.py stage runtime` 与 SDK 3.0.0、launcher 组装。`stage all --index https://pypi.org/simple` 生成十套开发锁、wheelhouse 与平台包，逐 ZIP 核对 SHA-256、CRC 与描述符身份。`dist/OhMyMeme-worker-runtime-win_amd64.zip` 解包后通过宿主目标和库存校验，`dist/plugins/` 放置十包。开发锁不是 `checks pack` 所需的 `payload.lock.json`。
- `5fa9395`、`d72887c`、`34a2653`：Inno Setup 6.7.4 缺中文语言包时不再写入 Program Files；固定上游版本并校验下载和离线缓存，缓存独立于 dist。安装器与打包契约 42 项通过，缓存位置调整后 8 项复测通过。编译器提示管理员模式涉及当前用户的快捷方式和自启项，需在隔离 Windows 账户验证实际安装行为。
- `mise run build-frontend` 两入口通过，Vite 提示两个产物超过 500 kB。Chromium 首次 2/5，`ee32432` 修正 Bridge 信封、无连接启动和测试连接回收，`mise exec -- npm run test:e2e` 5/5 通过，并发重复 15/15 通过。
- `e2d4b13`：`PackageStore.prepare_zip` 临时解包后，由源码 `Supervisor` 指向冻结目录的运行时，以空 grants 逐包 `start` / `stop`，不调用业务动作。修复前十包都能握手但退出码 1；单包对照收到关闭应答后不发 EOF 等待 5 秒仍超时。修复后十包均通过原生 launcher 完成协议 3 初始化并退出 0；定向 61 项、lint 和 Python 类型检查通过。整树兜底仍保留。
- 冻结版使用新建的 APPDATA、LOCALAPPDATA、TEMP、WebView2 目录，启动前确认无既有自启项或同名进程。WebView2 158.0.4370.61 显示空图库，从更多菜单进入设置及插件页；先关闭设置再关闭主窗口退出 0。无确认回调的 `probe device` 十包均拒绝 `permission_required`，一次设置页本地 ZIP 安装尝试等待超时并清理测试进程；没有批准权限或验证真实安装成功。待人工核对原生确认、重启启用与插件动作。
- 本地工作目录 `%TEMP%\opencode\omm-5db75de`，含 `stage/report.json`、`probe/probe-report.json`、`workers-bbq_gn24/report.json` 与构建日志；产物和临时数据不提交。未执行系统安装、真实账号/远端/手机操作、推送或发布。回退时保留必要日志，移走本轮隔离输出，使用上一套匹配的宿主和运行时。
- `e2d4b13` 后重建并在 `desktop-UQdeNJ` 复验冻结版，主窗口、设置插件页和退出通过。核对 stage、冻结目录、运行时 ZIP 的 55 个文件逐字节相同。`dist/SHA256SUMS.txt` 记录本地 13 个文件的哈希；`dist/OhMyMeme-0.6.3-setup.exe` SHA-256 为 `bed19dbde01bf8b5535fdc525699f687081eb3b331e80c3738d15880298bc8eb`，仅对应本次本机输出。
- `07fc76d` 增加关闭应答前输入仍打开、空连接加载成功不出现重试菜单的断言，隔离运行时单元 31 项与 Chromium 5 项复测通过。

### 26.4 独立插件发行仓库

- `74378d2`：源码中官方插件查询改为 `OhMyMeme/OhMyMeme-Plugins/releases/latest`，排除预发布和草稿，安装复核预览时的具体标签。宿主更新仍使用原仓库。定向合成测试 77 项和 Python 类型检查通过。§26.3 中的旧安装器未包含这次发现逻辑变更。
- `3722b9a`、`f63905a`、`12eb4e6`：离线构建在封存库存前清除本机 wheel 地址、修正脚本解释器和 RECORD，识别临时环境生成的 Windows 包装器。构建测试 137 项通过；进一步收窄包装器识别后，定向单元通过，原十包中涉及的 6 个 EXE 均核对为仅含 `__main__.py` 的启动器。
- 预发布使用独立标签，按批次在草稿阶段核验全部附件。若发现问题，撤下问题预发布并以新标签重新验收，不覆盖已有附件。正式输入、跨平台目标、真实业务及安装生命周期仍按 S2–S5 跟踪，`release_verified: false`。
- [v0.1.0-rc.1](https://github.com/OhMyMeme/OhMyMeme-Plugins/releases/tag/v0.1.0-rc.1)（Release ID `479619948`）已公开，标为预发布。离线重打包后逐包核对内容与本机路径，十包以空 grants 完成原生启动、握手和退出 0（`workers-ghy7ler3/report.json`）。草稿及公开后均核对 11 个附件名、大小和 SHA-256；匿名直链下载校验清单与本地一致。对应本地副本在 `dist/plugins-v0.1.0-rc.1/`，与 §26.3 的原始开发包分开。仅独立仓库有远端变更。

### 26.5 宿主分支推送与 CI

- 随后获准将 `architecture-optimization` 推送至 `03a0a3f`。首轮 [Check](https://github.com/OhMyMeme/OhMyMeme/actions/runs/48996900746) 和 [Plugins](https://github.com/OhMyMeme/OhMyMeme/actions/runs/48996900838) 均在 mise 安装工具时失败：锁定的 Node 尚未就绪，npm 已开始安装。未进入业务测试。
- `3468204` 调整四个工作流的安装顺序，先安装锁定的 Node 和 Python，再安装 npm。37 项架构测试通过，远端冷缓存复验待完成。回退可单独撤销此提交。

### 26.6 Windows 插件安装与权限持久化

- 经用户授权，在 §26.3 冻结版以隔离空图库进行。校验 §26.4 的十个 ZIP 后从设置页逐个提交，原生权限由用户确认。十次安装均返回 HTTP 200 且 `ok: true`，界面提示成功，权限文件含十个对应 ID。首次退出码 0。
- 重用相同应用数据并换用新 WebView2 目录。安装后与重启后各十个版本 `0.1.0` 均为 `configured_enabled/effective_enabled/can_use: true`，`pending_restart: false`。仅验收本地安装及静态可用性，不代表业务动作、在线安装或系统安装器通过。
- 第二次先关设置窗口，再经 `CloseMainWindow()` 关闭主窗口，PID 36424 返回 `0xC000041D`。Windows 应用日志同 PID 的 .NET Runtime 事件 1026 记录 `c0000005`，原因未定。复制隔离数据再测，十包状态正常，PID 37384 退出 0；单次未复现不作为修复证据。后续需对照托盘退出和窗口关闭路径，复发时采集异常栈。
- 现场位于 `%TEMP%\opencode\omm-5db75de\install-PXfwE7`，复测目录 `install-Omz3Ic`。仅在隔离数据中保留授权；回退时退出测试程序、保留日志并移走对应隔离目录。

### 26.7 插件界面与交互验收

- 用户授权在隔离环境继续验收插件 UI。旧版 `install-XUM8Ab`：720×560 窗口中部分弹窗底边达到 571px。部分界面等待初始化超过 10 秒，首轮超时中止。保留原 RC 和安装现场，在独立副本复测。
- `ce2512f`、`484c8e0`、`78f94b1`、`df15b77`：入口按宿主图标与焦点规范渲染，等待握手时显示进度并允许重试，设置窗口最小尺寸与持久化下限一致。合成 Chromium 在 540×380 校验键盘打开、真实 iframe 握手、完整可见及键盘关闭。相关前端单元 41 项、窗口单元 14 项通过。
- `a13332a`：实际加载 UI 资源时宿主需要复核插件资格。改用磁盘枚举并逐文件计算 SHA-256，拒绝链接、重解析点和库存差异，不跨请求缓存资格。相同本机大包 `payload_digest` 单次 cProfile 样本从 6.144 秒到 3.354 秒，仅为局部采样，不代表界面端到端耗时。82 项定向检查通过。
- `060d060`、`664778c`、`f0c331d` 统一十个插件的暗色表单和窄窗布局。管理页将设置和功能入口置顶，折叠诊断和 JSON 编辑，禁用与卸载增加确认。十包内存 DOM 测试 40 项通过。
- `dd2fc9c` 在解析前逐段检查 payload 声明路径，读取库存前拒绝链接与非普通文件。运行时及 Windows 暂存相关合成测试 49 项通过，覆盖包内外重定向与路径访问失败。
- `6fff070` 从点击起计时，10 秒提示慢加载，120 秒超时。重载立即撤销旧会话，等待刷新时关闭不会重新打开弹窗，刷新超时后可重新请求目录。前端单元 164 项、类型检查和双入口生产构建通过。设置页脚本为 602.03 kB（gzip 后 180.18 kB），触发 Vite 体积提示。

### 26.8 Windows WebView2 插件界面复验（2026-12-13）

- 用户授权继续实机验收并代为处理弹窗。重建十个 ZIP，核对权限与公开 RC 一致，验证包内两份 UI 与源码一致。`install-TR3O8D` 使用新配置和独立图库，经设置页安装，逐次核对测试进程、原生弹窗标题、插件 ID 和权限内容后确认。十次安装均返回 HTTP 200 和成功结果，重启后十包有效启用且可用。
- `2d2659b` 修复空入口标题和列表双重边框，有内容的区域保留名称。前端 164 项、类型检查与生产构建通过。`922b005` 修复旧归档缺少路径仍要求重新授权的问题，保留真实旧路径重选和草稿校验。路径与设置 73 项通过。用安装副本复验，QQNT、Telegram 的误记分别从 2、1 条降至 0。
- 最终冻结版 `922b005` 在 `install-oulN6k` 使用同批已安装插件。十个页面在 720×560、600×480 下弹窗、iframe 和底部操作均在窗口内，另将 iframe 缩到 320px，未发现横向溢出。此轮点击到插件初始化为 1371–2776ms，不含首次目录加载和后台检测。FTP 入口 HTML、外链脚本分别模拟一次 404，慢加载提示后手动重载成功，键盘关闭后焦点均回到入口。禁用和卸载确认均测试取消，未发送变更请求。
- 四个同步插件使用测试路径，各自通过按钮和 Enter 保存，重载回读一致；密钥从设置切回保持时清空并禁用输入。各轮正常完成的宿主退出码均为 0，§26.6 原生异常根因仍未确认。未使用真实账号导入、连接远端或与手机互联。公开 RC 仍为旧版，保持 `release_verified: false`。
- 本地 `dist/ui-922b005/` 包含冻结目录、`plugins/` 和 `screenshots/overview.png` 等截图。55 个运行时文件、两份前端脚本和十个 ZIP 均核对 SHA-256。隔离现场位于 `%TEMP%/opencode/omm-5db75de/`，退出后移除相应测试目录即可撤销隔离安装。回退路径提示修正时用旧隔离副本，避免覆盖新设置。

### 26.9 OpenUI 默认主题与十包迁移（2026-12-13）

- `2a5ddfc` 提取 [OpenUI 静态组件库](../packages/plugin-openui/README.md)。默认主题从宿主 Radix 色阶、圆角和过渡参数生成。SDK3 `init.theme.colors` 可覆盖包内色值，`ui.resize` 仅调整当前已初始化 iframe 的高度上限。普通模式沿用宿主蓝底白字，对比度约 3.26:1，高对比度偏好下改用较深蓝色。
- `f1bb02b` 迁移十包并在插件 CI 增加生成一致性检查。相对 `87f8bad`，139 个 input、select、option、button、progress 的顺序及非 class 属性一致，旧 ID 均保留。十份 HTML 均通过 SDK 静态策略校验。`ee68de3` 补充旧宿主高度回归。组件 5 项、插件交互 40 项、前端 165 项、架构与库存 60 项、前端类型检查、生产构建及仓库 lint 通过。
- 第一轮 `install-TSxCPI` 的 FTP 保存栏挡住部分密码选择框。`408f931` 将字段区和保存栏分开。最终 Windows x64 冻结宿主及十包位于 `dist/ui-openui/final/{OhMyMeme,plugins}/`。复核 55 个运行时文件、两份前端脚本和十个 ZIP 的 SHA-256。全新隔离安装 `install-EvIYgc` 的页面目录及 payload 共 80 份 UI 文件与源码逐字节一致。回退时可使用 §26.8 的隔离副本；旧宿主缺少色板和尺寸支持时使用包内默认值和宿主原有高度。
- WebView2 重启后十包可用，初始化耗时 501–4038ms。720×560 和 600×480 下弹窗、iframe 及底栏均在窗口内，320px iframe 无横向溢出。十包实测字号 13px，首个输入框底色 `#111111`、边框 `#3a3a3a`，主按钮 `#0090ff` 配白字。抖音正文高度缩至 217px。`dist/ui-openui/screenshots/comparison.png` 并排展示 §26.8 和本轮 FTP、抖音页面，`overview.png` 展示十包。
- 四同步页在 720×560 下逐个聚焦可用输入框和选择框，字段区与保存栏相隔 6px，无焦点遮挡。点击及 Enter 共八次保存测试路径，重载回读均成功。FTP 模拟 HTML 和 settings.js 404 后均恢复，键盘关闭后焦点返回入口。安装、重启两轮退出码均为 0。未验证真实账号导入、远端同步、手机互联及其他平台，公开 RC 未更新，保持 `release_verified: false`。

### 26.10 合入 temp 与插件预发布（2026-12-13）

- `892e103` 合并 `6bd48f3` 和 `9375e9f`，保留双方历史。`0df4869` 的 [Check](https://github.com/OhMyMeme/OhMyMeme/actions/runs/49081794123) 与 [Plugins](https://github.com/OhMyMeme/OhMyMeme/actions/runs/49081794089) 通过。合并后插件弹窗的浏览器夹具使用第 0 代，缺失代次仍拒绝握手。
- [插件预览版 v0.1.1-rc.1](https://github.com/OhMyMeme/OhMyMeme-Plugins/releases/tag/v0.1.1-rc.1) 对应插件源码 `16dc01b`，包内版本为 `0.1.1`。独立仓库 `0019f6f` 提供[公开索引](https://github.com/OhMyMeme/OhMyMeme-Plugins/blob/0019f6f/index.json)。草稿和公开后均核对十个 ZIP 与校验文件的 SHA-256。宿主读取公开索引，逐包预览、下载并验证摘要及包内库存。稳定 Release 发现仍跳过预发布。
- `880fdf8` 的 Windows x64 冻结宿主携带独立运行时，十包以原生启动器握手并退出，退出码均为 0。托管 Python 环境的合成探针覆盖首代指针损坏、指针目录缺失和显式重装，提交失败保留旧现场。未验收真实来源账号、同步服务和手机互联，保持 `release_verified: false`。
- `c3abe50` 的[手动构建](https://github.com/OhMyMeme/OhMyMeme/actions/runs/49081141627)通过五个托管运行器上的制品验证步骤。Windows 测试 0.7.2 升级、回滚、新装及卸载，窗口程序以退出码验证入口。Linux 双架构解包 deb、rpm 并运行 AppImage，macOS 双架构挂载 DMG 后核查版本。Intel Mac 后续上传附件时 GitHub 创建制品请求超时，该次工作流整体失败。
- `0df4869` 的[手动构建](https://github.com/OhMyMeme/OhMyMeme/actions/runs/49081825882)通过五个任务并上传全部制品。后续 `0d1ef0c` 和 `970e867` 在上传心跳及取消收尾时保留远端组内顺序，包括仅以 `dir` 声明的成员。`137182d` 以 ID、文件名、目录和内容哈希为条件删除 SQLite 原行，身份冲突时阻止误删。同步相关合成测试 192 项和 3 个子测试通过。
