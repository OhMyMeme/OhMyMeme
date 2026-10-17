# S3 / OSS（SDK2）

本包独立拥有 S3 设置、密钥、校验、中文 iframe、`s3_*` 迁移和网络实现，不导入宿主或其他插件。服务 `store` 返回独立 `S3Backend`，配置来自本 namespace，远端路径相对对象前缀。`save-settings` 经 `config@1` 提交显式 secret 操作，`test` 连接后检查 bucket 并关闭。

保留 OSS 默认 SigV2、可选 SigV4、virtual/path 寻址、分页、流关闭及 multipart 完成/中止。两项凭据必须明确配置，不使用环境凭据链。boto3/botocore 由本插件 pyproject 声明，运行期不借宿主依赖。

平台 payload 槽位尚未物化，不能依据源码工厂或本地开发环境宣称可用。已有 `tests/runtime_probe.py` 原样保留，本轮只运行 fake boto/socket 单元测试，不访问云、不安装或冻结。
