# WebDAV（SDK3）

本包使用 SDK3 描述符及 `ohmymeme.plugins.v3` 入口；公共协议与能力协商见 [SDK 文档](../../packages/plugin-sdk/README.md)。

本插件拥有 URL/认证/CA/timeout/目录设置、校验、中文 iframe 和 `webdav_*` 旧字段迁移。服务 `store` 使用自身 `ctx.settings` 返回独立 `WebDAVBackend`，远端路径相对本插件连接根，连接参数目前仅允许空对象。

保留路径编码、Basic 认证、PROPFIND/HEAD 回退、目录创建复核、原子下载和错误脱敏。MKCOL 缓存仅属于该连接；连接初始化及 `clear_directory_cache()` 清空，宿主每个同步 run 应显式调用缓存清理端口。

同步预览依赖可读取的目录清单。目录请求返回 `404` 时，只有父集合枚举成功且确认该目录缺失，才按空目录处理。`207` 响应中的权限错误会阻止预览或同步继续写入。

`save-settings` 使用 `config@1` 的 set/clear/keep 操作；`test` 执行 PROPFIND 并清理认证信息。py3-none-any payload 尚未物化，源码工厂/模拟 HTTP 测试不是 runtime、真实服务或发布验收。本轮未真实联网、安装或启动浏览器。

「WebDAV 同步」提供连接保存与测试。操作区使用已保存的连接和同步策略，提供手动上传、下载、文件名比较及孤儿文件扫描与清理。可分别设置启动获取索引、自动下载、自动下载时清理本地独有文件、1–8 路传输并发和手动上传、下载的删除策略。启用多个自动下载目标时会保留本地独有文件，并跳过覆盖冲突。确认、扫描列表和进度由宿主显示。旧宿主仅显示连接表单。

表单保存与连接测试使用按钮事件并保留原生约束校验。运行 `mise exec -- node --test plugins/sync.webdav/tests/test_ui.cjs` 检查表单逻辑。同步区的合成测试在 [共享组件库](../../packages/plugin-openui/README.md)。
