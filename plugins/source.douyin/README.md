# 抖音来源插件（SDK3）

本包使用 SDK3 描述符及 `ohmymeme.plugins.v3` 入口；公共协议与能力协商见 [SDK 文档](../../packages/plugin-sdk/README.md)。

插件独占 ABogus、curl_cffi 网络请求、Cookie 解析、分页/下载、错误/任务流程、
SVG 图标、iframe 向导和开发 CLI。代码不导入宿主或邻插件。
`abogus.py` 的 TikTokDownloader/GPL-3.0 署名与包内 LICENSE 保留，
不重生成旧许可报告/哈希，不表示 gmssl 等依赖已取得交付批准。

## 动作与 UI

唯一公开动作 `import` 是可取消 single task，占用 `library.write`。
`cookie` 为输入 schema 的 `x-secret` 字段，只来自该次 action arguments，
不保存实例字段、设置、KV、进度或错误原文；Cookie 组件初始化失败也不泄露。
唯一公共服务为 `library.import@1.import_batch`，只提交 workspace 内相对图片路径
和显示名。实际 HTTP、ABogus、TLS chrome124、图片校验均在插件内执行。
同步 HTTP 有超时，取消后不继续分页/下载/提交；回调等待请求退出并关闭 session。

插件自有 HTML/JS/CSS 可直接服务，无需构建。向导包含瞬时 Cookie、进度、
login_failed/sign_failed/no_stickers 的中文建议、取消与连接重试；
使用 ExtensionSlot SDK3 `ready/init/call/task.get/task.cancel`，只信任当前父窗口，
轮询失败保留任务身份，收到取消终态后才解锁下次导入。

`python -m ohmymeme_plugin_douyin.cli` 或独立安装后的
`ohmymeme-douyin-download` 提供开发 CLI（limit/out/cookie），
复用签名、分页上限、内容校验，不保留宿主 CLI shim。
CLI 运行本身可能联网；本次没有实际执行下载命令。

## 配置、依赖与交付边界

旧 DouyinWizard 的 Cookie 原本即瞬时请求参数，没有合法的持久 Cookie 配置；
settings schema 为严格空对象，`migrations: []`，不虚构旧字段映射，
也不将任何旧档里的未知 Cookie 变成持久插件配置。
SDK1 专属宿主 Bridge/UI/CLI 和旧根测试的删除由主会话统一执行。

插件 pyproject 声明 SDK3、curl_cffi、gmssl、Pillow 依赖与 v3 entry point。
保留 ABogus 算法，不以缺依赖为由删除测试或切换宿主副本。
manifest 的 cp312 Windows/Linux/macOS 四个 payload 目标槽尚未物化，
安装状态必须 fail-closed；不借宿主 site-packages，不运行时 pip。
锁定 wheel 闭包、原生 payload、平台测试与许可发布证据尚待交付流程完成。

## 离线回归保留映射

旧 `test_abogus.py` 的全部有效算法断言保留：UA/寄存器、默认/Win32 浏览器、
17 段尺寸、SM3 长度/确定性/差异、RC4 空值/往返、GET/POST/字符串参数、
签名字符集/差异、随机前缀、char_code 和 XOR check。
旧 `test_douyin_dl.py` 的有效 CLI/生产语义保留：随机串/指纹版本与分段、
签名参数不变/URL 编码、真实签名差异、CLI 惰性定义与缺包提示、共享调用、
分页上限/403/游标终止、session 初始化四阶段各两种关闭故障、成功转交所有权、
Cookie 整串及组件异常不泄露。新增 SDK3 注册→下载假图→相对 sink、取消排空、
失败/无数据/无效 sink 和内存 iframe 消息测试。旧 SDK1 host policy/worker
专属接线已由公共上下文 mock 取代，不保留插件对宿主的测试依赖。

```powershell
mise exec -- python -m pytest plugins/source.douyin/tests -q
mise exec -- node --test plugins/source.douyin/tests/test_ui.cjs
```

单元屏蔽真实 DNS/socket/Popen；未 HTTP、浏览器、账号、设备、真实安装、
冻结或原生 payload 验收。公共服务无功能阻塞缺口，生产 payload 未交付。
