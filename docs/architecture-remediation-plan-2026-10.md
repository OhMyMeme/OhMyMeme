# 架构整改计划（2026-10）

输入：[架构与依赖评估](architecture-review-2026-10.md)（2026-10-21，分支 `architecture-optimization`）。
本计划只定义整改的顺序、改动面、验收与风险，不声称任何条目已经完成。
状态标记：`待决策`、`待实施`、`待复核`、`已完成`。完成情况见 §14 实施记录。

## 1. 目标

把评估中的 P0 与 P1 收敛为可交付、可复核的工程任务，先恢复"文档声称存在的能力"，
再收口安全、事务、插件生命周期与交付链；P2 只在被 P0/P1 直接触及时顺带处理，不做全面重构。

完成后的可检验结果：

1. 设置页备份与恢复可用，或明确下线；不存在"UI 在、后端无"的中间态。
2. 本地 HTTP 具备应用层防护（token + CSP），线程化服务器、缩略图原子写、贡献者缓存与文档一致。
3. 写事务有统一入口，`set_collection_members` 失败不会留下悬挂删除；关闭报告覆盖 mutation 租约与超时。
4. 插件状态查询不再整包哈希，卡死动作可被强制回收，`uses` 在安装/资格期可判定，插件日志可见。
5. 缓存重扫与首屏查询的 N+1、重复 manifest 发布有可度量的下降，并补上关键索引。
6. 前端 `useMemes` 不再依赖模块级单例，`MainWindow` 有可维护的职责边界，行模型不随 `total` 全量重建。
7. Python 依赖有单一真源与锁，`pip install .` 或文档化替代路径可验证；CI 权限、action 固定与构建输入可复现。
8. 关键决策有 ADR，`AGENTS.md` 与代码的漂移有检查或明确收敛。

## 2. 范围

### 2.1 包含

- 评估中的 P0-1、P1-1 至 P1-14。
- 与 P0/P1 同路径的 P2：P2-1/P2-2（死端口与领域壳）、P2-3/P2-4（索引与唯一约束）、
  P2-5（远端元数据双路径）、P2-6（busy_timeout）、P2-7（locate 兜底）、P2-8（错误折叠）、
  P2-9（Windows 名称）、P2-10（sync 服务边界）、P2-11（Bridge 反射）、P2-12/P2-13（分帧与版本）、
  P2-14（同源 SVG）、P2-15（delete_all 目录化）、P2-16（日志卫生）、P2-17/P2-18（前端可访问性与类型）。
- P2-4 的唯一约束不在首批直接落地：先加索引并测量重复数据，唯一约束按迁移结果单独决策，
  该决策记录进 ADR，不能以"评估"二字挂空。
- 文档落点：`README.md`、`AGENTS.md`、`docs/project-structure.md`、新增 `docs/adr/`。

### 2.2 不包含

- Vite 7/8、TypeScript 7、pystray/keyboard 替换；评估已判定收益低于风险。
- 恢复宿主中的来源专属逻辑、旧 SDK1 shim、固定品牌分支；这些与当前插件化边界冲突。
- 全量 DDD 重写、把 `MemeDB` 改成 ORM、引入新 Web 框架或前端状态库。
- 真实发布验收、真实设备、真实编译、浏览器/E2E 执行；这些仍需要单独授权，`release_verified` 保持 `false`。
- 插件市场、签名与不受信任 Python 沙箱。

## 3. 约束与证据边界

- 遵循 `AGENTS.md`：宿主零专属、SDK2 边界、运行期不 pip、插件 payload fail-closed。
- 默认只做静态审查；任何 pytest/vitest/Playwright/构建/应用运行都需要用户明确授权。
  计划中的"验收"分为"静态可证"与"需授权执行"两类，不能把后者写成已完成。
- 不修改用户当前未提交的 `AGENTS.md`、`core/config.py`、`app/container.py` 与两个测试文件，
  直到该工作单独提交或用户确认可合并。W0-1 需要改 `config.py`/`container.py`，
  因此执行前必须先满足以下之一：该工作已单独提交；用户确认可覆盖；或在独立 worktree/分支中实施。
  未满足前 W0-1 保持 `待实施`，不得以"计划需要"为理由改写用户的未提交内容。
- 每个阶段独立提交、独立复核；复核由未参与实现的 subagent 执行，主模型负责决策与最终审查。

## 4. 最佳实践依据

以下页面在制定计划时实际抓取成功（HTTP 200），用于确定做法而不是装饰：

| 主题 | 来源 | 计划中的用法 |
| --- | --- | --- |
| SQLite 事务与 autocommit | <https://docs.python.org/3/library/sqlite3.html> | 不依赖 `with conn` 隐式行为，显式 `BEGIN IMMEDIATE` + 回滚 |
| Bottle server_class | <https://bottlepy.org/docs/dev/api.html> | 恢复线程化 WSGI server 时使用官方扩展点 |
| wsgiref / ThreadingMixIn | <https://docs.python.org/3/library/wsgiref.html>、<https://docs.python.org/3/library/socketserver.html> | `daemon_threads=True`、请求超时与绑定顺序 |
| uv 项目与锁 | <https://docs.astral.sh/uv/concepts/projects/> | `[project]`、`uv.lock`、路径依赖与 `uv sync --locked` |
| Vue 状态管理 | <https://vuejs.org/guide/scaling-up/state-management.html> | 用工厂函数创建 store，不用模块级单例 |
| CSP | <https://developer.mozilla.org/en-US/docs/Web/HTTP/Headers/Content-Security-Policy> | `default-src 'none'`、`frame-ancestors`、按需 nonce/hash |
| WCAG 2.2 SC 2.5.7 | <https://www.w3.org/WAI/WCAG22/Understanding/dragging-movements.html> | 排序的键盘/单击替代路径 |
| PyPA pyproject | <https://packaging.python.org/en/latest/guides/writing-pyproject-toml/> | `[project]` + `[build-system]` 单一元数据源 |
| pip secure installs | <https://pip.pypa.io/en/stable/topics/secure-installs/> | 哈希锁与可审计安装 |
| GitHub Actions secure use | <https://docs.github.com/en/actions/reference/security/secure-use> | 最小权限、SHA 固定、并发与超时 |
| ADR | <https://cognitect.com/blog/2011/11/15/documenting-architecture-decisions> | 记录不可逆决策 |
| Keep a Changelog | <https://keepachangelog.com/en/1.1.0/> | `Unreleased` 与分类 |
| JSON-RPC 2.0 / VS Code Manifest | <https://www.jsonrpc.org/specification>、<https://code.visualstudio.com/api/references/extension-manifest> | 插件协议与能力声明的对照 |

## 5. 决策门

这些决策会改变后续任务量，必须在对应阶段开始前确认。计划给出推荐项，但不代替用户决定。

| 编号 | 决策 | 推荐 | 备选 | 影响 |
| --- | --- | --- | --- | --- |
| D1 | 备份恢复：接线还是下线 | 接线：保留现有 UI 与算法，补服务装配/Bridge/契约 | 下线：移除设置页分组与文档，保留算法模块并标注未接线 | 阶段 0 的 1-2 天差异 |
| D2 | SDK 分发 | 开发/源码安装用本地路径依赖并在 CI 验证；正式发布再决定是否发布到索引 | 立即发布 `ohmymeme-plugin-sdk` 到 PyPI | 决定 `pip install .` 是否可直接用 |
| D3 | Python 锁工具 | 引入 `uv`（由 mise 管理），生成并提交 `uv.lock` | `pip-compile --generate-hashes` | 影响 `mise.toml`、CI、`requirements*.txt` |
| D4 | CSP 强度 | 先做 pywebview 注入兼容性 spike，再上严格 CSP；`style-src 'unsafe-inline'` 保留 | 仅 `frame-ancestors` + 关键指令的宽松 CSP | 影响 W1-2 的实现与验收 |
| D5 | 本地 HTTP token 的定位 | 作为 CSRF/机会性防护，不宣称能认证同用户进程 | 引入 OS 级 IPC 认证 | 影响安全文案与验收口径 |
| D6 | token 交付方式 | 页面加载后由 pywebview 注入到运行时变量；不写 HTML/URL/日志 | 首次页面响应注入短时 token | 影响首屏时序与可实现性；由 W1-1 spike 决定 |
| D7 | 插件错误契约 | 保留 `{ok,error}` 兼容字段，新增 `{code,message}`；前端与新路由同时迁移 | 只保留 `{code,message}` | 影响 `test_extension_routes.py` 与插件 UI |
| D8 | `library@1` 权限粒度 | 先做方法级内部复核，保留服务名兼容；下一版本再拆 `library.read/write` | 立即拆服务名 | 影响 10 个现有插件的 `uses` |
| D9 | 关闭二次超时 | 本轮只记录 `timed_out` 并阻止 DB 关闭，不实现 `os._exit` | 实现强制退出 | 影响 W1-4 的范围与证据要求 |
| D10 | 设置窗口类型策略 | 复用 `generated/bridge.ts` 的 DTO，不新增 settings 专用生成文件 | 新增 settings DTO 生成链 | 影响 `test_pywebview_bridge.py:188` 的"settings DTO 不存在"断言 |

D1 若选择下线，W0-1 改为"移除 UI/文档 + 契约测试断言方法不存在"，后续 W0-3 的 Bridge 契约测试仍保留。
D2 若选择立即发布，W5-1 增加发布流水线；否则 `README` 明确"源码安装需先安装本地 SDK"。

### 5.1 门禁联动清单

以下测试会在对应任务中失效或需要扩展，必须与实现放在同一提交，不能先改代码后补测试：

| 任务 | 受影响门禁 | 处理 |
| --- | --- | --- |
| W0-1 | `tests/contracts/test_pywebview_bridge.py` 的 `SETTINGS_METHODS`；`tests/application/test_task_contract.py:38-49`；`tests/app/test_container.py` | 同步方法清单与 `TaskKind` 集合，新增 `container.backups` 装配/关闭断言 |
| W0-1 | 新建 `tests/application/test_backup_service.py` | 用当前 API 重写备份往返，不解除陈旧文件的整体 skip |
| W0-2 | `tests/presentation/test_desktop_bottle_security.py`；`tests/presentation/test_route_callbacks.py:161-186` | 新增 server/CSP 断言；把"无缓存"改为 TTL/单飞断言 |
| W1-1 | `tests/presentation/test_desktop_bottle_security.py` 的合法 POST | 合法请求补 token；新增缺失/错误 token 的 403 |
| W1-3 | `tests/application/test_pull_metadata_commit.py:265-287`；`tests/test_core.py:1145-1241` | 复用 TEMP TRIGGER 与并发断言，新增 `test_transaction_context.py` |
| W2-2 | `packages/plugin-sdk/src/ohmymeme_plugin_sdk/plugin.schema.json`；`descriptor` 测试 | 增加可选 `task.timeout_seconds`，同步 SDK README 与校验 |
| W2-4 | `tests/presentation/test_extension_routes.py`；前端 `error` 读取 | 保留 `{ok,error}` 兼容字段，新增 `code/message`，前后端同批迁移 |
| W4-2 | `tests/test_startup.py` 对 `MainWindow.vue` 模板字符串与 tsconfig 排除项的断言 | 拆分后同步更新静态契约，不删除断言 |
| W4-4 | `tests/contracts/test_pywebview_bridge.py:188,405-411` | 复用生成 DTO，不新增 settings DTO 文件；保留 `decodeBridgeResult`/`BridgeDecodeError` 符号 |
| W4-1 | `tests/frontend/meme_cache.test.ts` 的 `vi.resetModules` 隔离 | 改为每用例新建 store，保留 39 条竞态断言 |
| W5-1 | `tests/test_plugin_packaging.py:16-36`；`tests/architecture/test_quality_gates.py:35-90`；`scripts/package_smoke.py` | 夹具复制 `pyproject.toml`；同步元数据断言与构建字符串 |
| W5-3 | `tests/architecture/test_quality_gates.py:128-135` | 三份 workflow 均检查 SHA/权限/并发/超时 |
| W5-4 | `scripts/package_smoke.py:198-245` | 增加 notices 文件与 `.isl` 锁断言 |

## 6. 工作流

### 阶段 0：恢复可交付（预计 3-4 人日）

目标：消除 P0，恢复三项与文档一致的基础加固，先让"当前版本能做什么"重新可信。

#### W0-1 备份恢复接线（依赖 D1）

- 现状：`BackupService` 算法完整（`src/ohmymeme/app/backup.py:208-340`），但
  `TaskKind` 缺 `BACKUP_CREATE/BACKUP_RESTORE`（`core/domain/sync.py:15-23`），
  `_MUTEX_GROUPS` 无对应键（`app/operation_coordinator.py:49-60`），
  `Container` 未实例化（`app/container.py:99` 附近），
  `SettingsBridgeFacade` 与 `core/schemas/bridge.py` 无 `backup_*`。
- 改动：
  1. `core/domain/sync.py` 增加两个 `TaskKind`；`operation_coordinator._MUTEX_GROUPS` 映射到
     `"library"`（与 `CACHE_RESCAN` 一致），并确认同组互斥不会与导入/同步冲突。
  2. `app/container.py` 在 `operations` 之后装配 `self.backups = BackupService(config, db, build_manifest, remote_mutations, operations)`；
     关闭路径不额外调用 `backups`（任务由 `operations.shutdown()` 统一排空）。
  3. `core/config.py` 的 `DEFAULTS` 增加 `"backup_dir": ""`（当前缺失导致自定义目录重启丢失）。
     该文件当前有未提交改动，执行前必须先按 §3 的前置条件处理。
  4. 在 `presentation/desktop/api/settings_facade.py` 增加 7 个方法：
     `backup_get_info`、`backup_pick_dir`、`backup_delete(name)`、`backup_create`、
     `backup_pick_zip`、`backup_restore(path)`、`backup_progress`。
     通过 `_webui._container.backups` 调用；文件/目录选择复用
     `PyWebViewAdapter.file_dialog("settings", ...)`（参考 `legacy.py:750-758,864-881`）。
  5. `core/schemas/bridge.py` 为 7 个方法登记 `_JSON_OBJECT` 结果与 `_STRING` 参数；
     `tests/contracts/test_pywebview_bridge.py` 的 `SETTINGS_METHODS` 同步增加。
  6. 错误映射分两层：facade 只处理同步路径（`delete` 的 `FileNotFoundError`、`set_directory` 的 `OSError`、
     对话框失败）；后台 `restore_backup` 的 `BadZipFile` 发生在 worker 内，必须由 `BackupService`
     在进度状态里写 `error_code`（如 `invalid_package`）与脱敏 `error`，facade 的 `backup_progress`
     原样返回，不能把 worker 异常当成 facade 异常处理。
  7. 恢复被 `tests/test_review_regressions.py` 整体 `skip` 覆盖的备份往返用例，
     但改写为当前 API（`container.backups`），或拆成新的 `tests/application/test_backup_service.py`；
     不要解除整个陈旧文件的 skip。
- 验收（需授权执行）：`pytest tests/application/test_backup_service.py tests/contracts/test_pywebview_bridge.py tests/application/test_task_contract.py`；
  `test_task_contract.py:38-49` 断言 `TaskKind` 的精确集合，新增成员时必须同步；
  静态验收：UI 调用的 7 个方法均存在于 `SettingsBridgeFacade` 与 `SettingsBridgeContract`。
- 风险：`BackupService.start` 的 `finally database.close()` 只关闭 worker 线程连接（已确认），
  但恢复后 `FolderWatch` 可能在扫描；需在服务内停止/rebind 或复用 `_IMPORT_LOCK` 的现有约束，
  并在计划中记录为实施时验证点。
- 委派建议：主模型完成 `TaskKind`/Container/契约设计；副手模型实现 facade 与测试改动；主模型复核。

#### W0-2 恢复本地服务加固

- 现状：`bottle.run` 未传 `server_class`（`window_manager.py:463-470`）；
  `contributors.py:13-28` 无缓存；`media.py:61` 直接 `write_bytes`；`_file_cache` 无上限。
- 改动：
  1. 恢复 `_ThreadedWSGIServer(ThreadingMixIn, WSGIServer)`，`daemon_threads=True`；
     `bottle.run(..., server_class=_ThreadedWSGIServer)`；为 `WSGIRequestHandler` 设置读超时。
  2. 端口与就绪：先同步绑定 `("127.0.0.1", 0)` 取得端口，或保留 `_find_free_port` 但在
     `server_bind` 成功后置 `threading.Event`；`start()` 等待事件（带超时）再创建窗口，
     绑定失败记录并退出，不让窗口加载未监听端口。
  3. 缩略图：`mkstemp` + `flush/fsync` + `os.replace`；同一 `(meme_id,size)` 用锁或
     "临时文件 + 独占 rename"避免并发交错；`_file_cache` 改为有上限 LRU（建议 4096），
     并在重命名/移动时按 `filename+rel_path` 失效。
  4. 贡献者接口：模块级 `_CONTRIBUTORS_CACHE` + `_CONTRIBUTORS_LOCK`，1h TTL、
     失败 60s 退避、并发单飞、旧缓存回退；同步修改
     `tests/presentation/test_route_callbacks.py:161-186` 的"无缓存"断言。
  5. 恢复后同步 `AGENTS.md:286-288` 的三项描述；如果 D4 暂不上 CSP，不改安全段落。
- 验收（需授权执行）：`pytest tests/presentation/test_desktop_bottle_security.py tests/presentation/test_route_callbacks.py`；
  静态验收：`rg server_class|Content-Security-Policy|os.replace` 命中预期实现。
- 风险：线程化会放大 SQLite 写并发与 `_file_cache` 竞态，必须与第 3 项同批完成；
  请求超时值需在真实 WebView2 上验证（需授权）。
- 委派建议：副手模型实现三项小改动；主模型复核并发与响应头。

#### W0-3 文档与契约防漂移

- 改动：
  1. 在 `tests/contracts/test_pywebview_bridge.py` 增加"前端调用名集合 ⊆ Bridge 方法表"的静态检查：
     扫描 `settings-vue`/`main` 中 `api('...')` 与 `api("...")` 字面量，断言均在
     `MAIN_METHODS ∪ SETTINGS_METHODS`。这能直接防住本次 P0 的静默失败。
  2. 为 `AGENTS.md` 的安全加固段增加可核查的代码锚点（函数名/测试名），或在实现完成后
     把段落改为指向 ADR/测试；不在文档里重复易漂移的实现细节。
  3. 新增 `docs/adr/0001-backup-service-wiring.md`（或下线决策）、`0002-local-http-auth.md`、
     `0003-plugin-capability-model.md`、`0004-transaction-boundary.md`，一页一决策。
- 验收：静态审查 + 契约测试（需授权）；`docs/project-structure.md` 增加 `docs/adr/` 条目。
- 委派建议：副手模型起草契约测试与 ADR 骨架；主模型定稿决策内容。

### 阶段 1：安全与正确性（预计 7-10 人日）

#### W1-1 本地 HTTP token（依赖 D5/D6）

- 改动：启动时 `secrets.token_urlsafe(32)`；`bottle_app.before_request` 对写方法
  （POST/PUT/PATCH/DELETE）要求 `X-OhMyMeme-Token` 常量时间比较；token 仅经 `pywebview`
  在页面加载后注入（`window.__ohmymemeToken` + `fetch` 包装），不写入 HTML/日志/URL。
- 限制：同用户进程仍可读取页面或注入脚本，因此它是 CSRF/机会性防护，不是进程认证；
  在 ADR 与 README 中如实写明。插件 iframe 不直连 HTTP，不需要 token。
- 验收：新增 `tests/presentation/test_desktop_token.py`（缺失/错误/正确 token 的 403/200）；
  现有 `test_desktop_bottle_security.py` 的 200/403 用例必须同步构造 token，
  否则会把"合法请求"误判为 403（该文件当前不发送 token，属于 W1-1 的必改测试）。
- 风险：token 注入时序会导致首屏请求失败；实施时先注入再执行应用入口，或由后端在
  首次页面响应中注入短时 token（后者可被同机进程读取，二选一需在 ADR 记录）。

#### W1-2 文档 CSP（依赖 D4）

- 改动：`after_request` 为两个窗口文档加 CSP；先做 spike 验证 pywebview 的
  `_jsApiCallback`/`evaluate_js` 注入是否受 `script-src 'self'` 限制。
  推荐策略：`default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline';
  img-src 'self' data: blob:; connect-src 'self'; font-src 'self' data:; base-uri 'none';
  object-src 'none'; frame-ancestors 'none'; form-action 'none'`。
  若注入被拦，使用 `script-src 'self' 'nonce-<随机>'` 或对注入脚本白名单哈希，不直接放宽到
  `'unsafe-inline'`；插件资源路由单独保留其 CSP 并补 `frame-ancestors 'self'`。
- 验收：`test_desktop_bottle_security.py` 增加两个窗口的 CSP 断言；
  浏览器实测需授权，未做前只记为"静态已实现，运行未验证"。

#### W1-3 统一写事务（依赖 W0-1）

- 设计：
  1. `MemeDB` 增加 `transaction()` 上下文：`RLock`（替换当前非重入 `Lock`）+
     线程本地事务深度（连接本身是每线程一个）+ `BEGIN IMMEDIATE` + 异常 `rollback` + 最外层 `commit`。
  2. 内部写方法在事务深度 > 0 时不自行 `commit`；深度为 0 时保持现有行为。
     先改 `set_collection_members`、`delete_memes`、`update_meme`、`create_collection`、
     `delete_collection`、`rename_collection`、`reorder_collections`、`record_use`。
  3. `LibraryService._persist*` 用 `transaction()` 包裹持久化；manifest 重建放在事务提交之后，
     不能把文件写入放进 DB 事务（否则 DB 回滚而文件已发布，形成新的双真源）。
     如果需要在提交前登记重建意图，写 journal/marker，而不是直接写 manifest。
  4. 捕获 `sqlite3.Error` 时显式 `rollback`，并返回结构化错误（与 W1-5 合并）。
- 验收：复用 `tests/application/test_pull_metadata_commit.py:265-287` 的 TEMP TRIGGER 注入
  第二行失败，断言 `not conn.in_transaction` 且成员/标签/顺序回滚；新增
  `tests/application/test_transaction_context.py`（嵌套、并发、异常）。
- 风险：`RLock` + 延迟 commit 会改变所有写方法语义，必须分批提交；
  第一提交只做基础设施与三个方法，第二提交迁移其余方法。

#### W1-4 关闭契约（依赖 W1-3/D9）

- 改动：
  1. `RemoteMutationCoordinator` 增加只读 `active_lease`/`wait_for_idle(timeout)`；
     `Container` 在 `ShutdownReport` 之外单独检查 mutation 租约，或扩展报告字段
     （`ShutdownReport` 是 frozen slots，追加默认字段）。
  2. `shutdown_blocked` 纳入 `timed_out`、未排空线程/进程、mutation 租约；
     `close()` 遇 busy 时保持 `_closed=False`，允许重试。
  3. 固定顺序：停止准入 → 排空 mutation → 排空任务 → 关 worker → 关 DB/config；
     `remote_mutations.close()` 放在 DB 关闭之前。
  4. 二次超时的强制退出单独设计（先写日志、确认 journal 原子落盘），没有运行期证据前不实现
     `os._exit`，只记录"未排空"并返回明确状态。
- 验收：`test_task_contract.py` 增加 mutation 持有期间 close 的用例；
  复用 `test_extension_tasks.py:210-241` 的 `shutdown(timeout=0)` 后重试范式。
- 风险：关闭顺序变化会影响 `bootstrap` 与 GUI 退出；需要主模型逐路径复核。

#### W1-5 错误可观测性

- 改动：`LibraryService._persist*` 返回 `{"ok": false, "reason": "busy"|"conflict"|"io"|"sql"}`，
  或抛出 typed error 由 facade 映射；至少 `logger.warning(..., exc_info=True)`。
  统一 `routes/upload.py`、`api/legacy.py` 的 `str(error)` 回传为稳定码；日志缓冲固定 INFO，
  `log(level)` 白名单，导出前脱敏 `password/token/Authorization`。
- 验收：新增 4 个错误路径用例；静态检查不再有 `return False` 静默分支。
- 委派建议：副手模型做机械替换；主模型复核错误码契约。

#### W1-6 Bridge 反射面与同源 SVG

- 改动：facade 只挂载窄对象，不把 `_legacy` 及其宿主引用暴露为可遍历属性；对安装、删除全部、
  执行安装器等高危动作在 callee 内做二次参数/状态校验；增加"非法 `funcName` 到达 facade 必须拒绝"的回归。
  贡献者 SVG 改为服务端净化（拒绝 `script/foreignObject/事件属性/外部引用`）或
  `Content-Disposition: attachment` + 严格 CSP。
- 验收：`tests/presentation/test_contributors.py`（新增）验证净化/附件头；
  `tests/contracts/test_pywebview_bridge.py` 增加非法属性路径拒绝用例。
- 风险：pywebview 的反射行为随版本变化；回归必须能描述版本，不把框架内部行为当作稳定契约。

### 阶段 2：插件生命周期（预计 5-6 人日）

#### W2-1 插件摘要缓存

- 现状：`status()` → `resolve_descriptor()` → `payload_digest()` 整包哈希，且在 `_start()` 全局锁内。
- 改动：在 `PackageStore` 激活记录或 `IsolatedRuntime` 中以 `(root, revision, manifest_mtime, size)`
  缓存摘要；安装/升级时计算一次，`status` 只做 mtime/size 抽样复核；完整校验下沉到
  `commit`/`activate`/`Supervisor.start`；`payload_digest` 改流式读取。
- 验收：`tests/core/test_isolated_runtime.py` 增加"status 不重复读文件"的计数断言；
  `tests/application/test_extension_host.py` 增加缓存失效用例。
- 风险：payload 被外部篡改时缓存会放行；抽样复核需覆盖文件数与总大小，且只在安装根不可写时可信。

#### W2-2 插件动作强制回收

- 改动：为 request/task 增加 deadline。task 动作在 `plugin.schema.json` 的 `task` 对象增加可选
  `timeout_seconds`（当前该对象 `additionalProperties: false`，不改 schema 会被 descriptor 校验拒绝），
  同步 `descriptor.py` 校验、SDK README 与插件打包器；request 动作使用宿主默认值。
  超时后 `lease.terminate()` → grace → `lease.kill()`，置 `cancelled/failed`；
  `change()` 等待超时时先终止整树再重试一次。
- 兼容：新字段可选，旧插件不受影响；旧宿主读新插件会被 `additionalProperties: false` 拒绝，
  由 `engines.host_api` 范围阻止混用，不新增协议版本。
- 验收：`tests/application/test_extension_tasks.py` 增加"不响应取消的 fake worker"用例；
  验证 `plugin_busy` 不会永久存在。
- 风险：长任务（LAN serve、同步）需要声明更长 deadline 或豁免；默认值需按动作类型区分。

#### W2-3 能力清单与最小权限（依赖 D8）

- 改动：宿主导出 `service@version → methods` 能力表（`extension_services.py:105-122`），
  安装/`status()` 校验 `uses` 子集；未知能力使 `can_use=false` 并给 `capability_unsupported`；
  `library@1` 拆为方法级 scope 或至少按 `library.read/write` 复核；密钥改为按需读取。
- 验收：`tests/application/test_extension_services.py` 增加未支持 `uses` 的安装/资格用例；
  现有插件（10 个）逐包静态核对 `uses` 全部存在于能力表。
- 风险：拆分服务名会破坏现有插件；先做"宿主能力覆盖检查 + 方法级内部校验"，
  服务名拆分放在后续版本并保留 `library@1` 兼容。

#### W2-4 日志与错误码（依赖 D7）

- 改动：`worker_notify` 增加 `log` 分支，写宿主 logger（plugin_id/generation/task_id/source）；
  `RpcError.code` 保留并映射到宿主命名空间；`get_task()` 返回 `{code,message}`；
  `routes/extensions.py` 在保留 `{ok,error}` 兼容字段的同时新增 `{code,message}`，
  前端与 `tests/presentation/test_extension_routes.py` 同批迁移，不直接删除旧字段。
- 验收：`tests/sdk/test_worker_rpc.py` + `tests/application/test_extension_host.py` 增加
  "log 到达 logger"与"错误码不被类名替换"用例；路由测试同时断言旧字段与新字段。
- 委派建议：副手模型实现；主模型复核协议文档与路由投影。

#### W2-5 协议与版本细节

- 改动：宿主复用 SDK `encode_frame/read_frame` 或给 `readline` 加 `HEADER_LIMIT+1`；
  内部错误响应固定文本；插件 `version` 要求 SemVer；`PackageStore.list` 的 revision 是
  `version-fingerprint`，不能直接 `packaging.version.parse`，需先按最后一个 `-` 取版本前缀
  （或把记录改为结构化 `{version, revision}`），再按版本排序；`activate()` 前
  `resolve_descriptor` 预检；UI 入口父目录约束移入 SDK 描述符校验。
- 验收：`tests/core/test_extension_packages.py` 增加非 SemVer 与根目录 UI 入口用例；
  `tests/core/test_isolated_runtime.py` 增加恶意超长 header 用例。

### 阶段 3：数据路径（预计 6-8 人日）

#### W3-1 manifest 发布批处理

- 改动：`ImageImportService` 增加"延后发布"参数；`FolderSyncService._run_pipeline` 合并发布；
  `register_existing_path` 在扫描期间不触发 manifest；导入 journal 的每文件写入合并为
  "每批一次 + 阶段转换一次"，保留崩溃恢复语义（先写意图、后写结果）。
- 验收：`tests/application/test_folder_sync.py` 增加"扫描 N 文件只发布一次"的计数断言；
  `test_import_service.py` 的 journal 阶段用例全部保留。
- 风险：合并 journal 会削弱单文件恢复粒度；必须先证明阶段机仍能重放，不能只减少 I/O。

#### W3-2 读路径 N+1 与索引

- 改动：`favorite_ids(ids)` 批量查询或 JOIN；`get_collections()` 一次取全量后在内存建树；
  `count` 改为 `GROUP BY collection_id`；manifest 复用一次行集；补
  `meme_collections(collection_id)`、`collections(parent_id)`、`collections(name,parent_id)`、
  `memes(sort_order)` 索引；评估 `UNIQUE(filename, rel_path)` 与 `UNIQUE(name,parent_id)`。
- 验收：`EXPLAIN QUERY PLAN` 记录（需授权）+ 1 万条 fixture 的首屏/滚动基线；
  现有 `test_manifest_v4.py`、`test_folder_sync.py` 全部通过。
- 风险：唯一约束可能与旧库重复数据冲突；先加索引，再加唯一约束并在迁移中收敛重复。

#### W3-3 远端元数据单一路径

- 改动：扩展回调改走 `apply_remote_pull_metadata` 的目录唯一归属语义，或抽
  `apply_metadata(projection, *, move_files)`；`apply_remote_metadata` 标注为兼容/只做排序，
  不再追加成员；更新 `Container._extension_apply_metadata` 与 `sync.apply_remote_collections` 的调用。
- 归属语义：`apply_remote_pull_metadata` 只写 DB，`FolderRebuilder` 下一轮会按磁盘覆盖成员关系。
  因此扩展回调若声明目录变化，必须同时执行受控文件移动（与 pull 提交同一路径/lease），
  或明确只允许"不改变归属的排序/元数据"；不能让 DB 声称的归属与磁盘长期不一致。
  在 ADR 0003 中写清"扩展元数据是否允许移动文件"。
- 验收：`tests/services/test_extension_sync.py` 增加"扩展元数据不产生多对多"的断言；
  `test_pull_metadata_commit.py` 保持通过。

#### W3-4 路径与缓存细节

- 改动：`assets.locate_in` 增加进程内 `filename → path` 索引并在文件事件时失效；
  `is_safe_dir`/`is_safe_filename` 拒绝尾随点/空格与 Windows 保留名；
  `delete_all_local` 改为按 DB 登记相对路径受控递归删除；
  pull 暂存文件补 `fsync`；`_transcript` 加容量上限。
- 验收：`tests/core/test_assets.py` 增加 Windows 名称用例；
  `test_route_callbacks.py` 增加目录化删除用例。

#### W3-5 领域/端口与 sync 边界（决策型）

- P2-1/P2-2：删除 `core/ports/sqlite.py` 的反向依赖，或把 DTO 上移为纯数据类；
  `core/domain` 的未使用值对象二选一——让 Repository 返回领域对象，或删除空壳并写明
  "领域模型以 DB 行 + TypedDict 为真源"。选择写入 ADR，不能继续保留"文档 DDD、实现事务脚本"的中间态。
- P2-10：`services/sync/service.py` 的 push/pull/delete/cleanup 编排上移到 `app/sync/`，
  `services/sync` 只留差异规划、文件名/目录校验与 backend 适配；删除或隔离 `_pull_worker`，
  并加一条 `services` 不得导入 `app` 的架构测试（与现有 `test_package_boundaries.py` 同风格）。
- 验收：架构测试新增方向断言；`tests/services/test_extension_sync.py` 与 `test_sync.py` 全部通过。
- 风险：这是阶段 3 中唯一"结构性搬移"，建议在性能修复之后再单独提交，不与 W3-1/W3-2 混合。

### 阶段 4：前端（预计 8-10 人日）

#### W4-1 `createMemesStore`（依赖 W3-1 的接口稳定）

- 改动：把 `useMemes.ts:53-108` 的模块级状态搬入 `createMemesStore()`；`useMemes()` 每次返回独立 store；
  `dispose()` 后禁止复活（删除 `search()` 的 `disposed=false` 复位）；`providers` 或显式传参注入。
- 兼容：现有 39 条 `meme_cache.test.ts` 的 `vi.resetModules` 夹具改为"每个用例新建 store"，
  保留所有竞态断言；`MainWindow` 的 `state` 消费保持不变。
- 验收：新增"两个 store 互不影响"用例；全部 vitest 通过（需授权）。

#### W4-2 `MainWindow` 职责拆分

- 顺序（从最独立开始）：`useWindowDrag` → `useStartupFlow` → `useMemeActions`（右键动作表）→
  `useGridLayout`（测量/startMargin/回顶）→ `useGridMarquee` → `useDragSort` 接线。
- 约束：每个 composable 接收显式 ref/回调，不新增模块级单例；`gridInteraction` 纯函数保持不动；
  拆分为纯搬移，不改行为。
- 验收：`main_window_virtual.test.ts` 与新增组件测试全部通过；`MainWindow.vue` 目标 < 1,200 行
  （不是硬性门禁，但作为复核指标）。`tests/test_startup.py` 里对模板字符串与 tsconfig 排除项的
  静态断言必须同批更新，不能为了通过测试而删除断言。

#### W4-3 行模型与选择集

- 改动：`rows` 拆为 `rowRanges`（只依赖 total/cols）与 `rowKeys`（按槽位写入增量维护）；
  `selectAll` 改走后端只返回 id 的投影或分页累积；选择集用"基准 Set + 增量/排除集"表达。
- 验收：1 万条 fixture 下补页不重建全部行对象；新增 `rows` 计数用例。

#### W4-4 设置窗口类型与 Bridge 共用（依赖 D10）

- 改动：抽 `frontend/shared/bridge-core.ts`（方法表 + decode + 重载），主/设置窗口共用；
  `settings-vue/shared/bridge.ts` 用生成 DTO 声明返回类型（复用 `generated/bridge.ts`，
  不新增 settings 专用生成文件，避免触碰 `test_pywebview_bridge.py:188` 的"settings DTO 不存在"断言）；
  `types.ts` 改为 re-export generated；`tsconfig` 把 `main.ts`/`bridge.ts` 纳入根文件，
  `frontend/shared/**/*.ts` 显式 include。保留 `decodeBridgeResult`/`BridgeDecodeError` 符号，
  因为 `test_pywebview_bridge.py:405-411` 直接读取源码。
- 验收：`vue-tsc --noEmit` 通过（需授权）；新增"设置窗口方法名 ⊆ 契约"的静态测试（与 W0-3 合并）。

#### W4-5 可访问性

- 改动：排序增加 Alt+Arrow 或工具栏"前移/后移"按钮，复用 `buildDropOrder`/`reorder*`；
  网格改 `role="grid"`/`gridcell` + roving tabindex，或卡片非交互容器 + 内部按钮；
  分组树补 `role="tree"`/`group`；`#grid-wrap` 加 `scroll-padding-bottom`；
  实心主按钮改 `blue-11` 或深色文字；`grid-foot` 拆静态计数与错误 alert。
- 验收：键盘路径组件测试；不引入截图回归。

### 阶段 5：交付与演化（预计 6-8 人日）

#### W5-1 元数据与锁（依赖 D2/D3）

- 改动：`pyproject.toml` 增加 `[build-system]` 与 `[project]`（name/version dynamic/requires-python/
  dependencies/optional-dependencies/urls/license）；`setup.py` 保留为三行 `setup()` 兼容垫片，
  不直接删除（`tests/test_plugin_packaging.py:16-36` 会把 `setup.py` 复制到临时目录并用
  `setuptools.build_meta` 生成元数据，删除会导致该测试失去输入）；该测试的夹具必须同时复制
  `pyproject.toml`，否则 `[project]` 元数据不会进入构建。
  `requirements*.txt` 变为导出产物或删除；`environment.yml` 改为 `pip install -e .[dev]`；
  `uv.lock` 入库，删除空壳；`mise.toml` 增加 `uv` 工具与 `sync` 任务；
  `ohmymeme-plugin-sdk` 用 `[tool.uv.sources]` 本地路径。
- 安装冒烟：先构建 SDK wheel（`python -m build packages/plugin-sdk`），再
  `pip install --find-links dist ohmymeme-plugin-sdk`，最后 `pip install .`；
  仅用 `pip install --no-deps` 只能证明 wheel 可解包，不能证明依赖可解析，不能作为唯一证据。
  若 D2 选择不发布 SDK，README 必须给出同样的两步源码安装路径，并在 CI 验证。
- 触达断言：`tests/architecture/test_quality_gates.py:35-90` 会检查 pyproject 子串、
  requirements-dev pin 与 environment.yml 文案，必须同步更新；不要在 basedpyright `exclude` 前
  插入第二个 `exclude = [`。
- 验收：干净环境安装冒烟（需授权）；`uv lock --check`；`package-smoke --contract-only`。

#### W5-2 依赖下界与审计

- 改动：Pillow 下界抬到 13.x、cryptography 抬到 50.x（或经 OSV 复核的最近安全版本）；
  `pydantic` 改为 `>=2.11,<3` 并由锁固定；`pyinstaller` 移入 build extra；
  增加 `pip-audit`/`npm audit` 的只读检查（不自动升级）。
- 验收：依赖表与 OSV 查询记录；锁文件中的实际版本可追溯。

#### W5-3 CI 安全姿态

- 改动：`build.yml`/`nightly.yml` 顶层 `permissions: contents: read`，发布 job 单独 `contents: write`；
  所有 action 固定 40 位 SHA + 行尾版本注释；加 `concurrency` 与按 job `timeout-minutes`；
  增加 `.github/dependabot.yml`（github-actions weekly）。
- 验收：`tests/architecture/test_quality_gates.py` 扩展为三份 workflow 均检查 SHA/权限/并发；
  静态 YAML 审查。

#### W5-4 构建可复现与合规

- 改动：固定 InnoSetup 版本并校验安装包哈希；`.isl` 入库或锁 commit+sha256；
  构建依赖走锁；构建期从已安装 dist 生成 `THIRD-PARTY-NOTICES`（含 LGPL 文本与替换说明），
  打进安装包；`README` 说明 LGPL 组件的替换途径。
- 验收：`scripts/package_smoke.py` 增加 notices 文件断言；构建产物清单可追溯。

#### W5-5 测试工程与文档

- 改动：`[tool.pytest.ini_options]`（testpaths/addopts/markers）、`conftest.py`、
  `pytest-cov` 先报告后阈值；Playwright `forbidOnly/retries/trace` + WebKit project；
  Windows 单元 job；`HISTORY.md` 改 Keep a Changelog；`Makefile` 删除或转发 `mise`；
  `docs/adr/` 落地；`docs/project-structure.md` 更新。
- 验收：门禁定义与文档一致；覆盖率报告生成（需授权）。

## 7. 提交与复核节奏

每一步独立提交，提交信息使用 `fix|feat|docs|test|build|ci` 前缀，并在提交正文引用任务编号。

| 提交 | 内容 | 复核方式 |
| --- | --- | --- |
| C0 | W0-1 备份接线（或下线） | 主模型静态审查 + 独立 subagent 复核 API/契约 |
| C1 | W0-2 服务加固 | 主模型复核并发与响应头 + 定向测试（授权后） |
| C2 | W0-3 契约测试与 ADR | 独立 subagent 复核测试能否防住 P0 |
| C3 | W1-3 事务基础设施 | 主模型逐方法审查 + 故障注入测试（授权后） |
| C4 | W1-3 其余写方法迁移 | 主模型审查 + 全量应用测试（授权后） |
| C5 | W1-4/W1-5 关闭与错误 | 并发用例 + 静态审查 |
| C6 | W2-* 插件 | 插件单测 + 协议文档一致性 |
| C7 | W3-* 数据路径 | 性能基线 + 迁移/恢复用例 |
| C8 | W4-* 前端 | vitest + 组件测试 + 键盘用例 |
| C9 | W5-* 交付 | 安装/构建冒烟（授权后） |

每个提交完成后由未参与实现的 subagent 做一次"证据核对"：只检查代码/测试/文档是否支持提交声明，
不重跑全部测试；发现问题回到主模型修订，再提交一次修正。未满足验收不得标记完成。

## 8. 验收矩阵

| 任务 | 静态可证 | 需授权执行 | 完成判据 |
| --- | --- | --- | --- |
| W0-1 | 方法/枚举/装配/契约存在 | 备份往返、空库拒绝 | UI 7 方法全部可达，往返保留标签/收藏/分组 |
| W0-2 | server_class、CSP/缓存/原子写代码 | 并发路由、缩略图、TTL | 慢路由不阻塞静态资源，缩略图无坏图 |
| W0-3 | 调用名 ⊆ 方法表测试 | 契约测试 | P0 类静默失败被测试挡住 |
| W1-1 | token 校验分支 | 403/200 用例 | 缺失/错误 token 拒绝写操作 |
| W1-2 | CSP 头 | 浏览器加载与 Bridge 调用 | 文档与插件 iframe 均正常 |
| W1-3 | transaction 上下文/调用点 | 故障注入、并发 | 无悬挂事务，成员关系回滚 |
| W1-4 | 报告字段/关闭顺序 | 关闭竞态 | mutation 期间不关 DB，超时可重试 |
| W1-5 | 无静默 `return False` | 错误码用例 | 用户可区分 busy/conflict/io/sql |
| W2-* | 缓存/能力/日志/回收代码 | fake worker 用例 | 插件不永久 busy，日志可见，错误码稳定 |
| W3-* | 批处理/索引/单一路径 | 1 万条基线、迁移 | 扫描发布次数下降，查询计划命中索引 |
| W4-* | store/拆分/类型 | vitest、键盘 | 两 store 隔离，MainWindow 职责收敛 |
| W5-* | pyproject/lock/CI YAML | 安装/构建冒烟 | 干净环境可安装，产物可追溯 |

## 9. 风险登记

| 风险 | 概率 | 影响 | 缓解 |
| --- | --- | --- | --- |
| 备份接线复活旧全局 API | 中 | 高 | 只复用方法名与对话框形状，服务依赖全部从 Container 注入；不 import 旧 `webui.py` |
| `Config.DEFAULTS` 缺 `backup_dir` 导致目录不持久 | 高 | 中 | W0-1 第一步补默认值并加迁移/回读测试 |
| 事务改为 RLock + 延迟 commit 引入死锁 | 中 | 高 | 分两批迁移；先加基础设施与三个方法；用 TEMP TRIGGER + 并发用例验证 |
| 线程化服务器放大 SQLite 写冲突/缩略图竞态 | 中 | 中 | W0-2 同批加 LRU、锁/原子写；`busy_timeout` 统一到 5s |
| CSP 阻断 pywebview 注入 | 中 | 高 | D4 spike；用 nonce/hash 而非 `unsafe-inline`；未实测前不宣称通过 |
| token 被同用户进程读取 | 高 | 中 | 明确威胁模型，不宣称进程认证；ADR 记录边界 |
| 插件摘要缓存放行被篡改 payload | 低 | 高 | 缓存只用于 status；激活/启动做完整校验；安装根不可写假设写入文档 |
| 强制回收误杀长任务 | 中 | 中 | 动作声明 deadline/豁免；terminate→grace→kill；保留 transcript |
| manifest 批处理破坏恢复粒度 | 中 | 高 | 保留阶段机与"意图先落盘"；故障注入覆盖每个阶段 |
| 唯一约束与旧库重复数据冲突 | 中 | 中 | 先加索引；迁移中收敛重复；失败时 fail-closed 并保留现场 |
| 前端 store 拆分破坏既有竞态语义 | 中 | 高 | 逐函数搬移，不改算法；39 条缓存用例全部保留；新增双 store 用例 |
| 依赖锁与构建脚本/门禁冲突 | 高 | 中 | 单独提交；同步 `test_quality_gates.py`、`package_smoke.py`；保留旧 requirements 导出 |
| SDK 未发布导致 `pip install .` 仍失败 | 高 | 中 | D2 明确替代路径；CI 验证"先装 SDK 再 `--no-deps`"；发布另立任务 |
| 运行时/浏览器验收未授权 | 高 | 中 | 所有运行期结论标注"未验证"；`release_verified` 不变 |

## 10. 并行与里程碑

```text
阶段 0（串行，3-4d）
  W0-1 备份 ─┬─ W0-3 契约/ADR
  W0-2 服务 ─┘
      │
阶段 1（可与阶段 0 的 W0-2 并行）
  W1-1 token ─ W1-2 CSP
  W1-3 事务 ─ W1-4 关闭 ─ W1-5 错误 ─ W1-6 Bridge/SVG
      │
阶段 2（独立轨道，5-6d）      阶段 3（依赖 W1-3，6-8d）
  W2-1..W2-5                    W3-1..W3-5
      │                            │
阶段 4（独立轨道，8-10d） ────────┘
  W4-1..W4-5
      │
阶段 5（独立轨道，6-8d）
  W5-1..W5-5
```

里程碑：

- M0（阶段 0 完成）：备份可用/下线、三项加固与文档一致、契约测试挡住 P0 类回归。
- M1（阶段 1 完成）：本地 HTTP 有 token/CSP，事务与关闭契约有故障注入证据。
- M2（阶段 2/3 完成）：插件不再永久 busy，扫描/首屏性能有基线，索引命中。
- M3（阶段 4/5 完成）：前端边界收敛，依赖可复现，CI 姿态统一，ADR/变更日志落地。

## 11. 任务与评估发现映射

| 评估编号 | 任务 |
| --- | --- |
| P0-1 | W0-1、W0-3 |
| P1-1 | W1-1 |
| P1-2 | W1-2 |
| P1-3 | W0-2 |
| P1-4 | W1-3、W1-5 |
| P1-5 | W1-4 |
| P1-6 | W3-1、W3-2 |
| P1-7 | W2-1 |
| P1-8 | W2-2 |
| P1-9 | W2-3 |
| P1-10 | W2-4 |
| P1-11 | W5-1、W5-2 |
| P1-12 | W5-2 |
| P1-13 | W5-3、W5-4 |
| P1-14 | W4-1、W4-2、W4-3 |
| P2-1/P2-2 | W3-5 |
| P2-3/P2-4 | W3-2（唯一约束的最终取舍写入 ADR） |
| P2-5 | W3-3 |
| P2-6 | W0-2（busy_timeout 统一） |
| P2-7 | W3-4 |
| P2-8 | W1-5 |
| P2-9 | W3-4 |
| P2-10 | W3-5 |
| P2-11 | W1-6（与 W4-4 共用契约） |
| P2-12/P2-13 | W2-5 |
| P2-14 | W1-6 |
| P2-15 | W3-4 |
| P2-16 | W1-5 |
| P2-17 | W4-5 |
| P2-18 | W4-4 |

## 12. 完成定义

一个任务只有同时满足以下条件才算完成：

1. 代码、测试、文档三处一致，提交信息引用任务编号。
2. 静态验收项全部满足；需授权执行的项若未获授权，明确标注"未执行"，不得写"通过"。
3. 独立 subagent 复核未发现"声明超出证据"的问题。
4. `AGENTS.md`、`README.md`、`docs/project-structure.md` 的相关段落已同步，或明确记录不需要同步的理由。
5. 没有引入新的宿主专属分支、插件专属依赖或任意 Bridge 方法。

本计划不是发布批准。阶段 5 完成前，`release_verified` 仍为 `false`；真实冻结、安装、浏览器与设备验收
需要单独授权与证据。

## 13. 复核记录（2026-10-21）

计划初稿由独立 subagent 按"映射完整性、代码事实、顺序依赖、验收证据、项目约束、遗漏项"复核，
以下问题已回填到正文：

| 复核项 | 处理位置 |
| --- | --- |
| 与用户未提交的 `config.py`/`container.py` 冲突 | §3 前置条件；W0-1 第 3 步 |
| 阶段 4/5 会打破 `test_startup.py`、`test_pywebview_bridge.py`、`test_plugin_packaging.py` 等门禁 | §5.1 门禁联动清单；W4-2/W4-4/W5-1 |
| token 改动会使现有安全测试的合法 POST 变成 403 | W1-1 验收说明；§5.1 |
| 插件错误码改动会破坏路由测试与前端 `error` 读取 | W2-4 + D7；§5.1 |
| 删除 `setup.py` 会破坏元数据测试；`--no-deps` 不能证明可安装 | W5-1 保留垫片 + SDK wheel 两步安装冒烟 |
| 插件 deadline 需要改 SDK schema | W2-2 + `task.timeout_seconds` 兼容说明 |
| 远端元数据只写 DB 会被目录重建器覆盖 | W3-3 归属语义与 ADR 要求 |
| 后台恢复错误不是 facade 异常 | W0-1 第 6 步 |
| 事务深度必须线程本地；manifest 不能放进 DB 事务 | W1-3 第 1/3 步 |
| `version-fingerprint` 不能直接用 `packaging.version` 解析 | W2-5 |
| P2 映射缺项/重复、决策门不足 | §2.1、§11、D6-D10、W1-6、W3-5 |

复核结论：初稿"需修订"，修订后未再发现阻断性问题；实施阶段仍需逐提交复核，不能以本记录替代。

## 14. 实施记录

### 2026-10-28 W0-1 备份恢复接线

- 状态：已完成（静态与定向测试）；未做 GUI/WebView2 实测。
- 提交：`1ef77cc7`。
- 落地：`TaskKind.BACKUP_CREATE/BACKUP_RESTORE`（`library` 互斥组）、`Container.backups`、`Config.DEFAULTS.backup_dir`、7 个 `backup_*` Settings Bridge，契约只注册到 settings surface；worker 失败回传 `error_code`（`invalid_package`/`io_error`/`operation_failed`/`cancelled`）与通用文案，原始异常写日志；启动异常不再把状态留在 `running`。
- 测试：`tests/application/test_backup_service.py`（Container 往返保留标签/收藏/分组、非空库拒绝、备份目录重启回读、非法包错误码）、`tests/app/test_container.py`（装配与关闭）、`tests/contracts/test_pywebview_bridge.py`（settings 专属注册）、`tests/application/test_task_contract.py`（TaskKind 集合）。定向执行 41 passed。
- 复核后续修复（2026-10-28）：
  - `7f04e820`：`OperationContext.fail()` 让 worker 显式标记 FAILED，备份错误不再被 `OperationCoordinator` 记为 COMPLETED。
  - `49976c08`：`backup_pick_zip` 对话框失败在设置页给出提示，取消仍静默。
  - `2fa32389`：清理 `test_plugin_sdk2_bridge.py` 对已删除 `plugin_dispatch` 的引用，`tests/contracts` 恢复 72 passed。
- 仍未收口：未做 GUI/真实 WebView2 验收，`release_verified` 不变。

### W0-3 前端调用契约测试

- 状态：已完成（静态扫描测试通过）。
- 落地：`tests/contracts/test_pywebview_bridge.py` 的 `test_frontend_bridge_calls_are_declared_and_backed_by_contract`：两个窗口的字面量 `api('...')` 必须落在 `MAIN_METHODS`/`SETTINGS_METHODS`；动态调用文件集合固定为 5 个允许项；两套方法元组必须是各自契约的子集。
- 边界：动态方法名（`api(method)`、`api('delete_all_' + x)`）只能靠允许清单约束，不做运行时解析；新增动态调用必须显式登记。
