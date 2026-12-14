# 插件 OpenUI 组件库

使用 [OpenUI Lang](https://openui.com/docs/openui-lang) 的 `@openuidev/lang-core` 解析静态声明。`library.mjs` 导出组件注册表 `library` 和 `compilePage(source)`，后者返回 `{ html, script }`。构建期使用 Node 和 Zod，插件运行时只加载包内资源。

## 生成页面

在 `packages/plugin-openui` 目录运行以下命令。首次安装按锁文件获取依赖，之后可离线生成。

```sh
mise exec -- npm ci --ignore-scripts
mise exec -- npm run build
mise exec -- npm run check
```

在 `plugins/<id>/ui.openui` 声明页面。每行一条赋值，入口为 `root`，允许前向引用。构建器读取 `plugin.json` 中的单个 iframe 入口 `src/<包名>/ui/index.html`。业务脚本应放在同一目录，由插件实现 SDK3 握手、动作与事件处理。将生成的 `index.html`、`style.css`、`theme.js` 和声明一起提交。回退时一并恢复声明、组件及生成文件，再重新打包。

```text
root = Page("导入", "index.js", [config, task])
config = Config([location, Row([Button("start", "开始导入", true)])])
location = Field("path", "目录", [Row([Input("path", {readonly: true, placeholder: "尚未选择"}), Button("pick", "选择目录")])])
task = Task("导入进度", "取消任务", "重新连接")
```

## 选用组件

| 用途 | 组件与行为 |
| --- | --- |
| 布局 | `Row` 自动换行，`Stack` 纵排，`Columns` 在 440px 及以下切成单列。`Group`、`Section`、`List` 负责分组。`Details` 初始隐藏，业务脚本设置 `hidden = false` 后用户才能展开。 |
| 输入 | `Field` 用 ID 关联标签。`Input`、`Select`、`Check`、`Button` 保留原生控件语义。`Config` 默认禁用，初始化完成后由插件启用。 |
| 设置 | `Form` 内用 `Setting`、`Choice`、`Secret`，最后一个子组件须为 `SaveBar`。高度超过 220px 时字段区独立滚动。`Secret` 默认保留旧值，切换时由插件清空新值。保存和 Enter 事件由包内脚本处理。参见 [FTP](https://github.com/OhMyMeme/OhMyMeme-Plugins/blob/main/sync.ftp/ui.openui)。 |
| 同步操作 | `SyncControls("store")` 放在连接 `Form` 后，且必须引用本包声明的 `object-store` v1 服务。构建器将同步样式和消息处理一起生成到该页的 `style.css`、`theme.js`。收到宿主初始化中匹配的 `sync_services` 条目后才显示。宿主负责执行、确认、扫描列表与进度。 |
| 反馈 | `Note`、`Status`、`Alert`、`Instructions`、`Suggestions` 展示说明和反馈。`Task` 放在 `Config` 外，避免任务期间取消按钮一起禁用。 |

`build.mjs` 从宿主 `tokens.ts` 和 `theme.css` 生成默认深色主题。`theme.js` 仅接收父窗口第一次 SDK3 初始化中的灰、蓝、红、绿 1–12 档六位十六进制颜色。缺少色板时保留本地值。正文高度变化通过可选的 `ui.resize` 通知宿主。主按钮沿用宿主蓝色 9 档配白字，普通模式对比度约 3.26:1，偏好较高对比度时使用 7、8 档。
