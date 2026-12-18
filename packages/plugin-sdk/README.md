# 插件 SDK 3

独立分发包 `ohmymeme-plugin-sdk==3.2.0`，Python ≥3.12，仅标准库。
本包提供契约与纯标准库 worker 协议实现，不提供解释器或宿主业务实现，不加载任何具体来源。
worker、RPC 和 bootstrap 由独立 runtime 实现消费这些契约。
wheel 包含 PEP 561 的 `py.typed` 标记，类型检查器可读取公开接口的内联类型声明。

## 图库与图片右键动作

`host_api 3.1.0` 保持 `schema_version: 3`。依赖新方法时声明 `engines.host_api` 为 `>=3.1,<4`，在动作或服务的 `uses` 中加入 `library@1`，并检查 `host.features`。包根导出 `HOST_API_VERSION` 和下列特性常量。

| 特性常量 | 回调与权限 | 调用约定 |
| --- | --- | --- |
| `LIBRARY_QUERY` | `library@1/query`，`library.read` | 用 `ids` 查最多 200 张，或按 `after_id` 和 `limit` 分页。返回 `items`、`has_more`、`next_after_id`。 |
| `LIBRARY_EXPORT_PREVIEW` | `library@1/export_preview`，`library.read` | 必填 `meme_id`。可设 `max_edge`、`format`、`animated_grid`，返回工作区相对路径、摘要和预览属性。 |
| `LIBRARY_PATCH_METADATA` | `library@1/patch_metadata`，`library.write` | `items` 每批 1 至 100 项，每项携带 `meme_id` 和查询取得的 `expected_file_hash`，按需传入描述、标签增删和名称。任务须声明 `library.transaction` 或 `library.write` 资源。逐项检查 `results`。 |

稳定扩展点 `main.context_menu` 只支持 `action`。`input_schema` 使用对象，声明整数数组 `meme_ids` 接收右键目标。可选的 `collection_id` 仅在声明后注入，全部视图下允许 `null` 才传空值。若该字段必填且不允许空值，全部视图自动隐藏该动作。只接受这两个必填字段。`when` 可限制视图、选择数量、搜索与启用状态。完整字段和错误语义见[协议](../../docs/plugin-worker-protocol.md)。

## 搜索提供方

`host_api 3.2.0` 提供 `main.search_provider` 稳定贡献点（search-provider v1）。声明 `engines.host_api` 为 `>=3.2,<4`，贡献通过 `action` 引用可取消的 task，`interaction` 为 `none`，省略 `background` 或设为 `false`。按实际回调声明权限和 `uses`。

- 输入 `{version:1,query:string,image_id:integer,limit:integer}`，文本（最多 500 字符，至少一个非空白字符）与正整数图库 ID 二选一，另一字段为 `0` 或 `""`，`limit` 为 1 至 100。查询和命中的图库 ID 均不得超过 `Number.MAX_SAFE_INTEGER`。
- 结果 `{version:1,hits:[{id:integer,score:number}],error_code:string}`。`id` 为正整数，分数为有限数，命中数量不得超过 `limit`，按提供方返回的排名排列。成功时 `error_code` 为 `""`。
- action 的 `input_schema`、`result_schema` 及 `hits` 元素均使用封闭对象（`additionalProperties: false`），声明上述字段的类型，并将所有字段列入 `required`。SDK worker 与宿主均校验固定协议及动作声明。

目录投影给出 `renderer: "search_provider"` 和 `execution: "task"`，调用、查询和取消沿用 SDK3 action/task 接口。

bootstrap 按 runtime.json 构造封闭 `sys.path`：stdlib 路径、解释器目录（可执行文件
所在目录，embeddable 的 `_socket.pyd`/`_ssl.pyd` 等原生标准库扩展在此）、SDK、
插件 payload/site-packages。解释器目录属 runtime 内部，同时进入模块来源允许根；
`built-in`/`frozen` 模块直接放行，但其下名为 `site-packages`/`Scripts` 的路径不放行。

宿主静态检查实际独立 SDK 的版本声明，有库存时一并核对版本文件的 SHA-256。插件的 `engines.host_api` 须同时覆盖当前宿主和独立 SDK 的 API 版本。旧 SDK 3.0.0 的字面量版本声明格式仍可识别，兼容的旧插件可继续使用。需要新 API 的插件在 SDK 过旧时显示 `runtime_sdk_incompatible`，版本文件或库存异常显示 `runtime_sdk_invalid`。没有库存的手动运行时仍须提供有效版本声明。构建宿主使用的完整库存要求 SDK 版本与构建宿主 API 一致。

## 描述符

`normalize_descriptor(document, root=None)` 返回独立 dict；字段 schema 支持
内联对象或插件根下的相对 JSON 文件，解析后在原字段展开为对象。
`load_descriptor(root)` 读取该根的 `plugin.json`。文件 schema 必须提供 root。
返回值 `raw_document` 是未补字段、未展开 schema 的原始数据副本；安装持久化
应保存它，而不是把解析结果再作为原描述符。SDK 不负责保存原始 JSON 字节。
省略 services/contributes/resources/migrations 时解析结果补空数组，不改原文。

`descriptor_schema()` 返回随包 `plugin.schema.json` 的结构约束；解析器额外
检查 schema 子集、task 条件、唯一 ID、包内路径及贡献动作引用。
`runtime.payloads` 只描述已构建 payload，不下载/安装依赖，也不探测可运行性。
SDK3 拒绝 `runtime.dependencies`。离线依赖在构建时组成完整平台 payload；声明 `runtime.environment` 的包使用独立托管环境。
描述符 `schema_version` 为 3，`engines.host_api` 为兼容宿主 API 的范围字符串。
入口 group 为 `ohmymeme.plugins.v3`，name 等于插件
ID，value 为 `module:create_plugin`。所有声明路径为包内 POSIX 相对路径。

动作 execution 为 request 或 task。task 必须声明 cancellable、concurrency
（single）及 resources；资源包含 library.read/library.write/library.transaction/config.write。
长驻任务使用 library.transaction，仅在公共图库回调中取得短事务，不在整个
监听生命周期持有图库互斥；该标记不能绕过宿主的 mutation、DB lease 或导入校验。
uses 是 `service-name@positive-version` 列表，不是可直接执行的 Python 名称。
服务暂只声明 object-store 协议版本 1：id/protocol/version/open_schema/uses。
可选能力字段包括 `actions[].timeout_seconds`（0..86400）用于
请求型动作的调用预算；`actions[].interaction`
（none/dialog/native_confirm，缺省 none）、`services[].mode`（on_demand/serve，缺省
on_demand）、顶层 `permissions`（library/filesystem/ui/background/events）与
`triggers`（startup/interval/event）受宿主资格和作用域限制，不等于任意能力均已可用。
贡献以 `point` 标识，iframe view 声明 `entry` 与 `assets_root`，入口须位于资源根内；actions 引用本插件
的已声明动作。resources 支持本地 id/path/sha256 声明，migrations 支持
legacy-flat-config-v1 的 source/target/secret 映射规则及
legacy-service-selection-v1 的精确值别名到本插件服务/设置补丁声明；解析不执行迁移或下载。
未知可选描述符字段可保留；已知字段和引用仍严格校验，任务并发仅支持 single。

HTML 使用 UTF-8 和外置可执行脚本，不使用 `on*` 事件属性或 `style` 属性；样式可置于
`<style>` 或包内 CSS。构建器与宿主共用纯 stdlib 的 `ui_policy.validate_ui_html(bytes)`，
对实际返回字节生成样式 CSP 摘要，不启用 `unsafe-inline`，也不放宽 iframe sandbox。

可用 [OpenUI 组件库](../plugin-openui/README.md) 生成包内页面。SDK3 `init.theme.colors` 可选，包含 `--gray-1` 等 Radix 色值，缺失时沿用包内默认主题。初始化后 iframe 可以发送 `{type: 'ui.resize', sdk: 3, height: 240}`，单位为 CSS 像素。宿主只接受当前窗口的正安全整数，将最大高度约束在 160–540px 并受窗口可用高度限制。此通知不需要 `request_id` 或响应。旧宿主可忽略它。
该校验不是 HTML 净化器，不提供 OS 沙箱，也不替代实际 WebView 的运行验证。

`extension_dependencies` 为 `[{"id":"vendor.plugin","version":">=1.0,<2"}]`，版本范围使用公开的
`host_api_matches` 同一解析器；无效范围、旧字符串数组、重复及自依赖拒绝。宿主按实际安装版本判断资格。
`locales` 可声明显示名和设置字段文案；SDK 的 `localize_descriptor` 只做本地化投影，不改变身份或授权。
`permissions` 与 action/service 的 `uses` 均须按实际能力声明，宿主仍复核作用域和权限。

## 字段 schema

`validate_value(value, schema)` 原样返回合法值，不补默认值或做类型转换。
`apply_defaults(schema, values)` 在深副本上补默认值，再验证结果，返回新 dict。
可选父对象没有显式 default 时不会凭空创建；已有对象和数组项递归补默认值。

支持 type（含 nullable 类型列表）、enum、properties、required、
additionalProperties（boolean 或 schema）、items、min/maxLength、pattern、
min/maxItems、min/maxProperties、minimum/maximum、exclusiveMinimum/Maximum、
default、title、description、x-secret、x-path-grant。`$schema` 只允许 2020-12 URI 作为标记，
不表示支持其全部词汇。`pattern` 使用 Python re.search，不承诺完整 ECMA 正则。
所有 `$ref`（包括本地）、组合词汇、format、未知关键词和非有限 JSON 值拒绝。
boolean 不作为 integer/number；enum 递归按具体类型比较（1、1.0、true 不同）。
x-secret 仅为声明标记，SDK 不承担宿主的加密存储和传输脱敏。

`x-path-grant` 仅用于默认值为空字符串的 string，声明 `{kind,mode}`：kind 为
`file`、`directory`、`save`，mode 为 `read`、`write`、`execute`。路径选择与撤权边界见
[worker 协议](../../docs/plugin-worker-protocol.md#路径授权)。

## 旧服务选择声明

`normalize_descriptor(document, root=None)` 与 `load_descriptor(root)` 接口不变。
`migrations` 新增第二个封闭分支，字段必须恰为：

```json
{
  "id": "selection-v1",
  "from": "legacy-service-selection-v1",
  "source": "previous_choice_field",
  "aliases": {"old_value": {}, "another_value": {"enabled": true}},
  "service": "declared_object_store_service_id"
}
```

`source` 为不解释含义的字符串，`service` 为已声明服务的非空 ID；
`aliases` 为非空对象，别名为原样保留的字符串，
每个值为本插件 settings 的 partial patch。`service` 必须引用本描述符已声明的
object-store v1 服务。SDK 不认识旧字段名或别名含义，不做大小写折叠、表达式、
脚本或条件匹配；执行方只能按旧数据的字符串精确相等选择对应补丁。

补丁只验证实际提供的值，递归对象不要求其他 `required` 字段，不补默认值；
数组是完整替换值，数组项仍执行完整 schema 校验。字段类型、未知属性与其他
值约束保持严格。任何实际涉及 `x-secret` 的补丁均拒绝，包括直接明文、密文或
自定义操作对象；整体替换包含密钥的对象/数组也拒绝，不能通过 null/空数组清除
密钥。判定只依据 schema 标记，不猜字段名或密文前缀。

旧 `legacy-flat-config-v1` 仍仅允许 `id/from/rules`；新分支没有 `rules`。
结构 schema 表达两类字段的类型并拒绝未知字段，解析器再按 `from` 检查分支的
精确字段集合、服务引用与补丁约束。两类迁移的 ID 在同一列表内必须唯一。
normalized 迁移保持原数据，`raw_document` 独立保留未展开的原始声明。

SDK 不读取旧配置、不选择服务、不写配置、不处理安装状态/冲突，也不覆盖现存
连接。宿主消费方须先按 `from` 分流，不得对新分支读取 `migration["rules"]`。
旧归档读取、字段迁移后应用别名补丁、连接写入、未知/未安装别名保留及冲突处理
均由宿主通用机制实现，插件声明提供具体值与补丁，不增加宿主品牌分支。

## 注册和上下文

```python
registrar = Registrar(descriptor["actions"], descriptor["services"])
plugin.register(registrar)
registrar.freeze()
result = registrar.dispatch("import", context, arguments)
```

`action(id, handler)` 绑定 `handler(context, arguments)`；
`service(id, factory)` 绑定 `factory(context, arguments)`；
`open_service(id, context, arguments)` 调用冻结工厂，返回服务实例。
注册必须恰好覆盖声明，无遗漏/重复/额外项，不使用任意 getattr 分发。
描述符声明带 schema 时校验输入/结果；也可用纯 ID 集合注册，由调用方校验。
服务实例的方法契约及其关闭由运行时负责，SDK 不做任意方法反射执行。

`context.host` 返回宿主能力快照副本，`context.supports(feature)` 查询协商结果。
`context.command(id, arguments)` 仅在协商 `x-commands` 后可用，宿主仍复核目标、依赖、
权限和状态。实验命令默认关闭；启用需显式配置并重启，运行期关闭即时拒绝新调用。
事件 handler 成功后 worker 才以请求 `event.ack({event_id,token})` 确认；缺 token、未知主题或
处理失败不确认，重投会再次执行 handler，应按业务需要保证幂等。

## 设置页同步操作

声明 `object-store` v1 的插件可在 `settings.section` 使用 OpenUI `SyncControls("store")`，参数为服务 ID。宿主在 `init.sync_services` 中给出本插件的 `{service_id, policy}` 数组。未提供数组时隐藏操作区，缺少策略时可用 `read` 重试。

iframe 发送 `{type: 'sync.request', request_id, service_id, operation}`。`operation` 支持 `read`、`save`、`push`、`pull`、`compare` 和 `cleanup`。仅 `save` 附加完整 `policy`，包含整数 `sync_threads`（1–8）和布尔值 `sync_auto_fetch_index`、`sync_auto_sync`、`sync_auto_remove_local`、`sync_delete_remote`、`sync_remove_local`。连接配置仍由插件自行保存。

按 `request_id` 匹配 `result` 或 `error`，成功响应的 `result` 可包含 `policy` 和 `message`。宿主决定目标身份、显示确认、保管清理凭据并管理传输进度。关闭页面会取消尚未确认的操作，已启动的传输可在主窗口查看。

## object-store v1 会话 RPC

插件通过 `registrar.service(service_id, factory)` 绑定
`factory(context, arguments) -> instance`。工厂读取只读 `context.settings`；
`context.task_id` 为 `owner_task_id`，回调权限仅来自该服务的 `uses`，不借动作权限。
工厂只构造本连接，连接网络应留给后续 `connect()`；工厂在返回实例前若自行取得
资源又抛异常，必须自行释放未返回的资源。SDK 负责所有已返回实例的真实关闭。

- `service.open` 参数必须为
  `{service, owner_task_id, workspace, settings, arguments}`，返回 `{handle}`。
  `service` 为描述符的服务 ID，必须声明 `object-store`/版本 `1`；
  `arguments` 按 `open_schema` 校验，`settings` 按插件配置 schema 补默认值并校验。
  `workspace` 是宿主当前 owner 的实际临时目录，不能是图库或其他任务目录。
- `service.call` 参数为 `{handle, method, arguments}`，无参数方法允许省略
  `arguments` 或传 `{}`。只支持以下显式分派，不对输入名称做任意 `getattr`：

| method | arguments | 实例方法签名 |
| --- | --- | --- |
| connect | `{}` | `connect()` |
| test_connection | `{}` | `test_connection()` |
| clear_directory_cache | `{}` | `clear_directory_cache()` |
| upload_file | `{path, key}` | `upload_file(Path, remote_path)` |
| download_file | `{key, path}` | `download_file(remote_path, Path)` |
| list_files | `{prefix}` | `list_files(prefix)` |
| ensure_remote_dir | `{prefix}` | `ensure_remote_dir(prefix)` |
| file_exists | `{key}` | `file_exists(key)` |
| delete_file | `{key}` | `delete_file(key)` |

结果保留原 JSON 值，不把 `False` 转为成功，不过滤或改写 `list[dict]`；无返回值
的控制方法可返回 JSON `null`。后续宿主负责布尔结果、远端列表及业务内容过滤。
`path` 只能为该连接工作区的 POSIX 相对文件路径；上传文件必须存在，下载可创建
受控父目录及新文件，绝对路径、点段、反斜杠、盘符/ADS、符号链接和 junction
均拒绝。`key/prefix` 为远端字符串，不得被当成本地文件路径解释。

- `service.close` 参数 `{handle}`，返回 `{ok: true}`。真实 `instance.close()`
  成功后才删除 handle；关闭失败返回 `service_close_failed`，仍持有实例与 handle，
  可以再次 `service.close`。显式关闭一个连接不取消同 owner 其他正常连接。
  `close()` 的失败必须抛异常，不能用返回 `False` 表示未释放资源。
- 同 owner 可开多连接，但工作区必须一致；跨 owner 并发返回 `owner_busy`。
  动作与服务不共用 busy 记录，同 owner 动作可与连接共存。每个连接独立加锁，
  不允许 call/close 同时使用同一实例；不同连接由 RPC 业务线程并行执行。
- `task.cancel {task_id: owner_task_id}` 通知该 owner 全部 context，并用独立四线程
  清理池等待活动工厂/调用退出再关闭。工厂/实例调用失败也会取消并关闭该 owner
  其余连接。协议、schema 和路径准入失败没有执行插件方法，不取消其他正常连接。
  取消回复不代表排空，`worker.drained` 在会话/工厂真实退出前保持未置位。
- `runtime.shutdown` 先停止准入并取消所有 context；RPC 回复发送后由 worker 主循环
  关闭连接并等待动作、工厂及清理线程退出。EOF/通道失败使用相同清理路径。
  阻塞网络或永久关闭失败不能假装完成；实例保持可回收，宿主 deadline 整树回收。

稳定错误包含 `service_unknown`、`service_protocol_unsupported`、
`service_handle_unknown`、`service_method_unknown`、`invalid_service_arguments`、
`path_invalid`、`owner_busy`、`owner_scope_mismatch`、`task_cancelled`、
`service_open_failed`、`service_call_failed`、`service_close_failed` 和 `invalid_state`。
执行错误不回传底层异常中的凭据。此接口不公开 socket、LAN 或任意插件方法。

`PluginContext(task_id, call, report=None, log=None, cancelled=None, uses=())`
注入回调，不持有宿主对象。call 回调签名为
`call(service, method, arguments, timeout=None)`，context 会检查 uses 和取消状态，
复制 JSON 输入输出。report 接收进度 dict，log 接收 level/message；
cancelled 回调必须返回 bool。`check_cancelled()` 抛 `TaskCancelled`。
report/log 在取消后仍可用于报告清理结果；宿主必须独立复核任务作用域、权限、
排空和脱敏，不能把 SDK 的本地检查当恶意插件沙箱。

真实图库消费由宿主 ExtensionHost/HostServices 实现：动作调用
`context.call("library.import@1", "import_batch", {"items": [...]})`，
宿主校验 task staging 后接入现有导入服务。SDK 的 `ImportResult(...).as_dict()`
只投影 imported_ids/rejected，绝不反向 import 宿主或 Pillow。

分组导入先检查 `context.supports("library.import@1/import_grouped_batch")`，再用
`context.call("library.import@1", "import_grouped_batch", arguments)`。缺少能力时
SDK 抛出 `grouped_import_unsupported`，插件应提示升级宿主。声明 `library.write`
权限和 `library.import@1` 用途，长任务选择 `library.transaction` 资源。
每批提交两级 `collection_path` 和含唯一 `client_id` 的 `items`，按 `results`
逐项处理。续写同组时传回 `batch_token` 和 `collection_token`，同一主组新建子组
仅传前者。省略未签发的空令牌，失效令牌禁止自动重建。详见
[worker 协议](../../docs/plugin-worker-protocol.md)。

## Python 托管环境

描述符的 `runtime` 在 `payloads` 与 `environment` 中选择一项。托管环境的
`code_root` 指向 ZIP 内的 Python 代码目录，并从该目录加载 `entry_point`。可在
`requirements` 中声明 uv 需求，每个字符串是一个独立参数，例如
`requests[socks]>=2.32` 或 `./wheels/example-1.0-py3-none-any.whl`。相对路径
以插件包根为准，包内本地项目在本次构建专用的源码副本中构建。依赖也可以使用兼容索引、直接 URL、Git 引用或本地 Python 项目。
源码构建取决于宿主交付的工具链和依赖来源。旧宿主无法解析此运行时模式。

```json
{
  "entry_point": {
    "group": "ohmymeme.plugins.v3",
    "name": "example.demo",
    "value": "example_plugin:create_plugin"
  },
  "environment": {
    "code_root": "code",
    "requirements": ["requests[socks]>=2.32"]
  }
}
```

使用项目的构建工具生成托管插件 ZIP。

```sh
mise exec -- python plugins/tools/build.py package --plugin-root "path/to/plugin" --target py3-none-any --out "dist/plugins"
```

`--target` 使用兼容的附件平台标签，`py3-none-any` 用于跨平台声明。托管模式由
`runtime.environment` 自动选择。将 `./` 引用的本地依赖放在 `code_root` 下，或用
`resources` 声明代码根外的 wheel 等文件。CLI 从插件包根保留这些路径，并静态检查
入口模块与打包成员。完整离线 payload 模式另传 `--payload-root`。
独立插件仓可以按原目录结构使用 `plugins/tools/build.py` 和
`plugins/tools/payload/package.py`，并安装支持 `runtime.environment` 的同版 Python SDK。

托管包的动作或服务声明 `uses: ["python.environment@1"]` 后，可通过 `ctx.supports()`
检查协商结果。`ctx.install_python([...])` 经过宿主确认后返回 `task_id`。
`ctx.python_install_status(task_id)` 查询进度和解析结果，
`ctx.cancel_python_install(task_id)` 请求取消。现有宿主任务查询与取消入口也可消费
此 ID。新需求追加到上次成功的需求集合，构建完成后等旧业务 worker 退出再发布。
当前动作应在持久化检查点后返回，并由后续显式动作使用新依赖。
`ctx.rollback_python_environment()` 异步切回上一代，返回同类任务 ID。
解析记录包含解释器 ABI、平台、已安装版本及 PEP 610 直接来源信息。

托管运行时在 `runtime.json` 的 `managed_environment` 中列出库存内的
`python` 与 `uv` 相对路径。可配置 `indexes`，或用 `offline: true` 与包内 wheel
执行离线安装。开发运行时也可指定库存内 `wheelhouse` 与显式 `build_path` 目录。
锁定构建通过 `plugins/tools/build.py runtime --uv-input` 传入与
`runtime.lock` 的 `managed_environment.uv` 证据匹配的 uv，基础解释器制品须包含
完整标准库的 venv 模块。制品能否在冻结应用上启动及支持特定原生扩展，仍需平台验收。

## 单元测试

仓库根执行 `mise exec -- python -m pytest packages/plugin-sdk/tests -q`。
会话及动作兼容单元：`mise exec -- python -m pytest tests/sdk/test_worker_services.py tests/sdk/test_worker_execution.py -q`。
包内 conftest 只在当前 pytest 进程临时加入本包 src，不改环境变量、用户环境
或宿主导入路径。测试只覆盖 SDK 契约，不代表宿主真实图库提交或 worker 验收。
