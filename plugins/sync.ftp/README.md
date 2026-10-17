# FTP / FTPS（SDK2）

本插件拥有连接设置、校验、中文设置 iframe、旧 `ftp_*` 字段迁移和真实 FTP 算法。
服务 `store` 的工厂只接收本 namespace 的 `ctx.settings` 与空连接选项，返回独立 `FtpBackend`；远端路径相对配置的根目录。`save-settings` 使用 `config@1` 显式密钥操作，`test` 在插件内连接、NOOP 并关闭。

显式 FTPS 保留系统/自定义 CA 校验与默认数据通道加密。旧 `sync_type=ftps` 的选择关系无法仅凭字段映射安全转换为 `tls=true`，须由宿主通用连接迁移方案确认，不能直接按明文 FTP 回退。

源码声明的 `payloads/py3-none-any` 尚未物化；没有 inventory 和 SDK2 runtime 时不可运行。源码工厂单元测试不是发布、真实服务或冻结验收证据。测试仅使用 fake ftplib/socket，不访问网络。
