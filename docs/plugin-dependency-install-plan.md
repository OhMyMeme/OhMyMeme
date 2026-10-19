# 插件依赖安装期物化：规划

## Steps
- [x] D0：规则与描述符契约冻结
- [x] D1：依赖物化核心（锁、wheel 来源、哈希校验、目标目录）
- [x] D2：镜像源设置与并发择优（核心：dependency_index.py；宿主设置项与 UI 在 D5 接线）
- [x] D3：插件自带 wheel 路径（打包器 --dependencies 与 dependency_install.prepare_dependencies）
- [x] D4：自定义编译脚本路径（核心：dependency_build.py，未确认零进程；原生确认框在 D5 接线）
- [x] D5：安装流程、任务与前端接线（同步安装；取消任务化留待后续，见文末）
- [x] D6：文档同步与门禁核对（各插件依赖锁待有真实 wheelhouse 后补，不在本轮）

## 背景与目标

现状：ZIP 必须携带完整平台 payload，缺失即 `payload_build_required`，运行期与安装期均不联网取依赖。体积大，国内下载依赖不便，缺 wheel 的原生包（tgcrypto、gmssl 等）无处可补。

目标：插件 ZIP 可只带代码与依赖锁；安装时由宿主在插件私有目录物化依赖，来源优先级为 插件自带 wheel、镜像/PyPI 下载 wheel、插件自定义编译脚本。运行期路径不变：sidecar 仍以 `-I -S -u -B` 启动，只加载该插件已物化的 payload，缺失仍 fail-closed。

需修改 AGENTS.md 的“运行期不 pip”：改为“仅安装阶段、带哈希锁、不执行 setup.py 的 wheel 物化；运行期仍不 pip”。该改动须用户确认后随 D0 提交。

## 不变量

1. 宿主不出现任何具体包名、品牌或镜像之外的网络协议特判。
2. 所有进入 payload 的 wheel 必须与锁中 sha256 一致，并通过现有 WHEEL 标签、RECORD 路径归属校验（复用 `scripts/plugin_payload_build.py` 的逻辑，逻辑迁入核心库而非复制）。
3. 只接受 wheel，禁止 sdist、`--no-binary`、直接执行 `setup.py`。
4. 镜像不被信任，仅负责搬运；哈希不符即拒绝并换源重试。
5. 物化失败不留半成品：先写临时目录，完整校验后原子换入，沿用 PackageStore 的 revision 与 activate 语义。
6. 自定义编译脚本是用户机器上以用户权限执行的任意代码，必须经原生确认、受限启动、产物按哈希复核，且不可被官方默认流程隐式触发。
7. 取消、超时、进程树回收、lease/workspace 排空沿用现有隔离运行规则。

## D0 规则与描述符契约冻结

在 `plugin.json` schema 增加可选 `dependencies` 块（schema_version 仍为 2，新增字段向后兼容）：

- `lock`：包内锁文件相对路径，逐平台条目含 distribution、version、`wheel` 文件名、`sha256`、标签。
- `wheels`：包内自带 wheel 的目录或清单（可选），文件名须与锁一致。
- `build`：可选自定义构建声明，每个平台一个脚本入口、期望产物 wheel 文件名与 sha256、超时、是否需要编译器；缺 `build` 时不得安装时编译。
- 与既有 `payloads[]` 的关系：存在完整 `payloads[]` 时走旧路径不变；仅有 `dependencies` 时走安装期物化；两者都缺则维持 `payload_build_required`。

交付物：schema 与 SDK 描述符解析、`docs/plugin-worker-protocol.md` 与 SDK README 的字段说明、AGENTS.md 规则改写。委派：规划与 schema 由主模型完成，解析与测试由副手实现。

## D1 依赖物化核心

新增 `core/plugins/dependency_materializer.py`（放 core，不放 scripts），职责：

- 读取并校验锁；按当前平台标签选条目；对每条按来源顺序取 wheel：包内 `wheels/`、本地缓存、镜像下载。
- 下载使用标准库 `urllib` 到临时目录，限制体积与重定向，流式算 sha256，不符即删除；不依赖宿主 pip。
- 通过校验后解压到 `payloads/<tag>.tmp`，封存后原子重命名。宿主运行时无 `packaging`/pip，核心库用纯标准库实现 wheel 文件名/标签匹配、zip 成员安全检查和解压（仅 purelib/platlib，拒绝 scripts/headers/data）；`scripts/plugin_payload_build.py` 保留其构建期闭包验证，不合并为一份实现（偏离原稿“抽出”，以免无关重构）。锁由作者预展开传递依赖，宿主不做依赖闭包求解。
- 产出结构化结果与错误码：`wheel_missing`、`hash_mismatch`、`tag_mismatch`、`network_failed`、`build_required`。
- 全程可取消，返回可回收记录。

测试：用合成 wheel（测试内构造）覆盖哈希错、标签错、缺 wheel、取消、原子换入；不联网。

## D2 镜像源设置与择优

- 宿主通用设置 `dependency_index`：镜像列表（默认含官方 PyPI 与若干国内镜像）、用户自定义条目、超时、并发探测开关。
- 复用 `services/updates.py` 的镜像并发探测思路，抽一个通用小工具，只测可达与首包延迟，不下载大文件。
- 下载 URL 规则：锁里只存文件名与哈希，URL 由“镜像基址 + simple 页面解析”或“JSON API”得到；优先用 PyPI JSON 的 `urls` 字段匹配文件名，失败再回退 simple 页。
- 失败回退：当前镜像失败、哈希不符、404 都换下一个，最终回退官方源，并记录每个源的结果供 UI 展示。
- 不保存凭据；带认证的私有源不在本阶段范围。

测试：本地 HTTP 假服务（`http.server` 线程）模拟镜像成功、失败、篡改、慢响应。

## D3 插件自带 wheel

- 打包器 `scripts/plugin_extension_package.py` 新增模式：按锁收录 `wheels/<tag>/*.whl`，不再要求完整解包 payload；ZIP 体积由 wheel 决定。
- 安装期物化直接使用包内 wheel，优先于联网，哈希仍按锁校验。
- 原生包缺现成 wheel 时，推荐插件作者预编译并放入 `wheels/`；文档给出构建命令示例（作者侧，非宿主流程）。

## D4 自定义编译脚本

仅当锁条目无可用 wheel 且描述符 `dependencies.build` 声明了该平台入口时可用。流程：

1. 安装前宿主原生对话框（`dialog@1`）显示：插件名、将运行的脚本、需要的工具、风险说明；默认拒绝，需显式确认；来源为本地 ZIP 与官方发行同样需要确认。
2. 用 sidecar 的 Python 以 `-I -u -B` 启动脚本，参数仅有输出目录与锁条目 JSON；工作目录为临时工作区；环境变量白名单；设置超时。
3. 脚本输出必须是单个 wheel 文件；宿主复核文件名、sha256 与锁、WHEEL 标签，之后与 D1 相同路径入库。哈希不符一律拒绝。
4. 进程树 deadline 回收、取消、失败清理沿用 `isolated_runtime` 机制。
5. 日志落任务快照与日志文件，敏感环境不外泄。

明确不做：沙箱隔离、编译器自动安装、联网下载编译器。无编译器时给出明确错误码 `toolchain_missing`。

测试：合成脚本覆盖成功、超时、取消、产物哈希不符、产物多文件、拒绝确认。

## D5 安装流程、任务与前端接线

- `PackageStore` 安装流程新增“依赖就绪”阶段，状态进入 `can_use` 资格判断：`dependencies_pending`、`dependencies_installing`、`dependencies_failed`、`ready`。查询仍不联网、不启动 worker。
- 物化作为通用长任务，使用命名空间 task key 与资源组，进度对象含当前包、字节数、使用的镜像。
- `routes/extensions.py` 增加安装、重试、取消、查看结果的通用路由；前端 `ExtensionManager.vue` 显示依赖状态、镜像选择、重试按钮与编译确认。不得出现插件专属文案。
- 设置窗口加入“依赖镜像”通用设置项，沿用脏标记与保存协议。
- 升级/回滚：新 revision 物化失败时保留旧活动版本。

## D6 插件迁移、文档与门禁

- 为 6 个有第三方依赖的插件写依赖锁；其余 4 个仅依赖 SDK，无需 `dependencies`。
- tgcrypto、gmssl 若无目标平台 wheel：由插件作者决定预编译 wheel 或提供 build 脚本；缺失时按错误码明确失败。
- 更新 README、AGENTS.md、`docs/project-structure.md`、`docs/plugin-worker-protocol.md`、各插件 README 的依赖说明。
- CI 门禁：新增核心物化单元测试，不联网；插件独立 QA 仍按包执行。
- 报告仍为 `release_verified: false`；联网下载与真实编译属实物验收，R8 之外未获授权的不执行。

## 阶段依赖与分工

D0 → D1 →（D2 ∥ D3）→ D4 → D5 → D6。

- 主模型：D0 契约与安全规则、D4 的威胁模型与确认流程、每阶段复核。
- 副手模型（deepseek-flash）：D1、D2、D3 的实现与测试，D5 的路由与前端接线，D6 的文档与插件锁。
- 每阶段完成后做静态审查与相关单元测试，通过后 Git 提交；未满足完成条件不勾选。

## 风险与待决

- sidecar 是否自带 pip 无关，本方案不依赖 pip；若需兼容 pip 生态的 `requires-dist` 解析，传递依赖由锁预先展开。
- 锁由谁生成：建议提供开发期脚本从 `pip download --only-binary` 结果生成锁，作者提交锁文件。
- 国内镜像列表需维护，默认列表放配置，可被用户覆盖。
- Windows 上原生包常无编译环境，D4 的实际成功率低，文档应引导优先预编译。

## 实施偏离记录

- D1：宿主运行时无 packaging/pip，物化核心用纯标准库实现，未从 plugin_payload_build.py 抽取共享代码。
- D2：默认 aliyun 基址已含 /pypi，JSON 路径会先 404 再回退 simple，功能正确，仅多一次请求。
- D5：安装保持同步 HTTP 调用，未任务化；cancelled 参数已贯通核心，但前端尚无取消入口，需要后续用通用任务 key 与资源组接入。GitHub 安装路由未接 allow_build。
- D5：save_settings 桥接为 void，后端拒绝不会抛到前端，前端以回读配置判断是否生效。
- D6：文档与门禁核对已完成，但 6 个有第三方依赖的插件未生成实际依赖锁（缺真实 wheel 与哈希），插件迁移待有真实 wheelhouse 后补；未做真实联网下载与真实编译验收。
- R8 联调发现并修复 纯 Python wheel 在原生标签下被误拒，以及 .data/scripts 被一刀切拒绝。
