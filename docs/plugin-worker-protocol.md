# 插件 worker 协议（SDK2）

本文描述当前独立 SDK 的通用线路，不再把历史 SDK1 的 `hello/operation.start`、
`sync.*`、`lan.*`、来源 helper/昵称 callback 当作新接口。权威实现位于
`packages/plugin-sdk/src/ohmymeme_plugin_sdk/{bootstrap,rpc,worker,object_store}.py`；
公共字段/schema 子集、工厂和迁移见 [SDK README](../packages/plugin-sdk/README.md)。

这是 2026-10-18 源码协议说明，不是整轮或发布验收：旧宿主接线已删除，发布证据待输入，
R3 生产源码 worker 的 TDF$/TDEF 两图假数据原型不等于真实账号或冻结运行。
R8 freeze/install/browser/device 未授权、不执行，launcher 源码未编译，报告仍
`release_verified: false`。

## 执行与传输边界

- 宿主 `IsolatedRuntime/RuntimeSupervisor` 只使用显式 sidecar CPython、stdlib/SDK 和
  当前插件平台 payload。解释器以 `-I -S -u -B` 等隔离参数启动，缺运行时/原生
  launcher（目标环境要求时）/匹配 payload 明确失败，不能回退宿主 EXE、venv/site-packages 或邻插件。
- 新 worker 入口在独立 SDK，不以 `python -m ohmymeme` 或冻结宿主 EXE 解释插件。
  模块边界拒绝宿主命名空间；原生依赖须完整落盘，不能把 wheel ZIP 加 sys.path 冒充安装。
  sys.path 由 runtime.json 固定为 stdlib、解释器目录、SDK 与当前 payload；embeddable
  布局的解释器目录（含 `_socket.pyd` 等原生标准库扩展）属 runtime 内部，一同进入模块
  来源允许根，`built-in`/`frozen` 模块放行，其下 `site-packages`/`Scripts` 不放行。
- stdio 承载 JSON-RPC 2.0，帧为 `Content-Length: <UTF-8字节数>\r\n\r\n<JSON>`。
  stdout 仅协议，stderr 为日志；单帧上限 16MiB。大文件通过 owner workspace，
  不把图库图片和整库配置塞入巨型 JSON/base64 RPC。
- 请求带 `id/method/params`，响应带 `id/result` 或 `id/error`，通知无 id。
  错误形状 `{code,message,data?}`；执行错误不得回显操作凭据。

## 初始化、动作与任务

宿主启动前已固定插件 ID、活动版本、payload 与 generation；worker 收到
`runtime.initialize {plugin_id,generation}` 后重新读取包内 plugin.json，核对身份、
API/平台与入口，加载 `module:create_plugin` 并执行显式注册/冻结。
描述符 `runtime.dependencies` 仅声明安装期物化输入，worker 不读取、不下载、不执行其中任何内容。
成功返回协议版本 `2`、plugin_id、generation 和声明动作列表。
SDK1 条目只能被管理目录标为需升级，不能送入这条新执行链。

| 方法 | params | 结果/作用 |
| --- | --- | --- |
| `runtime.initialize` | `{plugin_id,generation}` | 读取描述符、核验入口与注册；不认识官方品牌 |
| `action.invoke` | `{task_id,action,arguments,workspace,settings,...}` | 同步执行已声明 handler；schema 校验后返回 JSON 结果 |
| `task.cancel` | `{task_id}` | 通知任务或服务 owner 的取消事件，不等于已排空 |
| `runtime.shutdown` | `{}` | 停止准入、通知取消并回复，随后主循环关闭真实资源 |

`action.invoke` 的配置来自本次宿主校验过的快照，工作区为临时 owner 根。
request 和 task 都有受控上下文；宿主 UI 对长 task 先返回 task_id，查询同一任务，
不把插件 handler 变成额外 StartThread 或固定来源 `start/get/cancel` Bridge。
当前执行器明确采用 single 普通动作策略，不因描述符能表达 parallel 就声称已支持。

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
- `library@1/snapshot,export_file,apply_metadata,describe` → 有限图库/manifest 投影、
  workspace 导出或短元数据事务；describe 按真实 ID 返回资产信息，不猜内容变换后的哈希。
- `config@1/read,patch`、`storage@1/get,put,delete`、`resource@1/resolve` → 自身命名空间/
  声明资源；secret 修改显式 set/clear/keep，不输出完整 Config 或插件持久路径。
- `dialog@1/pick_path,confirm` → 宿主原生交互；审批策略归消费插件，不提供专属确认回执 API。
- `settings.transfer@1/export,apply` → 受控基础/插件映射投影，密钥须当前作用域原生授权；
  不接受插件提供 approved，不保证跨多个配置文件全局原子。

| 通知 | params | 说明 |
| --- | --- | --- |
| `progress` | `{task_id,value}` | value 为插件自有 JSON 进度对象，宿主放入 task.progress |
| `log` | `{task_id,level,message}` | 有限级别日志，不写入瞬时密钥 |

瞬时密码仅为动作 x-secret 参数，不持久化；后端持久密钥按插件 settings schema 加密，
每次执行只取得本次所需快照。旧字段与旧服务选择迁移仅来自插件数据声明，不在 Host
解释旧品牌名。配置分享默认无密钥，明确授权与空字段语义不能靠 truthy 判断绕过。

## 排空与失败

1. 宿主先登记 worker 进程树/临时根，再执行可阻塞调用；活动版本变更先停止准入。
2. `task.cancel` 立即通知全部所属 contexts，清理池等待工厂/网络调用真正返回后 close。
   返回 cancelled 不代表 worker.drained；每个连接不能与关闭同时使用。
3. 工厂或实例执行失败取消该 owner 其他会话；协议/schema/路径准入失败未调用插件方法，
   不冒充业务成功。close 失败保留实例/handle，明确错误后可重试。
4. runtime.shutdown 先回 RPC，主循环再清理会话，等待动作、工厂、callback 和资源退出；
   EOF/通道异常同样触发收尾。阻塞或永久 close 失败不能谎报退出，宿主 deadline 整树回收。
5. DB/文件持久提交仍在宿主。取消保留已提交批次，不伪装成整体回滚；manifest/journal
   错误按实际恢复规则报告，不用 worker 退出代替存储一致性证明。

worker 提供崩溃/资源隔离，不是恶意 Python 沙箱；插件仍有用户 OS 权限。不得恢复
nickname/helper/ADB/LAN 专用 callback，亦不开放任意 execute、动态 Bridge 或 SQL。
完整公开接口及错误码以 SDK 当前实现/单元为准，本次仅静态核对、未运行脚本或验收。
