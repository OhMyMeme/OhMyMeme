# Cloudflare R2（SDK2）

R2 自持配置、校验、中文设置 iframe、`r2_*` 迁移和全部网络代码，不导入 S3 插件或宿主。服务 `store` 从本 namespace 的明文 settings 创建独立 `R2Backend`，连接选项目前为空对象，远端路径相对本插件的对象前缀。

默认 endpoint 按账号派生，region 为 auto，固定 SigV4；保留自定义 endpoint、virtual/path、multipart 完成与中止、分页及响应流关闭。凭据必须显式配置，关闭后撤销会话快照。boto3/botocore 由本包声明。

平台 payload 仍未物化，缺 inventory/runtime 必须静态不可用。源码注册和 mock 测试不是运行环境可用或发布通过证明。保留原有 runtime probe 文件；本轮不真实联网、安装、启动进程或冻结。
