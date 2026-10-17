# OhMyMeme

轻量化跨平台表情包管理系统 — 突破表情包上限，快捷键呼出、搜索即复制。

插件解耦与架构改造的范围、阶段状态及验证边界见 [执行记录](docs/plugin-decoupling-implementation.md)。

新的严格插件化改造以 [宿主零专属内容实施记录](docs/plugin-neutral-host-implementation.md) 为准：专属界面、配置、动作及依赖将归各插件；上轮有限解耦不等于该目标已经完成。

SDK2 公共契约位于 `packages/plugin-sdk`；设置页通用扩展入口使用插件描述符提供动作与界面。独立 worker 已有本机隔离原型，缺少运行时或匹配 payload 时明确不可运行，不回退宿主依赖。来源迁移与发布交付仍按实施记录分阶段推进。

构建期可用 `scripts/plugin_payload_build.py` 从显式锁与离线输入物化 runtime/payload，宿主构建以 `--worker-runtime` 接收已校验运行环境；运行期不执行 pip。未提供运行环境时仅基础图库可用。原型库存、构建输入检查与当前发布验收是不同的证据。

SDK2 单平台插件 ZIP 由 `scripts/plugin_extension_package.py` 组装。Telegram 已迁为自有 SDK2 动作/配置/界面与测试，详情见 `plugins/source.telegram/README.md`；真实账号、浏览器与发布产物验收仍未执行。

其他来源的专属代码、界面与工具也归各 `plugins/source.*`；手机版 QQ 为 `source.qq-mobile`。微信 helper 的 CMake/C++ 与 offsets 位于微信插件中，不再是宿主打包输入。来源包缺少平台 payload 时仍不可运行，不借用宿主环境。

本文描述当前源码及本轮工作树实现，不等于发布验收：真实冻结产物启动、真实 GitHub 仓库导入及真实设备 LAN 联调仍须另有证据。历史 staging、许可证矩阵和旧计划中的通过记录不能替代这些验收。

### **QQ交流群：891636253**

![picture](https://raw.githubusercontent.com/OhMyMeme/OhMyMeme/refs/heads/dev/resource/picture.gif)

## 功能

- **系统托盘运行** — 最小化资源占用，后台常驻
- **单实例运行** — 重复启动时自动检测已有实例（Windows 命名 mutex / POSIX 锁文件），Windows 弹窗提示后退出、其他平台静默退出，避免多开引起的数据冲突
- **全局快捷键** — 默认 `Ctrl+Alt+N` 呼出/隐藏主面板；Windows 可选在鼠标所在屏幕显示隐藏的主面板，默认关闭。内置运行期自愈：回调异常不会拖垮键盘监听线程，守护线程周期性检测监听线程存活，Windows 下另以无害 F15 探针（每 30s）验证键盘钩子未被系统静默移除，任一失效自动重启监听并重新注册，无需重启软件；热键相关事件（注册/异常/线程死亡/自愈）会追加到 `data_dir/hotkey.log` 便于排查
- **表情管理** — 导入/搜索/标签分类/收藏/自定义分组
- **分页虚拟网格** — 按每页 200 项加载与复用连续缓存窗口，视口外卡片不挂载（需要 ResizeObserver 与元素滚动方法）；未加载处显示等尺寸骨架，可直接跳到远处加载；底部显示查询总数或加载状态，失败时可点击「加载失败，点击重试」重新加载；滚动超过两屏后显示「回到顶部」，返回包含子分组文件夹的网格顶部；框选、排序手势及保存期间禁用这两项操作
- **一键复制** — 点击表情包自动复制到剪贴板（GIF 保留动画）；Windows 可选在全局快捷键呼出后安全尝试粘贴回原窗口。仅由全局快捷键从隐藏状态呼出的主窗口，会在复制成功后自动隐藏，普通窗口、托盘呼出及复制失败时保持可见
- **整理模式** — 单开关合并点选、自研框选与拖拽换位：单击/回车勾选、当前挂载真卡的空白框选（重复框选反选，空白点击不清空）；可排序视图支持卡片拖拽与上下边缘自动滚动、按需加载目标页；底部悬浮工具栏支持全选（按当前筛选结果全量选择）/ 取消选择 / 批量删除；此模式下点击不复制、不显示快捷收藏
- **原生文件拖拽** — 关闭整理模式后可将表情拖到外部应用；仅由全局快捷键从隐藏状态呼出的主窗口，会在拖拽成功后自动隐藏，普通窗口、托盘呼出及拖拽失败时保持可见
- **复制处理** — 设置页四种模式（不处理 / WebP 缩放 / 转 GIF / 转 GIF 隐写原图）：复制超限尺寸（>200px）的静态图时按所选模式处理，WebP 模式缩放到小尺寸，转 GIF 的两种模式保持原分辨率；隐写模式可无损还原原图；导入含隐写的 GIF 会自动解码并只入库还原后的原图（网格显示原图并标记「隐写导入」，载体 GIF 不入库，此行为不受模式影响）
- **拖放导入** — 直接拖拽图片到窗口即可导入
- **文件夹导入** — 一键导入整个文件夹的图片，可选自动创建同名分组
- **右键菜单** — 重命名/收藏/打标签/添加分组/加入分组（任意视图可用，子菜单列出全部分组树，可搜索）/从分组移除/删除；表情卡悬停显示快捷收藏按钮，侧边栏分组悬停显示「⋯」快速操作入口
- **设置界面** — 表单改动未保存时关闭会提示确认；局域网开关/密钥传输/存储位置等立即生效的选项带「立即生效」标注
- **标签** — 右键表情打开标签编辑器：点选已有标签、搜索过滤、或输入新建，点击标签按多标签交集筛选；搜索框关键词同时匹配文件名与标签名
- **GIF 动图** — 网格内自动播放，可在设置中关闭
- **分组筛选** — 按收藏夹或自定义分组过滤，点击标签+分组叠加搜索；分组名未手动排序时按自然顺序展示（数字按数值 1,2,10，中文按拼音）
- **目录即分组** — 分组就是表情包图片目录（`cache_dir`）下的子文件夹，可直接在资源管理器里新建/改名/移动目录整理，应用会自动跟上（磁盘改名表现为新建同名组、旧组保留但清空）；应用内加入分组 = 把文件移动到该分组目录，改名分组 = 重命名目录，双向一致
- **未分类分组** — 自动汇总根目录（未归入任何分组文件夹）的表情，可在设置中开关显示
- **分组/标签栏横向滚动** — 栏内溢出时显示细滚动条，鼠标滚轮横向翻页
- **本地缓存** — 缩略图+原图双层缓存，离线可用
- **缓存扫描** — 启动时自动扫描缓存目录（含各分组子目录），已有文件无需重复导入；按相对路径 + SHA-256 双重去重
- **导入限制** — 拒绝接收超过 2K 分辨率（最长边 2560px）或超过 20MB 的表情，跳过并提示
- **自定义存储位置** — 设置页可更换表情包图片存放目录，切换时可选迁移原图与合法空目录；先停止并排空目录监控，再发布共享资产路径的新根，跨卷复制校验哈希。未完成变更按持久阶段在启动时恢复，不承诺任意失败均自动前滚
- **同步进度条** — 上传/下载实时显示进度、速度、当前文件，支持后台运行
- **本地备份与恢复** — 设置页一键导出全量备份 ZIP（原图 + 数据库，标签/收藏/分组/排序随库保留，不压缩省时间），备份内按相对路径保留分组目录结构，可选备份目录与备份列表管理；新设备空库一键恢复（兼容旧版扁平备份包），仅 PC 间迁移
- **远程同步** — FTP / S3 / R2 / WebDAV 多端同步
- **局域网互联** — 与同一局域网内的手机版 OhMyMeme 配对，互相同步表情包与配置（UDP 发现 + 密钥握手 + AES-GCM 加密会话）
- **手机导入** — ADB 一键从 Android 手机拉取 QQ 表情包缓存并打包 ZIP（自动识别主存储与外置 TF 卡路径）
- **电脑版 QQ 提取** — 从 PC 版 QQ（QQNT）本地缓存批量提取收藏表情（可复用模块，见下）
- **Telegram 表情导入** — 从 Telegram Desktop 本地缓存解密提取表情包（WebP 直取、WebM 有损 q80 转 WebP 且保留透明通道，自动跳过动态表情的静态重复版），支持手动指定 tdata 目录并记忆
- **微信表情导入** — 从微信电脑版缓存提取收藏表情（Windows，需微信正在运行）：C++ 辅助二进制提取进程内存密钥 → AES-CBC 解密表情数据库 → CDN 下载并校验 MD5；支持多账号选择，二进制发布时校验 SHA-256 防篡改（发布版内置真实哈希，未配置时默认拒绝执行）
- **危险操作** — 设置页一键清空本地或云端全部数据（需双重确认）
- **无边框窗口** — 自定义标题栏，鼠标拖拽移动
- **自动更新** — 启动时检测新版本，运行期间每日自动检测，下载安装包后一键升级

## 快速开始

### 官方插件扩展边界

`config/plugin-manifest.json` 是唯一的 canonical 清单，registry 只接受其中按固定顺序声明的九个官方 provider。每个条目使用 `ohmymeme.plugins.v1` 的标准入口点；零参数 `create_plugin()` 每次都返回独立状态实例，缺失、禁用或不兼容的 provider 保留原失败哨兵而不回退到其他 provider。

| 提供方标识 | 入口点 |
| --- | --- |
| `source.qqnt` | `ohmymeme.plugins.v1:source.qqnt = ohmymeme_plugin_qqnt:create_plugin` |
| `source.telegram` | `ohmymeme.plugins.v1:source.telegram = ohmymeme_plugin_telegram:create_plugin` |
| `source.douyin` | `ohmymeme.plugins.v1:source.douyin = ohmymeme_plugin_douyin:create_plugin` |
| `source.wechat` | `ohmymeme.plugins.v1:source.wechat = ohmymeme_plugin_wechat:create_plugin` |
| `sync.ftp` | `ohmymeme.plugins.v1:sync.ftp = ohmymeme_plugin_sync_ftp:create_plugin` |
| `sync.s3` | `ohmymeme.plugins.v1:sync.s3 = ohmymeme_plugin_sync_s3:create_plugin` |
| `sync.r2` | `ohmymeme.plugins.v1:sync.r2 = ohmymeme_plugin_sync_r2:create_plugin` |
| `sync.webdav` | `ohmymeme.plugins.v1:sync.webdav = ohmymeme_plugin_sync_webdav:create_plugin` |
| `transport.lan` | `ohmymeme.plugins.v1:transport.lan = ohmymeme_plugin_lan:create_plugin` |

- 宿主拥有 SQLite、缓存、manifest、Config、UI、原生能力与 LAN 安全边界；这包括数据库写入、缩略图/缓存、manifest 提交、WebView/Bridge、剪贴板/拖拽/窗口，以及 LAN 认证、审批、加密和命令白名单。
- 插件仅接收窄配置、限域密钥和 operation 临时目录，不接收持久 Config、缓存或存储路径。Telegram passcode、抖音 Cookie 和同步凭据仅在本次 operation 内可用，输出先由宿主脱敏后再交给 UI。
- OperationCoordinator 管理 provider 的启动、取消和资源回收；宿主创建 operation、注册线程/进程/socket，并在 drain 后清理临时目录，插件只通过窄端口提交结果或执行网络/导入职责。
- `scripts/plugin_packaging.py` 提供源码/元数据检查、`--pack-zips`（生成 `OhMyMeme-plugin-<id>-v<version>.zip`）与 `--install-dev`（按真实安装事务装入指定 data_dir），并保留显式 staging 输入的 source/frozen parity 检查。旧 `fixtures/plugin-parity/frozen-staging` 是历史证据，不是当前冻结产物；依赖它的报告须按现行分发重新生成，不能据此声称真实冻结运行通过。
- 九个 provider 的 parity 基线只允许 ids、timestamps、temporary paths、thread ordering 差异；`scripts/plugin_docs_check.py` 读取 Todo1 inventory、canonical manifest 和三份架构文档，防止文档脱离当前入口和边界；`fixtures/plugin-parity/docs-invalid/` 与 `fixtures/plugin-parity/docs-conflicting-nonfeatures/` 分别覆盖缺失事实和矛盾非功能声明。
- 许可证、来源和历史发布范围见 `docs/plugin-license-matrix.json`、`NOTICE`、`LICENSES/` 与 `THIRD-PARTY-NOTICES/`；材料及现有校验脚本均保留。旧 Todo14 生成链依赖当前缺失的 `.omo/evidence/pluginized-recomposition-parity/` 输入，现行宿主基础依赖与独立插件 ZIP 的范围和哈希需再生成，现存矩阵不是当前发布批准。外部下载的微信 helper 及其 CMake/OpenSSL 输入不随制品交付；本地 helper 源码映射不构成外部 helper EXE 的来源到二进制可复现性证明。
- 这是固定官方包的重组边界，不提供 marketplace 或不受信任插件沙箱。
- 官方插件不随安装包（冻结产物与各平台安装包）分发、也不随应用启动自动加载：首次使用在设置「插件」中从 GitHub 仓库导入（推荐，默认匹配当前版本 tag，失败回落 HEAD，直连失败经 GitHub 镜像重试）或选择官方插件 ZIP 导入，安装后仍由独立 worker 进程运行；未导入时对应导入/同步/LAN 入口隐藏或返回原有失败哨兵。旧版本平铺种子的 `bundled` 副本会在启动时清理，需重新导入。
- 第三方插件仅支持本地 ZIP 安装、卸载与重启生效的启用管理；也不接收动态 Bridge、任意 HTML/JS 注入或任意执行能力。UI 仅限声明式 UI 注入白名单（`ui.json`）与插件详情页沙箱 iframe。
- 插件目录查询 `/api/plugins` 无启动副作用。`enabled`/`configured_enabled` 表示保存的启用意图，`effective_enabled` 是本进程启动时生效的状态，差异由 `pending_restart` 提示；只有已安装、依赖/兼容满足且本进程有效启用时 `can_use` 才为真，不代表 worker 已启动。两窗口共用 `frontend/shared/plugin-state.ts` 的实现、各自持有状态；初始或请求失败不放行业务入口，有失败重试，安装/卸载/重载/回退及保存后同窗刷新，跨窗通过可见/聚焦重取而非轮询。管理页仍列出全部可安装官方项及不可用原因。
- 导入行（含第三方注入）、LAN 区及其状态/IP 查询、同步后端选项均按 `can_use` 门控；旧同步类型不可用时保留配置但隐藏可操作表单/按钮，无可用同步插件时隐藏自动同步选项。主窗口远端菜单与启动 `run_auto_sync` 还要求所选 `sync_type` 对应后端可用。
- 当前是**宿主供应共享基础依赖的过渡方案**：`requirements.txt`、构建脚本和插件 `runtime_modules` 显式声明/检查 boto3、botocore、cryptography、curl_cffi 等；插件代码独立交付不等于依赖已完全从宿主剥离。冻结构建仍排除 `gmssl`，抖音插件会报告依赖缺失，不应承诺冻结版导入可用。

`plugins/source.qqnt` 是实际 QQNT 算法包，入口为 `ohmymeme_plugin_qqnt:create_plugin`（`ohmymeme.plugins.v1`）。实例通过 operation 临时目录和 `ImportSink` 工作；昵称缓存、用户输出路径、外部导出覆盖校验、线程和数据库生命周期均属于宿主。旧 `ohmymeme.integrations.imports.qqnt` 保留兼容接口。完整九包源码、仓库 `plugin.json` 与发布 ZIP 由 `scripts/plugin_packaging.py` 统一校验。

`plugins/source.telegram` 和 `plugins/source.douyin` 分别持有 Telegram 解密/转换/批量导入与抖音协议/ABogus 算法，工厂为 `ohmymeme_plugin_telegram:create_plugin`、`ohmymeme_plugin_douyin:create_plugin`。进度、取消和子进程清单按实例隔离；passcode/Cookie 仅从 operation 临时密钥读取，输出经宿主 policy 脱敏，结束后清除。旧模块保留公开调用接口，不保存算法副本。

`plugins/source.wechat` 持有微信账号检测、helper JSON 协议、源 SQLite/WAL 解密与 CDN 下载算法，入口为 `ohmymeme.plugins.v1:source.wechat = ohmymeme_plugin_wechat:create_plugin`。helper 持久缓存、发布 SHA-256 和 ResourceLocator/offsets 定位仍由宿主保管，只把校验后的 helper 与 offsets 的 operation 内副本交给插件。读取的是用户微信源库，不是应用数据库；下载结果仅交 `ImportSink`，不直接写入应用 DB、缓存或 manifest。保留 masked/RVA 协议、CDN 白名单、逐跳 SSRF 与 MD5/图片字节校验，缺少真实 helper 哈希时默认拒绝。取消和 90 秒 helper 超时通过宿主 OperationCoordinator 回收进程，等待退出后清理临时目录。

四个默认导入界面沿用原标签、参数、结果与失败哨兵，宿主固定 dispatcher 为同一提供方保留同一实例的进度/取消会话；缺失、禁用、不兼容的包不会回退到其他提供方。旧 `ohmymeme.integrations.imports.wechat` 仅保留发布 ABI 与宿主 helper 资源策略。九个官方包可通过 `mise exec -- python scripts/plugin_packaging.py --install-editable-official` 配合九个包路径离线安装（开发/测试用）；发布 ZIP 由 `mise run plugins-pack`（等价 `--pack-zips --out dist/plugins`）生成，冻结产物不再收集插件模块，官方插件按上述按需导入模型加载。

### 下载

从 [Releases](https://github.com/OhMyMeme/OhMyMeme/releases/latest) 下载对应系统的安装包或可执行文件，直接运行。

### 从源码运行

**环境要求**: Python 3.10+

项目提供 `mise.toml` 与 `mise.lock` 固定 Python 3.12 和 Node 22，并统一常用开发命令：

```bash
mise install python node npm --locked
mise run setup
mise run run
```

可用任务通过 `mise tasks ls` 查看；`mise run check` 会依次执行 lint、Python 严格类型与测试、Vue 严格类型与 Vitest、契约测试、前端构建、Playwright 浏览器测试和发布契约 smoke。各门禁也可独立运行：`lint`、`typecheck-python`、`test-python`、`typecheck-frontend`、`test-frontend`、`test-contracts`、`build-frontend`、`e2e`、`package-smoke`。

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
cd ohmymeme
pip install -r requirements.txt
python -m ohmymeme
```

主窗口与设置窗口都是 **Vue 3 + Naive UI**：主窗口源码在 `src/ohmymeme/presentation/frontend/main/`（按 app、features 与 shared 组织），设置窗口源码在 `src/ohmymeme/presentation/frontend/settings-vue/`，两者共用 `frontend/shared/` 的 Naive 主题与设计 token。每个窗口都是独立 webview，分别由 `vite.config.ts` 与 `vite.settings.config.ts` 构建为 IIFE 单文件 `src/webui/dist/ohmymeme.js` 与 `src/webui/dist/settings-vue.js`。`src/ohmymeme` 是唯一 Python 包，不能使用已移除的 `src.*` 模块路径导入。**源码运行**时若任一产物缺失会自动执行对应构建；手动构建方式：

```bash
mise exec -- npm ci       # 按 package-lock.json 安装前端依赖
mise run build-frontend   # 依次构建两个窗口 → src/webui/dist/{ohmymeme,settings-vue}.js
```

`src/webui` 与 `src/resources` 是源码运行时静态资源，不是 Python 包；对应产物缺失时页面返回 503 并给出构建提示。冻结构建会将它们分别放入 `ohmymeme/webui` 与 `ohmymeme/resources`，并将 `config/offsets.json` 与 canonical `config/plugin-manifest.json` 原样放入 `ohmymeme/config/`。

### 同步与 LAN 实现包

`plugins/sync.ftp`、`plugins/sync.s3`、`plugins/sync.r2`、`plugins/sync.webdav` 分别持有真实 FTP/FTPS、S3/OSS、R2 和 WebDAV 网络实现。四包的 `ohmymeme.plugins.v1` 入口分别为 `sync.ftp = ohmymeme_plugin_sync_ftp:create_plugin`、`sync.s3 = ohmymeme_plugin_sync_s3:create_plugin`、`sync.r2 = ohmymeme_plugin_sync_r2:create_plugin`、`sync.webdav = ohmymeme_plugin_sync_webdav:create_plugin`。宿主 `RemoteBackendPort` 适配器接收旧配置，验证后只投递不可变配置 record 与操作限域的密钥读取器；每个线程/连接有独立实例，关闭后撤销密钥并清理临时文件。上传和下载通过宿主临时投影，插件不接收持久缓存路径。R2 包已持有自己的网络实现，不再跨包 import S3 插件；仍使用宿主提供的 boto3/botocore，不通过 S3 provider 选路。

`plugins/transport.lan` 的入口为 `transport.lan = ohmymeme_plugin_lan:create_plugin`，只负责 socket 字节 I/O、UDP 发现与多接口源地址选择。宿主保留 LAN v1 帧限额/解析、HMAC/PBKDF2/AES-GCM、重放策略、设备审批、命令白名单、文件校验和持久化。listeners、sessions 和等待任务先注册到 `OperationCoordinator`；关闭 socket 会唤醒阻塞读，挂起会话在 deadline 报告中保持可见，真正退出前不会释放宿主状态 lease。启停不持久化，默认不分享密钥。

`Container.sync`、`Container.lan` 经运行时加载已安装包，`PluginCatalog` 统一判断可用资格；缺失、禁用、描述符/入口不兼容均拒绝，固定 Bridge/UI 不变。配置错误（包括 bool 冒充 int）在加载 provider 或访问网络前报告具体字段；不再把无效超时/寻址配置悄悄转换为默认值。`docs/plugin-{sync,lan}-config-matrix.json` 与 `scripts/plugin_{sync,lan}.py` 是离线/回环 fixture 的证据入口，不是本轮真实服务或设备验收。editable 安装仅供显式开发/旧测试，不是用户 ZIP 安装的前提；`--source` 需显式提供 staging 等输入，其工厂探针不等于冻结可执行文件运行。

`Container.build_manifest`/写入回调使用本实例可重入锁，并显式传入 DB 与资产路径；`core/manifest_format.py` 是唯一格式/解析实现，`app/manifest_service.py` 仅兼容导出。`SyncService` 持有实例进度和进度锁，旧模块级变量只供兼容入口。生产 pull 由 `PullCommitService` 管理文件替换与 journal v2，`MemeDB.apply_remote_pull_metadata` 单事务提交文件目录、元数据、排序和唯一分组；恢复对照完整提交期望而非仅凭同名行，旧 v1 模糊提交窗口会保留日志并报错，需人工核验。该内部 journal 升级不改变 manifest v4、当前 DB 身份或 LAN v1 协议。

### 固定插件兼容边界

设置页通过只读 `/api/plugin-ui` 消费 `src/webui/plugin-ui.json` 的九个固定宿主 UI 投影。`api/ui_contributions.py` 逐字段严格校验既有 label/icon/screen/handler、action 参数 schema 与进度映射，设置窗口先整体校验该投影且设置加载成功后才挂载外壳并绑定原来源行和同步面板；SVG、布局、取消/结果和 Bridge 公开签名不变。UI 数据由 `scripts/plugin_ui_dispatch.py --write-host --actions docs/plugin-action-matrix.json` 从 Todo6 固定矩阵生成，再运行 `mise exec -- npm run build:settings` 构建设置窗口产物；`--check` 核对矩阵、schema、fixture、宿主 JSON 产物与现用 Vue 消费接线，不证明冻结制品或浏览器运行结果。固定投影之外，插件 UI 仅经声明式 UI 注入白名单（`ui.json`：导入区行、详情面板，字段类型受白名单约束）与详情页沙箱 iframe（显式加载、严格 CSP、postMessage 动作 allowlist）接入；不加载任意插件 HTML 到宿主 DOM，不支持额外字段、动态 Bridge/DOM 注入；UI 记录不进入 Config，手机版 QQ/ADB 仍在边界外。

插件目录、安装/卸载/重载/回退、GitHub 和 UI 路由的实现位于 `presentation/desktop/routes/plugins.py`，由 `window_manager.py::build_bottle_app` 注册；窗口模块不再保留第二份内联插件路由。

桌面 Bridge 的四个导入入口（QQNT、Telegram、抖音、微信）经固定 dispatcher 与 `app/runtime_imports.py` 进入 worker RPC，保留原方法、参数默认值、成功/取消对象及进度字段。宿主保留 sink、昵称缓存、外部导出和资源协调，不直接 import 已安装插件执行算法；显式缺失、禁用或不兼容仅返回该方法的失败哨兵，不改用其他 provider。同步与 LAN 保持宿主固定动作映射，手机版 QQ/ADB 不参与插件分派。

`docs/plugin-abi-matrix.json` 与 `docs/plugin-action-matrix.json` 固定现有契约及调用方，可用 `mise exec -- python scripts/plugin_abi_matrix.py --check --abi docs/plugin-abi-matrix.json --actions docs/plugin-action-matrix.json --report <报告路径>` 离线核对。适配器属于宿主，不作为插件上下文传递；官方插件在独立 worker 进程中运行，只接收对应操作参数和窄端口，不接收完整 Config、WebUI、数据库或宿主持久目录。此边界不支持任意命令、动态 Bridge 方法、任意脚本贡献或市场；不受信任代码沙箱不提供，插件详情页 iframe 仅为受限沙箱。

### 源码目录与依赖方向

```text
src/
  ohmymeme/                 唯一 Python 包，可通过 python -m ohmymeme 启动
    app/                    启动、容器、目录与设置
    core/                   纯领域值/规则、配置、数据库、资产、导入与 manifest
    services/               同步、局域网与更新服务
    integrations/           平台能力与外部导入适配器
    presentation/           pywebview、Bottle 与前端源码
    cli/                    独立命令行入口
  webui/                    主窗口与设置窗口的源码静态资源
  resources/                启动视频、图标等运行时资源
  wechat_keyfinder/         微信密钥提取辅助程序源码
config/                     发布配置输入，例如 offsets.json
scripts/                    开发、启动器与构建脚本
tests/                      单元、集成、协议与发布契约测试
```

依赖方向从入口层流向 `core` 和服务层，平台集成与 UI 通过应用层调用核心能力。静态资源不作为 Python 模块导入。源码布局由 `mise.toml` 设置 `PYTHONPATH=src`，实际导入形式是 `ohmymeme.core...`，不是 `src.ohmymeme...`。源码启动命令固定为 `python -m ohmymeme`。

完整的目录、子目录、文件职责和推荐阅读顺序见 [`docs/project-structure.md`](docs/project-structure.md)。

主窗口启动时播放 `src/resources/OhMyMeme.mp4` 启动动画（全屏遮罩，视频结束或 6s 兜底后淡出），仅启动时播放一次，快捷键/托盘呼出不重播。设置页「显示启动动画」开关（配置 `show_startup_animation`，默认开）可关闭动画：关闭时不播放视频，降级为 300ms 延时后加载后续内容；开启时动画播放期间即并行加载（无 300ms 延时，动画天然覆盖桥接稳定时间）。

可用调试参数：

| 参数 | 说明 |
|------|------|
| `--debug-update` | 强制弹出更新对话框（测试用） |
| `--debug-startup` | 输出开机自启检测详情（注册表键、启动文件夹） |
| `--debug-adb` | 输出 ADB 检测详情及运行时日志（路径、版本、adb 命令） |
| `--debug` | 输出所有 DEBUG 级别日志 |
| `--silent` | 启动时最小化到托盘（源码模式下需显式传入） |

或使用 conda：

```bash
conda create -n ohmymeme python=3.12
conda activate ohmymeme
pip install -r requirements.txt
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

点击标题栏⚙按钮打开设置窗口：

| 选项 | 说明 |
|------|------|
| **快捷键** | 自定义全局热键，格式如 `Ctrl+Shift+M` |
| **热键在鼠标处显示** | 默认关闭，仅 Windows 生效；全局热键打开隐藏主面板时按鼠标所在显示器的工作区放置，不影响托盘激活 |
| **开机自启** | 系统登录时自动启动，可选静默启动（仅托盘） |
| **GIF 动画** | 关闭后网格中仅显示 GIF 首帧 |
| **复制处理** | 复制超限静态图时的处理模式：不处理 / WebP 缩放（默认，唯一缩放原图）/ 转 GIF（原分辨率）/ 转 GIF 隐写原图（原分辨率，可无损还原）；导入含隐写的 GIF 始终自动解码，只入库还原后的原图 |
| **上传进度条** | 上传时显示实时进度弹窗 |
| **上传完毕提示** | 上传完成后弹窗告知结果 |
| **下载进度条** | 下载时显示实时进度弹窗 |
| **下载完毕提示** | 下载完成后弹窗告知结果 |
| **从手机导入** | 通过 ADB 从 Android 手机拉取 QQ 表情包缓存并打包为 ZIP（设置页「导入」列表项，点击即开始） |
| **从电脑导入** | 从 PC 版 QQ（QQNT）本地缓存提取收藏表情（向导式：环境检查/选账号/输出位置/进度汇总） |
| **Telegram 导入** | 从 Telegram Desktop 本地缓存解密提取表情包（WebP/WebM，WebM 需 ffmpeg 有损 q80 转 WebP 且保留透明通道，自动跳过与动态表情重复的静态版；未自动检测到目录时可手动指定 tdata 并记忆） |
| **抖音导入** | 通过抖音网页版 API 下载自定义表情包（需粘贴登录 Cookie，WebP 原格式保存） |
| **微信导入** | 从微信电脑版缓存提取收藏表情（Windows，需微信运行）：辅助二进制提取密钥 → 解密数据库 → CDN 下载校验；支持多账号选择；发布版含二进制 SHA-256 防篡改（未配置真实哈希时拒绝执行） |
| **危险操作** | 一键清空本地/云端全部表情包（需输入 confirm 双重确认） |
| **局域网互联** | 设置端口与连接密钥，开启后同一局域网内手机版可发现并同步表情包/配置（见下） |
| **远程同步** | 配置 FTP / S3 / R2 / WebDAV 同步（见下） |
| **关于** | 版本号与检查更新、项目贡献者名单（`contributor.starsfire.top` 徽章） |

### 远程同步

支持四种后端同步多台设备的表情包库：

- **FTP** — 服务器地址、端口、用户名/密码（留空为匿名登录）
- **S3** — Endpoint、Region、Bucket、Access Key、Secret Key、路径前缀
- **R2** — Account ID、Access Key ID、Secret Access Key、Bucket、路径前缀（Endpoint 自动拼接）
- **WebDAV** — 配置项：`webdav_url`（服务地址）、`webdav_user`（用户名）、`webdav_password`（密码）、`webdav_path`（远程路径前缀，可选）。使用用户名/密码 Basic Auth 认证，密码自动加密保存；基于 Python 标准库 `urllib.request` 实现，无需新增依赖。同一批上传只对 `memes/` 目录创建一次，且已确认存在的目录进程内缓存，避免多线程上传时重复 `MKCOL` 触发远端锁

配置完成后点击「测试连接」验证，然后使用标题栏的⬆上传 / ⬇下载按钮同步。

同步索引 `meme-index.json` 使用 version 4，每个表情携带相对目录 `dir`；下载时按目录落回本地分组子目录（同一文件名出现在多个分组时只落在层级最深的分组），分组结构随同步分发到其他设备。

> ⚠️ 若设置中开启了「同步时删除远程文件」，上传操作会删除远程端已不存在的文件。
>
> ⚠️ version 4 索引与旧版本客户端不兼容：旧客户端读取会以「不支持的版本」拒绝整份索引，同步报「远端 manifest 解析失败」。当前实现直接写入 v4、暂不发版过渡，请在同步的两端使用同版本软件。

### 局域网互联

与同一局域网内的手机版 OhMyMeme 配对，无需公网即可互相同步表情包与配置：

1. **配置** — 设置页「局域网互联」设置端口（默认 17852）与连接密钥（留空表示同局域网内无需密钥，不推荐）
2. **开启** — 勾选「开启互联访问」临时启动服务（重启后默认关闭，不写入配置）
3. **连接** — 手机版扫描局域网发现本机，输入密钥配对；配对成功后电脑弹窗确认设备信息，允许后才开始同步
4. **安全** — 数据帧使用 AES-GCM 会话加密；设备连接需电脑端确认；配置同步默认剔除 FTP/S3/R2/WebDAV 等密码字段，开启「允许密钥传输」（仅本次会话，弹窗警示）后才会包含密钥；`push_file` 四重校验（文件名、≤64MB、sha256、合法图片），不合法字节绝不落盘

> ⚠️ 服务绑定 `0.0.0.0`，同一局域网内所有设备均可探测到本机（发现响应不含任何密钥信息）。仅在你信任的 Wi-Fi 下开启。

### 电脑版 QQ（QQNT）收藏表情提取

`ohmymeme.integrations.imports.qqnt` 提供从 PC 版 QQ（QQNT）本地缓存批量提取收藏表情的可复用模块：

- 自动读取 `C:\Users\Public\Documents\Tencent\QQ\UserDataInfo.ini` 获取用户数据目录（自适应 GBK/UTF-8 编码，支持 BOM）
- 多账号（纯数字子目录）识别，可通过 `uapis.cn` 查询昵称（本地 JSON 缓存 1 小时，可选、依赖网络）
- 表情目录：`<UserDataSavePath>/<QQ号>/nt_qq/nt_data/Emoji/personal_emoji/Ori`
- `os.walk` + `shutil.copy2` 复制，**逐文件容错**（失败跳过继续并通过 `on_error` 上报、清理半成品），进度/日志通过 `on_progress`/`on_log` 回调输出，不依赖任何 UI 框架；支持 `image_only` 仅提取图片、`overwrite` 覆盖已有目录（默认拒绝写入非空目录）
- 环境探测 `get_extract_status()` 可区分「配置缺失」「路径失效」「无可用账号」三种情况
- 已集成到设置页「从电脑导入」向导：环境检查 → 选账号 → 输出位置 → 进度与结果汇总；手动选择的配置文件/用户数据目录会持久化，提取过程支持取消；「选择配置文件/选择用户数据目录」按钮在探测成功后仍显示，指定用户数据目录后完全覆盖 INI 推导路径（应对多用户 Windows 下 `UserDataInfo.ini` 仅记录第一个用户路径的场景）
- 复制后按文件头魔数修正扩展名（QQ 缓存文件常无扩展名或扩展名错误）
- 无弹窗、无 `sys.exit`，失败以返回值/异常表达

> ⚠️ **许可证**：本项目按 **GPL-3.0-only** 协议分发。`ohmymeme.integrations.imports.qqnt` 改编自 GPL-3.0 项目 [QQFavoriteExtract](https://github.com/VanillaNahida/QQFavoriteExtract)（作者：香草味的纳西妲），其原始署名与 GPL 说明保留在对应插件源码中。

### 路径说明

| 用途 | 路径 |
|------|------|
| 配置文件 | `%APPDATA%/OhMyMeme/config.json` |
| 数据库 | `%LOCALAPPDATA%/OhMyMeme/memes.db` |
| 缓存原图 | `%LOCALAPPDATA%/OhMyMeme/cache/` |
| 缩略图 | `%LOCALAPPDATA%/OhMyMeme/thumbnails/` |
| 索引文件 | `%LOCALAPPDATA%/OhMyMeme/meme-index.json` |

## 构建

依赖 PyInstaller 6.0+。构建脚本使用 `src/ohmymeme/__main__.py` 作为包入口，不能依赖已移除的 `src.*` 入口。构建前请确认两个前端产物已生成：`src/webui/dist/ohmymeme.js` 与 `src/webui/dist/settings-vue.js`，源码运行时缺失会自动构建。

> **⚠️ 注意**: PyInstaller **不支持交叉编译**。`--windows` 参数只能在 Windows 系统上使用，`--linux` 参数只能在 Linux 系统上使用，`--macos` 参数只能在 macOS 上使用。
> 如需在本地构建其他平台安装包，请使用 [GitHub Actions](#ci-github-actions)（推送到 `main` 分支自动触发，或手动运行 workflow）。

```bash
pip install pyinstaller

# 自动检测当前系统打包
python scripts/build.py

# Windows 目标（仅在 Windows 上运行）
python scripts/build.py --windows

# Linux 目标（仅在 Linux 上运行）
python scripts/build.py --linux

# macOS 目标（仅在 macOS 上运行，产出 .app + .dmg；架构默认按机器自动检测）
python scripts/build.py --macos

# 指定 macOS 架构（arm64 / x86_64）
python scripts/build.py --macos --arch x86_64

# 仅打包，跳过安装包
python scripts/build.py --build-only

# 仅制作安装包（PyInstaller 已打包完时，仅 Windows）
python scripts/build.py --installer-only

# Linux 目标指定包类型：all | appimage | deb | rpm（默认 all）
python scripts/build.py --linux --installer-only --package deb
```

**Windows 安装包**: 需 [InnoSetup 6/7](https://jrsoftware.org/isdl.php)。

**Linux 包**: 支持 .deb / .rpm / AppImage，`--package` 指定包类型（`all` / `appimage` / `deb` / `rpm`，默认 `all`）。构建前需安装 GTK/WebKit 依赖（同上）。

**macOS 包**: `--macos` 产出 `.app`（PyInstaller `--windowed`，自动用 iconutil 从 `src/resources/icon.png` 生成 icns）与 `.dmg`（hdiutil 打包，含 /Applications 快捷方式）；文件名带架构后缀 `OhMyMeme-v{version}-{arch}.dmg`，`--arch` 指定 arm64/x86_64（默认自动检测）。

```bash
# 等价于 bash scripts/installer/linux/build.sh all / deb / rpm / appimage
python scripts/build.py --linux --installer-only --package all
python scripts/build.py --linux --installer-only --package deb
python scripts/build.py --linux --installer-only --package rpm
python scripts/build.py --linux --installer-only --package appimage
```

> 原 Nuitka 构建脚本已移至 `scripts/nuitka/build.py`，待申诉完成后重新启用。

输出目录: `dist/`。冻结包内的运行时资源固定位于 `ohmymeme/webui`、`ohmymeme/resources`、`ohmymeme/adb-help.txt`、`ohmymeme/config/offsets.json` 和 `ohmymeme/config/plugin-manifest.json`。

插件 ZIP 发布渠道须区分：`.github/workflows/build.yml` 生成 ZIP 并上传 **Actions artifact**，没有自动附加到正式 Release 的步骤；`.github/workflows/nightly.yml` 则收集插件 ZIP 并上传到 `nightly` prerelease 附件。正式 Release 如需 ZIP 附件，仍须另行上传或补发布流程，不能把 artifact 等同于 Release 附件。

## 外部兼容契约

以下内容属于升级与互操作契约，目录整理不得改变：用户数据仍位于 `%APPDATA%/OhMyMeme/config.json` 与 `%LOCALAPPDATA%/OhMyMeme/`，数据库、缓存、缩略图和 `meme-index.json` 的含义不变；远程同步仍使用 `{root}/memes/` 与 `{root}/meme-index.json`（远端保持扁平 `memes/`，不改为远端目录树），manifest 升级为 version 4：在原有文件名关联的分组格式上，每个表情新增 `dir`（相对 `cache_dir` 的目录，根为 `""`），下载时按目录落回本地分组子目录、同名冲突只取层级最深的分组；**旧客户端无法读取 version 4（会拒绝整份 manifest 并报解析失败），此为已知的破坏性变更，当前直接写 v4、暂不发版过渡**；局域网仍使用 UDP 发现、TCP 明文握手和 AES-GCM 数据帧，默认不传输密钥配置；更新器仍只选择稳定版 release，并保留既有安装包文件名、平台架构和升级入口。目录名称变化只影响源码和冻结包内部位置，不改变这些用户数据、协议、URL、manifest 或升级合同。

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

CI 会自动运行上述统一质量门禁。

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

两个窗口前端基于 **Vue 3 + Naive UI**：主窗口（`frontend/main/`）通过 `shared/bridge.ts` 调用后端 `JsApi`，设置窗口（`frontend/settings-vue/`）通过自身受控桥接调用 `SettingsApi`，分别构建为 `src/webui/dist/ohmymeme.js` 与 `src/webui/dist/settings-vue.js`。这些是静态资源路径，不是可导入的 `src.*` 模块路径。

## 实现要点

### 启动时序
启动先由 `get_init_data()` 渲染数据库数据，后台执行 `rescan_cache()`，再读取插件状态和选定同步类型，仅后端 `can_use` 时调用 `run_auto_sync()`；更新检测与后台工作并行，不依赖同步成功。**动画开启时动画播放期间即并行加载**；**动画关闭时降级 300ms 延时**。**先 rescan 再 sync**（文件与 DB 一致后再对比远端）。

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
整理模式（标题栏单开关）同时承担点选、框选与拖拽换位：单击/回车勾选、当前挂载真卡的空白框选、已加载卡片拖拽调整顺序、点击不复制；底部悬浮工具栏提供全选（按当前筛选全量选择）/ 取消选择 / 批量删除与退出。`canReorder()` 仅在未搜索、未按标签筛选，当前为全部/未分类/普通分组（含子分组），且已开启整理模式时允许排序。虚拟网格卡片保持等宽等高，行距由卡高和 10px 间隙确定；框选限当前挂载已加载区域，滚动取消；拖拽通过边缘自动滚动到新挂载真卡，提交扩展连续窗口的完整顺序。选择 id 不随缓存淘汰丢失；长拖期间受保护缓存可临时超过常规 2000 项，结束后回收。此时普通表情卡最终为 `scale(0.95)`，带 3px `var(--gray-7)` 描边和 3px 偏移，并以独立 `rotate` 属性作轻微快速晃动；正在拖拽、FLIP 让位、列表加载入场和文件夹卡均不晃动，系统减少动态效果偏好会禁用该动画。独立拖动预览使用最终 `translate(...) scale(0.90)`，真实槽位保持等尺寸占位，保留现有透明度、阴影和 FLIP 效果，变换不得叠加。开启工具栏整理开关时沿用现有入场反馈；仅明确关闭该开关时保留当前卡片，以动画退场。搜索、标签筛选、切换分组或进入虚拟分组导致的资格变化均按普通刷新处理，不播放退场动画。不支持跨视口连续框选、修饰键选择语义或键盘拖拽；已有 Enter/Space 勾选与全选按钮可作为键盘替代。部分已加载表情的排序采用位置保持的置换语义：只交换传入表情原先占用的槽位，未传入项的位置不变；后端以单事务规范化整个全局或分组作用域的排序编号。

## 技术栈

| 模块 | 技术 | 理由 |
|------|------|------|
| UI | PyWebView (v6) + Bottle + Vue 3 + Naive UI + Lucide | 原生 WebView 渲染，Vue 3 + Naive UI 组件化前端（Vite 构建，图标用 Lucide） |
| 托盘 | pystray | 最轻跨平台托盘库 |
| 热键 | keyboard → pynput → 轮询回退 | 三级降级保障 |
| 图片 | Pillow | 业界标准 |
| 剪贴板 | ctypes (Win32 API) | 零外部依赖，GIF 动画原始字节 |
| 数据库 | SQLite3 (WAL) | 内置，线程安全 |
| 加密 | cryptography (Fernet) | 轻量对称加密 |
| 窗口 | frameless + JS 拖拽 | 自定义无边框体验 |

## 许可证

GPL-3.0

`docs/plugin-license-matrix.json`、`NOTICE`、`LICENSES/` 和 `THIRD-PARTY-NOTICES/` 保留既有许可证、署名、来源与分发级记录；它们不因插件拆包而失效或可随意删除，但源码/依赖变化后不能沿用旧哈希作为新发布批准。`scripts/build_notice_bundle.py` 与 `scripts/plugin_license_matrix.py` 仍保留，旧生成链依赖缺失的 `.omo` Todo14 研究/环境证据与历史 frozen staging，需恢复可审计输入并重界定“宿主制品 + 独立插件 ZIP”范围后再生成校验；本轮文档同步未执行这些工具。

现有 `hash_policy` 保留源码/文档/pyproject/staging 元数据的 UTF-8/LF 规范化与许可、NOTICE、RECORD、二进制的逐字节边界，canonical `plugin-manifest.json` 仍按精确 LF 原始字节校验。不得把 legacy `License` 元数据伪造成 PEP 639 证明，也不得把历史 wheel RECORD/WHEEL/SBOM 记录表述为当前冻结运行或上游 link-map 证明。构建脚本仍要求携带 `ohmymeme/LICENSE`、`NOTICE`、`LICENSES/` 与 `THIRD-PARTY-NOTICES/`，仍排除缺少完整许可证正文的 `gmssl`。本地微信 helper 源码映射不是外部下载 EXE 的来源-二进制证明，helper 及其 CMake/OpenSSL 输入不随制品交付。
