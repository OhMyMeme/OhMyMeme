import { createLibrary, createParser, defineComponent } from '@openuidev/lang-core'
import { z } from 'zod'

const text = z.string()
const id = text.regex(/^[a-zA-Z][a-zA-Z0-9_-]*$/)
const flag = z.boolean().optional()
const children = z.array(z.unknown())
const choices = z.array(z.array(text).length(2)).min(1)

// 只接受组件声明的属性，文本和属性值均转义。
function escape(value) {
  return String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;').replaceAll("'", '&#39;')
}

// 布尔属性不写 false，避免浏览器按存在性启用。
function attrs(values) {
  return Object.entries(values).map(([key, value]) => {
    if (value === undefined || value === false) return ''
    return value === true ? ` ${key}` : ` ${key}="${escape(value)}"`
  }).join('')
}

// 使用静态 HTML 保留原生键盘行为与脚本的 DOM 绑定。
function component(name, shape, render) {
  return defineComponent({ name, props: z.strictObject(shape), description: name, component: render })
}

// 只递归渲染注册组件，不求值表达式、动作或外部数据。
function render(node) {
  if (node?.type !== 'element' || node.partial || node.hasDynamicProps || !Object.hasOwn(library.components, node.typeName)) {
    throw new Error('Expected a complete, static OpenUI component')
  }
  const entry = library.components[node.typeName]
  return entry.component(entry.props.parse(node.props))
}

// 一组子组件按声明顺序输出。
function content(items) {
  return items.map(render).join('\n')
}

// 入口脚本必须是当前 UI 目录下的文件。
function page({ title, script, children, strictCsp }) {
  // 不透明来源的 iframe 由宿主响应头限定脚本和样式的精确 URL。
  const policy = strictCsp ? `\n  <meta http-equiv="Content-Security-Policy" content="connect-src 'none'; img-src 'none'; font-src 'none'; form-action 'none'; base-uri 'none'">` : ''
  return `<!doctype html>
<!-- Generated from ui.openui by @ohmymeme/plugin-openui -->
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">${policy}
  <title>${escape(title)}</title>
  <link rel="stylesheet" href="style.css">
  <script src="theme.js" defer></script>
  <script src="${script}" defer></script>
</head>
<body>
${content(children)}
</body>
</html>\n`
}

// 构造按钮，所有提交均由包内脚本显式处理。
function button({ id, label, primary, disabled, hidden }) {
  return `<button${attrs({ id, type: 'button', class: primary ? 'primary' : undefined, disabled, hidden })}>${escape(label)}</button>`
}

// 路径、密码和数字输入仅暴露封闭的属性集合。
function input({ id, options = {} }) {
  const { describedBy, spellcheck, ...rest } = options
  return `<input${attrs({ id, ...rest, spellcheck: spellcheck?.toString(), 'aria-describedby': describedBy })}>`
}

// 显式标签让同行的选择按钮不被包含在输入框标签内。
function field({ target, label, children, id, hidden }) {
  return `<div class="field"${attrs({ id, hidden })}><label for="${target}">${escape(label)}</label>\n${content(children)}</div>`
}

// 保留原生选择器的键盘和读屏语义。
function options(items) {
  return items.map(([value, label]) => `<option value="${escape(value)}">${escape(label)}</option>`).join('')
}

// 长任务状态和取消/重连入口独立于禁用中的配置区。
function task({ label, cancel, retry, elapsed }) {
  return `<div class="task">
<div class="feedback"><p id="status" role="status">等待宿主初始化</p>
<progress id="progress" max="100" value="0" aria-label="${escape(label)}"></progress>
${elapsed ? '<p id="elapsed"></p>' : ''}<p id="error" role="alert"></p></div>
<div class="row">${button({ id: 'cancel', label: cancel, disabled: true })}
${button({ id: 'reconnect', label: retry, hidden: true })}</div></div>`
}

// data-default 是 JSON 字面量，字符串需保留双引号。
function binding(key, type, value) {
  const literal = JSON.stringify(value).replaceAll('&', '&amp;').replaceAll("'", '&#39;').replaceAll('<', '&lt;')
  return `data-setting="${key}" data-type="${type}" data-default='${literal}'`
}

// 带默认值的持久设置由插件脚本读取，布尔字段占整行。
function setting({ key, label, kind, initial, options = {} }) {
  const value = kind === 'string' ? initial : JSON.parse(initial)
  if (kind === 'boolean') {
    z.boolean().parse(value)
    return `<label class="check full"><input ${binding(key, kind, value)} type="checkbox">${escape(label)}</label>`
  }
  if (kind === 'integer') z.int().parse(value)
  const { full, min, max, autocomplete, hint, hintId } = options
  const properties = attrs({ type: kind === 'integer' ? 'number' : undefined, min, max, autocomplete, 'aria-describedby': hintId })
  const note = hint ? `<small${attrs({ id: hintId })}>${escape(hint)}</small>` : ''
  return `<div${full ? ' class="full"' : ''}><label>${escape(label)}<input ${binding(key, kind, value)}${properties}></label>${note}</div>`
}

// 每个密钥均有独立操作、状态和默认禁用的新值输入框。
function secret({ key, label, next }) {
  return `<div><label>${escape(label)}<select data-secret-op="${key}" aria-describedby="secret-state-${key}">${options([['keep', '保持不变'], ['set', '设置新值'], ['clear', '清除']])}</select></label>
<small id="secret-state-${key}"></small></div>
<label>${escape(next)}<input data-setting="${key}" data-type="secret" type="password" autocomplete="new-password" disabled></label>`
}

// 需要连续输入密钥时提供单输入框和显式操作按钮。
function secretInput({ key, label, next }) {
  const action = (operation, text) => `<button type="button" data-secret-action="${key}" data-operation="${operation}" aria-pressed="${operation === 'keep'}">${text}</button>`
  return `<div class="full">
<label for="${escape(key)}">${escape(next)}</label>
<input id="${escape(key)}" data-setting="${escape(key)}" data-type="secret" type="password" autocomplete="new-password" aria-describedby="secret-state-${escape(key)}">
<div class="row" role="group" aria-label="${escape(label)}操作">${action('keep', '保留当前')}${action('set', '替换')}${action('clear', '清除')}</div>
<small id="secret-state-${escape(key)}"></small></div>`
}

// 保存操作始终可见，反馈状态与表单一起保留。
function saveBar({ save, test }) {
  return `<div class="save-bar"><div class="row">${button({ id: 'save', label: save })}${button({ id: 'test', label: test })}</div>
<p id="status" role="status" aria-live="polite">等待宿主初始化。</p></div>`
}

// 同步页只声明当前服务的控件，执行和确认由宿主接管。
function syncControls({ service }) {
  const action = (operation, label, props) => button({ id: `sync-${operation}`, label, ...props })
  const check = (key, label) => `<label class="check"><input type="checkbox" id="${key}">${escape(label)}</label>`
  const threads = Array.from({ length: 8 }, (_, index) => [index + 1, index + 1])
  return `<section id="sync-panel" data-service="${service}" aria-labelledby="sync-title" hidden>
<h2 id="sync-title">同步操作</h2>
<p class="note">同步和维护操作使用已保存的连接与策略。修改后请先保存。</p>
<fieldset id="sync-controls" disabled>
<div class="row">${action('push', '手动上传')}
${action('pull', '手动下载')}</div>
<fieldset class="group"><legend>同步策略</legend>
<div class="stack">
${check('sync_auto_fetch_index', '启动时获取远端索引')}
${check('sync_auto_sync', '启动时自动下载')}
${check('sync_auto_remove_local', '自动下载时删除本地独有文件')}
<p class="note">启用多个自动下载目标时，保留本地独有文件，跳过会覆盖本地文件的冲突项。</p>
<label class="sync-threads">传输并发数<select id="sync_threads">${options(threads)}</select></label>
${check('sync_delete_remote', '手动上传时删除远端独有文件')}
${check('sync_remove_local', '手动下载时删除本地独有文件')}
<div class="row">${action('save', '保存同步策略', { primary: true })}</div>
</div></fieldset>
<fieldset class="group"><legend>维护</legend><div class="row">${action('compare', '比较文件名')}
${action('cleanup', '扫描与清理孤儿文件')}</div></fieldset>
</fieldset>
<div class="row"><p id="sync-status" role="status"></p>${action('read', '重试', { hidden: true })}</div>
<p id="sync-error" role="alert"></p>
</section>`
}

const inputOptions = z.strictObject({
  type: z.enum(['text', 'password', 'url', 'number']).optional(), placeholder: text.optional(),
  readonly: flag, disabled: flag, autocomplete: text.optional(), spellcheck: flag, describedBy: text.optional(),
  min: z.int().optional(), max: z.int().optional(), maxlength: z.int().positive().optional(), value: text.optional(),
})
const checkOptions = z.strictObject({ checked: flag, danger: flag, hint: text.optional(), describedBy: text.optional() })
const settingOptions = z.strictObject({
  full: flag, min: z.int().optional(), max: z.int().optional(), autocomplete: text.optional(), hint: text.optional(), hintId: id.optional(),
})

export const library = createLibrary({
  root: 'Page',
  components: [
    component('Page', { title: text, script: text.regex(/^[\w-]+\.js$/), children, strictCsp: flag }, page),
    component('Config', { children }, p => `<fieldset id="config" disabled>${content(p.children)}</fieldset>`),
    component('Form', { children }, p => {
      const footer = p.children.at(-1)
      if (footer?.typeName !== 'SaveBar') throw new Error('Form must end with SaveBar')
      return `<form id="form"><fieldset id="fields" disabled><div class="form-body">${content(p.children.slice(0, -1))}<p class="note">${escape(footer.props.note)}</p></div>${render(footer)}</fieldset></form>`
    }),
    component('Group', { title: text, children }, p => `<fieldset class="group"><legend>${escape(p.title)}</legend><div class="grid">${content(p.children)}</div></fieldset>`),
    component('Section', { id, title: text, children }, p => `<section aria-labelledby="${p.id}"><h2 id="${p.id}">${escape(p.title)}</h2>${content(p.children)}</section>`),
    component('List', { id, title: text }, p => `<div><h3>${escape(p.title)}</h3><ul id="${p.id}" aria-label="${escape(p.title)}"></ul></div>`),
    component('Details', { id, label: text, children }, p => `<details id="${p.id}" hidden><summary>${escape(p.label)}</summary>${content(p.children)}</details>`),
    ...['Row', 'Stack', 'Columns'].map(name => component(name, { children }, p => `<div class="${name.toLowerCase()}">${content(p.children)}</div>`)),
    component('Field', { target: id, label: text, children, id: id.optional(), hidden: flag }, field),
    component('Input', { id, options: inputOptions.optional() }, input),
    component('Button', { id, label: text, primary: flag, disabled: flag, hidden: flag }, button),
    component('Select', { id, prompt: text, items: choices.optional(), describedBy: text.optional() }, p => `<select${attrs({ id: p.id, 'aria-describedby': p.describedBy })}>${options(p.items ?? [['', p.prompt]])}</select>`),
    component('Check', { id, label: text, options: checkOptions.optional() }, p => `<label class="check${p.options?.danger ? ' danger' : ''}"><input type="checkbox"${attrs({ id: p.id, checked: p.options?.checked, 'aria-describedby': p.options?.describedBy })}><span>${escape(p.label)}<small>${escape(p.options?.hint ?? '')}</small></span></label>`),
    component('Note', { label: text, id: id.optional() }, p => `<p class="note"${attrs({ id: p.id })}>${escape(p.label)}</p>`),
    component('Status', { id, hidden: flag, message: text.optional() }, p => `<p role="status"${attrs({ id: p.id, hidden: p.hidden })}>${escape(p.message ?? '')}</p>`),
    component('Alert', { id }, p => `<p id="${p.id}" role="alert"></p>`),
    component('Instructions', { id }, p => `<pre id="${p.id}"></pre>`),
    component('Suggestions', { label: text }, p => `<div id="suggestions" hidden><p>${escape(p.label)}</p><ul id="candidates"></ul></div>`),
    component('Task', { label: text, cancel: text, retry: text, elapsed: flag }, task),
    component('Setting', { key: id, label: text, kind: z.enum(['string', 'integer', 'boolean']), initial: text, options: settingOptions.optional() }, setting),
    component('Choice', { key: id, label: text, initial: text, items: choices, full: flag }, p => `<label${p.full ? ' class="full"' : ''}>${escape(p.label)}<select ${binding(p.key, 'string', p.initial)}>${options(p.items)}</select></label>`),
    component('Secret', { key: id, label: text, next: text }, secret),
    component('SecretInput', { key: id, label: text, next: text }, secretInput),
    component('SaveBar', { save: text, test: text, note: text }, saveBar),
    component('SyncControls', { service: id }, syncControls),
  ],
})

// 不将流式解析的残缺树、未解析引用或动态状态交付至插件包。
export function compilePage(source) {
  const names = new Set()
  for (const line of source.split(/\r?\n/)) {
    if (!line.trim()) continue
    const name = /^\s*([a-zA-Z_]\w*)\s*=\s*[A-Z]\w*\(.*\)\s*$/.exec(line)?.[1]
    if (!name || names.has(name)) throw new Error(`Invalid or duplicate declaration: ${line}`)
    names.add(name)
  }
  const parser = createParser(library.toJSONSchema(), 'Page')
  const { root, meta, stateDeclarations, queryStatements, mutationStatements } = parser.parse(source)
  if (root?.typeName !== 'Page' || meta.incomplete || meta.unresolved.length || meta.orphaned.length || meta.errors.length ||
      Object.keys(stateDeclarations).length || queryStatements.length || mutationStatements.length) {
    throw new Error(`Invalid static OpenUI page: ${JSON.stringify(meta)}`)
  }
  const html = render(root)
  const ids = [...html.matchAll(/<[^>]*?\sid="([^"]+)"/g)].map(match => match[1])
  if (new Set(ids).size !== ids.length) throw new Error('Duplicate control ID')
  const sync = root.props.children.at(-1)
  if (ids.includes('sync-panel') &&
      (sync?.typeName !== 'SyncControls' || root.props.children.at(-2)?.typeName !== 'Form')) {
    throw new Error('SyncControls must follow the connection form at the end of the page')
  }
  return sync?.typeName === 'SyncControls'
    ? { html, script: root.props.script, syncService: sync.props.service }
    : { html, script: root.props.script }
}
