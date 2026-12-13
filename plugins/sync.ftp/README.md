# FTP / FTPS（SDK3）

本包使用 SDK3 描述符及 `ohmymeme.plugins.v3` 入口；公共协议与能力协商见 [SDK 文档](../../packages/plugin-sdk/README.md)。

本插件拥有连接设置、校验、中文设置 iframe、旧 `ftp_*` 字段迁移和真实 FTP 算法。
服务 `store` 的工厂只接收本 namespace 的 `ctx.settings` 与空连接选项，返回独立 `FtpBackend`；远端路径相对配置的根目录。`save-settings` 使用 `config@1` 显式密钥操作，`test` 在插件内连接、NOOP 并关闭。

显式 FTPS 保留系统/自定义 CA 校验与默认数据通道加密。旧 `sync_type=ftps` 的选择关系无法仅凭字段映射安全转换为 `tls=true`，须由宿主通用连接迁移方案确认，不能直接按明文 FTP 回退。

同步预览依赖可读取的目录清单。服务器返回 `550` 时，插件通过父目录枚举核实目录或文件是否缺失。无法核实的枚举或删除结果会报告失败，供用户检查权限后重试。

源码声明的 `payloads/py3-none-any` 需要完整构建产物；没有 inventory 和 SDK3 runtime 时不可运行。源码工厂单元测试不是发布、真实服务或冻结验收证据。测试仅使用 fake ftplib/socket，不访问网络。

「FTP / FTPS 同步」提供连接保存与测试。操作区使用已保存的连接和同步策略，提供手动上传、下载、文件名比较及孤儿文件扫描与清理。可分别设置启动获取索引、自动下载、自动下载时清理本地独有文件、1–8 路传输并发和手动上传、下载的删除策略。启用多个自动下载目标时会保留本地独有文件，并跳过覆盖冲突。确认、扫描列表和进度由宿主显示。旧宿主仅显示连接表单。

表单保存与连接测试使用按钮事件并保留原生约束校验。运行 `mise exec -- node --test plugins/sync.ftp/tests/test_ui.cjs` 检查表单逻辑。同步区的合成测试在 [共享组件库](../../packages/plugin-openui/README.md)。
