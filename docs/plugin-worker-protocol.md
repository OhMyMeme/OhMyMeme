# 插件 worker 协议（SDK3）

本文描述当前独立 SDK 的通用线路，不再把历史 SDK1 的 `hello/operation.start`、
`sync.*`、`lan.*`、来源 helper/昵称 callback 当作新接口。权威实现位于
`packages/plugin-sdk/src/ohmymeme_plugin_sdk/{bootstrap,rpc,worker,object_store}.py`；
公共字段/schema 子集、工厂和迁移见 [SDK README](../packages/plugin-sdk/README.md)。

这是源码协议说明，不是完整联调、真实设备、平台 payload、冻结安装或发布验收；
`release_verified: false`。具体能力以实际宿主协商结果为准。

## 执行与传输边界

- 宿主 `IsolatedRuntime/Supervisor` 按描述符使用 sidecar CPython 和完整平台 payload，
  或由该插件活动代次的 venv 解释器启动。两条路径都以 `-I -S -u -B` 启动。
  托管路径先保留协议管道，再加载 venv 的 `site-packages` 和 `.pth`。
  缺少所需运行时、环境或原生 launcher 时返回明确原因。
- 新 worker 入口在独立 SDK，不以 `python -m ohmymeme` 或冻结宿主 EXE 解释插件。
  模块边界拒绝宿主命名空间；原生依赖须完整落盘，不能把 wheel ZIP 加 sys.path 冒充安装。
  离线路径的 sys.path 由 runtime.json 固定为 stdlib、解释器目录、SDK 与当前 payload；embeddable
  布局的解释器目录（含 `_socket.pyd` 等原生标准库扩展）属 runtime 内部，一同进入模块
  来源允许根，`built-in`/`frozen` 模块放行，其下 `site-packages`/`Scripts` 不放行。
- stdio 承载 JSON-RPC 2.0，帧为 `Content-Length: <UTF-8字节数>\r\n\r\n<JSON>`。
  stdout 仅协议，stderr 为日志；单帧上限 16MiB。大文件通过 owner workspace，
  不把图库图片和整库配置塞入巨型 JSON/base64 RPC。
- 请求带 `id/method/params`，响应带 `id/result` 或 `id/error`，通知无 id。
  错误形状 `{code,message,data?}`；执行错误不得回显操作凭据。

## 初始化、动作与任务

宿主启动前已固定插件 ID、活动版本、payload 或环境代次与 generation；worker 收到
`runtime.initialize {plugin_id,generation,protocol_version:3,host:{host_api,features}}` 后重新读取包内 plugin.json，核对身份、
API/平台与入口，加载 `module:create_plugin` 并执行显式注册/冻结。
SDK3 使用完整 `runtime.payloads` 或 `runtime.environment`。托管环境的依赖由独立安装任务在候选代次中准备。
成功返回协议版本 `3`、plugin_id、generation 和声明动作列表。旧 SDK 条目不能作为 SDK3 执行，
升级前须备份并按离线迁移流程处理；不提供运行期别名。

| 方法 | params | 结果/作用 |
| --- | --- | --- |
| `runtime.initialize` | `{plugin_id,generation,protocol_version,host}` | 核验身份、宿主 API 范围与注册，保存能力快照 |
| `action.invoke` | `{task_id,action,arguments,workspace,settings,...}` | 同步执行已声明 handler；schema 校验后返回 JSON 结果 |
| `task.cancel` | `{task_id}` | 通知任务或服务 owner 的取消事件，不等于已排空 |
| `runtime.shutdown` | `{}` | 停止准入、通知取消并回复，随后主循环关闭真实资源 |

`action.invoke` 的配置来自本次宿主校验过的快照，工作区为临时 owner 根。
request 和 task 都有受控上下文；宿主 UI 对长 task 先返回 task_id，查询同一任务，
不把插件 handler 变成额外 StartThread 或固定来源 `start/get/cancel` Bridge。
描述符及当前执行器仅支持 single 普通动作策略。

插件通过 `ctx.host` / `ctx.supports(feature)` 查询快照，不推测宿主特性。
托管包可协商 `python.environment@1`。声明 `uses` 后，用现有 `callback.call`
提交安装、回滚或查询及取消所属安装任务。安装返回任务 ID，旧 worker 完成本次调用后才允许代次切换。
`ctx.command(id,arguments)` 需协商 `x-commands`，并由宿主验证命令、权限、目标和
`extension_dependencies` 的 `{id,version}` 版本范围。实验命令默认关闭；显式启用后重启才协商，
运行期关闭即时拒绝新调用。命令能力仍须以实际协商和宿主接线为准。
贡献使用 `point` 与 iframe `entry/assets_root`；`locales` 是显示文案，不授予权限。

### iframe 后台任务

动作可声明 `{"id":"listen","execution":"task","background":true}`。`background` 是可选布尔值，省略时默认为 `false`，仅可用于 `execution: "task"`。启用时要求 `task.cancellable: true`，并沿用已有的任务权限和资源声明。插件在用户操作启动控件后发送既有 `call` 消息，期间可以异步保存配置。该调用由宿主在任务准入前进行一次原生确认，已有 `interaction: "dialog"` 或 `"native_confirm"` 使用同一次确认流程。确认绑定本次请求、插件、动作及代次。宿主接管已准入的后台任务，即使面板在启动回执到达前关闭。关闭面板时仍请求取消该会话持有的私有任务。

SDK3 `init` 带有 `background_tasks` 和 `background_starting`。握手立即发送宿主已知快照，原生确认和启动回执可随后到达。`background_starting` 是启动未决的动作 ID 数组，例如 `["listen"]`。同一插件、动作及代次的未决启动期间，重复 `call` 返回 `background_start_pending`。`background_tasks` 示例为 `[{"task_id":"task-123","plugin_id":"example.listener","action_id":"listen","generation":4,"state":"running","cancellable":true,"cancel_requested":false}]`。两组数据仅限当前插件、代次和当前贡献声明可调用的后台动作，任务数组仅含宿主已知的非终态任务。快照省略动作参数、设置、进度、结果和错误内容。

快照变化时，宿主向匹配且已经握手的当前 iframe 发送完整替换消息，例如 `{"type":"background.tasks","sdk":3,"background_starting":[],"background_tasks":[]}`。启动成功时移除相应未决动作并登记任务，拒绝、关闭原生确认或请求失败时也移除未决动作。iframe 关闭不会释放仍在处理的启动，重开的 iframe 可继续显示等待。UI SDK 的 `client.onBackgroundTasks(listener)` 在握手及后续变化时传递这两组数据，并返回解除订阅函数。插件可按 `action_id` 更新启动控件，使用既有 `task.get`、`task.cancel` 及 `task_id` 查询或停止。停止回执中的 `cancel_requested` 表示已请求停止。宿主的「更多 → 扩展任务」也可以查看并停止已接管任务。

宿主以 `event.deliver` 通知 `{event_id,token,topic,...}`；handler 成功后 worker 发送
请求 `event.ack({event_id,token})`。缺 token、未知主题或处理异常不确认；重投再次执行 handler，
不提供恰好一次语义。

工厂返回独立实例，通过 `register(registrar)` 绑定 `handler(context,arguments)` 与
服务工厂。注册恰好覆盖声明，不能按来自 UI 的任意名称对实例/宿主做 getattr。
任务 key 是命名空间字符串，资源按公共效果协调，不为每个来源新增枚举。

## object-store v1 会话

服务由 descriptor.services 声明并经 `Registrar.open_service` 调用
`factory(context,arguments) -> instance`。服务 context 的 task_id 为 owner_task_id，
权限取该服务 uses，配置取只读 context.settings；工厂未返回前自行取得的资源若失败
须自行释放。正常网络连接放在后续 `connect()`，SDK 才能跟踪实例的完整生命周期。

| RPC | params | 结果 |
| --- | --- | --- |
| `service.open` | `{service,owner_task_id,workspace,settings,arguments}` | `{handle}`；service 为本包已声明 object-store v1 的 ID |
| `service.call` | `{handle,method,arguments}` | 原有限 JSON 值，不将 False 改为成功 |
| `service.close` | `{handle}` | `{ok:true}`，真实 instance.close 成功后才删除句柄 |

固定方法仅以下九种，close 只由 service.close 生命周期入口执行：

| method | arguments | 实例调用 |
| --- | --- | --- |
| connect / test_connection / clear_directory_cache | `{}` 或省略 | 各自零参数方法 |
| upload_file | `{path,key}` | `upload_file(Path,key)` |
| download_file | `{key,path}` | `download_file(key,Path)` |
| list_files / ensure_remote_dir | `{prefix}` | 各自接收远端 prefix |
| file_exists / delete_file | `{key}` | 各自接收远端 key |

`path` 必须为已绑定 workspace 内相对普通文件；上传源存在，下载可逐级创建受控
父目录，拒绝绝对路径、点段、符号链接/junction、盘符/ADS 和 Windows 设备名。
key/prefix 只表示远端对象，不作本地路径。宿主不能把持久 cache 根作为 workspace。
SDK 保留布尔/列表/控制 null，宿主按公共业务合同验证、过滤，不在 SDK 推断品牌。

同 owner 可开多连接但不能更换工作区；跨 owner 并发明确拒绝。服务不塞入普通动作
busy 表，同 owner 动作可共存；每连接的 call/close 持同一锁，不同连接可并行。
Host 的 ServiceOwner 持同一操作的 worker 租约及 workspace，多连接各持独立句柄，
关闭后才允许回收 staging；不把此协议扩展为任意 socket 或 LAN 专用 RPC。

## worker → 宿主 callback 与通知

`context.call(service,method,arguments,timeout=None)` 发送：

```json
{
  "method": "callback.call",
  "params": {
    "task_id": "host-owned-task-or-service-owner",
    "service": "library.import@1",
    "method": "import_batch",
    "arguments": {"items": [{"path": "output/image.webp", "original_name": "image"}]}
  }
}
```

HostServices 从当前 worker 通道/owner/generation 绑定身份，复核 scope、uses、取消
和资源 lease，不接受参数覆盖宿主身份。实际消费公共服务：

- `library.import@1/import_batch` → `{imported_ids,rejected}`，经宿主真实 sink/事务。
- `library.import@1/import_grouped_batch` 仅供声明 `uses: ["library.import@1"]`、拥有 `library.write` 权限的 task 使用。资源声明可选 `library.write` 或 `library.transaction`，长任务用后者，仅在提交时取得图库写门。worker 初始化的 `host.features` 须包含 `library.import@1/import_grouped_batch`，缺失时提示升级宿主，禁止退回扁平导入。
  - 请求为 `{collection_path,items,batch_token?,collection_token?}`。`collection_path` 必须是主组、子组两个合法目录段。`items` 为非空数组，每项 `{client_id,path,original_name,tags?,position?}`。`client_id` 为批内唯一的非空字符串，`path` 指向当前工作区内的普通文件，使用 POSIX 相对路径，`original_name` 仅含文件名。`tags` 为非空字符串组成的数组，`position` 为从零开始的非负有符号 64 位整数。参数或路径非法时拒绝整批。
  - 响应为 `{collection_path,batch_token,collection_token,results}`，返回实际两级名称和字符串令牌。每项结果 `{client_id,status,meme_id?,reason?}`，`imported` 新增原图和成员，`linked` 复用原图新增成员，`already_member` 表示已有成员，`rejected` 表示拒绝并附原因。
  - 首批省略令牌。同一主组下新建子组只传 `batch_token`，续写或重试同一子组须同时传两个令牌。全拒绝时保留传入的令牌，未创建的层级返回空串，下次省略空串。宿主按插件、包修订、主组和子组身份验证签名，同一宿主实例内可跨任务使用。改名后按身份返回新名称。分组删除、父子关系变化、签名无效或宿主重启后调用失败，不能自动丢弃令牌按名重建。
- `library@1/snapshot,export_file,apply_metadata,describe` → 有限图库/manifest 投影、
  workspace 导出或短元数据事务；describe 按真实 ID 返回资产信息，不猜内容变换后的哈希。
- `host_api 3.1.0` 在 `host.features` 按 `uses`、图库权限和实际绑定公布以下三个方法。调用时服务名仍为 `library@1`，方法名为斜线后的部分。未知参数或类型错误返回 `invalid_service_arguments`，未绑定返回 `service_unavailable:library@1`。
  - `library@1/query` 需要 `library.read`。按 ID 升序返回 `{items,has_more,next_after_id}`。默认从 `after_id=0` 开始，每次 `limit=50`，允许 1 至 200。末页游标为 `null`。传 `ids` 时对最多 200 个正整数去重，忽略分页，空数组返回空结果。可按 `missing_description`、`untagged` 两个布尔值过滤，默认均为 `false`。`collection_id` 可为空或正整数，`exclude_collection_ids` 最多 200 个正整数，两者均包含子孙分组。隐藏载体不返回。每项只有 `id,filename,file_hash,name,description,tags,collection_ids,width,height,file_size,mime_type,is_animated,updated_at`，不含存储路径。
  - `library@1/export_preview` 需要 `library.read`。必填正整数 `meme_id`。`max_edge` 为 64 至 1024，默认 768。`format` 为 `jpeg`（默认白底）、`png` 或 `webp`。`animated_grid` 默认 `true`，动图最多拼接四帧，关闭时仅取首帧。拒绝隐藏、缺失或超过 64 MiB 的原图。返回 `{path,size,sha256,mime_type,width,height,frame_count,grid}`，路径相对本次工作区，帧数为原图帧数。
  - `library@1/patch_metadata` 需要 `library.write`。task 另须声明 `library.transaction` 或 `library.write` 资源。`items` 每批 1 至 100 项，每项必填 `meme_id`、`expected_file_hash`。`description` 最多 4000 字符，`name` 最多 255 字符，省略或 `null` 保持原值。`description_mode` 和 `name_mode` 默认 `if_empty`，可用 `replace` 覆盖。空名称忽略，空串替换描述会删除描述。描述还可用 `append` 换行追加未包含的文本。先按 `remove_tags` 删除再按 `add_tags` 添加，忽略大小写，每个数组至多 64 个标签，去空白后每个 1 至 64 字符。名称、描述和标签拒绝空字符。返回 `{results:[{meme_id,status,reason?}]}`，状态为 `missing`、`conflict`、`unchanged`、`updated` 或 `rejected`。合并超限以 `description_too_long` 或 `too_many_tags` 拒绝该项全部修改。每批一个短事务，仅改名重建清单，有更新才通知图库刷新。
  - 上述三个图库方法的 ID 为正整数，游标为非负整数，均小于 `2**63`。名称拒绝 U+0000 至 U+001F、U+007F 和未配对代理码位，非法时写前拒绝整批。改名发布清单保留空手工分组，发布失败回滚本批数据库修改。
- `main.context_menu` 自 3.1 起为稳定动作扩展点。`when` 中的 `view`（`all/uncategorized/collection/recent/favorites`）、`has_selection`、`selection_count_gt`、`search_active`、`plugin_enabled` 须同时满足。搜索包括关键词或标签。右键已选图片时 `meme_ids` 为全组选图，否则只含该图片。对象参数仅可要求 `meme_ids`、`collection_id`。前者须接受数组，声明 `items` 时须允许 `integer` 或 `number`。未声明 `meme_ids` 时须允许附加属性，附加属性子模式同样须接受整数数组。后者只在声明时传入，普通分组为正 ID，收藏、最近、未分类分别为 -2、-3、-4，全部视图仅在允许 `null` 时传入。必填分组不允许空值时，全部视图隐藏该动作。
- `main.search_provider` 自 3.2 起为稳定动作扩展点（search-provider v1）。贡献引用 `execution: "task"`、`task.cancellable: true`、`interaction: "none"` 的动作，`background` 缺省或为 `false`。目录只投影可用贡献，包含 `renderer: "search_provider"`、`execution: "task"` 和已声明的 `action`。调用使用现有 `/api/extensions/<plugin_id>/invoke`，携带当前 `expected_generation`；按返回的 task ID 查询 `/api/extensions/tasks/<task_id>`，请求取消使用其 `/cancel` 子路径。worker 仍使用 `action.invoke`、`task.cancel`。
  - 输入固定为 `{version:1,query:string,image_id:integer,limit:integer}`。文本搜索要求至少一个非空白字符且 `image_id` 为 `0`。图搜时 `query` 必须为 `""`，且 `image_id` 为正整数。文本长度至多 500 字符，`limit` 为 1 至 100。请求及命中的图库 ID 最大为 `2^53 - 1`，确保页面能精确识别。
  - 结果固定为 `{version:1,hits:[{id:integer,score:number}],error_code:string}`，`id` 为正整数，分数为有限数，命中数量不得超过请求 `limit`。数组顺序为提供方排名，成功时 `error_code` 为 `""`。任务级失败和取消遵循已有终态语义。
  - 描述符的输入、结果及命中对象 schema 须声明对应字段类型、全部必填且不允许附加字段。宿主准入和 SDK worker 均执行固定输入协议校验，worker 返回及宿主接收时均校验固定结果协议及动作 schema。
  - 主窗口将命中 ID 以 `{ids:[...]}` 提交至宿主 `POST /api/extensions/search-results`，上限 100 个。宿主过滤已删除和隐藏项，按首次出现顺序去重，在成功信封的 `data` 中返回 `{ok:true,items:[{id,name,filename}]}`。这些字段用于展示和复制，不回传给插件。
- `config@1/read,patch`、`storage@1/get,put,delete`、`resource@1/resolve` → 自身命名空间/
  声明资源；secret 修改显式 set/clear/keep，不输出完整 Config 或插件持久路径。
- `dialog@1/pick_path,confirm` → 宿主原生交互；审批策略归消费插件，不提供专属确认回执 API。
- `settings.transfer@1/export,apply` → 受控基础/插件映射投影，密钥须当前作用域原生授权；
  不接受插件提供 approved，不保证跨多个配置文件全局原子。

| 通知 | params | 说明 |
| --- | --- | --- |
| `progress` | `{task_id,value}` | value 为插件自有 JSON 进度对象，宿主放入 task.progress |
| `log` | `{task_id,level,message}` | 有限级别日志，不写入瞬时密钥 |

`log` 是 worker 发出的协议通知；宿主日志消费、通知和剪贴板能力以各自实现及协商为准，
此处不将其视为已完成的宿主服务。

## 路径授权

持久路径通过 `dialog@1.pick_path({kind,mode,setting})` 选择并绑定声明了
`x-path-grant` 的设置字段；单次导出使用 `{kind,mode,lifetime:"operation"}`。
仅 `kind: "save"`、`mode: "write"` 可附 `save_filename` 作为原生对话框建议文件名，须为不超过 255 字符的安全单段名称。最终授权路径以用户在对话框中的选择为准。
返回 `{"grants":[{"grant_id":"…","display_path":"…"}]}`，取消时数组为空；不接受旧 `paths`。
设置只保存 grant 引用，显示路径仅供展示。使用前以 `ctx.resolve_path(grant_id, mode)` 调用
`resource@1.path.resolve({grant_id,mode})`，宿主返回 `{path}` 并校验身份、作用域及授权。
动作须声明 `resource@1`；选择动作还须声明 `dialog@1` 与 dialog interaction。

旧绝对路径不是授权：先备份旧配置和路径信息，由用户重新选择；`migration_required` 不会
自动签发 grant。撤权只约束后续 resolve，不能收回已返回的路径或中断已有文件句柄。
插件仍以用户 OS 权限运行，此机制不是 OS 沙箱。

瞬时密码仅为动作 x-secret 参数，不持久化；后端持久密钥按插件 settings schema 加密，
每次执行只取得本次所需快照。旧字段与旧服务选择迁移仅来自插件数据声明，不在 Host
解释旧品牌名。配置分享默认无密钥，明确授权与空字段语义不能靠 truthy 判断绕过。

## 排空与失败

1. 宿主先登记 worker 进程树/临时根，再执行可阻塞调用；活动版本变更先停止准入。
2. `task.cancel` 立即通知全部所属 contexts，清理池等待工厂/网络调用真正返回后 close。
   返回 cancelled 不代表 worker.drained；每个连接不能与关闭同时使用。
3. 工厂或实例执行失败取消该 owner 其他会话；协议/schema/路径准入失败未调用插件方法，
   不冒充业务成功。close 失败保留实例/handle，明确错误后可重试。
4. runtime.shutdown 先回 RPC，宿主收到应答后关闭子进程 stdin 发送 EOF，解除读线程阻塞。
   主循环清理会话，等待动作、工厂、callback 和资源退出；
   EOF/通道异常同样触发收尾。阻塞或永久 close 失败不能谎报退出，宿主 deadline 整树回收。
5. DB/文件持久提交仍在宿主。取消保留已提交批次，不伪装成整体回滚；manifest/journal
   错误按实际恢复规则报告，不用 worker 退出代替存储一致性证明。

worker 提供崩溃/资源隔离，不是恶意 Python 沙箱；插件仍有用户 OS 权限。不得恢复
nickname/helper/ADB/LAN 专用 callback，亦不开放任意 execute、动态 Bridge 或 SQL。
完整公开接口及错误码以 SDK 当前实现/单元为准。Windows x64 本地握手与退出验证见[收尾计划 §26](architecture-redesign-2026-11.md#26-合并前收尾计划2026-12-12)。
