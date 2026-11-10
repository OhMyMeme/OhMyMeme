# 微信来源插件（SDK3）

本包使用 SDK3 描述符及 `ohmymeme.plugins.v3` 入口；公共协议与能力协商见 [SDK 文档](../../packages/plugin-sdk/README.md)。

插件独占账号检测、SQLite/AES/WAL、CDN 校验/下载、辅助工具 JSON 协议、
工具获取/哈希/缓存/偏移与 iframe 向导。运行代码不导入宿主或邻插件。
保留包内 GPL-3.0 LICENSE；`tools/` 的 C++/CMake 为原构建输入的文本复制，
`resources/offsets.json` 为原偏移输入复制，未编译或运行原生工具。
此源码不是外部 EXE 来源证明，也不表示发布批准。

## 动作与公共服务

- `inspect`：只读账号环境；不启动 helper、不联网。
- `pick-path` / `pick-tool`：`dialog@1.pick_path` 选择目录/文件，
  `config@1.patch` 保存本插件设置。
- `save-settings`：保存工具 SHA-256、可选 HTTPS 地址；根目录和工具由选择器签发 grant。
- `scan`：可取消单实例任务，仅报告数量，不回传 CDN 密钥或完整元数据。
- `import`：可取消单实例任务，下载到 workspace，
  经 `library.import@1.import_batch` 提交相对路径与显示名。
- `resource@1.resolve` 仅解析插件声明的 `offsets`；
  `storage@1.get/put` 只使用本插件 KV 缓存。

iframe 为无需构建的本地 HTML/JS/CSS，自带微信图标、根目录选择、多账号选择、
仅扫描、进度、错误提示、取消与重连。使用 ExtensionSlot 的 SDK3
`ready/init/call/task.get/task.cancel`；取消请求不等于排空终态。
关闭外壳由宿主通用会话逻辑取消任务。

根目录使用持久 directory/read grant，helper 使用持久 file/read grant；访问前经
`resource@1.path.resolve`。账号选择只传授权根内枚举的 ID，账号及数据库路径须留在授权根内。
旧路径先备份并重新选择，不自动授权。grant 不是 OS 沙箱，撤权只影响后续 resolve；
公共契约见 [SDK 文档](../../packages/plugin-sdk/README.md)。

## 工具策略与依赖

`helper_sha256` 必须是 64 位小写十六进制真实值。空值、PLACEHOLDER、
错误摘要一律拒绝；`allow_missing` 参数和旧开发环境变量均不能绕过。
不沿用宿主外部 EXE 的历史摘要作当前发布信任证据。
显式 `helper_path` 优先；否则仅在配置 HTTPS `helper_url` 后由插件下载，
最大 8 MiB，验哈希后才能执行。没有路径/URL/真实哈希会给出明确错误。

工具复制到本次 workspace 后再次验哈希，偏移来自插件声明资源。
最多 512 KiB 的已验证工具按摘要在自身 KV 保存 base64 副本，缓存命中也重验；
更大文件不存 KV，可使用显式路径避免重复下载。当前公共服务没有持久二进制
文件仓储，本实现不借宿主缓存目录、不传 `helper.wechat` 专属回调。
Popen 只在该任务内执行，`--no-snapshot`，退出/取消/90s 超时均 wait/kill 排空，
并由通用 worker 进程树监管。helper 错误只回传稳定白名单码；密钥不写配置、
KV、进度或日志，不回显 helper stdout/stderr。

Python 依赖为 SDK3、cryptography、Pillow；原生构建输入使用 C++17、
Windows API、OpenSSL Crypto。manifest 仅声明 Windows cp312 x64 payload 目标槽。
槽位尚未物化，源码可做离线单元，不可宣称已安装可运行或发布可用；
不得借宿主 Python/依赖回退。未安装、下载或编译任何依赖/EXE。

## 旧字段与回归

本迁移读取的旧向导/Bridge 中，`user_root`、`account_path`、`download`
均为瞬时请求参数；目录选择没有持久配置键。`migrations: []` 是有意的，
不虚构 `wechat_root` 旧键。新持久字段只由插件 schema 解释。
SDK1 宿主路由/Bridge、旧 integration 和旧 helper 缓存删除由主会话处理；
本子任务没有修改或删除宿主/根测试。

包内回归保留旧有效语义：SHA-256 缺失/不符拒绝、独立工厂、目录探测、
多账号选择、真实 AES/SQLite 与已提交 WAL 回退、错误 WAL 无修改、
masked/RVA helper JSON 到 sink、超时/取消 terminate→kill→wait/close、
helper 密钥错误防泄露、CDN 主机/DNS/重定向/内容/MD5 拒绝、明文扫描/导入。
旧 SDK1 元数据/专属 callback/真实 worker 安装测试不伪装成 SDK3 验收。
旧 `test_wechat_env.py` 的非 wxid/宽搜索/3.x 诊断 xfail 能力仍未新增，
本次只承诺现有 wxid 与两个索引位置；不借迁移扩大账号支持范围。

单元命令（仓库根）：

```powershell
mise exec -- python -m pytest plugins/source.wechat/tests -q
mise exec -- node --test plugins/source.wechat/tests/test_ui.cjs
```

单元全程屏蔽真实 DNS/socket/Popen。未进行真实账号读取、helper 执行、
HTTP、浏览器、设备、真实安装、冻结或跨平台 payload 验收。
