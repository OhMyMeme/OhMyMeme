# OhMyMeme

轻量化跨平台表情包管理系统 — 突破表情包上限，快捷键呼出、搜索即复制。

当前实施以已批准的 [宿主零专属内容记录](docs/plugin-neutral-host-implementation.md) 为准；此前有限解耦记录已删除，追溯用 git 历史。专属算法、界面、配置、动作、依赖、工具与测试归各插件，宿主保留图库与通用扩展能力。

**当前重构状态**：六层架构、SDK3 和十个独立插件已完成源码迁移。Windows x64 已完成本机构建，跨平台交付、安装升级及设备验收仍待完成。见 [合并前收尾计划](docs/architecture-redesign-2026-11.md#26-合并前收尾计划2026-12-12)。

[纯标准库 SDK3](packages/plugin-sdk/README.md) 使用独立 sidecar CPython。插件可以交付完整平台 payload，或在宿主提供完整 CPython 和 uv 时声明每插件独立环境。基础图库可独立使用。`plugins/tools/build.py` 负责构建期 runtime、wheel payload、平台 ZIP、库存及隔离 QA，详见[构建](#构建)。

本轮 Windows 本地验证使用隔离数据、原生 launcher 和独立 CPython。安装包编译成功不代表安装、升级和卸载已验收。未发布，报告保持 `release_verified: false`。

### **QQ交流群：891636253**

![picture](https://raw.githubusercontent.com/OhMyMeme/OhMyMeme/refs/heads/dev/resource/picture.gif)

## 功能

- **系统托盘运行** — 最小化资源占用，后台常驻
- **单实例运行** — 重复启动时自动检测已有实例（Windows 命名 mutex / POSIX 锁文件），Windows 弹窗提示后退出、其他平台静默退出，避免多开引起的数据冲突
- **全局快捷键** — 默认 `Ctrl+Alt+N` 呼出或隐藏主面板，长按只触发一次，快速连按时最多保留一次待处理切换。Windows 可选在鼠标所在屏幕显示窗口，并按该屏缩放比例定位。macOS 需要系统授权，Linux 支持 X11，Wayland 下仅能接收 XWayland 应用的部分输入事件。热键注册、异常和恢复事件记录在 `data_dir/hotkey.log`。
- **表情管理** — 导入/搜索/标签分类/收藏/自定义分组
- **分页虚拟网格** — 按每页 200 项加载与复用连续缓存窗口，视口外卡片不挂载（需要 ResizeObserver 与元素滚动方法）；未加载处显示等尺寸骨架，可直接跳到远处加载；底部显示查询总数或加载状态，失败时可点击「加载失败，点击重试」重新加载；滚动超过两屏后显示「回到顶部」，返回包含子分组文件夹的网格顶部；框选、排序手势及保存期间禁用这两项操作
- **一键复制** — 点击表情包可复制到剪贴板并保留 GIF 动画。用全局快捷键呼出的主窗口默认在复制成功后隐藏，可在设置中关闭自动隐藏。Windows 还可选择粘贴回原窗口。
- **整理模式** — 单击或回车勾选，也可在空白处框选。在可排序视图拖动已选卡片，可将整组选中项按原相对顺序移到落点。卡片完整跟随鼠标，多选时层叠显示，张数标在鼠标左上方。选中一枚表情后也可用「前移一位」「后移一位」调整顺序。底部工具栏提供全选、取消选择和批量删除。
- **手动重新扫描** — 主窗口「更多 → 重新扫描」扫描本地缓存目录，完成后刷新表情、分组和标签。
- **原生文件拖拽** — 关闭整理模式后可将表情拖到外部应用。用全局快捷键呼出的主窗口在拖拽成功后遵循同一自动隐藏设置。
- **复制处理** — 设置页四种模式（不处理 / WebP 缩放 / 转 GIF / 转 GIF 隐写原图）：复制超限尺寸（>200px）的静态图时按所选模式处理，WebP 模式缩放到小尺寸，转 GIF 的两种模式保持原分辨率；隐写模式可无损还原原图；导入含隐写的 GIF 会自动解码并只入库还原后的原图（网格显示原图并标记「隐写导入」，载体 GIF 不入库，此行为不受模式影响）
- 图片导入用例位于 `ohmymeme.application.imports.service`；媒体验证、文件与恢复日志 I/O、SQLite 事务由对应适配器注入。GIF 隐写编解码及命令行入口位于 `ohmymeme.adapters.media.gif_stego`。
- 桌面媒体定位和隐写解码使用组合根注入的能力，切换存储目录后继续跟随共享资产路径。
- **拖放导入** — 直接拖拽图片到窗口即可导入。浏览器提供图片链接时，应用直接尝试从该地址获取图片并导入。
- **文件夹导入** — 一键导入整个文件夹的图片，可选自动创建同名分组
- **右键菜单** — 重命名/收藏/打标签/添加分组/加入分组（任意视图可用，子菜单列出全部分组树，可搜索）/从分组移除/删除；表情卡悬停显示快捷收藏按钮，侧边栏分组悬停显示「⋯」快速操作入口
- **设置界面** — 宿主表单改动未保存时关闭会提示确认；存储位置等立即生效项有明确标注，插件配置和任务流程由其 iframe 提供
- **搜索与分组** — 搜索框在标题栏内相对窗口居中，同时匹配文件名与标签名。侧边栏开关居中贴合分隔线，分组树在同层预留统一的展开箭头列。右键侧边栏空白处可新建分组。面包屑显示当前位置和结果数。表情卡片内的图片和动图保持原比例完整显示。
- **标签** — 右键表情打开标签编辑器，可选择已有标签或输入新标签。点击多个标签时筛选同时匹配的表情。
- **GIF 动图** — 网格内自动播放，可在设置中关闭
- **分组筛选** — 按收藏夹或自定义分组过滤，点击标签+分组叠加搜索；分组名未手动排序时按自然顺序展示（数字按数值 1,2,10，中文按拼音）
- **目录即分组** — 分组就是表情包图片目录（`cache_dir`）下的子文件夹，可直接在资源管理器里新建/改名/移动目录整理，应用会自动跟上（磁盘改名表现为新建同名组、旧组保留但清空）；应用内加入分组 = 把文件移动到该分组目录，改名分组 = 重命名目录，双向一致
- **未分类分组** — 自动汇总根目录（未归入任何分组文件夹）的表情，可在设置中开关显示
- **分组/标签栏横向滚动** — 栏内溢出时显示细滚动条，鼠标滚轮横向翻页
- **本地缓存** — 缩略图+原图双层缓存，离线可用
- **缓存扫描** — 启动时自动扫描缓存目录（含各分组子目录），已有文件无需重复导入；按相对路径 + SHA-256 双重去重
- **导入限制** — 拒绝接收超过 2K 分辨率（最长边 2560px）或超过 20MB 的表情，跳过并提示
- **自定义存储位置** — 设置页可更换表情包图片存放目录，切换时可选迁移原图与合法空目录；先停止并排空目录监控，再发布共享资产路径的新根，跨卷复制校验哈希。未完成变更按持久阶段在启动时恢复，不承诺任意失败均自动前滚
- **同步进度与结果** — 上传或下载时显示进度、速度和当前文件。后台运行后可从发起窗口重新查看进度和最近一次结果。
- **本地备份与恢复** — 在设置页导出全量备份 ZIP，保留原图、标签、收藏、分组和排序。在备份列表点对应文件的「恢复」，确认文件名即可恢复到空图库；其他位置的 ZIP 仍可通过文件选择器打开。备份保留分组目录结构，兼容旧版扁平备份包。任务由 `application/backup.py` 协调，ZIP 与目录 I/O 由 `adapters/filesystem/backup_archive.py` 实现，恢复与其他图库写入共用写门。
- **远程同步扩展** — 可选 FTP/FTPS、S3、R2、WebDAV 插件；需独立安装及可用 runtime/payload
- **局域网扩展** — LAN v1 配对、发现、加密和命令均由插件实现，旧宿主专属实现已移除；不代表真实设备已验收
- **来源扩展** — 手机版 QQ、QQNT、Telegram、抖音、微信各自提供动作、设置与 iframe；工具条件、格式限制及回归见下方各包 README，不随基础图库自动安装
- **危险操作** — 设置页一键清空本地或云端全部数据（需双重确认）
- **无边框窗口** — 按住标题栏空白处拖动窗口，Windows 和 Linux 优先使用系统原生拖动。搜索框和标题栏按钮可独立操作。
- **自动更新** — 启动时检测新版本，运行期间每日自动检测，下载安装包后一键升级

## 快速开始

### SDK3 插件扩展边界

十个官方插件共用 [OpenUI 组件库与默认主题](packages/plugin-openui/README.md)。开发时编辑各包的 `ui.openui`，构建时生成本地 HTML、CSS 和主题脚本。安装后可离线显示，短表单随内容收缩，长表单保留可见的保存操作。

当前 SDK 入口组为 `ohmymeme.plugins.v3`，`plugin.json` 是每个安装包的权威描述符。
零参数 `create_plugin()` 返回独立实例，通过 `register(registrar)` 注册精确声明的
request/task 动作和 object-store 服务工厂。官方发行索引 `plugins/index.json`
只用于官方发行项目索引，不作为运行时固定数量/品牌白名单，也不编进宿主。

| 插件 | 自有实现、配置、UI、工具与回归说明 |
| --- | --- |
| `source.qqnt` | [QQNT README](plugins/source.qqnt/README.md) |
| `source.qq-mobile` | [手机版 QQ / ADB README](plugins/source.qq-mobile/README.md) |
| `source.telegram` | [Telegram README](plugins/source.telegram/README.md) |
| `source.douyin` | [抖音 README](plugins/source.douyin/README.md) |
| `source.wechat` | [微信 README](plugins/source.wechat/README.md) |
| `sync.ftp` | [FTP / FTPS README](plugins/sync.ftp/README.md) |
| `sync.s3` | [S3 / OSS README](plugins/sync.s3/README.md) |
| `sync.r2` | [R2 README](plugins/sync.r2/README.md) |
| `sync.webdav` | [WebDAV README](plugins/sync.webdav/README.md) |
| `transport.lan` | [LAN v1 README](plugins/transport.lan/README.md) |

在主窗口打开「更多 → 插件」。首次使用时，点「浏览官方插件」查看官方仓库的插件。右上角工具栏常驻「安装本地 ZIP」，仓库读取失败时也可以选择已下载的插件包。安装后，从顶部切换来源，选中插件即可看到可用功能和版本。窄窗口下点「返回插件列表」切换插件。

选中仓库插件后，点击「安装」或「升级」。在线检查通过后，确认框会显示版本、来源、适用平台、下载大小和兼容状态。展开「查看技术详情」可核对完整仓库地址、平台标签、发行标签、安装包文件名和预期 SHA-256。确认后才会下载并校验安装包。

仓库列表使用 15 分钟的本地索引缓存。点击右上角刷新可立即检查更新。网络故障或 GitHub 限流时，列表会显示最近 7 天内的缓存及获取时间。限流提示会注明何时可重试。预览和安装仍需联网复核。

在「设置 → 基础设置 → GitHub Token」可以保存、替换或清除[个人访问令牌](https://github.com/settings/personal-access-tokens/new)。只读公开仓库即可，无需写权限。GitHub REST API 的[常规额度](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api)从匿名每 IP 每小时 60 次提高到认证后每账号每小时 5,000 次，与同账号的其他应用共享。Token 在本机加密保存，仅用于插件仓库和 Release 元数据查询。保存立即生效，下次联网时验证。

点「管理仓库」可添加其他来源，或通过「查找官方插件」查看[独立插件仓库](https://github.com/OhMyMeme/OhMyMeme-Plugins/releases)的最新稳定版附件。手动下载 ZIP 时，请核对同一版本的 `SHA256SUMS.txt`。

每个已安装的 SDK3 插件只有一个「启用插件」开关，重启后生效。同步插件启用后会自动出现在可用同步目标中。在插件里配置好服务器和账号，即可手动上传或下载。

可以同时启用多个同步插件。进入「插件」打开对应插件的操作页，先保存连接并测试，再单独保存同步策略。每个服务都可设置启动获取索引、自动下载、自动清理、上传并发数（1–8，默认 3）以及手动上传和下载的删除选项。文件名比较和孤儿文件清理也在该页。进度和完成提示在「基础设置 → 同步提示」统一管理。

新版宿主需要配合含独立操作页的同步插件（官方包从 0.1.2 起）。已安装的 0.1.1 包需要单独升级。原默认连接继承原有策略，其他服务默认关闭自动下载和删除。禁用或卸载某个插件不会把它的策略转给其他插件。

在已安装列表中选择插件，点击「检查更新」即可在线查询原安装仓库。发现新版本后，点击「升级」核对版本、来源和权限。通过本地 ZIP 安装或原仓库已移除时，请自行选择仓库核对来源。禁用和卸载需要再次确认。

打开插件界面超过 10 秒时，可以继续等待或点「重新加载」。超过 2 分钟仍未完成初始化，弹窗会提示超时，点「重试」即可重新加载。重新加载会丢弃未保存的输入，并请求取消当前界面的私有可取消任务。宿主接管的后台任务可在重新打开插件后查看和停止。

- **宿主**拥有图库 SQLite、图片持久提交、缩略图、manifest、同步 diff/hash/排序/pull commit、备份/恢复，以及原生窗口、剪贴板、拖拽和通用原生对话框。`ExtensionHost` 管安装身份/状态/动作，`HostServices` 只开放受控公共 callback；不把 DB、完整 Config、WebUI 或持久缓存目录交给插件。
- worker 回调的身份及授权复核、排空计数、进度与有界日志由 `application/plugin/callbacks.py` 管理；原始插件日志不保证脱敏。
- 插件任务的 worker 启动、工作区和资源排空由 `application/plugin/tasks.py` 协调。
- 插件任务和服务的临时工作区经注入的文件系统能力创建，worker 或回调未排空时不释放；清理失败保留重试记录。
- 独立运行时、GitHub 来源及插件包、设置、权限、路径授权和 KV 存储位于 `adapters/plugins`；宿主通过 `ports/plugin_stores.py` 契约显式注入存储能力。
- 插件安装时由宿主列出权限，Windows 使用深色原生窗口，其他平台使用系统确认框。同一插件升级时复用已批准的相同权限声明。日常选择目录或文件会直接打开选择器。保存的选择在当前插件修订内复用，换包或撤销后需重新选择。明确要求确认的操作、后台任务启动和共享密钥仍单独确认。
- 通知仅在支持通知的托盘就绪后开放，文本剪贴板仅在桌面窗口及可用后端就绪后开放，关闭时撤销这些能力。具体桌面平台行为尚未进行真实设备验收。
- **插件**拥有专属算法、字段及校验、依赖/工具、复杂 iframe、来源协议和 LAN 网络/加密/审批/命令。通过 context 的窄 `settings`、临时 `workspace` 和声明的 `uses` 调公共服务；图片相对产物最终经宿主 sink 校验、去重、入库和维护 manifest。
- **UI**来自描述符 `contributes[].point` 的稳定扩展点投影；显式打开后在 `sandbox="allow-scripts"` iframe 内运行。统一 `ready/init/call/task.get/task.cancel`，绑定当前 frame、request_id、任务和 generation；未知或 proposed 点不渲染，不直连 pywebview、不向宿主 DOM 注入脚本。
- **后台任务**由可取消动作声明 `background: true`，经用户启动后可在关闭扩展面板时继续运行。重新打开原扩展面板或选择「更多 → 扩展任务」可查看和停止。关闭面板仍会请求取消该面板的私有任务。
- **配置**在 `plugin-data/<id>` 按 schema 存储；`x-secret` 密钥用显式 set/clear/keep 操作，通用 UI 不回显。瞬时密码/Cookie 只作为本次动作参数。旧字段及服务选择分别由 `legacy-flat-config-v1`、`legacy-service-selection-v1` 描述；SDK 只解析数据，宿主通用迁移保留旧原始字节，未知/卸载别名不乱选，已有连接不覆盖，冲突明确失败。
- **运行环境**按描述符选择离线 payload 或托管 venv。托管模式使用宿主库存中提供的 uv，候选环境在独立任务和源码副本中构建。首代环境与包修订一起提交，后续环境在旧 worker 排空后切换。重启后回收已确认排空的候选现场。
- **资格与生命周期**由 `/api/extensions` 与 `extension-state.ts` 消费声明。`can_use` 不等于正在运行或远端已连通；有效启用与保存意图分别显示，状态查询不启动 worker/不联网。任务取消不是排空，回调、连接与进程退出后才释放 workspace/lease；关闭失败不能伪装完成。
- **分发**支持完整离线平台 ZIP 和本地托管环境 ZIP。应用仅在实际动作、服务或已配置的触发器需要时启动业务 worker。旧 SDK 包需升级。

完整公共 API 见 [SDK 文档](packages/plugin-sdk/README.md) 与 [worker 协议](docs/plugin-worker-protocol.md)；各插件条件及未经验证的限制以包内说明为准。

### 安装插件

离线插件须包含完整依赖，托管插件需要宿主提供完整 CPython 和 uv。出现 `payload_build_required` 时，请获取完整平台包。出现 `runtime_missing` 时，请使用包含独立插件运行环境的宿主版本。

### 下载

命令行参数 `--version` 在初始化桌面和图库前退出。有标准输出时会打印版本号。手动触发 GitHub Actions 的 Build 工作流会在托管运行器上验证 Windows 新装、从 0.7.2 升级、回滚和卸载，并检查 Linux 包与 macOS 磁盘映像中的程序架构和版本。Windows 静默安装后需自行启动应用。

从 [Releases](https://github.com/OhMyMeme/OhMyMeme/releases/latest) 下载对应系统的安装包或可执行文件，直接运行。

插件发行方可通过公开 GitHub 仓库的根索引声明插件版本和平台 ZIP。索引格式、示例与管理接口见[插件仓库索引](docs/plugin-repositories.md)。

插件可使用 [OpenUI UI SDK](packages/plugin-ui-sdk/README.md) 构建 SDK3 iframe 面板。SDK 提供 Naive UI 组件清单、主题快照、动作与任务客户端，以及两份离线构建示例。

### 从源码运行

**环境要求**: Python 3.12；前端构建使用 Node 22。宿主开发环境与插件运行环境分离。

项目通过 `mise.toml` 与 `mise.lock` 统一管理 Python、uv、Node 和 npm。首次运行或工具链更新后，在仓库根目录执行以下命令。

```bash
mise install python uv node npm --locked
mise run setup
mise run run
```

可用任务通过 `mise tasks ls` 查看。`check` 包含 lint、类型、测试、前端构建、浏览器与契约 smoke。SDK 单元使用 `mise run test-sdk`，各插件通过 `plugins/tools/build.py checks qa --plugin <id> --execute` 在独立环境中测试。

Windows 隔离 GUI 验收入口为 `mise exec -- python plugins/tools/build.py probe device --gui --stage <已组装目录> --work <新的临时目录>`。它使用完整宿主、独立数据目录和显式 sidecar，不预装插件；从界面安装 ZIP 才算界面安装验收。默认生成回环 CDP 端口，实际窗口、WebView2 数据目录与版本记录在 `gui-session.json`。目录已存在时拒绝覆盖；重开本工具创建的目录须加 `--resume`，无调试复核加 `--no-cdp`。GUI 模式保留现场，不自动清理；这不是 OS 沙箱或发布批准。

2026-10-19 的 [历史 GUI 验收](docs/plugin-neutral-host-implementation.md) 覆盖大包 ZIP 连续上传、iframe 初始化和原生文件框导入合成图片。2026-12-13 的 [Windows WebView2 复验](docs/architecture-redesign-2026-11.md#268-windows-webview2-插件界面复验2026-12-13) 覆盖十个插件的安装和窗口布局，并在 FTP 页面验证了加载失败后的重试。FTP、S3、R2、WebDAV 均已用测试路径验证按钮点击、输入框 Enter 保存与重载回读，真实远端连接仍待验证。

前端类型门禁采用 `tsconfig.json` 的严格配置：主窗口 `app/`、`features/` 的 TS/Vue、`main/shared` TS、设置窗口与 `tests/frontend` TS 纳入根文件；`main/app/main.ts` 与 `main/shared/bridge.ts` 暂不作为根文件，被 import 的 bridge 仍进入依赖检查，`main_window_virtual` 接线测试不再临时排除。类型检查不等于运行时 Bridge 数据验证。

发布产物 smoke 只验证六个目标的离线契约，不构建或安装制品。

**Linux 额外依赖**:
```bash
# Debian / Ubuntu
sudo apt install python3-gi
# apt install gir1.2-webkit2-4.0  # 按系统版本选择 webkit2gtk 包

# Arch Linux
sudo pacman -S python-gobject
yay -S webkit2gtk  # 依赖 libsoup，通过 yay 安装
```

> **说明（GTK 后端）**: 本项目 Linux 使用 pywebview 的 GTK 后端（`WebKit2`）。
> - **deb / rpm 安装包**已内置 `gi` 与 WebKit2/Soup typelib，无需额外安装 python3-gi；但依赖系统的
>   `gir1.2-webkit2-4.1`（或 4.0）包提供的 WebKitGTK 运行库，`apt install gir1.2-webkit2-4.1` 或安装
>   `libwebkit2gtk-4.1-0` 即可（deb 安装时自动处理依赖）。
> - **源码 / conda / venv 运行**必须让当前 Python 能导入 `gi`：先按上面命令在系统层安装 `python3-gi`
>   （含 `gir1.2-webkit2-*`），再让 venv/conda 环境能看到系统 dist-packages，两种方式任选其一：
>   - 创建 venv 时加 `--system-site-packages`：`python -m venv --system-site-packages .venv`
>   - 运行前设置 `PYTHONPATH=/usr/lib/python3/dist-packages`（Arch 为 `/usr/lib/python3.12/site-packages`）
>   - conda 中可执行 `conda install -c conda-forge pygobject` 直接在环境内装 PyGObject

```bash
git clone https://github.com/OhMyMeme/OhMyMeme.git
cd OhMyMeme
mise install python uv node npm --locked
mise run setup
mise run run
```

OhMyMeme 在一个 WebView 中运行 **Vue 3 + Naive UI**。主窗口源码位于 `src/ohmymeme/presentation/frontend/main/`，设置与插件弹层组件位于 `frontend/settings-vue/`，共用 `frontend/shared/` 的主题与设计 token。`vite.config.ts` 将桌面入口构建为 `src/webui/dist/ohmymeme-desktop.js`，源码启动时若缺少它会自动构建。独立设置入口仅供前端预览测试。`src/ohmymeme` 是唯一宿主 Python 业务包，SDK 和插件独立成包。

```bash
mise exec -- npm ci       # 按 package-lock.json 安装前端依赖
mise exec -- npm exec -- vite build   # 构建桌面入口 → src/webui/dist/ohmymeme-desktop.js
```

根目录的 `.npmrc` 为 `@openuidev/lang-core` 的安装脚本设置其上游遥测退出变量。直接在仓库内运行 `npm ci`、`mise run setup`、CI 和打包补装都使用这份配置，并继续执行其他依赖的安装脚本。

`src/webui` 与 `src/resources` 是宿主静态资源，不是 Python 包；对应产物缺失时页面返回 503 构建提示。冻结构建的宿主目标为 `ohmymeme/webui` 与 `ohmymeme/resources`；来源工具、偏移与 UI 归插件，不能恢复宿主专属工具打包输入。官方发行索引不编入宿主，运行时只读安装描述符。

### 通用同步、会话与公共 callback

宿主保存的同步选择只包含精确服务引用：

```json
{"plugin_id":"selected.plugin","service_id":"declared_service","arguments":{}}
```

该对象为 `sync_connection`，服务必须在已安装描述符中声明为 object-store v1，
arguments 由该服务的 `open_schema` 校验。连接的专属配置与密钥只归插件 settings，
不从品牌 ID、安装顺序或旧类型字符串猜选路。旧值的字段映射和别名补丁由插件声明，
先迁字段再应用别名补丁；未知/卸载项保留旧归档、歧义失败，已有新连接不被覆盖。
宿主后端表单、旧字段与固定分派已移除；上述代码及假数据原型不等于远端服务验收。

`application/plugin/sessions.py` 的 `ServiceOwner` 在一个宿主操作内持单一 worker 租约、
窄配置与 workspace，每个 `ServiceSession` 对应独立连接。SDK 固定分派
`service.open/call/close`：每连接串行、不同连接可并行；文件只传 workspace 相对路径，
不把持久缓存路径交给插件。宿主 `ObjectStoreBackend` 保留 staging、布尔校验和列表过滤，
`SyncService` 保留 diff/hash/manifest/排序/清理与 pull 提交，不识别网络品牌字段。

取消采用协作式停止：发送取消请求不等于线程和连接已经退出，资源排空前仍保持操作互斥。
pull 下载中断会回收本次暂存文件；文件开始发布后则完成提交或保留恢复日志，不承诺取消后零变更。
同步用例位于 `application/sync/`：`service.py` 管准入和资源生命周期，`push.py`、`pull.py`
与 `transfer.py` 管算法和传输，进度只归当前服务实例，不再提供模块级执行与状态回退。

`HostServices` 提供声明 uses 范围内的 `library.import@1`、`library@1`、`config@1`、
`storage@1`、`resource@1`、`dialog@1`、`settings.transfer@1`。`application/plugin/transfer.py`
只输出公共基础设置与描述符映射的受控投影；密钥 export/apply 须经当前作用域原生确认，
不接受插件提交 approved，不输出完整 Config，不承诺跨文件全局事务。

LAN 的 socket/发现、手机协议、加密、审批和命令全部在 [LAN 插件](plugins/transport.lan/README.md)，
经上述通用图库/设置/对话框能力与宿主交互；不是在宿主保留协议、只把 socket 放到插件。
旧宿主 LAN 实现、专属 UI/Bridge 已移除。协议/命令使用包内单元验证，未进行真实 socket、手机或浏览器验收。

图库数据合同不变：Container 持 manifest 实例锁，`domain/manifest.py` 唯一解析，
生产 pull 消费注入的 `ports/pull_commit.py`，文件阶段机位于
`adapters/filesystem/pull_commit.py`，以 journal v2 和 `MemeDB.apply_remote_pull_metadata`
提交目录/顺序/唯一分组；恢复核对完整期望，不以同名行认定成功。

### 源码目录与依赖方向

```text
src/
  ohmymeme/                 唯一 Python 包，可通过 python -m ohmymeme 启动
    domain/                 纯格式、路径、准入及扩展点规则
    ports/                  已有真实消费者的持久化、平台和生命周期端口
    application/            图库、导入、同步、扩展及调度用例
    adapters/               SQLite、文件、原生平台及密钥能力
    composition/            对象图、平台能力与桌面生命周期装配
    application/operations/ 任务准入、资源清单与关闭排空
    presentation/           pywebview、Bottle 与前端源码
  webui/                    主窗口与设置窗口的源码静态资源
  resources/                启动视频、图标等运行时资源
packages/plugin-sdk/        独立 stdlib SDK3、worker、object-store、runtime 库存校验
plugins/                    每包 descriptor/schema/UI/算法/工具/依赖/tests，含 index.json 发行索引与 tools/ 插件侧构建入口
scripts/                    宿主开发、启动器与构建脚本
tests/                      单元、集成、协议与发布契约测试
```

依赖方向为 `composition → presentation | adapters → application → ports → domain`，表现层和适配器互不依赖，具体能力由组合根注入；import-linter 与 AST 门禁不使用越界忽略或基线。静态资源不作为 Python 模块导入。源码布局由 `mise.toml` 设置 `PYTHONPATH=src`，实际导入以 `ohmymeme` 开头，不是 `src.ohmymeme`。源码启动命令固定为 `python -m ohmymeme`。

宿主配置默认值位于 `domain/config_defaults.py`，文件读写位于 `adapters/config_store.py`；热键日志使用实例显式注入的数据目录，不再通过全局配置获取。

完整的目录、子目录、文件职责和推荐阅读顺序见 [`docs/project-structure.md`](docs/project-structure.md)。历史架构评估与整改计划已删除，追溯用 git 历史。破坏性重构正在分阶段实施，最新状态见 [架构重构方案 §25](docs/architecture-redesign-2026-11.md#25-w1w8-全量实施2026-11-10)，不含发布批准。

manifest 构建协调位于 `application/library/manifest.py`，组合根注入文件能力及 `adapters/filesystem/journal.py` 的 JSON 原子发布原语；恢复用例仍分别管理自身阶段，单文件替换不代表文件与数据库形成同一事务。

备份用例位于 `application/backup.py`，ZIP 和目录 I/O 由 `adapters/filesystem/backup_archive.py` 经端口注入；任务与关闭资源分别由 `application/operations/`、`application/lifecycle.py` 协调。同步 push/transfer 的文件定位绑定共享 `assets.locate`，存储切根后仍跟随同一资产对象。
图库写入用例位于 `application/library/service.py`，只消费注入的持久化与文件移动端口；SQLite 异常由具体持久化适配器翻译，不泄露数据库实现到应用规则。
扩展公共回调位于 `application/plugin/services/host.py`；工作区元数据、导出文件及包内资源的实际 I/O 由 `adapters/plugins/service_files.py` 经 `PluginFilesPort` 注入，仍保留 64MiB 元数据准入和回调内的短租约。

可靠事件的 SQL 存取位于 `adapters/sqlite/events.py`，派发协调位于 `application/plugin/events.py`；业务写入与 outbox 共用数据库事务，确认 token 由可信调度和 worker 通道处理，仍为至少一次投递。
触发器的持久状态由 `adapters/sqlite/triggers.py` 实现，调度器经 `ports/triggers.py` 使用，不直接执行 SQL；调度线程退出仍须释放其数据库连接。

插件 iframe 的构建期 HTML 校验和宿主样式 CSP 摘要共用 SDK 的 `ui_policy.validate_ui_html`，不放宽 sandbox；浏览器和原生 WebView 验证不在当前单元测试范围内。

主窗口启动时播放 `src/resources/OhMyMeme.mp4`。点击全屏遮罩会立即跳过，视频自然结束或达到 6s 兜底时淡出。快捷键或托盘呼出不会重播。设置页「显示启动动画」开关（配置 `show_startup_animation`，默认开）关闭时，后续内容延时 300ms 加载。开启时，后续内容在播放期间并行加载。

可用调试参数：

| 参数 | 说明 |
|------|------|
| `--debug-update` | 强制弹出更新对话框（测试用） |
| `--debug-startup` | 输出开机自启检测详情（注册表键、启动文件夹） |
| `--debug` | 输出所有 DEBUG 级别日志 |
| `--silent` | 启动时最小化到托盘（源码模式下需显式传入） |

或使用 conda：

```bash
conda create -n ohmymeme python=3.12
conda activate ohmymeme
uv sync --locked
python -m ohmymeme
```

## 使用

### 基本操作

1. **启动** — 运行后系统托盘出现蓝色图标，按 `Ctrl+Alt+M` 呼出主面板
2. **导入** — 点击标题栏「导入」按钮或直接拖拽图片到窗口，支持 png/jpg/gif/webp
3. **复制** — 点击任意表情包自动复制到剪贴板（GIF 保留动画）
4. **搜索** — 搜索栏输入关键词实时筛选（同时匹配文件名与标签名）；点击标签或分组名叠加过滤
5. **右键菜单** — 重命名 / 收藏 / 添加到分组 / 从分组移除 / 删除

### 收藏与分组

- 右键 →「收藏」将表情加入收藏夹，点击左上角⭐按钮筛选收藏内容
- 右键 →「添加到分组」创建或选择已有分组；**加入分组会把表情文件移动到 `cache_dir` 下对应的分组文件夹**（移出则移回根目录），未分类即位于根目录
- 分组显示在搜索栏下方，点击即可筛选该分组内的表情
- 分组就是 `cache_dir` 的子文件夹，可以直接在文件资源管理器里整理：新建文件夹、改名、把表情拖进/拖出目录，应用会自动跟上（新建目录成新分组；磁盘上改名表现为新建同名组、旧组保留但清空；应用内改名分组则同步重命名目录）
- 分组名需为合法文件夹名（不能含 `/`、不能为空、不能叫 `thumbnails`）；删除分组只会在目录为空时回收目录，成员会先移回上一级

### 设置

在标题栏「更多」菜单中打开「设置」或「插件」。两者都在主窗口内打开，点击右上角关闭按钮返回。拖动主窗口右下角可调整窗口大小，双击标题栏的 OhMyMeme 标志会在浏览器中打开 GitHub 项目页。

| 选项 | 说明 |
|------|------|
| **快捷键** | 自定义全局热键，格式如 `Ctrl+Shift+M` |
| **热键在鼠标处显示** | 默认关闭，仅 Windows 生效；全局热键打开隐藏主面板时按鼠标所在显示器的工作区放置，不影响托盘激活 |
| **开机自启** | 系统登录时自动启动，可选静默启动（仅托盘） |
| **GIF 动画** | 关闭后网格中仅显示 GIF 首帧 |
| **复制处理** | 复制超限静态图时的处理模式：不处理 / WebP 缩放（默认，唯一缩放原图）/ 转 GIF（原分辨率）/ 转 GIF 隐写原图（原分辨率，可无损还原）；导入含隐写的 GIF 始终自动解码，只入库还原后的原图 |
| **危险操作** | 一键清空本地/云端全部表情包（需输入 confirm 双重确认） |
| **关于** | 版本号与检查更新、项目贡献者名单（`contributor.starsfire.top` 徽章） |

来源扩展在「更多 → 导入表情包」中显示。各后端的连接、同步策略和 LAN 扩展在「更多 → 插件」中管理。

### 远程同步

普通图库同步消费公开 object-store v1 角色，不以品牌决定宿主字段或路由。
可选实现及协议设置见 [FTP/FTPS](plugins/sync.ftp/README.md)、[S3](plugins/sync.s3/README.md)、
[R2](plugins/sync.r2/README.md)、[WebDAV](plugins/sync.webdav/README.md)。插件必须独立安装，
并具有匹配平台的完整 payload。宿主按 `plugin_id` 和 `service_id` 定位服务，统一管理上传、下载和进度。连接字段和测试归各插件。

后端凭据不进入 `sync_connection`。旧别名及必要配置覆盖来自插件迁移声明；
SDK/宿主不靠旧类型名推断连接，不能把安全协议选择静默降级或改选其他服务。

同步索引 `meme-index.json` 的常规读写只支持 v5。上传时可单独升级旧 v4 远端索引，v2 和 v3 需离线迁移。v5 每个表情必须携带相对目录 `dir` 与唯一 `sort_order`。下载时按目录落回本地分组子目录，分组结构随同步分发到其他设备。

在主窗口「更多」菜单中上传时可多选或全选，按目标依次预览和执行。下载时一次选择一个来源。实际计划包含删除或已知覆盖时，确认窗口会显示目标和受影响数量。执行时重新核对范围，变化后需要重新预览。插件页发起的传输都由宿主确认，可从「更多」重新查看进度和结果。「危险操作」中的云端全量删除每次都需重新选择一个服务。

启动重扫成功后，按插件 ID 和服务 ID 顺序执行已开启的启动任务。自动下载默认保留本地独有文件。多个可用服务同时开启自动下载时，即使勾选了自动清理也会保留本地独有文件。遇到同名不同内容或可能覆盖已有文件的冲突，会跳过该目标、报告原因并继续处理其他目标。可从对应插件手动下载，核对预览后再决定是否覆盖。

> ⚠️ 如果其他客户端同时修改远端，现有对象存储协议无法保证范围复核和写入是一次原子操作。
>
> ⚠️ 旧客户端不保证能读取 version 5 索引，请在同步的两端使用同版本软件。升级前备份；远端已写入新格式后，只回退代码不能恢复旧格式数据。源码定向测试不代表发布或真实远端验收通过。

### 局域网互联

完整 LAN v1 协议、socket、多网卡发现、设备审批、加密、命令与配置 wire 映射
由 [transport.lan](plugins/transport.lan/README.md) 维护；使用插件 `serve` 任务、
通用 `task.cancel`、原生确认和受控图库/配置投影，不新增宿主 LAN 专属 Bridge。
默认不分享密钥，密钥 export/apply 还需宿主对当前作用域的原生确认。

当前插件单元采用内存 transport/native-dialog 桩；没有进行真实 socket/手机验收。
旧宿主 LAN 专属实现与兼容代理已删除。实际部署前还需
独立的运行环境、平台 payload 及设备验收；只应在可信网络中显式开启监听。

### 电脑版 QQ（QQNT）收藏表情提取

QQNT 插件从 0.1.3 起，打开面板时会自动检测默认目录并列出账号。已安装旧包的用户需单独升级插件。手动选择、默认路径和导出说明见 [QQNT 插件 README](plugins/source.qqnt/README.md)。
不再提供宿主 `integrations.imports.qqnt` 兼容代理或专属 Bridge。其改编来源
[QQFavoriteExtract](https://github.com/VanillaNahida/QQFavoriteExtract)（作者：香草味的纳西妲）
的原始署名与 GPL 说明保留在插件源码；拆包不撤销 GPL-3.0-only 的再分发义务。

### 路径说明

| 用途 | 路径 |
|------|------|
| 配置文件 | `%APPDATA%/OhMyMeme/config.json` |
| 数据库 | `%LOCALAPPDATA%/OhMyMeme/memes.db` |
| 缓存原图 | `%LOCALAPPDATA%/OhMyMeme/cache/` |
| 缩略图 | `%LOCALAPPDATA%/OhMyMeme/thumbnails/` |
| 索引文件 | `%LOCALAPPDATA%/OhMyMeme/meme-index.json` |
| 插件版本与活动登记 | `data_dir/plugins/` 与其 `installed.json` |
| 插件配置与 KV | `data_dir/plugin-data/<id>/` |
| 任务/服务工作区 | `data_dir/plugin-workspaces/` 下的临时 owner 目录，真实排空后回收 |

## 构建

依赖 PyInstaller 6.0+。构建脚本使用 `src/ohmymeme/__main__.py` 作为包入口。桌面前端产物为 `src/webui/dist/ohmymeme-desktop.js`，构建和源码运行时缺失会自动生成。

> **⚠️ 注意**: PyInstaller **不支持交叉编译**。`--windows` 参数只能在 Windows 系统上使用，`--linux` 参数只能在 Linux 系统上使用，`--macos` 参数只能在 macOS 上使用。
> 其他平台须在对应构建环境执行，参见仓库 [workflow 定义](.github/workflows/)；R7 输入/任务接线共享更新中，定义存在不证明该平台制品已验收。

宿主编译器及原生依赖按项目 mise/依赖清单准备，不能据以下命令声明当前平台已验收。
以下是构建接口示例，本次文档工作没有执行构建：

```bash

# 自动检测当前系统打包
mise exec -- python scripts/build.py

# Windows 目标（仅在 Windows 上运行）
mise exec -- python scripts/build.py --windows

# Linux 目标（仅在 Linux 上运行）
mise exec -- python scripts/build.py --linux

# macOS 目标（仅在 macOS 上运行，产出 .app + .dmg；架构默认按机器自动检测）
mise exec -- python scripts/build.py --macos

# 指定 macOS 架构（arm64 / x86_64）
mise exec -- python scripts/build.py --macos --arch x86_64

# 仅打包，跳过安装包
mise exec -- python scripts/build.py --build-only

# 仅制作安装包（PyInstaller 已打包完时，仅 Windows）
mise exec -- python scripts/build.py --installer-only

# Linux 目标指定包类型：all | appimage | deb | rpm（默认 all）
mise exec -- python scripts/build.py --linux --installer-only --package deb
```

**Windows 安装包**: 需 [InnoSetup 6/7](https://jrsoftware.org/isdl.php)。

**Linux 包**: 支持 .deb / .rpm / AppImage，`--package` 指定包类型（`all` / `appimage` / `deb` / `rpm`，默认 `all`）。构建前需安装 GTK/WebKit 依赖（同上）。

**macOS 包**: `--macos` 产出 `.app`（PyInstaller `--windowed`，自动用 iconutil 从 `src/resources/icon.png` 生成 icns）与 `.dmg`（hdiutil 打包，含 /Applications 快捷方式）；文件名带架构后缀 `OhMyMeme-v{version}-{arch}.dmg`，`--arch` 指定 arm64/x86_64（默认自动检测）。

```bash
# 等价于 bash scripts/installer/linux/build.sh all / deb / rpm / appimage
mise exec -- python scripts/build.py --linux --installer-only --package all
mise exec -- python scripts/build.py --linux --installer-only --package deb
mise exec -- python scripts/build.py --linux --installer-only --package rpm
mise exec -- python scripts/build.py --linux --installer-only --package appimage
```

### sidecar 与插件离线输入

`plugins/tools/build.py payload` 只消费显式离线输入：

| 子命令 | 必需输入 | 产物与限制 |
| --- | --- | --- |
| `runtime` | `--lock --artifact --sdk-root --out`，可选 `--launcher-input` | 独立 CPython/stdlib/SDK 原布局与库存，不运行或下载解释器 |
| `payload` | `--lock --wheelhouse --out`，可选 `--payload-root` | 当前插件与依赖的完整落盘 site-packages/native payload，不借本机库存 |

SDK 的 `runtime_bundle.validate_runtime_bundle` 静态验证锁、目标和完整库存。
`mise run run` 启动前执行 `mise run prepare-runtime`。首次使用从 `mise.lock` 指定的地址下载独立 CPython，校验 SHA-256 后缓存到 `cache/`，与当前 SDK 一起组装到 `cache/worker-runtime/`。以后复用库存，SDK 或锁定解释器变更时重建。手动放置的 `src/worker-runtime/` 优先使用，由你维护。只想离线启动基础图库时可直接运行 `mise exec -- uv run --locked python -m ohmymeme`，跳过准备步骤。

`scripts/build.py` 默认独立组装并打包运行时，Windows 需要 CMake 和 Visual Studio C++ 构建工具编译原生启动器。可传 `--worker-runtime "PATH_TO_LOCKED_RUNTIME"` 指定预制目录，或在未配置运行时变量时传 `--base-only` 仅构建基础图库。默认运行时支持携带完整依赖的插件 ZIP。需要托管环境的插件还需选择含 uv 的预制运行时。
使用 `uv sync --locked --group build --python 3.12` 安装宿主打包依赖。Inno Setup 缺少简体中文语言包时，构建脚本从上游固定提交下载并校验 SHA-256，后续可离线复用 `cache/inno/`；校验失败时移走损坏的缓存再重试，无需向编译器安装目录写入文件。

`package` 按 `plugin.json` 的运行时声明选择打包方式。托管环境包使用以下命令。

```sh
mise exec -- python plugins/tools/build.py package --plugin-root "path/to/plugin" --target py3-none-any --out "dist/plugins"
```

CLI 收集 `runtime.environment.code_root` 下的代码与包内数据、描述符声明的资源和 UI，
并保留相对路径。用于离线安装的本地 wheel 放在代码根内，或用 `resources` 声明代码根外的
wheel 文件。`requirements` 中 `./` 路径相对于插件包根。
打包只生成 ZIP，宿主公共安装器在用户安装时用 uv 准备托管环境。

完整 payload 模式还须传 `--payload-root "path/to/materialized-payload"`，且 `--target`
须与 `runtime.payloads` 的目标匹配。此模式校验已物化的离线库存。两种模式都生成
`OhMyMeme-extension-<id>-v<version>-<target>.zip`，输出 ZIP 路径及 SHA-256，报告保持
`release_verified: false`。

`scripts/nuitka/build.py` 对携 runtime 的 onefile/macOS app 明确拒绝，不能漏装原生文件后
声称支持；standalone 的库存接线也不等于真实产物验收。输出仍位于 `dist/`，宿主静态
资源为 `ohmymeme/webui` 与 `ohmymeme/resources`，插件工具/偏移/向导不再是宿主固定资产。

### CI 输入与交付

宿主 `build.yml` 与 `nightly.yml` 按平台读取 `WORKER_RUNTIME_<平台>_URL` 和 `WORKER_RUNTIME_<平台>_SHA256`。平台键为 `WINDOWS_X64`、`LINUX_X86_64`、`LINUX_AARCH64`、`MACOS_ARM64`、`MACOS_X86_64`。两个变量都留空时按 `mise.lock` 自动组装，覆盖默认值需同时提供 HTTPS ZIP 和独立 SHA-256。ZIP 根目录直接包含 `runtime.json` 及其完整库存，Unix 解释器需保留可执行位。宿主可构建的平台不代表每个插件都有对应原生包。

插件 `plugins.yml` 使用 `PLUGIN_INPUT_URL` 和 `PLUGIN_INPUT_SHA256`，nightly 使用 `NIGHTLY_PLUGIN_INPUT_URL` 和 `NIGHTLY_PLUGIN_INPUT_SHA256`。提供 HTTPS 离线归档与小写 SHA-256。归档根的 `revision` 文本须为工作流检出提交的完整 SHA。按每个 `plugin.json` 声明的目标准备 `<插件 ID>/<tag>/payload.lock.json`、同级 `wheelhouse/`（含插件本身的 wheel 与依赖闭包）及锁引用的许可证文件。锁中项目、版本、SDK 版本和目标必须匹配检出内容。`py3-none-any` 仅供不依赖平台和解释器版本分支的纯 Python 闭包。

```bash
mise exec -- python plugins/tools/build.py checks pack --inputs-archive "$ARCHIVE" --inputs-sha256 "$SHA256" --revision "$(git rev-parse HEAD)" --staging-root "$NEW_STAGING" --out dist/plugins
```

首次生成库存需全新 staging 路径。已有完整库存可只传 `--staging-root` 和 `--out`。工作流上传的 `OhMyMeme-extension-<id>-v<版本>-<tag>.zip` 是未验收的 Actions artifact。构建器在生成库存前移除本机 wheel 地址与绑定临时解释器的包装器。切换版本时需同步更换锁定输入，回退时恢复整套匹配的宿主、运行环境和插件。

插件发行独立于宿主版本。维护者使用新标签在 `OhMyMeme/OhMyMeme-Plugins` 创建 Release 草稿，上传本批平台 ZIP 和仅含这些附件的 `SHA256SUMS.txt`，逐一比对 GitHub 返回的附件名称、大小及 SHA-256。测试批次标记为预发布且不设为 Latest；正式版须单独验收。安装时按预览返回的具体标签重新校验附件，不跟随其间变动的最新版本。

## 外部兼容契约

用户数据仍位于 `%APPDATA%/OhMyMeme/config.json` 与 `%LOCALAPPDATA%/OhMyMeme/`；远程同步仍使用 `{root}/memes/` 与 `{root}/meme-index.json`，远端保持扁平布局。运行期 manifest 只读写 v5，目录 `dir` 相对 `cache_dir`，根为 `""`；旧 v4 远端可经显式 push 升级，pull 遇旧版会提示先迁移或 push。启动时若发现需要迁移的旧图库，会先询问是否升级。确认后自动备份并迁移，取消则退出。**旧客户端不保证能读取 v5；回滚本地图库需恢复升级前的备份。** 局域网保持 LAN v1，默认不传输密钥配置；更新器仍只选择稳定版 release，并保留既有安装包文件名、平台架构和升级入口。合成单元通过不代表真实远端、设备或发布验收已通过。

## PR 贡献

欢迎提交 Pull Request。提交前请确保通过以下检查：

```bash
mise run lint
mise run typecheck-python
mise run test-python
mise run typecheck-frontend
mise run test-frontend
mise run test-contracts
mise run build-frontend
mise run e2e
mise run package-smoke
```

上述是既有质量门目标；R7 的 SDK/插件独立环境和离线构建输入正在共享更新，实际结果以对应 workflow 为准，不能据文档或历史测试数字声称当前全绿。此清单不是本地自动运行未授权浏览器/制品测试的许可。

网格拖拽槽位回归探针位于 `tests/fixtures/grid_slot_probe.cjs`。

## 贡献者

[![Contributors](https://contributor.starsfire.top/OhMyMeme/OhMyMeme/)](https://github.com/OhMyMeme/OhMyMeme/graphs/contributors)

## AI 辅助开发

本项目包含 `AGENTS.md` 文件，供 AI 编码助手读取以了解项目结构、代码规范和关键实现细节。若通过 AI 修改代码，请确保 AI 读取该文件后再进行操作。

## 架构

```
┌─────────────┐     ┌──────────────────┐
│  系统托盘    │◄────│   全局快捷键      │
│  (pystray)   │     │  (Ctrl+Alt+M)    │
└──────┬──────┘     └──────────────────┘
       │ 呼出
┌──────▼──────┐     ┌──────────────────┐
│  WebView    │────►│   Bottle API     │
│  Vue 3      │     │   (localhost)    │
└──────┬──────┘     └──────────────────┘
       │ API 调用
┌──────▼──────┐     ┌──────────────────┐
│   SQLite    │     │   本地缓存目录    │
│  元数据      │     │  缩略图+原图     │
└─────────────┘     └──────────────────┘
```

主窗口、设置和插件弹层基于 **Vue 3 + Naive UI**，都使用主 WebView 上的显式 `JsApi` 契约。`frontend/main/` 负责图库和窗口，`frontend/settings-vue/` 负责弹层组件，生产构建统一输出 `src/webui/dist/ohmymeme-desktop.js`。

扩展不进入该宿主进程执行专属算法：

```text
插件 iframe → ExtensionSlot → /api/extensions → ExtensionHost
                                                  ↕ action / service / callback
sidecar CPython + stdlib SDK + 单插件 payload → 插件算法、协议与依赖
                                                  ↕ workspace 相对文件 / 公共服务
HostServices → Container sink / 图库事务 / manifest / 受控配置 / 原生对话框
普通同步 → ServiceOwner → 独立连接 sessions；diff/hash/pull commit 留宿主
```

上述调用链已接入 SDK3，旧宿主 LAN 与 SDK1 过渡路径已删除；源码门禁与合成单元不是正式制品或发布验收，仍保持 `release_verified: false`。

## 实现要点

### 启动时序
启动先由 `get_init_data()` 渲染数据库数据，后台执行 `rescan_cache()`，再读取扩展资格和精确同步连接，仅所选 object-store 服务可用时调用 `run_auto_sync()`；更新检测与后台工作并行，不依赖同步成功。**动画开启时动画播放期间即并行加载**；**动画关闭时降级 300ms 延时**。**先 rescan 再 sync**（文件与 DB 一致后再对比远端）。

### 缓存去重
扫描缓存目录（含分组子目录）时**双重去重**：按相对路径 + 文件名查 DB 防止每次启动重复注册（不同分组下的同名文件互不顶掉），按 SHA-256 哈希查 DB 防止同图不同名重复。导入（拖入/对话框）同样有哈希去重。

### GIF 剪贴板
Windows 上 GIF 复制同时写入三个剪贴板格式：`CF_DIB`（首帧 BMP）、`CF_HDROP`（文件路径，QQ/微信粘贴动图必需）、自定义 `"GIF"` 格式。**移除 CF_HDROP 会导致 QQ/微信粘贴 GIF 变静态图。**

### 复制处理模式
设置页「复制处理」下拉（配置 `copy_resize_mode`：0不处理；1webp缩放，默认；2转gif；3转gif隐写原图）：复制超过 `copy_resize_max`（默认 200px）的静态图时按模式处理，动图（GIF/动画 WebP）不受影响。仅模式 1 缩放原图（转 WebP 缩放到限制内，QQ/微信原生支持 WebP）；模式 2/3 按原分辨率转 GIF（模式 3 额外隐写原图，失败时原样复制原图）。处理结果写入系统临时目录 `ohmm_resize_<md5>_<max>_q<质量>_v<版本>.webp` / `ohmm_gif_<md5>_v<版本>.gif` / `ohmm_stego_<md5>_v1.gif` 并保留（CF_HDROP 需在粘贴时仍可读取）；缓存键含编码参数与版本号，改编码逻辑后旧缓存自动失效，命中时校验文件完整性，同一表情重复复制直接复用。

### 加密降级
加密优先使用 `cryptography.fernet.Fernet`，不可用时降级为 `hashlib.pbkdf2_hmac` + XOR + base64。**不能移除 XOR 降级**，否则无 `cryptography` 时系统崩溃。

### Sync 集合合并
远端 manifest 中的 `collections` 用文件名关联（非 ID）；v4 下按每个表情的 `dir` 落盘。生产 pull 的元数据事务更新本次表情的唯一目录归属与顺序，不清空无关本地表情/分组；旧 `_apply_remote_collections` 并集合并辅助入口仍供兼容/LAN 调用，不能用它代称整个生产 pull 提交链。

### Manifest 自动清理
构建 `meme-index.json` 时，空叶子手工分组在发布成功后从 DB 删除；空派生分组不从 DB 删除，但无成员也无子项时仍跳过序列化。因此本地存储迁移保留空目录，不代表空目录已随远端 manifest 同步。

### 整理模式反馈
整理模式（标题栏单开关）同时承担点选、框选与拖拽换位：单击/回车勾选、当前挂载真卡的空白框选、已加载卡片拖拽调整顺序、点击不复制；底部悬浮工具栏提供全选（按当前筛选全量选择）/ 取消选择 / 批量删除与退出。`canReorder()` 仅在未搜索、未按标签筛选，当前为全部/未分类/普通分组（含子分组），且已开启整理模式时允许排序。虚拟网格卡片保持等宽等高，行距由卡高和 10px 间隙确定；框选限当前挂载已加载区域，滚动取消；拖拽通过边缘自动滚动到新挂载真卡，提交扩展连续窗口的完整顺序。选择 id 不随缓存淘汰丢失；长拖期间受保护缓存可临时超过常规 2000 项，结束后回收。此时普通表情卡为 `scale(0.95)`，沿用浏览时的 2px 边框，并以独立 `rotate` 属性作轻微快速晃动；正在拖拽、FLIP 让位、列表加载入场和文件夹卡均不晃动，系统减少动态效果偏好会禁用该动画。拖动预览保留整张卡片与 `scale(0.95)` 的尺寸，真实槽位保持等尺寸占位。多选预览最多叠三层，鼠标旁显示完整数量。所选卡片跨出缓存时按需补页，加载完成后整组按原相对顺序提交。开启工具栏整理开关时沿用现有入场反馈；仅明确关闭该开关时保留当前卡片，以动画退场。搜索、标签筛选、切换分组或进入虚拟分组导致的资格变化均按普通刷新处理，不播放退场动画。不支持跨视口连续框选、修饰键选择语义或键盘拖拽；已有 Enter/Space 勾选与全选按钮可作为键盘替代。部分已加载表情的排序采用位置保持的置换语义：只交换传入表情原先占用的槽位，未传入项的位置不变；后端以单事务规范化整个全局或分组作用域的排序编号。

## 技术栈

| 模块 | 技术 | 理由 |
|------|------|------|
| UI | PyWebView (v6) + Bottle + Vue 3 + Naive UI + Lucide | 原生 WebView 渲染，Vue 3 + Naive UI 组件化前端（Vite 构建，图标用 Lucide） |
| 托盘 | pystray | 最轻跨平台托盘库 |
| 热键 | pynput | 支持 Windows、macOS 和 Linux X11 的全局组合键，长按只触发一次 |
| 图片 | Pillow | 业界标准 |
| 剪贴板 | ctypes (Win32 API) | 零外部依赖，GIF 动画原始字节 |
| 数据库 | SQLite3 (WAL) | 内置，线程安全 |
| 加密 | cryptography (Fernet) | 轻量对称加密 |
| 窗口 | frameless + JS 拖拽 | 自定义无边框体验 |

## 许可证

GPL-3.0，完整文本见根目录 `LICENSE`。

第三方许可矩阵、`NOTICE`、`LICENSES/` 与 `THIRD-PARTY-NOTICES/` 及其打包工具链已移除，不再随构建分发。微信工具及偏移归插件，C++/CMake 源码不是外部 EXE 来源-二进制证明，本轮未交付或验证这些真实原生制品。
