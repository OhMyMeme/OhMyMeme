# 手机版 QQ SDK3 插件

本包使用 SDK3 描述符及 `ohmymeme.plugins.v3` 入口；公共协议与能力协商见 [SDK 文档](../../packages/plugin-sdk/README.md)。

自包含迁入原宿主 `integrations/imports/adb_qq.py` 的实际用途：检查工具、等待手机授权、主存储/sdcard/TF 卡探测、pull、魔数识别、ZIP 导出。没有额外增加库内导入，不需要宿主 `save_qq_zip`、帮助、版本或专属下载 Bridge。

## 动作和工具

- `inspect`：仅静态检查显式工具，不启动进程或下载；配置已有摘要时必须核对，缺摘要不额外强制。
- `pick-tool`：用户选择完整 Platform Tools 目录内的 adb/adb.exe，插件记录选择时 SHA-256；后续更改需重新选择。完整目录和原生 DLL 由用户保留。
- `help`：返回包内 USB 调试说明与官方工具地址；`save-settings`：只控制是否允许插件自身下载策略。
- `export`：保存框建议名称为 `QQ收藏.zip`，用户本次选择 ZIP 保存位置；任务检查 ADB 版本，使用独立本地端口启动 ADB，拒绝多设备，等待/命令均可取消，清理子进程和独立 ADB server 后再提交 ZIP。创建、关闭临时文件或替换失败时回传错误并保留旧 ZIP。

设置为 `adb_path`、`adb_sha256`、`allow_download`。原流程没有持久化的 ADB 配置字段，故没有捏造旧键映射；原宿主 `.adb` 不隐式读取、移动或删除，也不读取宿主 PATH。旧工具需显式重新选择。

显式 ADB 使用持久 file/execute grant；ZIP 使用本次 operation 的 save/write grant，允许同父目录临时文件与 replace。实际访问前经 `resource@1.path.resolve`，设置保存引用而非路径；旧路径先备份再重选。grant 不是 OS 沙箱，撤权只影响后续 resolve。公共契约见 [SDK 文档](../../packages/plugin-sdk/README.md)。

`resources/adb-policy.json` 保存原上游下载来源（googledownloads.cn 的 Android Platform Tools 国内镜像）、平台 URL、版本状态与已有归档/二进制摘要槽。默认不下载；只有用户显式勾选 `allow_download` 并开始 `export`，且没有可用的显式工具时才获取 ZIP。配置的非空摘要必须核对；缺摘要仍允许用户授权的下载，不伪造摘要、不声称正式 verified release。UI 和进度明确提示原来源及缺完整发布摘要证明。

下载、受控解压和执行都在本次 operation 的 `workspace/tools`，保留完整 `platform-tools` 目录及相邻 DLL/NOTICE，不只拷贝 adb.exe。下载/解压失败或取消会清理本次半成品；任务结束先停止独立 ADB server、排空命令，再清理下载目录。不借宿主 PATH 或 `.adb`，不增加持久缓存、后台下载或宿主工具安装。未来若作为构建 payload 物化，仍需由构建锁和完整分发证据控制，不能用运行时可下载替代发布验收。

## 测试和待验收

`mise exec -- python -m pytest plugins/source.qq-mobile/tests -q --confcutdir=plugins`

`mise exec -- node --test plugins/source.qq-mobile/tests/test_ui.cjs`

保留主存储/sdcard/TF 卡、无命中、超时、取消及已有摘要不符拒绝等语义。复核修正了“新增空 SHA 策略导致下载永久失效”的回归：缺摘要与完整摘要两种下载均用 opener/ZIP/Popen 桩贯穿导出，检查 adb 与依赖 DLL 同目录、版本/启动/停止命令和 ZIP 结果；另覆盖错误 ZIP、缺二进制、错 SHA、下载/解压/启动后取消清理、无授权拒绝和状态查询不下载。所有 subprocess/urlopen/socket 使用桩，未运行真实 ADB、下载或设备操作。

payloads 只是目标槽位，尚未物化；真实 ADB 分发/许可、冻结包、安装、浏览器与设备行为都尚未验收。共享宿主清理、发行索引更新和公共文档由主会话负责。

前次两包组合结果属于迁移阶段记录，不代表本次下载回归闭环。本次仅运行本包直接单元和静态检查，结果随交接记录；未重跑 QQNT，也不据此标记整个 R4 完成。GPL-3.0 全文保存在本包 `LICENSE` 并由 pyproject 声明；这不替代未来 ADB 二进制本身的分发许可证据。

本次下载回归闭环：本包 Python 单元 43 项、Node 内存 UI 单元 6 项通过，Ruff（src/tests）与 Black（src）检查通过。真实网络下载、ADB/设备运行、浏览器、安装和冻结原型均未执行。
