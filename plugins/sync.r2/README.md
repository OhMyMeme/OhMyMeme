# Cloudflare R2（SDK3）

本包使用 SDK3 描述符及 `ohmymeme.plugins.v3` 入口；公共协议与能力协商见 [SDK 文档](../../packages/plugin-sdk/README.md)。

R2 自持配置、校验、中文设置 iframe、`r2_*` 迁移和全部网络代码，不导入 S3 插件或宿主。服务 `store` 从本 namespace 的明文 settings 创建独立 `R2Backend`，连接选项目前为空对象，远端路径相对本插件的对象前缀。

默认 endpoint 按账号派生，region 为 auto，固定 SigV4；保留自定义 endpoint、virtual/path、multipart 完成与中止、分页及响应流关闭。凭据必须显式配置，关闭后撤销会话快照。boto3/botocore 由本包声明。

平台 payload 仍未物化，缺 inventory/runtime 必须静态不可用。源码注册和 mock 测试不是运行环境可用或发布通过证明。保留原有 runtime probe 文件；本轮不真实联网、安装、启动进程或冻结。

「R2 同步」提供连接保存与测试。操作区使用已保存的连接和同步策略，提供手动上传、下载、文件名比较及孤儿文件扫描与清理。可分别设置启动获取索引、自动下载、自动下载时清理本地独有文件、1–8 路传输并发和手动上传、下载的删除策略。启用多个自动下载目标时会保留本地独有文件，并跳过覆盖冲突。确认、扫描列表和进度由宿主显示。旧宿主仅显示连接表单。

表单保存与连接测试使用按钮事件并保留原生约束校验。运行 `mise exec -- node --test plugins/sync.r2/tests/test_ui.cjs` 检查表单逻辑。同步区的合成测试在 [共享组件库](../../packages/plugin-openui/README.md)。
