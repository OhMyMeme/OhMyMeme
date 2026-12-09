import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { flushPromises } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useMessage, useNotification } from 'naive-ui'
import { defineComponent, h } from 'vue'
import { mount as connection } from '../examples/connection'
import { mount as importer } from '../examples/import'
import { Alert, CustomHtml, Grid, H2, Input, Li, P, Stack, Tabs, Text, Ul, Upload, createPanelLibrary, mountPanel, resolveTheme, type FrameClient } from '../src'
import { ActionButton, Badge, Breadcrumb, BreadcrumbItem, CheckboxGroup, DatePicker, Drawer, RadioGroup, Statistic, Switch, Table, Tbody, Td, Tr } from '../src'

function fakeClient() {
  const call = vi.fn(async (action: string) => {
    if (action === 'pick-path') return { path: 'sample-path' }
    if (action === 'import') return { task_id: 'task', state: 'running' }
    return { ok: true }
  })
  const getTask = vi.fn(async () => ({ task_id: 'task', state: 'running', progress: { percent: 50 } }))
  const cancelTask = vi.fn(async () => ({ task_id: 'task', state: 'cancelled' }))
  const client = { ready: Promise.resolve({ settings: {}, theme: { version: 1, colorScheme: 'dark' } }),
    call, getTask, cancelTask, close: vi.fn(), onTheme: () => vi.fn(),
  } as unknown as FrameClient
  return { client, call, getTask, cancelTask }
}

const cssStyles = () => Array.from(document.head.querySelectorAll<HTMLStyleElement>('style[cssr-id]'))
beforeEach(() => {
  vi.stubGlobal('matchMedia', vi.fn((media: string) => ({ media, matches: false })))
  Object.defineProperty(HTMLElement.prototype, 'scrollTo', { configurable: true, value: vi.fn() })
})
afterEach(() => {
  cssStyles().forEach(style => style.remove())
  document.body.replaceChildren()
  Reflect.deleteProperty(HTMLElement.prototype, 'scrollTo')
  vi.unstubAllGlobals()
})

function button(label: string) {
  const match = Array.from(document.querySelectorAll('button')).find(button => button.textContent?.trim() === label)
  if (!match) throw new Error(`没有找到按钮 ${label}。页面内容 ${document.body.textContent}`)
  return match
}

async function click(label: string) { button(label).click(); await flushPromises() }

function capture(name: string) {
  const out = 'examples/.styles'
  mkdirSync(out, { recursive: true })
  const parts = cssStyles().map(style => style.outerHTML)
  expect(parts.length).toBeGreaterThan(5)
  const html = parts.join('\n')
  expect(html.match(/<\/style>/g)).toHaveLength(parts.length)
  writeFileSync(`${out}/${name}.html`, html)
}

describe('离线示例在内存 DOM 中使用 OpenUI 和 Naive UI', () => {
  it('连接表单由用户提交已更新的字段，收集打开后的选择器样式', async () => {
    const { client, call } = fakeClient()
    const unmount = connection(document.body.appendChild(document.createElement('div')), client)
    try {
      await flushPromises()
      expect(call).not.toHaveBeenCalled()
      const endpoint = document.querySelector<HTMLInputElement>('input[aria-label="服务器地址"]')!
      expect(endpoint).toBeTruthy()
      endpoint.value = 'https://example.com'
      endpoint.dispatchEvent(new Event('input', { bubbles: true }))
      await flushPromises()
      await click('测试连接')
      expect(call).toHaveBeenCalledExactlyOnceWith('test-connection', { endpoint: 'https://example.com', port: 443, protocol: 'https', password: '' })
      document.querySelector<HTMLElement>('.n-base-selection')!.click()
      await flushPromises()
      expect(document.querySelector('.oom-overlay .n-base-select-menu')).toBeTruthy()
      capture('connection')
    } finally { unmount() }
  })

  it('导入示例渲染本地模板、跟踪任务并预收集延迟打开的 Modal 和进度样式', async () => {
    const { client, call, getTask, cancelTask } = fakeClient()
    const unmount = importer(document.body.appendChild(document.createElement('div')), client)
    try {
      await flushPromises()
      expect(document.body.textContent).toContain('sample.webp')
      expect(button('开始导入').disabled).toBe(true)
      await click('选择图片目录')
      const sample = document.querySelector<HTMLElement>('tbody [role="checkbox"]')!
      expect(sample).toBeTruthy()
      sample.click()
      await flushPromises()
      await click('开始导入')
      expect(call).toHaveBeenCalledWith('import', { path: 'sample-path', selected: ['sample'] })
      await click('刷新进度')
      expect(getTask).toHaveBeenCalledExactlyOnceWith('task')
      expect(document.querySelector('.n-progress')).toBeTruthy()
      await click('取消导入')
      expect(cancelTask).toHaveBeenCalledExactlyOnceWith('task')
      await click('查看导入说明')
      expect(document.querySelector('.oom-overlay .n-modal')).toBeTruthy()
      expect(document.body.textContent).toContain('导入后会保留原文件')
      capture('import')
    } finally { unmount() }
  })

  it('延迟出现的 Message 和 Notification 使用 iframe 内浮层', async () => {
    const { client } = fakeClient()
    const extension = defineComponent({ setup() {
      const message = useMessage()
      const notification = useNotification()
      return () => h('button', { onClick: () => { message.info('操作消息'); notification.info({ title: '操作通知' }) } }, '发送消息')
    } })
    const unmount = mountPanel(document.body.appendChild(document.createElement('div')), { client,
      source: 'root = Stack([CustomHtml("feedback")])', library: createPanelLibrary(Stack, CustomHtml),
      providers: { message: true, notification: true }, extensions: { feedback: extension },
    })
    try {
      await flushPromises()
      await click('发送消息')
      expect(document.querySelector('.oom-overlay .n-message')).toBeTruthy()
      expect(document.querySelector('.oom-overlay .n-notification')).toBeTruthy()
      capture('feedback')
    } finally { unmount() }
  })

  it('拒绝未知属性并保留错误提示', async () => {
    const { client } = fakeClient()
    const unmount = mountPanel(document.body.appendChild(document.createElement('div')), { client,
      source: 'root = Stack([Alert({title: "测试", unsupported: true})])', library: createPanelLibrary(Stack, Alert),
    })
    try {
      await flushPromises()
      expect(document.querySelector('[role="alert"]')?.textContent).toContain('options.unsupported')
    } finally { unmount() }
  })

  it('Drawer 描述项由 DrawerContent 渲染，DatePicker 的显示格式保留数值绑定', async () => {
    const { client } = fakeClient()
    const date = new Date(2024, 0, 15).getTime()
    const unmount = mountPanel(document.body.appendChild(document.createElement('div')), { client,
      source: `root = Stack([Drawer("about", true, [Text("内容")], {title: "详情", closable: false}), DatePicker("date", ${date}, {format: "yyyy/MM/dd"})])`,
      library: createPanelLibrary(Stack, Drawer, Text, DatePicker),
    })
    try {
      await flushPromises()
      expect(document.querySelector('.oom-overlay .n-drawer-header')?.textContent).toContain('详情')
      expect(document.querySelector('.oom-overlay .n-drawer-header button')).toBeNull()
      expect(document.querySelector<HTMLInputElement>('.n-date-picker input')?.value).toBe('2024/01/15')
    } finally { unmount() }
  })

  it('DatePicker 报告不适用于时间戳绑定的 valueFormat 路径', async () => {
    const { client } = fakeClient()
    const unmount = mountPanel(document.body.appendChild(document.createElement('div')), { client,
      source: 'root = Stack([DatePicker("date", null, {valueFormat: "yyyy/MM/dd"})])',
      library: createPanelLibrary(Stack, DatePicker),
    })
    try {
      await flushPromises()
      expect(document.querySelector('[role="alert"]')?.textContent).toContain('options.valueFormat')
    } finally { unmount() }
  })

  it('可区分省略和清空并只回写一次变更，禁用字段保持原值', async () => {
    const { client } = fakeClient()
    const observe = vi.fn()
    const unmount = mountPanel(document.body.appendChild(document.createElement('div')), { client,
      source: `$clear = null
root = Stack([Input("unset"), Input("clear", $clear, {"aria-label": "可清空"}), Input("disabled", "固定", {disabled: true})])`,
      library: createPanelLibrary(Stack, Input), onStateUpdate: observe,
    })
    try {
      await flushPromises()
      const [unset, clear, disabled] = document.querySelectorAll<HTMLInputElement>('input')
      expect([unset.value, clear.value, disabled.value]).toEqual(['', '', '固定'])
      expect(disabled.disabled).toBe(true)
      for (const field of [disabled, clear, clear]) {
        field.value = '改动'
        field.dispatchEvent(new Event('input', { bubbles: true }))
        await flushPromises()
      }
      expect(observe).toHaveBeenCalledTimes(1)
      expect(observe.mock.lastCall?.[0]).toMatchObject({ $clear: '改动' })
    } finally { unmount() }
  })

  it('Grid 和 Tabs 生成 Naive UI 需要的直接子节点', async () => {
    const { client } = fakeClient()
    const unmount = mountPanel(document.body.appendChild(document.createElement('div')), { client,
      source: `$tab = "first"
root = Stack([Grid({cols: 2}, [{span: 1, children: [Text("网格内容")]}]), tabs])
tabs = Tabs("tab", $tab, {}, [{name: "first", tab: "第一页", children: [Text("第一页内容")]}, {name: "second", tab: "第二页", children: [Text("第二页内容")]}])`,
      library: createPanelLibrary(Stack, Grid, Tabs, Text),
    })
    try {
      await flushPromises()
      expect(document.body.textContent).toContain('网格内容')
      expect(document.body.textContent).toContain('第一页内容')
      const tabs = [...document.querySelectorAll<HTMLElement>('.n-tabs-tab')]
      expect(tabs.map(tab => tab.textContent?.trim())).toEqual(['第一页', '第二页'])
      expect(tabs[1].getAttribute('tabindex')).toBe('0')
      tabs[1].dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
      await flushPromises()
      expect(document.body.textContent).toContain('第二页内容')
    } finally { unmount() }
  })

  it('排版组件保留标题、段落和列表语义', async () => {
    const { client } = fakeClient()
    const unmount = mountPanel(document.body.appendChild(document.createElement('div')), { client,
      source: 'root = Stack([H2({}, {default: [Text("导入说明")]}), P({}, {default: [Text("保留原图")]}), Ul({}, {default: [Li({}, {default: [Text("选择目录")]})]})])',
      library: createPanelLibrary(Stack, H2, P, Ul, Li, Text),
    })
    try {
      await flushPromises()
      expect(document.querySelector('h2')?.textContent).toBe('导入说明')
      expect(document.querySelector('p')?.textContent).toBe('保留原图')
      expect(document.querySelector('ul > li')?.textContent).toBe('选择目录')
    } finally { unmount() }
  })

  it('新属性经真实组件渲染，按钮仍只能通过点击提交声明动作', async () => {
    const { client, call } = fakeClient()
    const unmount = mountPanel(document.body.appendChild(document.createElement('div')), { client,
      source: `$notes = "原图"
root = Stack([input, button, breadcrumb, badge, table, Statistic({label: "总数", value: 12, tabularNums: true})])
input = Input("notes", $notes, {type: "textarea", rows: 3, maxlength: 12, minlength: 2, showCount: true, "aria-label": "备注"})
button = ActionButton("保存备注", "save", {notes: $notes}, false, "primary", {round: true, size: "large"})
breadcrumb = Breadcrumb({separator: "›"}, {default: [BreadcrumbItem({}, {default: [Text("图库")]}), BreadcrumbItem({showSeparator: false}, {default: [Text("设置")]})]})
badge = Badge({max: 9, value: 12}, {default: [Text("结果")]})
table = Table({striped: true, singleLine: false}, {default: [Tbody({}, {default: [Tr({}, {default: [Td({}, {default: [Text("表格内容")]})]})]})]})`,
      library: createPanelLibrary(Stack, Input, ActionButton, Breadcrumb, BreadcrumbItem, Badge, Text, Table, Tbody, Td, Tr, Statistic),
    })
    try {
      await flushPromises()
      expect(call).not.toHaveBeenCalled()
      const textarea = document.querySelector<HTMLTextAreaElement>('textarea[aria-label="备注"]')!
      expect([textarea.rows, textarea.minLength, textarea.maxLength]).toEqual([3, 2, 12])
      expect(document.querySelector('.n-input-word-count')?.textContent).toContain('12')
      expect(document.querySelector('nav')?.textContent).toContain('›')
      expect(document.querySelector('.n-badge')?.textContent).toContain('9+')
      expect(document.querySelector('table tbody tr td')?.textContent).toBe('表格内容')
      const saveButton = button('保存备注')
      expect(saveButton.style.getPropertyValue('--n-border-radius')).toBe(saveButton.style.getPropertyValue('--n-height'))
      expect(saveButton.style.getPropertyValue('--n-height')).not.toBe('')
      textarea.value = '新备注'
      textarea.dispatchEvent(new Event('input', { bubbles: true }))
      await flushPromises()
      await click('保存备注')
      expect(call).toHaveBeenCalledExactlyOnceWith('save', { notes: '新备注' })
    } finally { unmount() }
  })

  it('Switch 自定义值、RadioGroup 和 CheckboxGroup 回写实际值并守住禁用与选择上限', async () => {
    const { client, call } = fakeClient()
    const observe = vi.fn()
    const unmount = mountPanel(document.body.appendChild(document.createElement('div')), { client,
      source: `$sync = "off"
$radio = "a"
$checked = []
root = Stack([toggle, radios, checkboxes])
toggle = Switch("sync", $sync, {checkedValue: "on", uncheckedValue: "off", "aria-label": "同步"})
radios = RadioGroup("radio", $radio, {"aria-label": "范围", options: [{label: "全部", value: "a"}, {label: "图片", value: "b"}, {label: "其他", value: "c", disabled: true}]})
checkboxes = CheckboxGroup("checked", $checked, {max: 1, options: [{label: "甲", value: 1}, {label: "乙", value: 2}]})`,
      library: createPanelLibrary(Stack, Switch, RadioGroup, CheckboxGroup), onStateUpdate: observe,
    })
    try {
      await flushPromises()
      const toggle = document.querySelector<HTMLElement>('[role="switch"][aria-label="同步"]')!
      const radios = [...document.querySelectorAll<HTMLInputElement>('input[type="radio"]')]
      const checkboxes = [...document.querySelectorAll<HTMLElement>('[role="checkbox"]')]
      expect(document.querySelector('[role="radiogroup"][aria-label="范围"]')).toBeTruthy()
      expect(radios[0].name).toBeTruthy()
      expect(radios[1].name).toBe(radios[0].name)
      toggle.click()
      await flushPromises()
      expect(toggle.getAttribute('aria-checked')).toBe('true')
      radios[1].click()
      await flushPromises()
      expect(radios[1].checked).toBe(true)
      expect(radios[2].disabled).toBe(true)
      checkboxes[0].click()
      await flushPromises()
      checkboxes[1].click()
      await flushPromises()
      expect(observe).toHaveBeenCalledTimes(3)
      expect(observe.mock.lastCall?.[0]).toMatchObject({ $sync: 'on', $radio: 'b', $checked: [1] })
      expect(call).not.toHaveBeenCalled()
    } finally { unmount() }
  })

  it('覆盖清单根据实际签名记录直接属性，并保留受控值和本地 Vue 的边界', () => {
    const inventory = JSON.parse(readFileSync('coverage.json', 'utf8'))
    const prop = (component: string, name: string) => inventory.components.find((item: { name: string }) => item.name === component)
      ?.props.find((item: { name: string }) => item.name === name)
    expect(prop('NInput', 'minlength')).toMatchObject({ mapping: 'direct', signaturePath: 'options.minlength' })
    expect(prop('NDropdown', 'placement')).toMatchObject({ mapping: 'direct', signaturePath: 'appearance.placement' })
    expect(prop('NGridItem', 'suffix')).toMatchObject({ mapping: 'direct', signaturePath: 'items[].suffix' })
    expect(prop('NRadioGroup', 'value')).toMatchObject({ mapping: 'adapted' })
    expect(prop('NRadioGroup', 'name')).toMatchObject({ mapping: 'fixed', sdkBehavior: expect.any(String) })
    expect(prop('NButton', 'onClick')).toMatchObject({ mapping: 'adapted', signaturePath: 'action' })
    expect(prop('NButton', 'attrType')).toMatchObject({ mapping: 'fixed', sdkValue: 'button' })
    expect(prop('NPopover', 'trigger')).toMatchObject({ mapping: 'fixed', sdkValue: 'click' })
    expect(prop('NUpload', 'defaultUpload')).toMatchObject({ mapping: 'fixed', sdkValue: false })
    expect(prop('NInput', 'inputProps')).toMatchObject({ mapping: 'adapted', signaturePath: 'options.aria-label' })
    expect(prop('NInput', 'onUpdate:value')).toMatchObject({ mapping: 'fixed' })
    expect(prop('NDrawerContent', 'title')).toMatchObject({ mapping: 'direct', signaturePath: 'options.title' })
    expect(prop('NDrawerContent', 'closable')).toMatchObject({ mapping: 'direct', signaturePath: 'options.closable' })
    expect(prop('NDrawerContent', 'nativeScrollbar')).toMatchObject({ mapping: 'vue' })
    expect(prop('NDatePicker', 'valueFormat')).toMatchObject({ mapping: 'vue' })
    expect(prop('NCheckbox', 'value')).toMatchObject({ mapping: 'vue' })
    expect(prop('NInput', 'allowInput')).toMatchObject({ mapping: 'vue' })
    expect(prop('NUpload', 'action')).toMatchObject({ mapping: 'vue' })
  })

  it('主题快照使用宿主公共配色，已知 token 覆盖 Naive 配色', () => {
    expect(resolveTheme({ version: 1, colorScheme: 'dark' })?.Button?.colorPrimary).toBe('#0090ff')
    expect(resolveTheme({ version: 1, colorScheme: 'dark', tokens: { '--blue-9': '#123456' } })?.Button?.colorPrimary).toBe('#123456')
    expect(resolveTheme({ version: 1, colorScheme: 'light' })).toBeUndefined()
  })

  it('在现有面板及其浮层容器更新宿主主题，并在卸载时取消订阅', async () => {
    const { client } = fakeClient()
    const stop = vi.fn()
    let update!: Parameters<FrameClient['onTheme']>[0]
    client.onTheme = listener => { update = listener; return stop }
    const unmount = mountPanel(document.body.appendChild(document.createElement('div')), { client,
      source: 'root = Stack([])', library: createPanelLibrary(Stack),
    })
    try {
      await flushPromises()
      const panel = document.querySelector<HTMLElement>('.oom-panel')!
      expect(panel.dataset.scheme).toBe('dark')
      update({ version: 1, colorScheme: 'light', reducedMotion: true, tokens: { '--gray-1': '#ffffff', '--gray-12': '#111111' } })
      await flushPromises()
      expect(panel.dataset.scheme).toBe('light')
      expect(panel.dataset.reducedMotion).toBe('true')
      expect(panel.style.getPropertyValue('--oom-panel-text')).toBe('#111111')
      expect(panel.querySelector('.oom-overlay')).toBeTruthy()
    } finally { unmount() }
    expect(stop).toHaveBeenCalledOnce()
  })

  it('Upload 推送本地文件元数据，选文件时不触发宿主动作', async () => {
    const { client, call } = fakeClient()
    const observe = vi.fn()
    const unmount = mountPanel(document.body.appendChild(document.createElement('div')), { client,
      source: `$selected = []
root = Stack([Upload("files", "选择本地文件", $selected, {multiple: true})])`,
      library: createPanelLibrary(Stack, Upload), onStateUpdate: observe,
    })
    try {
      await flushPromises()
      expect(button('选择本地文件').disabled).toBe(false)
      const input = document.querySelector<HTMLInputElement>('input[type=file]')!
      const file = new File(['sample'], 'sample.txt', { type: 'text/plain' })
      Object.defineProperty(input, 'files', { value: [file] })
      input.dispatchEvent(new Event('change', { bubbles: true }))
      await flushPromises()
      expect(observe).toHaveBeenCalledWith({ $selected: [{ id: expect.any(String), name: 'sample.txt', size: 6, type: 'text/plain' }] })
      expect(call).not.toHaveBeenCalled()
    } finally { unmount() }
  })
})
