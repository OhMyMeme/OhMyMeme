# OhMyMeme

把散落在不同文件夹里的表情包放进一个本地图库。聊天时按 <kbd>Ctrl</kbd> + <kbd>Alt</kbd> + <kbd>N</kbd> 呼出面板，搜文件名或标签，点一下复制，回到聊天框粘贴。

[下载稳定版](https://github.com/OhMyMeme/OhMyMeme/releases/latest) · [平台兼容性](#平台兼容性) · [官方插件](https://github.com/OhMyMeme/OhMyMeme-Plugins) · [从源码运行](#从源码运行) · [反馈问题](https://github.com/OhMyMeme/OhMyMeme/issues)

> 本页介绍 `architecture-optimization` 分支的 **0.8.0 开发版**。当前稳定版为 [0.7.2](https://github.com/OhMyMeme/OhMyMeme/releases/tag/0.7.2)。如果你想试用下文的 SDK3 插件管理和检查更新，请从本分支运行。

![OhMyMeme 开发版在 Windows 上的主窗口，左侧是分组，右侧是搜索框和 18 张示例表情](resource/gallery-windows.png)

## 第一次使用

1. **导入图片。** 把图片拖进窗口，或选择「更多 → 导入表情包」导入文件或整个文件夹。图库会按内容去重，同一张图换了文件名也只收录一次。
2. **给表情起个好记的名字。** 右键选择「打标签」，加上“收到”“下班”这样的关键词。搜索时可以同时按分组和标签筛选。
3. **发到聊天里。** 单击图片复制，再到聊天框粘贴。用全局快捷键呼出的面板会在复制成功后自动隐藏，可以在设置中关闭。Windows 还可以把图片直接拖到聊天窗口或桌面。

基础图库可以离线使用，无需安装插件。图片默认保存在本机，远程同步和局域网传输需要单独启用。

### 整理和备份

- **常用表情**可以收藏，也可以从「最近使用」找回。打开标题栏的「整理」后，可以框选、多选和拖动排序。只选一张时，用 <kbd>Alt</kbd> + <kbd>↑</kbd> 或 <kbd>Alt</kbd> + <kbd>↓</kbd> 微调位置。
- **分组对应磁盘文件夹。** 在应用里移动表情或重命名分组，会同步移动图库里的文件。用文件管理器整理后，可以通过「更多 → 重新扫描」刷新图库。
- **换电脑前**，在设置中创建备份 ZIP。备份包含原图、分组、标签、收藏和排序。恢复要求目标图库为空，建议先保留原电脑上的图库，确认恢复成功后再清理。

<details>
<summary>在哪里找到图库和配置？</summary>

| 平台 | 默认数据目录 | 默认配置目录 |
| --- | --- | --- |
| Windows | `%LOCALAPPDATA%\OhMyMeme` | `%APPDATA%\OhMyMeme` |
| macOS | `~/Library/Caches/OhMyMeme` | `~/Library/Application Support/OhMyMeme` |
| Linux | `~/.local/share/OhMyMeme` | `~/.config/OhMyMeme` |

原图默认在数据目录的 `cache/` 下。自定义图片存储位置后，数据库和缩略图仍在数据目录。Linux 会优先使用 `XDG_DATA_HOME` 和 `XDG_CONFIG_HOME`。清理系统缓存前，请先确认图库位置并备份。

</details>

## 平台兼容性

下表说明本分支的实现范围。Windows x64 已在隔离环境中验证部分桌面操作。macOS 和 Linux 有构建流程，完整桌面交互及安装升级仍待实机验证。

| 平台 | 安装包与架构 | 呼出与窗口 | 图片复制和拖出 |
| --- | --- | --- | --- |
| Windows | EXE，x64 | 全局快捷键、系统托盘、原生标题栏拖动，可在鼠标所在屏幕呼出 | GIF 和 WebP 可提供原始数据及文件路径，支持向外拖出文件 |
| macOS | DMG，Apple Silicon / Intel | 全局快捷键需要系统授权，无菜单栏托盘，窗口用屏幕坐标移动 | 原生剪贴板提供 PNG、TIFF 和 GIF 原始数据。动画 WebP 仅提供静态首帧，暂不支持向外拖出 |
| Linux X11 | AppImage、DEB、RPM，x86_64 / ARM64 | 支持全局快捷键和 GTK 原生拖动，无系统托盘 | 图片复制依赖 `xclip`，暂不支持向外拖出 |
| Linux Wayland | 同 Linux X11 | 由合成器移动窗口。快捷键仅能收到部分 XWayland 应用的事件，无系统托盘 | 原生 Wayland 图片复制仍有限制，可能只复制文件路径，暂不支持向外拖出 |

动图能否粘贴为动画取决于接收应用。在 macOS 和 Linux 上，建议先确认快捷键能重新呼出窗口，再启用静默启动。Wayland 下请优先使用普通启动。

## 安装和更新插件

| 想做什么 | 可选插件 |
| --- | --- |
| 从其他应用导入或提取表情 | QQNT、手机版 QQ、Telegram、抖音、微信 |
| 在多台电脑间同步 | FTP / 显式 FTPS、WebDAV、S3、Cloudflare R2 |
| 在同一局域网内传输 | LAN 设备互联 |

打开「更多 → 插件」，选择「浏览官方插件」或在来源中选择官方仓库。选中插件后点击「安装」，核对来源和权限，按提示重启。以后在**已安装插件详情 → 检查更新**中查看新版本。通过本地 ZIP 安装的插件可能需要手动选择仓库。

当前[官方发行索引](https://github.com/OhMyMeme/OhMyMeme-Plugins/blob/main/index.json)中，FTP 和 WebDAV 提供通用 Python 包，其余八个插件提供 Windows x64 预览包。通用包仍需要兼容的插件运行时。具体版本、依赖和操作说明见[官方插件仓库](https://github.com/OhMyMeme/OhMyMeme-Plugins)。

插件进程以当前用户权限运行，请只安装信任的来源。手动安装时，从[插件发行页](https://github.com/OhMyMeme/OhMyMeme-Plugins/releases)下载对应平台的插件 ZIP，并用同一版本的 `SHA256SUMS.txt` 核对。GitHub 的 Source code 压缩包不能直接安装。

### 同步前先看差异

启用同步插件并保存连接后，从「更多」发起上传或下载。上传可以选择多个目标，下载一次选择一个。先核对预览中的新增、覆盖和删除项。默认保留本地和远端各自独有的文件。

> **从旧版迁移时请先备份。** 启动时若检测到旧图库，会在确认后先备份再升级。此分支使用 v5 同步清单，旧客户端可能读不了。旧 v4 远端需先迁移或通过上传升级。回退时请恢复升级前的备份。

## 从源码运行

安装 [Git](https://git-scm.com/) 和 [mise](https://mise.jdx.dev/)，使用下面的命令检出本分支和对应的插件源码。项目锁定 Python 3.12、Node.js 22、uv 和 npm。

```bash
git clone --branch architecture-optimization --recurse-submodules https://github.com/OhMyMeme/OhMyMeme.git
cd OhMyMeme
mise install python uv node npm --locked
mise run setup
mise run run
```

首次启动会下载并校验独立的插件运行时。Windows 需要 WebView2。Linux 使用 GTK 和 WebKitGTK，需安装相应系统库，并确保项目 Python 环境可以导入 `gi` 和 `WebKit2`。可参考 [Linux 构建环境](.github/workflows/build.yml)。

**已有检出**在拉取分支或切换提交后执行以下命令。`plugins/` 是 Git 子模块，主仓只记录插件仓库的固定提交。仅下载主仓源码 ZIP 会缺少插件构建工具。

```bash
git submodule update --init --recursive
git submodule status
```

检出源码不会自动安装插件。要修改插件，请先在 `plugins/` 中创建分支、提交并推送，再回到主仓执行 `git add plugins` 提交新引用。SDK 和共享 UI 组件继续在主仓维护。

## 参与开发

| 入口 | 内容 |
| --- | --- |
| [项目结构](docs/project-structure.md) · [开发约定](AGENTS.md) | 宿主分层、目录职责和测试入口 |
| [Python SDK](packages/plugin-sdk/README.md) · [OpenUI](packages/plugin-openui/README.md) | 编写插件、声明权限和构建界面 |
| [仓库索引](docs/plugin-repositories.md) · [进程协议](docs/plugin-worker-protocol.md) | 分发、安装校验和宿主通信 |
| [当前版本验收记录](docs/architecture-redesign-2026-11.md#26-合并前收尾计划2026-12-12) | 已验证范围与待验证事项 |

运行 `mise tasks ls` 查看任务。`mise run check` 执行主仓质量检查，`mise run test-sdk` 单独检查 SDK。以下命令列出插件并对单个插件运行隔离测试。

```bash
mise exec -- python plugins/tools/build.py inventory
mise exec -- python plugins/tools/build.py checks qa --plugin source.qqnt --execute
```

### CI 输入与交付

<details>
<summary>维护者使用的构建命令、运行时与离线输入</summary>

在目标操作系统上运行 `mise run build`，该任务会加载包含 PyInstaller 的 `build` 依赖组。默认携带独立运行时，`mise run build -- --base-only` 只构建基础图库。Windows 需要 CMake 和 Visual Studio C++ 构建工具，制作安装包还需要 Inno Setup 的 `ISCC.exe`。Linux 另需 PyGObject，系统依赖和打包命令见 [Build 工作流](.github/workflows/build.yml)。

[Build](.github/workflows/build.yml) 和 [Nightly](.github/workflows/nightly.yml) 默认根据 `mise.lock` 组装运行时。自定义输入需同时设置 `WORKER_RUNTIME_<平台>_URL` 和 `WORKER_RUNTIME_<平台>_SHA256`。平台键为 `WINDOWS_X64`、`LINUX_X86_64`、`LINUX_AARCH64`、`MACOS_ARM64`、`MACOS_X86_64`。HTTPS ZIP 根目录需包含 `runtime.json` 和完整库存，Unix 解释器需保留执行权限。

[插件工作流](.github/workflows/plugins.yml) 使用 `PLUGIN_INPUT_URL` 和 `PLUGIN_INPUT_SHA256`，夜间构建使用 `NIGHTLY_PLUGIN_INPUT_URL` 和 `NIGHTLY_PLUGIN_INPUT_SHA256`。离线归档根目录的 `revision` 填写工作流检出的**主仓完整提交号**，该提交同时固定 SDK 和插件子模块。每个目标需要 `<插件 ID>/<tag>/payload.lock.json`、同级 `wheelhouse/` 及锁引用的许可文件。

构建产物可在 Actions 中查看。正式版和预览版分别发布，真实安装、桌面操作及设备连接需单独验收。

</details>

## 交流与许可

遇到问题请在 [Issues](https://github.com/OhMyMeme/OhMyMeme/issues) 中附上应用版本、操作系统、复现步骤和预期结果。Linux 用户请注明 X11 或 Wayland。反馈插件问题时请附插件版本，并遮盖账号、令牌和私人路径。

QQ 交流群 **891636253** · [贡献者](https://github.com/OhMyMeme/OhMyMeme/graphs/contributors) · [GPL-3.0 许可证](LICENSE)
