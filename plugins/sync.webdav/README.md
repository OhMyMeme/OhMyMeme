# WebDAV（SDK2）

本插件拥有 URL/认证/CA/timeout/目录设置、校验、中文 iframe 和 `webdav_*` 旧字段迁移。服务 `store` 使用自身 `ctx.settings` 返回独立 `WebDAVBackend`，远端路径相对本插件连接根，连接参数目前仅允许空对象。

保留路径编码、Basic 认证、PROPFIND/HEAD 回退、目录创建复核、原子下载和错误脱敏。MKCOL 缓存仅属于该连接；连接初始化及 `clear_directory_cache()` 清空，宿主每个同步 run 应显式调用缓存清理端口。

`save-settings` 使用 `config@1` 的 set/clear/keep 操作；`test` 执行 PROPFIND 并清理认证信息。py3-none-any payload 尚未物化，源码工厂/模拟 HTTP 测试不是 runtime、真实服务或发布验收。本轮未真实联网、安装或启动浏览器。
