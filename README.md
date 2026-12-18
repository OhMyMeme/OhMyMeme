# OhMyMeme

OhMyMeme 是一个本地桌面表情库。聊天软件的收藏栏满了，就把常用的图收在这里。聊天时按 <kbd>Ctrl</kbd> + <kbd>Alt</kbd> + <kbd>N</kbd> 呼出面板，搜文件名或标签，点一下复制，再粘贴到聊天框。

[下载稳定版](https://github.com/OhMyMeme/OhMyMeme/releases/latest) · [平台兼容性](#平台兼容性) · [插件与同步](#插件与同步) · [从源码运行](#从源码运行) · [反馈问题](https://github.com/OhMyMeme/OhMyMeme/issues)

> 日常使用建议下载稳定版 [0.7.2](https://github.com/OhMyMeme/OhMyMeme/releases/tag/0.7.2)。本页介绍 `architecture-optimization` 分支的 **0.8.3 开发版**。应用内更新只提供稳定版，想体验 SDK3 插件管理和更新功能，请[从源码运行](#从源码运行)。

![OhMyMeme 0.8.0 开发版在 Windows 上的主窗口：左侧为固定分类与目录分组树，顶部居中是搜索栏，主区域展示表情缩略图网格](resource/gallery-windows.png)

## 日常怎么用

### 聊天时随手呼出、发完即走

- **快速选图**　<kbd>Ctrl</kbd> + <kbd>Alt</kbd> + <kbd>N</kbd> 只切换悬浮窗，主图库保持原来的显示、最小化或隐藏状态。主窗弹窗打开期间暂停全局快捷键。在基础设置中可录制或清除快捷键，保存后生效。
- **查找表情**　底栏左侧三个图标分别打开最近使用、收藏夹和全部。向右滚动查看分组名称，点击带 `>` 的名称进入子组，点击 `< 父组名` 返回上一级。固定的顶层分组排在最前，其余按在该组及子组成功使用表情的次数降序排列，子组保留图库顺序。顶部「分组」可以搜索完整路径、固定顶层分组。右键表情可查看所属分组、收藏或在主图库中定位。
- **复制与发送**　Windows 下单击默认复制并尝试粘贴到呼出前的输入框。中键或 Shift + 左键仅复制。可在「设置 → 悬浮窗」选择仅复制或粘贴后按 Enter，也可右键选「立即发送」。启用自动发送后可用 Ctrl + 左键发送。无法确认原窗口和焦点时仅复制。其他系统单击仅复制。
- **复制与拖出**　点一下缩略图，再回到 QQ、微信或其他聊天窗口粘贴。Windows 还支持直接把图拖进聊天框或桌面。
- **返回主图库**　点击悬浮窗右上角的「打开主图库」，或双击 Windows 托盘图标。主窗口的「−」最小化到任务栏，「×」隐藏主窗口。
- **自动收起**　默认在使用成功或点击窗外时收起悬浮窗。点图钉可保持打开，仍可用快捷键收起。在「设置 → 悬浮窗」可调整位置、尺寸记忆、透明度、动图和预览。
- **表情网格**　拖动悬浮窗右下角时，网格按可用宽度增减列数。默认每格约 64–80 像素，可在设置中调整目标宽度。动图默认自动播放，系统开启减少动态效果时静止显示。旧版的「悬停时播放」会一次性切换到自动播放，仍可在设置里选回。
- **启动动画**　首次打开时播放约 2.33 秒的 Lottie 矢量动画，按屏幕刷新节奏插值。点击即可跳过，也可以在设置中关闭。系统开启减少动态效果时会自动跳过。
- **静态大图处理**　复制时可选择缩放为 WebP、转为 GIF 或保留原样。这个设置不会修改图库中的原图，也不会对动图做缩放处理。

### 收集、查找与整理

1. **拖进来就入库：** 把图片文件直接拖进主窗口，或点右上角「更多 → 导入表情包」批量导入文件或整个文件夹。图库按内容哈希去重，同一张图改了文件名也不会重复收录；单张图片限 2560px 最长边与 20MiB 以内。
2. **用自己的话记图：** 右键图片选择「图片信息」，可预览原图、查看文件属性和所属分组，编辑展示名称、图片描述和标签。输入标签后按回车添加，按 Ctrl+Enter 保存。主图库和悬浮窗都能按名称、文件名、描述或标签搜索。修改展示名称不会改动磁盘文件名。描述和标签随整库备份恢复，不写入远端同步清单。
3. **常用图随手找回：** 悬停卡片左上角可快捷收藏，刚用过的图会自动出现在「最近使用」里。
4. **文件夹即分组：** 右键侧栏空白处可新建分组，右键顶层分组可新建子分组。要把图片放进分组，点击「整理」后拖到左侧目标组。习惯用系统文件管理器批量整理目录的，整理完点「更多 → 重新扫描」即可同步回图库。

   在侧边栏右键分组选择「删除」，确认框显示该目录及子目录中的图片总数和未入库数量。其他分组仍在使用的原图会移到保留组。默认「永久删除」会删除目录中其余图片，包括重复图、超尺寸图等未入库图片，无法撤销。文件在后台清理，磁盘空间会稍后释放。

   勾选「仅删除分组」会把所有图片原样移到上一级，重名时自动改名。使用此选项前需先处理子分组。遇到非图片文件、链接或目录联接时会停止操作，请先移出这些内容。预览后目录内容有变化时需重新确认。

   启动、手动重新扫描或目录监听发现未入库图片时，已核实的重复副本会移到应用数据目录的 `scan-quarantine/duplicates/`，最长边超过 2560 像素或文件超过 20 MiB 的图片会移到 `scan-quarantine/oversized/`。图库与应用数据目录不在同一磁盘时，隔离区位于图库旁的 `<图库文件夹名>-scan-quarantine/`。保留原目录层级，重名自动改名。可从这里取回原文件，隔离区不随图库备份或同步。扫描不会移动从图库外拖入或导入的源文件。

5. **批量挑选与排序**　点击图片总数右侧的「整理」，可点选、框选或批量删除表情。把单张或已选的多张表情拖到左侧分组或子分组，默认从当前分组移动到目标组，其他分组仍保留。按住 <kbd>Ctrl</kbd> 松手则复制到目标组，保留原组并共用一份原图。拖动中可随时按下或松开 <kbd>Ctrl</kbd>，鼠标旁会显示「移动」或「复制」。也可聚焦目标组，按 <kbd>Ctrl</kbd> + <kbd>Enter</kbd> 复制。底栏显示目标组、张数和处理进度。网格内拖动可调整显示顺序，选中一张时可用 <kbd>Alt</kbd> + <kbd>↑</kbd> 或 <kbd>Alt</kbd> + <kbd>↓</kbd> 微调位置。

   父分组也会显示子组图片。拖动时优先移出当前组，图片只在子组中时从对应子组移出。从「全部」、收藏夹或最近使用拖出时，按每张原图所在的目录确定来源。如果有多个分组且无法确定来源，就保留已有归属。未分类图片首次加入分组后会离开未分类列表。

   想让动图一直排在静图前面，在面包屑右侧点「排序」，开启「动图优先」。拖动手柄或聚焦手柄按 ↑ / ↓，可调整图片类型、收藏、标签、分组的优先级。排序自动保存在本机。「筛选」可临时限定图片类型、格式、收藏和标签状态。恢复默认排序并清空筛选后可继续手动排序。详见[图库排序与筛选](docs/gallery-sort-filter.md)。

## 本地存储与整库备份

基础图库完全离线工作，不登录账号、不装任何插件也能正常收图、分类、搜索与发送。所有图片默认留在你的电脑上，远端同步与局域网传输只在你主动安装并启用对应插件后才会工作。

- **自定义图片目录：** 可以在设置里把原图目录改到其他磁盘分区；数据库和缩略图缓存仍留在默认数据目录中。
- **换机整库备份：** 在设置页创建备份 ZIP，会一次打包原图目录结构、分组、标签、收藏和自定义排序。在新电脑上恢复时要求目标图库为空，建议确认新机恢复正常后再清理旧电脑上的原始图库。

<details>
<summary>各平台默认数据目录与配置目录</summary>

| 平台 | 默认数据目录 | 默认配置目录 |
| --- | --- | --- |
| Windows | `%LOCALAPPDATA%\OhMyMeme` | `%APPDATA%\OhMyMeme` |
| macOS | `~/Library/Caches/OhMyMeme` | `~/Library/Application Support/OhMyMeme` |
| Linux | `~/.local/share/OhMyMeme` | `~/.config/OhMyMeme` |

原图默认存放在数据目录的 `cache/` 下。Linux 会优先读取 `XDG_DATA_HOME` 和 `XDG_CONFIG_HOME`。使用系统清理工具清空缓存前，请先确认图库路径并做好备份。

</details>

## 平台兼容性

以下评估基于本分支的源码和已有测试。Windows x64 已在隔离环境中验证部分桌面操作，macOS 和 Linux 尚未完成真机验收。

✅ 已实现　⚠️ 部分支持或有使用限制　❌ 暂不支持

| 功能 | Windows | macOS | Linux X11 | Linux Wayland |
| :--- | :---: | :---: | :---: | :---: |
| 图库管理 | ✅ | ✅ | ✅ | ✅ |
| 搜索、标签、分组 | ✅ | ✅ | ✅ | ✅ |
| 图片导入、去重 | ✅ | ✅ | ✅ | ✅ |
| 自定义排序、框选 | ✅ | ✅ | ✅ | ✅ |
| 本地备份与恢复 | ✅ | ✅ | ✅ | ✅ |
| 自定义存储目录 | ✅ | ✅ | ✅ | ✅ |
| 静态图片复制 | ✅ | ✅ | ⚠️ | ⚠️ |
| GIF 动图复制 | ✅ | ⚠️ | ⚠️ | ⚠️ |
| WebP 动图复制 | ✅ | ⚠️ | ⚠️ | ⚠️ |
| 全局快捷键 | ✅ | ⚠️ | ✅ | ❌ |
| 快捷键在鼠标位置呼出 | ✅ | ❌ | ❌ | ❌ |
| 系统托盘 / 菜单栏 | ✅ | ❌ | ❌ | ❌ |
| 原生窗口拖动 | ✅ | ❌ | ✅ | ✅ |
| 窗口大小调整 | ✅ | ⚠️ | ✅ | ✅ |
| 拖拽表情到外部应用 | ✅ | ❌ | ❌ | ❌ |
| 开机自启动 | ✅ | ⚠️ | ⚠️ | ⚠️ |
| 软件更新 | ✅ | ⚠️ | ⚠️ | ⚠️ |
| 插件管理系统 | ✅ | ⚠️ | ⚠️ | ⚠️ |
| 独立插件安装包 | ✅ | ⚠️ | ⚠️ | ⚠️ |
| 安装包构建 | ✅ | ✅ | ✅ | ✅ |

- **Windows**（x64，EXE）在支持 Per-Monitor V2 的系统上，开发版会跟随窗口所在显示器的缩放比例调整界面。悬浮窗可在鼠标附近、上次位置或固定位置打开。复制 GIF 或 WebP 后能否保留动画，取决于接收应用。
- **macOS**（Apple Silicon / Intel，DMG）需要系统授权才能监听全局快捷键。标题栏可拖动，使用应用自身的移动逻辑。剪贴板保留 GIF 原始数据，动画 WebP 只复制首帧。
- **Linux**（x86_64 / ARM64，AppImage、DEB、RPM）的应用内更新只提供 AppImage。X11 下复制图片需要 `xclip`。Wayland 下可能只复制文件路径，快捷键也只能收到部分 XWayland 应用的输入，无法在整个桌面可靠呼出窗口。

macOS 和 Linux 目前没有托盘入口。请先确认快捷键能呼出悬浮窗并从中打开主图库，再隐藏主窗或开启静默启动。快捷键不可用时建议使用最小化。

## 插件与同步

支持图片右键菜单的插件可在主图库中直接使用。右键已选图片时，动作作用于整组选图。右键其他图片时，只处理该图。已启动的扩展任务可在「更多 → 扩展任务」查看。

开发版安装并启用支持 `search-provider` v1 的插件后，在主窗口输入一句描述，点击「扩展搜索」，或右键一张图库图片选择「以图搜图」。在弹窗中选好提供方，点击「搜索」才会提交。普通关键词搜索仍在本机执行。结果按插件给出的相关性排列，最多显示 100 张，点击图片即可复制，图库原有排序不变。

使用前请核对插件的隐私说明，查询文字或参考图片可能会发往模型服务。[AI 识图助手](plugins/ai.assistant/README.md) 分别控制远端文本与图片外发授权。它将查询或参考图转换为概念，在本机匹配已有描述和标签。没有描述和标签的图片需要先打标。

0.8.0 将第三方平台导入、云端同步和局域网互联都拆分为按需安装的插件，宿主本身只保留通用的图库能力：

| 使用场景 | 官方可选插件 |
| --- | --- |
| 从聊天或社交软件收集表情 | QQNT、手机版 QQ（ADB）、Telegram、抖音、微信 |
| 在多台电脑之间备份和同步 | FTP / 显式 FTPS、WebDAV、S3 / OSS、Cloudflare R2 |
| 在同一局域网设备间直接传输 | 局域网互联（LAN） |

开发版支持[按批次导入贴纸和图库多分组](docs/telegram-sticker-import.md)。同一张图片可以加入多个分组，各组独立排序，磁盘只保存一份原图。在分组内删除时，其他分组仍可使用这张图片。从「全部表情」永久删除会影响所有分组。跨机器迁移请使用图库备份，单独复制原图目录无法恢复额外的分组关系。

### 安装与更新插件

打开主窗口右上角「更多 → 插件」，点击「浏览官方插件」（或在来源列表选择官方仓库），挑选需要的插件点击「安装」，确认来源与所需权限后按提示重启生效。后续可在**已安装插件详情 → 检查更新**中查看新版本；若插件是通过本地 ZIP 安装的，检查更新时可能需要手动指定对应仓库。

- **当前可用包范围：** 在目前的[官方发行索引](https://github.com/OhMyMeme/OhMyMeme-Plugins/blob/main/index.json)中，FTP 和 WebDAV 提供通用 Python 包（仍需匹配兼容的插件运行时），其余八个插件目前提供 Windows x64 预览包。各插件的详细说明、依赖和限制见[官方插件仓库](https://github.com/OhMyMeme/OhMyMeme-Plugins)。
- **权限与手动校验：** 插件在独立子进程中以当前系统用户权限运行，请只安装你信任来源的包。手动安装时，请从[插件发行页](https://github.com/OhMyMeme/OhMyMeme-Plugins/releases)下载对应平台的插件 ZIP，并用同版本的 `SHA256SUMS.txt` 核对摘要；GitHub 自动生成的 Source code 压缩包不能直接安装。

### 同步前先看差异

启用同步插件并保存连接后，打开「更多 → 同步面板」上传、下载或查看同步进度和最近一次结果。所有同步连接共用这个入口。上传可以勾选多个目标逐一预览，下载一次选择一个目标。手动同步时，请先核对预览中的新增、覆盖和删除项。默认保留本地与远端各自独有的文件。

提供菜单工具的插件在「更多 → 扩展工具」中各显示一个「插件名面板」。打开面板后可选择该插件提供的操作。

> **从旧版升级**　开发版使用数据库 v6。升级 v5 图库前，程序会请求确认并备份。普通单组图库仍使用 v5 同步清单，跨目录共享图片时使用 v6。首次将远端 v5 清单升级到 v6 须手动预览并确认，旧索引保存在 `data_dir/sync-index-backups/`。其他设备需升级后才能读取 v6。回退时请恢复同一时间点的数据库、原图与索引。

> **使用图片信息前**　如果可能退回旧版，请先在旧版创建整库备份。新版首次打开 v6 图库时会自动补建图片描述表，早期 v6 客户端会拒绝打开含此表的图库。回退需使用升级前的备份。
>
> 新的图库迁移快照不复制 `data_dir/plugin-environments` 下的托管 Python 环境。恢复这些快照时，当前环境会保留在原位置。包含环境目录的旧快照仍按原清单恢复。

远端索引为 v2、v3 或 v4 时，请在有本地表情的新版客户端打开「更多 → 同步面板 → 上传到远端」。核对覆盖和删除数量后确认升级。程序先把原始 `meme-index.json` 备份到本机数据目录的 `sync-index-backups/`，再上传。备份失败会停止上传。远端独有图片默认保留，旧版收藏和标签仅保存在原始索引备份中。升级完成后，其他新版客户端就能下载。

索引备份不含图片。如需回退，先停止各设备同步，保留当前远端索引，再把对应备份恢复为远端 `meme-index.json`。若上传时覆盖或删除了图片，还需另行恢复对应的原图。

## 从源码运行

开发版使用 [Git](https://git-scm.com/) 和 [mise](https://mise.jdx.dev/) 管理工具链，项目锁定了 Python 3.12、Node.js 22、uv 和 npm。按以下步骤克隆本分支并启动：

```bash
git clone --branch architecture-optimization --recurse-submodules https://github.com/OhMyMeme/OhMyMeme.git
cd OhMyMeme
mise install python uv node npm --locked
mise run setup
mise run run
```

首次运行 `mise run run` 会自动下载并校验独立的插件运行时，随后在缺少前端构建产物时自动编译界面。

- **Windows：** 需要系统具备 WebView2 运行时。
- **Linux：** 界面基于 GTK 与 WebKitGTK，需提前安装对应的系统库，并确保项目 Python 环境可以导入 `gi` 和 `WebKit2`（具体系统包清单可参考 [Linux 构建工作流](.github/workflows/build.yml)）。

### 维护 `plugins/` 子模块

`plugins/` 以 Git 子模块形式指向官方插件仓库的固定提交。只下载 GitHub 的主仓源码压缩包会缺少插件源码和打包工具。已有本地仓库在拉取更新或切换分支后，请同步更新子模块：

```bash
git submodule update --init --recursive
git submodule status
```

检出源码本身不会自动安装任何插件。如果你需要修改插件代码，请先在 `plugins/` 目录内新建分支、提交并推送到插件仓库，再回到主仓运行 `git add plugins` 更新子模块引用；公共 SDK（`packages/plugin-sdk`）与共享界面组件（`packages/plugin-openui`）仍在主仓维护。

## 参与开发

欢迎提交 Issue 或 Pull Request。提交前请先阅读对应文档了解目录边界和契约约定：

| 文档入口 | 说明 |
| --- | --- |
| [项目结构](docs/project-structure.md) · [开发约定](AGENTS.md) | 宿主分层、代码规范、目录职责与质量门禁 |
| [Python SDK](packages/plugin-sdk/README.md) · [OpenUI](packages/plugin-openui/README.md) | 插件开发、权限声明、配置模式与内置界面构建 |
| [仓库索引](docs/plugin-repositories.md) · [进程协议](docs/plugin-worker-protocol.md) | 插件仓库索引格式、安装校验与宿主通信协议 |
| [版本验收记录](docs/architecture-redesign-2026-11.md#26-合并前收尾计划2026-12-12) | 当前分支已验证范围与待验证事项 |

常用开发与检查命令：

- 运行 `mise tasks ls` 查看所有项目任务。
- 运行 `mise run check` 执行主仓 lint、类型检查、单测与契约检查；运行 `mise run test-sdk` 单独测试插件 SDK。
- 枚举子模块内的插件，或为单个插件创建隔离环境运行测试：

```bash
mise exec -- python plugins/tools/build.py inventory
mise exec -- python plugins/tools/build.py checks qa --plugin source.qqnt --execute
```

### CI 输入与交付

<details>
<summary>维护者构建命令、独立运行时与离线插件输入说明</summary>

在目标系统上检出主仓及固定版本的插件子模块，运行以下命令。最后一行用示例标签指定版本，产物写入 `dist/`。

```sh
git submodule update --init --recursive
mise install --locked python uv node npm
mise run setup
mise run build-frontend
mise run build -- --tag prerelease-0.8.3
```

Linux 需先按工作流安装系统库，并将最后一行换成 `mise exec -- uv sync --locked --group build`、`mise exec -- uv pip install PyGObject`、`mise exec -- uv run --no-sync --group build python scripts/build.py --tag prerelease-0.8.3`，以保留额外安装的 GTK 绑定。

推送 `release-X.Y.Z` 或 `prerelease-X.Y.Z` 标签会触发 [Build](.github/workflows/build.yml)。三段均为十进制数字，安装版本取 `X.Y.Z`，完成后恢复源码。两个渠道使用相同的数字版本，同号预发布版不会收到同号正式版的升级提示。手动运行 Build 并选择分支时使用源码版本，同时执行托管运行器上的安装或启动检查。

在 Actions → Build → 对应运行 → Artifacts 下载五份归档，保留期设为 30 天，受仓库策略限制。Windows x64 提供安装 EXE，Linux x86_64 和 aarch64 各提供 AppImage、deb、rpm，macOS arm64 和 x86_64 各提供 DMG。解压后在 GitHub Releases 选择原标签，手动上传安装包，预发布时勾选 **Set as a pre-release**。Build 和 Nightly 都只上传 Actions 产物。

在目标操作系统上运行 `mise run build`，任务会自动加载含 PyInstaller 的 `build` 依赖组。默认打包携带独立插件运行时；若只需要基础图库，可运行 `mise run build -- --base-only`。Windows 冻结打包需要 CMake 和 Visual Studio C++ 构建工具，生成安装程序还需 Inno Setup 的 `ISCC.exe`；Linux 另需 PyGObject，完整系统依赖与步骤见 [Build 工作流](.github/workflows/build.yml)。

[Build](.github/workflows/build.yml) 与 [Nightly](.github/workflows/nightly.yml) 工作流默认按 `mise.lock` 组装独立运行时。若使用预制运行时，需同时提供 `WORKER_RUNTIME_<平台>_URL` 和 `WORKER_RUNTIME_<平台>_SHA256`，平台键包括 `WINDOWS_X64`、`LINUX_X86_64`、`LINUX_AARCH64`、`MACOS_ARM64`、`MACOS_X86_64`。对应 HTTPS ZIP 根目录须包含 `runtime.json` 及完整库存文件，Unix 解释器须保留可执行权限。

[插件工作流](.github/workflows/plugins.yml) 读取 `PLUGIN_INPUT_URL` / `PLUGIN_INPUT_SHA256`（夜间构建读取 `NIGHTLY_PLUGIN_INPUT_URL` / `NIGHTLY_PLUGIN_INPUT_SHA256`）。离线归档根目录的 `revision` 必须填写工作流检出的**主仓完整提交号**（该提交同时锁定 SDK 与插件子模块），每个目标目录下须包含 `<插件 ID>/<tag>/payload.lock.json`、同级 `wheelhouse/` 及锁文件引用的许可文件。

自动组装按平台校验 CPython 和 uv 的归档摘要，将带 `venv` 的完整 Python、标准库、SDK3、uv 和 Windows 原生启动器打入独立的 `worker-runtime`。预制运行时用于标签构建时也须声明 `managed_environment` 并带可执行的 uv。无需复制开发机 `.venv`。插件单独分发，离线 ZIP 自带依赖，托管插件安装时由内置 Python 和 uv 创建独立环境，下载依赖可能需要联网。

预制运行时中的 SDK 版本须与构建时的宿主 API 一致。源码运行遇到 `runtime_sdk_incompatible` 时，可用 `mise run prepare-runtime` 按源码更新开发缓存。若自行提供了 `src/worker-runtime/`，该目录优先，须自行更新其中的完整运行时。`runtime_sdk_invalid` 表示 SDK 版本声明或库存未通过校验。

</details>

## 反馈与许可

使用中遇到问题或有功能建议，欢迎在 [Issues](https://github.com/OhMyMeme/OhMyMeme/issues) 反馈。为了更快定位，请尽量附上应用版本、操作系统（Linux 请注明 X11 或 Wayland）、复现步骤和预期表现；涉及插件的问题请同时提供插件版本，并注意遮盖账号、令牌和个人目录路径。

QQ 交流群：**891636253** · [贡献者列表](https://github.com/OhMyMeme/OhMyMeme/graphs/contributors) · [GPL-3.0 开源许可证](LICENSE)
