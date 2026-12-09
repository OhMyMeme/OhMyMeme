# OhMyMeme 插件 UI SDK

`@ohmymeme/plugin-ui-sdk` 0.1.0 在 SDK3 插件 iframe 中运行静态 OpenUI Lang。组件使用 `@openuidev/vue-lang` 1.3.0 的组件注册、Renderer、Zod 参数和响应式绑定，并渲染 Naive UI 2.45.3 的公开 Vue 组件。每个插件通过 `createPanelLibrary(Stack, …)` 只选择自己使用的组件。插件将 Vue、OpenUI、Naive UI、面板 JS 和 CSS 一起打包，运行时资源均来自安装包。

## 构建和接线

在 OhMyMeme 主仓执行以下命令。

```bash
mise exec -- npm ci
mise exec -- npm run build -w @ohmymeme/plugin-ui-sdk
mise exec -- npm run inventory -w @ohmymeme/plugin-ui-sdk -- --check
mise exec -- npm run test -w @ohmymeme/plugin-ui-sdk
mise exec -- npm run build:examples -w @ohmymeme/plugin-ui-sdk
mise exec -- npm run test:package -w @ohmymeme/plugin-ui-sdk
```

根仓 `.npmrc` 在 `@openuidev/lang-core` 的 `postinstall` 进程中设置 `OPENUI_TELEMETRY_DISABLED=1`。从其他仓库安装本 SDK 时，如需关闭该安装遥测，请在运行 npm 前设置同一个环境变量。

`dist/index.js`、`dist/types`、`dist/style.css` 和 `coverage.json` 是作者制品。跨仓使用固定版本的 npm 包或 `npm pack -w @ohmymeme/plugin-ui-sdk` 生成的制品。面板入口自行引入 `@ohmymeme/plugin-ui-sdk/style.css`，将依赖全部打成一个经典 IIFE 脚本，再将 JS、CSS、`index.html` 及其他资源放进 `contributes[].view.assets_root`。包内路径以 `./` 开头。入口用带 `src` 的经典脚本，不需要跨源模块请求、运行时模板编译或外部字体。

连接表单及导入向导的源码在 [examples](examples)，从 SDK 的公开 JS 和 CSS 入口构建，输出分别在 `examples/dist/connection` 和 `examples/dist/import`。构建示例后执行 `npm pack` 可获得含两份离线产物的制品。连接表单在点击「测试连接」后调用 `test-connection({endpoint,port,protocol,password})`，等待 `{ok:true}`。导入向导用 `pick-path({})` 取得 `{path}`，用 `import({path,selected})` 启动任务。示例描述符应在对应贡献中列出这些动作，并将 `import` 标为 task。后端使用这些动作的包内实现，或为开发提供合成实现。示例表格中的 `sample.webp` 是合成数据。

```ts
import { ActionButton, Input, Stack, createPanelLibrary, mountPanel } from '@ohmymeme/plugin-ui-sdk'
import '@ohmymeme/plugin-ui-sdk/style.css'

const library = createPanelLibrary(Stack, Input, ActionButton)
const source = `
$name = ""
root = Stack([Input("name", $name, {"aria-label": "名称"}),
              ActionButton("保存名称", "save", {name: $name})])
`
const dispose = mountPanel(document.getElementById('app')!, { source, library })
```

`dispose()` 卸载 Vue、扩展模块和客户端。页面关闭时 `pagehide` 会拒绝未完成请求。进度与取消走 `getTask(taskId)` 和 `cancelTask(taskId)`，状态由成功的任务查询确定。超时只终结 UI 等待。初始化需要宿主 `init`，动作前由客户端读取该面板允许的 action ID，并由宿主再次执行授权和任务归属检查。

## 参数、状态和插槽

[`coverage.json`](coverage.json) 的 `signatures.$defs` 是 OpenUI 参数手册。各 `properties` 按位置参数顺序排列，`required` 标明必填位置，`options` 内使用具名参数。组件库还提供 `.toJSONSchema()`，可从插件实际选用的组件导出子集。

- 布局容器通常接收 `options, slots`，如 `Card({title: "设置"}, {default: [field], footer: [button]})`。Grid、Tabs、Steps、Descriptions 使用 `items` 对象数组来构造 Naive UI 要求的直接子节点。
- `H1`–`H6`、`P`、`Blockquote`、`Ol`、`Ul` 和 `Li` 使用相同的 `options, slots` 约定，输出原生标题、段落、引用或列表元素。`Text` 支持加粗、斜体、代码、下划线和删除线。
- 输入通常接收 `name, value, options`，Tabs 另接收 `items`。`$变量` 为响应式绑定。省略值保留 Naive UI 默认行为，支持清空的输入或选择器接受显式 `null`。`disabled` 和输入的 `readonly` 阻止用户回写。选项缺省保持缺省，未知具名属性及非法 `null` 经 Zod 检查。字段更新只有在值发生变化时写入一次。
- `ActionButton(label, action, arguments?, disabled?, type?, options?)` 在激活时发送 JSON 对象，`options` 可设置大小、圆角、块级布局及按钮变体。`PathSelect(name, value, label, action, arguments?, disabled?, resultKey?)` 将结果中的字符串写回绑定值，可从对象读取 `resultKey`。`Toggle(label, name, value, disabled?)` 只更新面板状态，可用于打开 `Modal(name, show, children, options?)` 或 Drawer。
- `RadioGroup`、`CheckboxGroup`、`AutoComplete`、`DynamicTags` 和 `Transfer` 沿用 `name, value, options`。分组选项使用文本标签和 JSON 标量值，选择结果回写绑定。`Switch` 和单独的 `Checkbox` 可用 `checkedValue` 与 `uncheckedValue` 指定文本、数字或布尔值。
- `DatePicker` 用 `options.format` 自定义显示，绑定值仍为数字时间戳、时间戳区间或空值。格式化字符串绑定及 `valueFormat` 由本地 Vue 使用。`Drawer` 的 `options.title` 和 `options.closable` 传给内部 `NDrawerContent`。
- `Badge`、`Breadcrumb`、`Empty`、`Result`、`Statistic`、`Timeline` 和 `Table` 等沿用 `options, slots`。Breadcrumb 用于展示路径，链接导航由本地 Vue 实现。`Dropdown` 的第四个参数 `appearance` 配置浮层方向、宽度和展示状态，选项仍使用第二个参数。
- `Upload(name, label, selection?, options?)` 提供本地选文件和清单。`selection` 绑定为 `{id, name, size, type}` 数组，供面板显示和决策。它只保留选择元数据，实际 File 对象和内容读取使用本地 Vue 扩展。需要让 Python 读取宿主授权目录时使用 `PathSelect`。
- DataTable 的 `options` 提供 `data`、`columns`、`rowKey` 和 `pagination`。选择列使用 `{type: "selection"}`，并以 `selectionName, selection` 绑定行键数组。排序列用 `sorter: "default"`，可选的 `sortAction` 在用户操作时发送 `{sorter: {columnKey, order}}`，多列发送数组，清空时允许 `null`。列的 `template` 名称选择本地注册模板，模板接收 `DataTableCellProps`。
- `CustomHtml(name, data?, changeAction?)` 在 iframe 里挂载插件提供的本地预编译 Vue 模块。模块通过 `extensions` 具名注册，用 `CustomHtmlProps` 接收 `data` 和同一个 iframe `client`。它可发出 Vue `change` 事件，SDK 验证 JSON 对象后分派给 `changeAction`。模块用 `onUnmounted` 或 `onScopeDispose` 释放自己的计时器、监听器和订阅。模板渲染函数、VNode、DOM 引用、实例 API 和作用域插槽可以保留在本地 Vue 模块。

`components` 记录锁定 Naive UI 公开组件、类型声明、文档中的默认值、插槽、事件以及可提取的实例 API。`direct` 和 `adapted` 均有调用者可设置的 `signaturePath`，分别表示直接传值和通过绑定、动作或转换生效。`fixed` 记录 SDK 固定值或托管行为，从调用者属性覆盖数中排除。`vue` 表示从本地 Vue 使用。回调、作用域插槽、Provider、Form 异步规则、外部资源和实例方法由本地 Vue 或宿主契约处理。新增直传属性需要在 `nativeOptions` 中显式声明，并通过锁定版 Naive UI 的公共 prop 类型检查。使用 `npm run inventory -w @ohmymeme/plugin-ui-sdk -- --compare path/to/previous-coverage.json` 查看新增、删除和 props 类型变化。

## 主题和离线样式

宿主在 SDK3 的 `init.theme` 发送 v1 快照 `{version: 1, colorScheme, tokens?, reducedMotion?}`。根元素的主题属性或系统减少动态效果偏好改变时，宿主向当前面板发送 `{type: "theme", sdk: 3, theme: snapshot}`。SDK 依据初始化宿主窗口和 origin 接收更新，并兼容先前只提供 `colorScheme` 的 `init.theme`。颜色 token 仅允许预定义 Radix 色阶和十六进制颜色值。快照和操作系统的减少动态效果设置均可收敛面板动画。暗色主题复用宿主通用色阶、共享主题 CSS 和 Naive overrides，浮层挂在面板内部，`providers` 可显式启用 Message 和 Notification。

Naive UI 的 css-render 会查找已有 `style[cssr-id]`。示例构建先在内存 DOM 挂载实际面板，打开延迟浮层及错误/进度分支，将静态标签放到入口 `head`，再生成包内 IIFE 和独立 CSS。宿主现有 HTML 策略对入口里的每段 CSS 计算哈希。作者为使用的组件和实际交互收集样式，包含下拉、浮层、消息以及任务状态。更换样式相关参数后重新收集。真实 WebView 的 CSP 执行、样式生效和焦点表现另行验收。
