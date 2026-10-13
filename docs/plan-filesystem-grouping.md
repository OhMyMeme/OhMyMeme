# 目录即分组（文件系统作为分组真源）规划

状态：S1–S4 已实施（2026-10-13）。实施前置条件：本计划中的两个能力损失已获用户接受。

S1–S4 已落地，`README.md`、`AGENTS.md`、`docs/project-structure.md` 的分组与同步描述已同步为「目录即分组」模型（S5 文档同步）。

## 实施记录（2026-10-13）

- S1（`rel_path` 与统一解析入口）：`memes.rel_path` 迁移、`is_safe_dir`/`AssetPaths.resolve/locate`、21 处扁平拼接改走解析、`scan_cache` 写相对目录；提交 `7f8fef01`。
- S2a（实时监控抽象）：`FsWatcherPort` + watchdog 适配器（`requirements.txt`、PyInstaller/Nuitka 收集、package-smoke 禁令收窄）；提交 `e0a872c8`。
- S2b（重建器）：`collections.derived` 列、`FolderRebuilder`（多层目录镜像、成员以磁盘为准、空派生分组豁免、目录消失清幽灵成员、`rel_path` 自愈）；提交 `0058b03d`；顺带修复 `MemeDB._migrate` 缺失导致的备份恢复崩溃（`e3c5356a`）。
- S2c1（移动语义）：`folder_moves`（移动/唯一命名/回滚/收敛）、`LibraryService` 全部应用内分组操作改为文件移动（加入/创建/改名/删除/移出），名称校验（合法单段且≠`thumbnails`）；提交 `7f7e7194`。
- S2c2（接线）：`FolderWatch` 去抖/串行/兜底协调器，`WebUI.start/stop` 生命周期接线，`rescan_cache` 触发「扫描→收敛→重建」并按需刷新 UI；提交 `78a91ced`。
- S3（manifest v4 与 pull 落盘）：`ManifestMeme.dir`（根 `""`）、`ManifestProjection.to_data()` 升到 `version: 4`、`parse_data` 兼容读 2/3/4（缺 `dir` 视为根），非法 `dir` 拒绝（`unsafe_dir`）；`build()` 每个表情带 `dir`，同 `filename` 只声明一次（最深 `rel_path`、并列取最小 id）；pull journal 条目补 `dir`（version 1 加法扩展）、目标 = `resolve(filename, dir)` 且替换前 `mkdir(parents=True)`，非法 `dir` 跳过并计数（结果新增 `skipped` 键），v2/v3 远端无 `dir` 时由 collections 树按最深分组推导；`_apply_remote_collections` 并集建嵌套组且同一文件名只归最深分组；提交 `700be1e9`。
- S4（备份、迁移与 LAN）：备份改为 `files/<rel_path>/<filename>`（POSIX），同名守卫改相对路径去重，恢复逐段校验（`is_safe_dir`+`is_safe_filename`）并按相对路径落盘，旧扁平包（`files/x.png`）继续按根恢复；LAN `push_file` 固定落根目录（`_safe_fname` 仍只接受 basename）；存储迁移沿用 `core/recovery.py` 的 `StorageRecovery`（marker `.ohmymeme-storage-recovery.json`，清单按相对路径天然保留目录结构）；提交 `23ebad90`。
- 行为说明：应用自身移动文件同样会触发监听，重建幂等（预期，无抑制逻辑）；watcher 不可用时按 60s 低频兜底重扫；磁盘目录改名在重建器中表现为「新目录建新组、旧组清空保留」，组身份跟随（按需重命名检测）留待后续。

## 后续增强 / 已知取舍

1. **磁盘目录改名的组身份跟随**：在资源管理器中直接改名目录时，重建器按 `name + parent` 对齐，表现为「新目录建新组、旧组清空保留」（旧组不删除、成员清空）。跨名称的重命名检测（把旧组身份迁移到新目录、保留分组 id 与收藏/排序）为后续增强；应用内改名已通过目录改名 + `rel_path` 前缀批量更新实现双向同步。
2. **pull 落盘后 `rel_path` 由重建器自愈**：pull 把新文件按 `dir` 落盘，写入 DB 的 `rel_path` 依赖随后的重建器对齐（启动/手动重扫或监控触发）；落盘与 DB 归属在同一次重扫内收敛，属已知行为。
3. **存储迁移不保留空目录**：`StorageRecovery` 只收集文件，迁移后空目录丢失，空派生分组可能在迁移后重建前消失（重建器会保留分组、清空成员），属已知限制。
4. **v4 旧客户端不兼容**：旧客户端 `parse_data` 对 `version: 4` 报 `unsupported_version`，同步报「远端 manifest 解析失败」。按决策暂不发版，直接写 v4、不做过渡版本。
5. **`core/manifest_format.py` 副本仅标注废弃未删除**：活动实现为 `app/manifest_service.py`；副本保留同步维护，docstring 标注废弃，待后续清理。

## 目标

把「分组」的表达从纯数据库关系改为本地文件系统目录树：`cache_dir` 下的子目录即分组，文件的所在目录即它的归属分组；应用内加入/移出分组时物理移动文件，目录与数据库始终一致；目录结构随同步分发到其他设备。

## 已确认决策

| 决策点 | 结论 |
| --- | --- |
| 真源目录 | `cache_dir` 自身，不新增外部监听根 |
| 应用内加入分组 | 物理移动文件（`os.replace`），目录与 DB 同步 |
| 分组是否参与多机同步 | 参与；manifest 每条目携带目录字段，pull 时按目录落盘 |
| 远端布局 | 保持扁平 `{root}/memes/`，不改为远端目录树（改为目录树需重写 push/pull/`_fetch_remote_memes`/孤儿清理） |
| 虚拟分组 -2/-3/-4 | 不落盘，不受影响；「未分类」语义对齐根目录 |
| 目录层级 | clamp 3 层，超出部分拍平到第 3 层 |

### 必须接受的能力损失

1. **同图多分组取消**：一个文件只能位于一个目录。多对多必须退出数据模型（或退化）——除非引入硬链接/符号链接，本计划明确不做。
2. **组内手动排序取消**：目录本身没有顺序。保留 `sort_order` 只对根目录与虚拟分组有意义；目录内顺序退化为按名称自然排序（`_name_sort_key` 已有实现）。用 `001_` 前缀改名换顺序会破坏 hash 文件名与内容去重，不做。

## 现状与阻碍（证据）

1. **扁平拼接遍布全链路**（21 处 `cache_dir / <name>`）：`app/backup.py:147`、`services/lan/commands.py:41`、`app/pull_commit_service.py:150/156/162/163/262`、`core/manifest.py:73`、`core/imports.py:161/275/444/564`、`services/sync/service.py:421/592/598/825/1136/1298`、`presentation/desktop/media.py:21`、`core/adapters/filesystem/atomic_repository.py:87/110`。
2. **查找侧已经递归**，所以目录化不会导致图片读不到，但也不精确：`services/lan/commands.py:38`、`presentation/desktop/window_manager.py:781/1792`、`presentation/desktop/media.py:29`、`core/adapters/filesystem/atomic_repository.py:90`（`rglob`）、`window_manager.py:2259` 的 `scan_cache`（`os.walk`）。数据库只记 basename，同名文件会互相顶掉。
3. **manifest 结构**：`app/manifest_service.py`（活动实现，`core/manifest_format.py` 是内容重复且当前无导入方的副本，改动时勿漏）中 `ManifestMeme` 字段为 `filename/name/sha256/file_size/mtime/sort_order`，`collections` 用文件名关联成员；`parse_data` 目前只接受 `version in (2, 3)`，v2 缺 `sort_order` 时按数组下标兜底——新增可选字段天然向后兼容。
4. **成员关系按文件名应用**：`services/sync/planning.py:80` 的 `_apply_remote_collections` 对每个 `filename` 调 `get_by_filename` + `add_to_collection`，同一文件名出现在两个分组会被写成多对多，与「目录唯一」直接冲突，必须定冲突规则。
5. **空分组会被删除**：`core/manifest.py:95` 在写盘后删除 `empty_ids`。目录派生分组一旦被当作空分组删除，用户目录就会消失，必须打标豁免。
6. **备份是扁平的且带同名守卫**：`app/backup.py:45` 用 `rglob` 收集、`:52` 在 `len({path.name}) != len(files)` 时抛 `缓存存在同名文件，无法生成完整备份`，`:78` 写 `files/<basename>`，`:147` 恢复时按 basename 落盘。目录化后该守卫必然触发。
7. **路径安全收敛在单点**：`core/assets.py:7` 的 `is_safe_filename` 被 manifest 解析、导入、pull、LAN、Bottle 路由共同引用，是新增 `is_safe_dir` 的天然位置。
8. **存储迁移与恢复**：`presentation/desktop/window_manager.py:1235` 的 `apply_storage_dir` 逐文件 `O_EXCL` 复制并以 `data_dir/storage_migration.json` 记录进度，目录结构不保留；`app/backup.py` 恢复走 `data_dir/backup_restore_tmp` staging 后按 basename 写回。

## 数据模型

- `memes` 新增 `rel_path TEXT NOT NULL DEFAULT ''`：相对 `cache_dir` 的 POSIX 风格目录串，空串表示根目录（即「未分类」）。旧库经 `core/adapters/sqlite/schema.py` 的 `MIGRATIONS` 追加迁移，并同步 `core/database.py` 的 `_RESTORE_REQUIRED_COLUMNS`（否则备份恢复会以「必需列缺失」拒绝合法库）。
- `collections` 新增 `derived INTEGER DEFAULT 0`：`1` 表示目录派生分组。用途有二：豁免 `build_manifest()` 的空分组删除；区分「改目录名」与「改分组名」的优先级。同样进入 `MIGRATIONS` 与 `_RESTORE_REQUIRED_COLUMNS`。
- 唯一性约束：`(rel_path, filename)` 语义唯一；`rel_path = ''` 时退化为现有 `filename` 唯一。不新增 SQL 唯一索引（旧库可能已有重复 basename，迁移期先按「保留首条、其余追加 hash 后缀重命名」收敛，再评估是否加索引）。
- 目录段与分组名一一对应，按 `collections.name + parent_id` 对齐既有分组，不做模糊匹配。

## 里程碑

### S1 数据层：`rel_path` 与统一解析入口

- 加列与迁移；`scan_cache`（`window_manager.py:2259`）在注册时写入相对目录；`register_existing_path` 路径信息随之进入导入服务。
- 引入单一解析入口（建议 `AssetPaths.resolve(filename, rel_path)`，内部仍用 `is_safe_filename` 校验 basename、新增 `is_safe_dir` 校验目录段），替换上述 21 处拼接。渲染侧保持「先直连、失败再递归」的现行为作为兜底，但以 `rel_path` 为准。
- `_safe_serve_filename`、`_safe_fname`、`_safe_remote_fname` 一律继续只接受 basename；目录信息只从数据库来，不从 URL 或请求参数来。
- 测试：旧库迁移幂等、相对路径解析、`_RESTORE_REQUIRED_COLUMNS` 一致。

### S2 重建器与移动语义

- 重建器：聚合 `rel_path` 得到目录树 → 按 `name + parent_id` 对齐既有分组（缺则建，`derived=1`）→ 覆盖式同步 `meme_collections`（目录为空不删分组、不删目录；`derived=0` 的手工分组不受覆盖影响，成员以目录为准）。
- `build_manifest()` 跳过 `derived=1` 的空分组，保留现有「删除空的手工分组」行为。
- 应用内「加入分组」改为移动文件：`os.replace`（同盘 rename），目标已存在同名文件时用 hash 前缀改名并同步列；失败按原位置回滚并向用户报错。移入「未分类」等于移回根本目录。
- 旧多对多成员迁移：一次性收敛为「按目录归属」，不保留额外成员关系；迁移写日志并按用户可见方式提示。收敛规则待定（见未决问题 1）。
- 触发方式：经抽象端口 `core/ports/fs_watch.py` 使用 `watchdog` 做实时监听（适配器 `integrations/platform/fs_watch.py`，递归、粗粒度事件：有变化至少回调一次，可能重复/合并/丢失）；消费侧去抖后跑重建器，后端不可用或事件溢出时退回低频重扫兜底；文件被占用或移动中则跳过并记账，下轮重试。

### S3 manifest v4 与 pull 落盘

- `ManifestMeme` 新增 `dir` 字段（POSIX 相对路径，根目录为 `""` 或缺省），`ManifestProjection.to_data()` 升到 `version: 4`；`parse_data` 接受 `2/3/4`，缺 `dir` 一律视为根目录。`core/manifest_format.py` 的重复副本同步修改或显式标注为废弃。
- `build_manifest()` 写入 `dir`；目录派生分组随 collections 一起进入 manifest。
- pull 落盘：`app/pull_commit_service.py` 的 stage 与 target 路径拼上 `dir`，落盘前 `mkdir(parents=True, exist_ok=True)`，journal（当前 `version: 1`）条目补记 `dir` 以支持中断回滚。
- 冲突规则：同一文件名在多个分组出现时，pull 只落最深路径，其余成员关系丢弃；push 侧按 `rel_path` 去重，保证同一文件只声明一次，避免每次 pull 在两处之间弹跳。
- 路径安全：`dir` 走 `is_safe_dir`，拒绝 `..`、绝对路径、盘符、反斜杠、超过 3 层与超长段；远端 manifest 中的 `dir` 在 `_fetch_remote_memes` 过滤、落盘前二次校验，与现有 `filename` 双检模式一致。
- 向后兼容代价：写出 v4 后，旧客户端 `parse_data` 会以 `unsupported_version` 拒绝整份 manifest，同步报「远端 manifest 解析失败」。发布节奏需配合（见未决问题 2）。

### S4 备份、迁移与 LAN

- 备份改为 `files/<rel_path>/<filename>`，同名守卫从「basename 去重」改为「相对路径去重」；恢复时按相对路径写回子目录并逐个校验路径安全（沿用 staging + 文件数核对）。
- `apply_storage_dir` 的复制阶段保留目录结构，`storage_migration.json` 清单条目补记 `rel_path`。
- LAN `push_file` 固定落根目录（`_safe_fname` 不放开子路径）：手机端不该决定目录归属，落根后由用户在本机归类。
- 缩略图保持 `data_dir/thumbnails` 扁平，不随分组目录化（缩略图按内容寻址、与分组无关）。

## 测试与验收

- 单测（`tests/test_core.py` 等）：`rel_path` 迁移与校验、重建器幂等（连跑两次不产生变更）、移动语义成功/同名/失败回滚、`build_manifest()` 不删目录派生空分组、manifest v3↔v4 互读（v3 缺 `dir` 视作根）、pull 目录落盘与冲突规则、备份往返保留目录结构。
- 契约：`tests/test_startup.py` 若涉分组渲染路径需同步断言。
- 工作区约定：实施阶段只做静态复核，不运行构建与测试，交由 CI 兜底；手工验收在交付前一次性覆盖导入、归类、重扫、同步、备份往返。

## 风险与回滚

- 最高风险：多机并行改动目录导致 pull 覆盖本地结构、文件被搬家。缓解：dir 变化才移动、journal 记录、失败回滚、push 侧去重。
- 次风险：v4 manifest 使旧客户端同步直接失败；需要按发布节奏安排，必要时先发布一版「能读 v4」的客户端再接目录化。
- 第三风险：Explorer 中的手工操作与数据库产生竞态（占用、移动中、权限）；重建器全程容错跳过并记账，宁可下轮重试也不做破坏性删除。
- 回滚：S1/S2 独立可保留（新增列不影响旧逻辑）；S3 通过版本号回退，S4 与 S1-S3 解耦，可单独 revert。

## 决策记录（2026-10-13）

1. 旧多对多成员一次性收敛：按「最早加入的分组」归属，其余成员关系丢弃，迁移日志留痕，不弹窗。
2. manifest v4 发布策略：暂不发版，实现直接写 v4、不做过渡版本；推送按「跳过 GitHub CI」处理（不以 CI 作为本阶段门禁）。
3. 改名语义：双向同步——目录改名等同分组改名；手工分组改名也重命名目录并移动文件，失败回滚并报错（不再采用「手工改名不触发目录改名」的建议）。
4. 深层目录：允许多层目录，不做 3 层拍平；`is_safe_dir` 按此放宽深度上限（仍限制段长、总长与非法字符）。既有「分组最多 3 层」上限与多层目录的映射在 S2 实施时定：默认 derived 分组按目录深度镜像，必要时解除 derived 分组深度上限。
5. 文件系统监控：引入 `watchdog`（Apache-2.0）做实时监听，经 `FsWatcherPort` 抽象层接入（`core/ports/fs_watch.py` + `integrations/platform/fs_watch.py`），便于后续替换；`requirements.txt` 与 PyInstaller/Nuitka 收集已更新；其许可证/NOTICE 证据并入待办的 Todo14 范围重界定。
