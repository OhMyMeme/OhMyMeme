# 局域网互联插件（SDK3，LAN v1）

本包使用 SDK3 描述符及 `ohmymeme.plugins.v3` 入口；公共协议与能力协商见 [SDK 文档](../../packages/plugin-sdk/README.md)。

UDP/TCP 监听、多网卡发现、challenge/proof 握手、AES-GCM、重放缓存、
设备审批、全部手机命令、配置扁平映射及设置/进度 UI 均由本插件持有。
不 import `ohmymeme` 或邻插件，不使用宿主 LAN dispatcher/socket 代理/专属 Bridge。
保留 GPL-3.0 LICENSE；依赖 SDK3、cryptography、Pillow 由插件声明。

## 动作、设置和迁移

- `inspect`（request）：只读平台、主机名、协议/插件版本和 crypto 能力；不创建 socket。
- `save-settings`（request）：仅调用 `config@1.patch` 保存本插件命名空间。
  密钥显式使用 `{"operation":"set","value":"..."}`、`keep` 或 `clear`；
  返回仅 `{ok:true}`，不把原生配置服务返回的密钥回显至 iframe。
- `serve`（可取消 single task）：直接运行完整服务，不再另设 `start/stop` 专属入口。
  公开 uses 为 `library@1`、`library.import@1`、`settings.transfer@1`、`dialog@1`。
  UI 启动调用 serve，停止调用通用 task.cancel；取消完成前不允许再次启动。
  resources 为 `library.transaction/config.write`：图库 mutation/DB lease 仅在
  公共回调的短事务内取得，不在 LAN 整个在线期占用 `library.write`，允许本地重扫/导入。
- settings schema：`port` 默认 17852、整数 0..65535（0 保留临时端口语义）；
  `secret` 的 schema 默认值为空且标记 `x-secret:true`，但启动服务须设置非空密钥；`hostname` 默认空，回退系统主机名。
- 旧字段迁移严格为 `lan_port → port`、`lan_secret → secret`（secret 标记为 true）。
  旧字节归档及命名空间密钥加密由宿主通用设置存储负责，不复制 Crypto/Config。
- `allow_secret_config` 不是持久设置，只是本次 serve 的 boolean argument，默认 false。
  改变它需先停止再启动；不保存启动开关或密钥授权。

插件自带无需构建的 HTML/JS/CSS、网络图标、密钥 keep/set/clear、端口/名称、
设备列表、状态/IP、错误与任务重连。严格使用 SDK3 `ready/init/call/task.get/task.cancel`。
iframe 只展示设备信息，没有批准设备的替代入口。关闭当前扩展外壳由通用
ExtensionSlot 取消任务；不会让脱离所属会话的监听器继续运行。

## 保持手机 LAN v1

- UDP `discover → hello{t,name,os,ver,need_secret}`，无密钥内容；保留 Linux
  `in_pktinfo` 的 spec_dst、Windows 的 ifindex/IP_UNICAST_IF 和 recvmsg/sendmsg 降级。
- TCP 明文四字节网络序长度；非空密钥使用 16 字节随机 nonce、
  HMAC-SHA256 proof、三次重试上限。PBKDF2-HMAC-SHA256 的盐
  `ohmy-meme-lan`、100000 次、32 字节不变；空密钥和零密钥回退被拒绝。
- 加密帧仍为 length + 12B IV + AES-GCM ciphertext/tag。MAX_FRAME 64MiB、
  握手 10s、空闲 60s、设备确认 60s、重放缓存 4096/600s 不变。
  重放身份限定 session/direction/frame-hash/command，只阻止写命令重放。
- `ver` 字段仍为非空语义版本；现在由独立插件报告自身 `0.1.0`，不再偷取宿主版本。
- 设备确认使用插件 `ctx.call("dialog@1","confirm",{title,message},timeout=60)`，
  仅 `approved is True` 放行；缺 UI/超时/取消/过期批准均拒绝。旧 headless
  无回调自动批准路径不保留。审批结果只作用当前会话，不接受可重用 confirm_id。

命令 `device_info/pull_manifest/push_manifest/pull_file/push_file/get_config/send_config/ping`
全部在插件分派。宿主不接收这些命令名：

| 插件命令 | 公共消费方 |
| --- | --- |
| pull_manifest | `library@1.snapshot_file({})` 返回 workspace JSON 文件引用，校验后还原原 v1 manifest dict |
| push_manifest | 将已收 manifest 写任务临时 JSON，再 `library@1.apply_metadata_file({path})`，由文件 snapshot 返回计数 |
| pull_file | `library@1.export_file({filename})`，只读 workspace 相对导出文件 |
| push_file | 插件先验证 basename/base64/64MiB/SHA-256/真实图片，再调用 `library.import@1.import_batch`，用返回 ID 经 `library@1.describe` 解析实际文件名 |
| get_config | `settings.transfer@1.export({include_secrets})` 的受控分享投影 |
| send_config | 无密钥 export 取得 mappings/selection 字段声明，拆分后 `settings.transfer@1.apply` |

上传非法字节不落盘，临时导入/导出文件在命令结束后清理，不读写 DB/cache/Config
持久路径。宿主 sink 继续施加 20MiB/像素及去重限制；文件大小常量仍为 64MiB，
但 base64/JSON/加密开销使 v1 单帧可用文件大小小于该值，未修改手机协议绕过。

清单同样保持 LAN v1 的 64MiB 帧边界；SDK IPC 仍仅 16MiB，不能直接传 16–64MiB
清单 dict。LAN 只消费 `snapshot_file → {path,size,sha256}` 和
`apply_metadata_file({path}) → {ok:true}`，不回落旧 snapshot/apply_metadata dict 方法。
文件引用必须是本任务 workspace 内无 symlink/junction 的普通文件，逐段检查相对
路径、范围、64MiB 大小与精确 SHA-256；还原 JSON 后仅校验对象和 memes 数组。
完整版本、dir/格式解析和提交仍由宿主同一个 ManifestService/DB lease 负责，
插件不维护第二份 manifest 解析器，也不增加 IPC 帧限制。

snapshot 文件消费后删除；push 的自建临时 JSON 在同步回调返回/已确认失败后
finally 删除，不早于回调完成。SDK RpcTimeout/ChannelClosed 不保证远端回调结束，
因此此类无确认异常保留本任务文件，由宿主排空回调及作用域后回收 workspace，
不提前删除仍可能被读取的输入。元数据回调从未接收宿主持久路径。

## 分享设置与授权

消费 `{base,plugins,mappings}` 及可选 `selection/selection_fields`，不识别具体同步品牌或字段。
映射 target 支持点分对象路径；外部 wire 保持旧 flat config。
`selection` 是声明驱动的旧选择字段到字符串别名的映射，原样展平到 v1 config；
`selection_fields` 是所有可分享服务选择字段的列表，即使当前没有选中服务，
也可将该字段收到的字符串原样路由到 apply 的独立 `selection` 参数，不混入 base。
未提供 selection 的旧三键投影保持兼容；无选择输入时不额外发送空 selection。
与 base/mappings 冲突的选择字段、非法类型仍拒绝；未声明的未知 flat 字段只忽略。
LAN 不执行 `legacy-service-selection-v1` migration，不识别字段名、别名或构造
相关服务安全补丁；宿主根据已安装有效服务的声明精确匹配 alias、应用必要的
非密钥安全补丁并保存公共服务引用。选择数据不是 secret grant，不放宽原生授权。
LAN wire 的未知 flat 字段忽略，不让旧手机/跨版本字段使整条配置失败；不会将
未知数据塞入 base、namespace、Config 或持久化未声明密钥。Host 公共 apply 的
未知字段拒绝与已知字段 schema 校验不放宽。未授权的已知 secret 字段忽略；已授权 secret 生成明确
set/clear patch，缺省不修改。base/profile 的公共白名单及输入校验由宿主负责，
不得在分享投影中包含 data/cache/backup 路径或私有 profile 字段。
普通配置 export 仅包含 object-store 角色插件及自身，不包含其他来源的路径设置。
apply 先校验全部输入，再逐命名空间原子写入；不是跨所有插件文件的全局事务。
I/O 失败可能返回 `settings_transfer_partial`，不能宣称 all-or-nothing 或自动全部回滚。

运行期传输开关启用前有原生警告，但该警告**不是 secret grant**。
每次 secret export/apply 都必须由宿主原生用户确认，仅当前操作有效。
插件永远不提交 `approved` 以跳过授权，不缓存可重用 grant 或完整配置。

旧行为证据：Git `12b8595a` 的 `services/lan/commands.py::_cmd_send_config`
先过滤未授权密钥，再调用 `Config.update_from_dict` 并返回 `{ok:true}`；同提交
`core/config.py::update_from_dict` 只在 `if k in self.DEFAULTS` 时执行 `self.set(k,v)`，
其他键不消费。现在仅在 LAN wire 翻译层保留该忽略语义，不恢复旧宿主代码；
未知命令仍拒绝，已知选择别名的精确匹配、密钥 native grant 与映射冲突检查不变。

## 生命周期与公共服务闭环

一个 serve task 持有 listener、连接、审批等待和全部非 daemon 线程。取消先
关闭 listener/session、唤醒等待，再 join 全部线程，清空 secret/设备清单后返回。
监听失效也走同一收尾路径；启动失败、并发启动、open 期间取消均不复活晚到资源。
native dialog 的 ctx.call 最长等待 60s；取消不把仍在等待审批回调的线程谎报为
已排空，晚返回的批准也不会放行。通用宿主如能取消 native dialog 可缩短等待，
不需要增加 LAN 专属 callback。

**STG3 内容变换缺口已由公共 describe 闭环**：import_batch 返回非空 ID 后调用
`library@1.describe({ids}) → {assets:[{id,filename,sha256,size}]}`，按真实 DB identity
校验并取得实际文件名，不再按上传哈希从 snapshot 猜名称。STG3 解码后的实际哈希
可以不同；describe 缺失、无匹配 ID、重复/无效描述或不安全 filename 均明确失败。
单文件导入只接受一个正整数 ID；空 imported_ids 保持旧 `{ok:true,dedup:true}` 哨兵。
包内包含有效 GIF/STG3 标记输入及不同入库哈希的 mock 成功回归和无效描述负例。

主会话已实现 library 的真实 Container binder、settings.transfer 投影及原生 secret
grant；本包仅运行相关公共协议 mock 单元，不把它当作完整宿主/设备验收。
旧宿主 LAN 清理仍未完成，整体 R6 不提前标记完成。

## 回归与交付边界

读取并迁移原 `test_lan.py`、`test_plugin_lan.py`、`protocol/test_lan_v1_protocol.py`、
`integration/test_lan_{server,coordinator}.py`、`test_lan_optional_crypto.py` 的有效语义：
wire oracle、截断/超长/篡改、派生/HMAC、重试、空密钥拒绝、UDP 布局/源接口/降级、
manifest 顺序、图片/哈希/路径/大小拒绝、secret 过滤与授权、审批拒绝/过期/会话隔离、
重放作用域/容量/TTL、无 crypto、并发启动、失败清理、取消等待及线程排空。
原真实 socket/安装/worker 测试不运行，改用内存管道及 transport/native-dialog 桩。
旧专属 Bridge/registry/coordinator 检查由通用 SDK3 测试负责，不复制旧宿主 shim。
新增 17MiB 合法未知字段填充清单证明：旧 dict IPC 拒绝，但文件回调只传小引用，
原 v1 帧仍可编码；同时覆盖 escape/symlink/摘要/大小/JSON 拒绝、回调期间保留
输入及结束清理。这是本地假数据单元，不是规模基准或真实网络互操作验证。

```powershell
mise exec -- python -m pytest plugins/transport.lan/tests -q
mise exec -- node --test plugins/transport.lan/tests/test_ui.cjs
mise exec -- python -m ruff check plugins/transport.lan
```

包内单元自动禁止 socket/socketpair/DNS/create_connection/Popen；线程用本地 Event
模拟阻塞并验证真实 join，不访问网络或设备。没有启动真实 worker/监听器/手机。
四个平台 payload 仅声明目标槽，尚未物化，因此必须 missing/fail-closed；
不得借宿主 Python/site-packages。未进行设备、真实网络、安装、冻结、跨平台或
生产 payload/许可闭包验收。宿主旧 LAN 源码/专属 UI/根测试/发行索引由主会话清理，
本任务未修改它们，也未修改其他来源插件、SDK、scripts 或根 docs。
选择字段投影只经匿名字段/别名的本地 mock 单元验证，不表示不同来源的同步库或
后端已进行实际网络互操作验收。
