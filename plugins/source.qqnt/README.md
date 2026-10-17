# QQNT SDK2 插件

依赖只有 `ohmymeme-plugin-sdk>=2,<3` 与 Python 标准库。源码、昵称网络请求与一小时 KV 缓存、目录命名/覆盖校验、UI 全部归本包；不导入宿主或邻包。

## 动作和配置

- `inspect`：环境、账号及文件数；可关闭昵称网络查询。
- `pick-path`：手动选择 INI 或数据根并保存；`save-settings` 保存手工输入。
- `import`：提取到任务 workspace，通过 `library.import@1/import_batch` 提交相对路径；图库校验、去重、最终持久化归公共服务。
- `export`：本次显式选择父目录，插件按昵称/账号生成子目录并直接复制；默认拒绝非空目录，`overwrite` 是不可恢复的显式清空授权。不接受前端任意 `output_dir` 参数。拒绝源目录及其父/子目录和路径别名。
- 旧 `qqnt_ini_path` → `ini_path`；`qqnt_userdata_path` → `userdata_path`（优先于 INI），由描述符迁移。旧宿主昵称文件不读取、不删除，新缓存使用自身 `storage@1`。

## 测试和证据边界

`mise exec -- python -m pytest plugins/source.qqnt/tests -q --confcutdir=plugins`

`mise exec -- node --test plugins/source.qqnt/tests/test_ui.cjs`

原 `tests/test_qqnt_import_boundary.py` / `test_qqnt_runtime.py` 的有效语义已转为本包 SDK2 单元覆盖：GB18030、外部保留坏图/非图片、非空目录拒绝、源路径别名/上下级保护、取消不提交、独立工厂、环境账号、相对 staging 与 imported_ids/rejected；图库真实内容校验/去重继续是公共图库服务责任，本包只模拟其结果。旧专属 Bridge 签名和 SDK1 宿主对象测试不再是 SDK2 契约，根文件由主会话统一清理。

UI 测试只使用 Node 内存 DOM/消息桩；没有浏览器、真实账号、网络或真实进程验收。payloads 仅声明目标槽位，本包没有物化的发布 payload，不能声称已经可安装交付。宿主共享专属向导、旧入口与索引/文档由主会话后续迁除。

本次两包合并直接单元结果：Python 63 项、Node UI 10 项通过；两包源码 Ruff/Black 检查通过。其中 QQNT 使用真实 SDK2 `WorkerContext` + `Registrar` 和内存 IPC 桩核对 library 回调、任务身份、相对路径与进度，不代表真实 worker/图库集成验收。
