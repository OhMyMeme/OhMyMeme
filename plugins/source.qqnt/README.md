# QQNT SDK3 插件

本包使用 SDK3 描述符及 `ohmymeme.plugins.v3` 入口；公共协议与能力协商见 [SDK 文档](../../packages/plugin-sdk/README.md)。

依赖 SDK3 与 Python 标准库。源码、昵称网络请求与一小时 KV 缓存、目录命名/覆盖校验、UI 全部归本包；不导入宿主或邻包。

## 动作和配置

- `inspect`：打开面板即检测账号和文件数。优先使用手动选择的目录，否则使用当前用户文档下的 `Tencent Files`。Windows 通过系统获取个人和公共文档位置，默认 INI 为公共文档下的 `Tencent/QQ/UserDataInfo.ini`。安装时列出这两处只读访问。仅检测到一个账号时自动选中，多个账号时由用户选择。联网查昵称只在点击后执行。
- `pick-path`：手动选择 INI 或数据目录。选定并校验成功后立即保存该目录或文件的授权引用，重新打开时可继续使用。取消选择保留原值。INI 的 `UserDataSavePath` 只提供目录提示，仍需手动选择数据目录。
- `import`：提取到任务 workspace，通过 `library.import@1/import_batch` 提交相对路径；图库校验、去重、最终持久化归公共服务。
- `export`：本次显式选择父目录，插件按昵称/账号生成子目录并直接复制；默认拒绝非空目录，`overwrite` 是不可恢复的显式清空授权。不接受前端任意 `output_dir` 参数。拒绝源目录及其父/子目录和路径别名。
- 旧 `qqnt_ini_path`、`qqnt_userdata_path` 的绝对路径先备份，迁移后须重新选择，不能自动签发授权。旧宿主昵称文件不读取、不删除，新缓存使用自身 `storage@1`。

目录选择使用持久 directory/read grant；导出父目录使用本次 operation 的 directory/write grant，实际访问前通过 `resource@1.path.resolve` 解析。授权不是 OS 沙箱，撤权只影响后续解析。公共契约见 [SDK 文档](../../packages/plugin-sdk/README.md)。

## 测试和证据边界

`mise exec -- python -m pytest plugins/source.qqnt/tests -q --confcutdir=plugins`

`mise exec -- node --test plugins/source.qqnt/tests/test_ui.cjs`

包内单元覆盖 GB18030、非空目录拒绝、源路径保护、取消不提交、环境账号与相对 staging；图库真实校验和去重由公共服务负责，测试只模拟其结果。

UI 测试只使用 Node 内存 DOM/消息桩；没有浏览器、真实账号、网络或真实进程验收。payloads 仅声明目标槽位，本包没有物化的发布 payload，不能声称已经可安装交付。宿主共享专属向导、旧入口与索引/文档由主会话后续迁除。

包内 `WorkerContext`、`Registrar` 和内存 IPC 桩覆盖公共回调，不代表真实 worker/图库集成验收。
