# OhMyMeme

轻量化跨平台表情包管理系统 — 突破表情包上限，快捷键呼出、搜索即复制。

### **QQ交流群：891636253**

<a href="https://apps.microsoft.com/detail/9PD2TD8H8ZH0?referrer=appbadge&mode=full" target="_blank"  rel="noopener noreferrer">
	<img src="https://get.microsoft.com/images/zh-cn%20dark.svg" width="200"/>
</a>

[**从Release下载**](https://github.com/OhMyMeme/OhMyMeme/releases/latest)

![picture](https://raw.githubusercontent.com/OhMyMeme/OhMyMeme/refs/heads/dev/resource/picture.gif)

## 功能

- **系统托盘运行** — 最小化资源占用，后台常驻
- **单实例运行** — 重复启动自动检测已有实例并退出，避免数据冲突
- **全局快捷键** — 默认 `Ctrl+Alt+N`；主窗口在前台时隐藏，否则显示并激活；热键失效自动修复，无需重启软件
- **图片列表缩放** — 在主窗口图片列表中按住 `Ctrl`，滚轮向上放大、向下缩小，按 `Ctrl+0` 恢复默认大小。缩放档位保存在本机，重启后保留，不参与同步。
- **表情管理** — 导入 / 搜索 / 标签 / 收藏 / 多级分组（最多 3 层）
- **悬停放大预览** — 鼠标悬停 0.5s 浮出完整原图，设置页可关闭
- **一键复制** — 点击表情包自动复制到剪贴板（GIF 保留动画）；开启自动隐藏后，复制成功自动隐藏
- **批量操作** — 多选模式下批量加组 / 移动 / 打标签 / 删除
- **原生文件拖拽** — 关闭拖拽排序后，表情可直接拖到 QQ/微信等外部应用
- **复制处理** — 默认仅把副本后缀改为 `.gif`（不转码、内容不变）；也可选择不处理 / WebP 缩放 / 转 GIF / 转 GIF 隐写原图（可无损还原）；可避免输出 WebP 以兼容微信等应用
- **多种导入** — 窗口拖放、文件夹导入（可自动建同名分组，并按原始文件夹层级建子分组，超过两级弹窗确认后并入所属上级子分组）
- **重复表情自动定位** — 拖入已存在的表情时不再只提示「已存在」，而是自动回到「全部」列表、翻到它所在的页并高亮该卡片；相似图选择「保留旧图」也会定位到那张旧图
- **右键菜单** — 重命名 / 收藏 / 打标签 / 添加分组 / 导出 / 删除；卡片悬停快捷收藏
- **标签** — 多标签交集筛选，搜索同时匹配文件名与标签名
- **GIF 动图** — 网格内自动播放，设置中可关闭
- **分组筛选** — 收藏夹/自定义分组，可与标签、搜索叠加；「未分类」分组自动汇总未分组表情；子分组支持右键「隐藏」（仅侧栏收起，主页文件夹卡仍显示）
- **排序切换** — 搜索框左侧一键切换 manifest 正/反向、显示名称 A-Z/Z-A（中文按拼音），重启后保留；导入后默认按自然序（数字按数值、中文按拼音），与 A-Z 一致
- **拖拽入组** — 拖拽排序模式下，表情可直接拖入左侧分组/子分组或主页子分组文件夹卡，快速调整归属
- **侧边栏滑动手势** — 左缘右滑展开、侧栏内左滑折叠
- **本地缓存** — 缩略图+原图双层缓存，离线可用；启动自动扫描去重
- **导入限制** — 超过 2K 分辨率或 20MB 的表情导入时弹窗选择是否保留；设置中可关闭大小限制
- **自定义存储位置** — 可更换图片存放目录，切换时自动迁移现有文件
- **本地备份与恢复** — 一键导出全量备份 ZIP，新设备一键恢复
- **导出** — 单个右键 / 多选批量 / 分组右键导出表情包到本地文件夹，文件按显示名保存，目录结构镜像分组层级（含子分组），重名自动加序号
- **远程同步** — FTP / S3 / R2 / WebDAV 多端同步，实时进度与速度；上传前按云端清单比对，仅上传缺失/变更的表情；分组移动与重命名也会随清单同步（同步完成提示会单独说明「清单已更新 / 分组 N 个 / 改名 K 个」）
- **同步状态指示** — 标题栏云图标显示已同步 / 缺失文件数；后台传输时显示进度环与剩余文件，点击查看详情
- **云端直接使用** — 本地未下载的云端表情带云角标显示，点击即下载并使用（默认开启）
- **互联（局域网 / USB）** — 与手机版配对，互相同步表情包与配置；局域网模式同网段发现 + 扫码直连，USB 模式经数据线 ADB 端口转发无需网络；开启后关闭设置窗口仍继续运行，设置页会显示是否已收到手机发现请求，便于区分防火墙/网段问题；服务运行时可显示连接二维码（IP + 端口 + 密钥），手机扫码即连
- **多源导入** — 手机 QQ 表情（ADB 拉取）、电脑版 QQ（QQNT）收藏、Telegram、微信电脑版收藏（Windows / Linux）、抖音自定义表情；设置页「导入」另提供统一提取向导（QQNT 收藏、本地 ZIP 图片与声明 `extractor` 权限的插件提取器，支持仅入库、仅导出文件夹 / ZIP、导出并入库及 `metadata.json` 清单、进度查看与取消）。ZIP 回读时仅在根清单与图片路径、内容匹配时恢复原名，否则保留文件名主干，不解析 `[有名]`、`[无名]` 或 `__`
- **插件系统** — 第三方插件扩展主窗口与设置页，可单独启用/停用；声明 `extractor` 权限可注册自定义提取来源到统一提取向导
- **无边框窗口** — 自定义标题栏，可选允许拖边框调整窗口大小
- **自动更新** — 启动时与每日自动检测新版本，一键升级；Microsoft Store 版本检测到新版后前往 Store 页更新

## 快速开始

### 下载

<a href="https://apps.microsoft.com/detail/9PD2TD8H8ZH0?referrer=appbadge&mode=full" target="_blank"  rel="noopener noreferrer">
	<img src="https://get.microsoft.com/images/zh-cn%20dark.svg" width="200"/>
</a>

从 [Releases](https://github.com/OhMyMeme/OhMyMeme/releases/latest) 下载对应系统的安装包或可执行文件，直接运行。

Windows 除 `.exe` 安装包外另提供 `.msix`（Microsoft Store 上架 / 侧载）格式。

隐私策略见 [docs/privacy.md](docs/privacy.md)（[English](docs/privacy-en.md)），用户协议见 [docs/user_agreement.md](docs/user_agreement.md)（[English](docs/user_agreement-en.md)）。首次运行时需勾选同意《用户协议》与《隐私策略》后方可使用。

### 从源码运行

**环境要求**: Python 3.10+

```bash
git clone https://github.com/OhMyMeme/OhMyMeme.git
cd ohmymeme
pip install -r requirements.txt
python -m src
```

- 主窗口与设置页前端均为 Vue 3，源码运行时若构建产物缺失会自动执行一次 `npx vite build`
- Linux 额外需要 GTK/WebKit 依赖（`python3-gi` + `gir1.2-webkit2-*`），详见 [CONTRIBUTING.md](CONTRIBUTING.md)

或使用 conda：

```bash
conda create -n ohmymeme python=3.12
conda activate ohmymeme
pip install -r requirements.txt
python -m src
```

## 使用

### 基本操作

1. **启动** — 运行后系统托盘出现蓝色图标，按 `Ctrl+Alt+N` 呼出主面板
2. **导入** — 点击标题栏「导入」按钮，或直接拖拽图片到窗口（支持 png/jpg/gif/webp）；文件夹导入会按原始层级建子分组，超过两级会弹窗确认
3. **复制** — 点击任意表情包自动复制到剪贴板（GIF 保留动画）
4. **搜索** — 搜索框输入关键词实时筛选（匹配文件名、显示名与标签名，中文名支持拼音全拼与首字母，如 `biaoqingbao` / `bqb`）；点击标签或分组叠加过滤
5. **右键菜单** — 重命名 / 收藏 / 打标签 / 添加分组 / 导出 / 删除

### 收藏与分组

- 右键 →「收藏」将表情加入收藏夹，点击左上角⭐按钮筛选收藏内容
- 右键 →「添加到分组」创建或选择已有分组；分组显示在搜索栏下方，点击即筛选
- 右键分组可新建小分组（最多 3 层）、重命名、导出、隐藏（仅侧栏收起）或删除；拖拽排序模式下可将表情直接拖入分组/子分组调整归属

### 设置

点击标题栏⚙按钮打开设置页，主要选项：

在「基础设置 → 窗口 → 主题」选择浅色或深色，保存后主窗口与设置窗口立即切换；重启后保留选择，恢复默认设置会切回深色。 保存失败时会提示重试；连续保存与恢复默认设置按提交顺序执行，旧版主窗口回退页面也支持主题。

| 选项 | 说明 |
|------|------|
| **快捷键** | 自定义全局热键，格式如 `Ctrl+Shift+M` |
| **热键在鼠标处显示** | 默认关闭，仅 Windows；热键呼出隐藏面板时放在鼠标所在显示器 |
| **开机自启** | 系统登录时自动启动，可选静默启动（仅托盘） |
| **允许调整窗口大小** | 默认关闭；开启后拖动边框调整窗口大小，尺寸自动记忆；可一键恢复默认 960×640 |
| **GIF 动画** | 关闭后网格中仅显示 GIF 首帧 |
| **复制处理** | 默认仅改后缀为 `.gif`（不转码）；也可选不处理 / WebP 缩放 / 转 GIF / 转 GIF 隐写原图 |
| **复制时避免 WebP** | 默认关闭；开启后复制产物不含 WebP，兼容微信等把 WebP 当文件的应用 |
| **导入** | 从手机（ADB）/ 从电脑（QQNT）/ Telegram / 抖音 / 微信；统一提取向导（QQNT 收藏 / 本地 ZIP / 插件提取来源，仅入库、导出文件夹或 ZIP、导出并入库） |
| **互联** | 设置页左栏「联网」下方的独立分组：端口与连接密钥（局域网/USB 共用）、「局域网互联」开关与二维码、「USB 互联」开关与二维码；已确认设备记入「互联设备」列表 |
| **远程同步** | 配置 FTP / S3 / R2 / WebDAV 同步；WebDAV 遇自签名证书时弹窗确认是否继续使用 |
| **云端同步** | 云端直接使用、标签/分组/收藏是否写入清单、缺失缩略图自动补传等开关 |
| **备份与恢复** | 备份目录、创建备份、备份列表管理、从 ZIP 恢复 |
| **插件** | 查看已安装插件、修改插件设置、启用/停用 |
| **危险操作** | 一键清空本地/云端全部表情包（需双重确认） |
| **关于** | 版本号与检查更新、GitHub 地址、QQ 群入口、贡献者名单 |

### 插件

把插件文件夹放入插件目录（设置页「打开插件目录」直达），目录内含 `plugin.json`，重启软件后加载。开发期可把插件路径加入 `config.json` 的 `plugin_dirs` 数组直连，免复制。

- 插件开发：见[插件模板仓库](https://github.com/OhMyMeme/omm-plugin-template)
- 官方[个性化插件](https://github.com/OhMyMeme/omm-personalized-plugin)可自定义启动动画、背景、字体与顶栏按钮布局

### 远程同步

支持 FTP / S3 / R2 / WebDAV 四种后端同步多台设备的表情包库。配置完成后点击「测试连接」验证，然后使用标题栏的⬆上传 / ⬇下载按钮同步。

标题栏云图标会显示当前同步状态：绿色对勾表示本机与云端一致，黄色感叹号表示存在差异；未配置云端时图标自动隐藏。点击图标可查看「本地缺失 / 云端缺失」文件数，也可手动重新检查云端清单。上传或下载转入后台后，图标变为传输样式并在外圈显示进度环，点击可查看剩余文件数、速度与当前文件。

> 使用 WebDAV 且服务器为自签名证书时，「测试连接」会提示证书不受信任；选择「继续使用」后会在配置中开启「忽略证书校验」，可随时在设置页关闭。

**云端直接使用**（默认开启）：本地未下载的云端表情与本地表情穿插显示在网格中（左下角云角标），点击云卡片即下载、校验并自动复制使用。

### 互联（局域网 / USB）

与手机版 OhMyMeme 配对，互相同步表情包与配置。设置页左栏「联网」下方有独立分组「互联」，包含三种入口：共用配置（端口 / 密钥 / 允许密钥传输）、「局域网互联」「USB 互联」。

**局域网互联**（同一 Wi-Fi / 局域网内，无需公网）：

1. **配置** — 「互联」页设置端口（默认 17852）与连接密钥
2. **开启** — 勾选「开启局域网互联」临时启动服务（重启后默认关闭）；**关闭设置窗口不会停服**，服务保持运行直到关闭该开关或退出软件
3. **连接** — 手机版扫描发现本机并输入密钥配对；或直接点设置页「显示连接二维码」，手机在「局域网互联」里点「扫码连接」对准二维码即连（二维码含 IP + 端口 + 密钥，手机端自动填入密钥后直接连接）。电脑端确认设备信息后开始同步
4. **设备列表** — 确认过的设备会记入设置页的「互联设备」列表（名称 / 系统 / 版本 / IP / 最近配对时间 / 在线状态），重启后仍可查看

手机扫描不到设备时，设置页状态行会区分两种情况：「尚未收到手机发现广播」说明广播没到（多为系统防火墙未放行 UDP/TCP 端口，或手机与电脑不在同一网段）；「回包失败」则说明收到了广播但回包发不出去（多网卡/虚拟网卡）。此时请先在防火墙中允许本程序使用该端口。

> ⚠️ 局域网服务可被同一局域网内所有设备探测到，仅在你信任的 Wi-Fi 下开启。

**USB 互联**（数据线连接，无需网络）：

1. **开启** — 手机用 USB 线连上电脑并开启「USB 调试」，「互联」页勾选「开启 USB 互联」。电脑自动检测（或下载）ADB，轮询在线设备并对设备执行端口转发；手机端扫描 USB 二维码（或手动输入 `127.0.0.1:端口`）连接
2. **模式** — 仅 USB 开启时服务只绑定本机回环（`127.0.0.1`），局域网内不可见；局域网与 USB 同时开启时服务绑定所有网卡、两种连接方式并存
3. **状态** — 设置页显示 ADB 是否就绪、每台设备的连接状态（未授权时请在手机上确认授权）与端口转发情况；关闭开关或退出软件会自动移除端口转发

> 两种互联方式共用同一套加密协议与配置同步能力，传输过程与局域网互联完全一致（challenge/HMAC 握手 + AES-GCM 加密帧 + 设备确认）。

### 路径说明

| 用途 | Windows | 其他平台 |
|------|---------|----------|
| 配置文件 | `%APPDATA%/OhMyMeme/config.json` | `~/.config/OhMyMeme/config.json` |
| 数据库 | `%LOCALAPPDATA%/OhMyMeme/memes.db` | `~/.local/share/OhMyMeme/memes.db` |
| 缓存原图 | `%LOCALAPPDATA%/OhMyMeme/cache/` | `~/.local/share/OhMyMeme/cache/` |
| 缩略图 | `%LOCALAPPDATA%/OhMyMeme/thumbnails/` | `~/.local/share/OhMyMeme/thumbnails/` |
| 同步清单 | `%LOCALAPPDATA%/OhMyMeme/meme-index.json` | `~/.local/share/OhMyMeme/meme-index.json` |
| 插件目录 | `%LOCALAPPDATA%/OhMyMeme/plugins/` | `~/.local/share/OhMyMeme/plugins/` |

macOS 对应 `~/Library/Application Support/OhMyMeme/`（配置）与 `~/Library/Caches/OhMyMeme/`（数据）。

## 构建

```bash
pip install pyinstaller
python scripts/build.py   # 自动检测当前系统打包
```

> **⚠️ 注意**: PyInstaller **不支持交叉编译**，Windows/Linux/macOS 各平台需在自己的系统上构建。
> 其他参数（`--windows`/`--linux`/`--macos`/`--package` 等）与打包细节见 [CONTRIBUTING.md](CONTRIBUTING.md)。
> 也可使用 [GitHub Actions](https://github.com/OhMyMeme/OhMyMeme/actions)（手动运行 `Release`/`Build` workflow）。

## PR 贡献

欢迎提交 Pull Request。提交前请确保通过以下检查：

```bash
ruff check src/       # lint 检查
black --check src/    # 格式检查
python -m pytest tests/ -v   # 测试
```

CI 会自动运行 lint+test，更多贡献指引见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 贡献者

[![Contributors](https://contributor.starsfire.top/OhMyMeme/OhMyMeme/)](https://github.com/OhMyMeme/OhMyMeme/graphs/contributors)

## AI 辅助开发

本项目包含 `AGENTS.md` 文件，供 AI 编码助手读取以了解项目结构、代码规范和关键实现细节。若通过 AI 修改代码，请确保 AI 读取该文件后再进行操作。

## Star History

<a href="https://www.star-history.com/?repos=ohmymeme%2Fohmymeme&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=ohmymeme/ohmymeme&type=date&theme=dark&legend=top-left" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=ohmymeme/ohmymeme&type=date&legend=top-left" />
   <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=ohmymeme/ohmymeme&type=date&legend=top-left" />
 </picture>
</a>

## 许可证

GPL-3.0
