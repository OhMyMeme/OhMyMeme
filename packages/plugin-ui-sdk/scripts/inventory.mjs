import { readFileSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import ts from 'typescript'
import * as sdk from '../dist/index.js'

const require = createRequire(import.meta.url)
const naive = require('naive-ui')
const version = require('naive-ui/package.json').version
const web = require('naive-ui/web-types.json').contributions.html['vue-components']
const sourcePath = require.resolve('naive-ui/es/index.d.ts')
const program = ts.createProgram([sourcePath], { strict: true, skipLibCheck: true, target: ts.ScriptTarget.ESNext,
  module: ts.ModuleKind.ESNext, moduleResolution: ts.ModuleResolutionKind.Bundler })
const checker = program.getTypeChecker()
const source = program.getSourceFile(sourcePath)
const flags = ts.TypeFormatFlags.NoTruncation | ts.TypeFormatFlags.InTypeAlias
const exports = new Map(checker.getExportsOfModule(checker.getSymbolAtLocation(source)).map(item => [item.name, item]))
const docs = new Map(web.map(item => [item.name, item]))

const adapters = { NButton: 'ActionButton', NDrawerContent: 'Drawer' }
const nested = { NGi: 'Grid', NGridItem: 'Grid', NTabPane: 'Tabs', NStep: 'Steps', NDescriptionsItem: 'Descriptions' }
const models = {
  NCheckbox: 'checked', NTree: 'selectedKeys', NPagination: 'page', NModal: 'show', NDrawer: 'show',
  NInput: 'value', NInputNumber: 'value', NSwitch: 'value', NSelect: 'value', NTreeSelect: 'value',
  NCascader: 'value', NDatePicker: 'value', NMenu: 'value', NTabs: 'value', NDataTable: 'checkedRowKeys',
  NAutoComplete: 'value', NCheckboxGroup: 'value', NDynamicTags: 'value', NRadioGroup: 'value', NTransfer: 'value',
}
const adaptedPaths = {
  NButton: { onClick: 'action' },
  NDataTable: { columns: 'options.columns', rowKey: 'options.rowKey', 'onUpdate:sorter': 'sortAction' },
  NDropdown: { onSelect: 'action' },
  ...Object.fromEntries(['NAutoComplete', 'NDynamicTags', 'NInput', 'NInputNumber', 'NSelect']
    .map(name => [name, { inputProps: 'options.aria-label' }])),
}
const modelPaths = { NDataTable: 'selection', NDrawer: 'show', NModal: 'show' }
const fixed = {
  NButton: { attrType: 'button' },
  NBreadcrumbItem: { clickable: false }, NHighlight: { autoEscape: true }, NImage: { previewDisabled: true },
  NDropdown: { trigger: 'click' }, NPopover: { trigger: 'click' }, NModal: { preset: 'card' },
  NUpload: { defaultUpload: false }, NConfigProvider: { locale: 'zhCN', dateLocale: 'dateZhCN' },
}
const managed = {
  NButton: { loading: '由 SDK 跟踪动作等待状态。' }, NRadioGroup: { name: '由 SDK 生成分组名称。' },
  NTabPane: { tabProps: '由 SDK 提供键盘行为和可访问状态。' },
  NUpload: { 'onUpdate:fileList': '由 SDK 提取并回写选择元数据。' },
  NConfigProvider: { theme: '由宿主主题快照选择。', themeOverrides: '由宿主主题快照生成。' },
}
const panelOverlay = new Set(['NAutoComplete', 'NCascader', 'NDatePicker', 'NDrawer', 'NDropdown', 'NMessageProvider',
  'NModal', 'NNotificationProvider', 'NPopover', 'NSelect', 'NTreeSelect'])
const positional = { NButton: ['type', 'disabled'], NDropdown: ['options'], NImage: ['src', 'alt'], NProgress: ['percentage'] }
const restricted = {
  NCheckboxGroup: { options: '支持由 label、value 和 disabled 组成的选项。' },
  NRadioGroup: { options: '选项值支持文本与数字，选项标签使用文本。' },
  NDataTable: { columns: '支持声明式普通列和选择列。自定义单元格使用本地模板名。', rowKey: '使用行数据的字段名。',
    pagination: '支持关闭分页或使用公开签名中的本地分页配置。' },
  NDatePicker: { valueFormat: 'OpenUI 绑定回写数值时间戳。格式化值与对应回调由本地 Vue 使用。' },
  NHighlight: { patterns: '按字面文本匹配，正则表达式留在本地 Vue。' },
  NImage: { src: '只接收随包交付的相对图片路径。' },
  NProgress: { type: '支持单个百分比的线形、圆形和仪表盘。' },
  NSelect: { fallbackOption: '只支持 false。自定义 fallback 函数留在本地 Vue。' },
  NTime: { type: '支持 date 和 datetime。相对时间留在本地 Vue。', time: '使用数字时间戳。' },
  NUpload: { showPreviewButton: '只支持 false。预览及文件内容由本地 Vue 处理。' },
}
const providers = new Set(['NConfigProvider', 'NMessageProvider', 'NNotificationProvider'])
const skipped = new Set(['key', 'ref', 'ref_for', 'ref_key', 'class', 'style'])
const camel = value => value.replace(/-([a-z])/g, (_, char) => char.toUpperCase())
const typeAt = (type, symbol) => checker.getTypeOfPropertyOfType(type, symbol.name)
  ?? checker.getTypeOfSymbolAtLocation(symbol, symbol.valueDeclaration ?? source)
function format(type) {
  // TypeScript 可使用 node_modules 的绝对路径打印类型，清单仅保留依赖模块路径。
  return checker.typeToString(type, source, flags).replace(/import\("([^"]+)"\)/g, (match, path) => {
    const normalized = path.replaceAll('\\', '/')
    const marker = '/node_modules/'
    const index = normalized.lastIndexOf(marker)
    return index < 0 ? match : `import("${normalized.slice(index + marker.length)}")`
  })
}

function publicType(name) {
  const exported = exports.get(name)
  if (!exported) return
  const symbol = exported.flags & ts.SymbolFlags.Alias ? checker.getAliasedSymbol(exported) : exported
  return checker.getDeclaredTypeOfSymbol(symbol)
}

function componentType(name) {
  const symbol = exports.get(name)
  const type = checker.getTypeOfSymbolAtLocation(symbol, symbol.valueDeclaration ?? source)
  const instance = type.getConstructSignatures()[0]?.getReturnType()
  const props = instance && checker.getTypeOfPropertyOfType(instance, '$props')
  const param = type.getCallSignatures()[0]?.parameters[0]
  return { props: publicType(`${name.slice(1)}Props`) ?? props ?? (param && checker.getTypeOfSymbolAtLocation(param, source)),
    slots: instance && checker.getTypeOfPropertyOfType(instance, '$slots') }
}

const entries = Object.values(sdk).filter(value => value?.component && value?.props?.shape)
const signatures = sdk.createPanelLibrary(...entries).toJSONSchema()

function signatureAt(parameters, path) {
  let node = { properties: parameters }
  for (const part of path.split('.')) {
    const array = part.endsWith('[]')
    node = node?.properties?.[array ? part.slice(0, -2) : part]
    if (array) node = node?.items
  }
  return node
}

const components = []
for (const [name, runtime] of Object.entries(naive).sort(([a], [b]) => a.localeCompare(b, 'en'))) {
  if (!/^N[A-Z]/.test(name) || !exports.has(name) || (!runtime?.setup && !runtime?.render && typeof runtime !== 'function')) continue
  const adapter = sdk[adapters[name] ?? nested[name] ?? name.slice(1)]
  const schema = signatures.$defs?.[adapter?.name]?.properties ?? {}
  const model = models[name]
  const native = componentType(name)
  const doc = docs.get(name)
  const documented = new Map(doc?.props?.map(item => [camel(item.name), item]))
  const props = new Map(native.props?.getProperties().map(item => [item.name, item]) ?? [])
  const propertyNames = [...new Set([...props.keys(), ...Object.keys(runtime.props ?? {}), ...documented.keys()])]
    .filter(value => !skipped.has(value) && !value.startsWith('onVnode')).sort()
  const status = adapter ? 'OpenUI' : providers.has(name) ? 'panel' : 'vue'
  const record = {
    name, status, ...(adapter ? { adapter: adapter.name } : {}), ...(doc?.['doc-url'] ? { documentation: doc['doc-url'] } : {}),
    props: propertyNames.map(prop => {
      const symbol = props.get(prop)
      const item = documented.get(prop)
      const adaptedPath = adaptedPaths[name]?.[prop] ?? (model === prop ? modelPaths[name] ?? 'value' : undefined)
      const directPath = nested[name] ? `items[].${prop}`
        : name === 'NDrawerContent' && !['title', 'closable'].includes(prop) ? undefined
        : positional[name]?.includes(prop) ? prop : `${name === 'NDropdown' ? 'appearance' : 'options'}.${prop}`
      if (adaptedPath && !signatureAt(schema, adaptedPath)) throw new Error(`${name}.${prop} 的适配路径无效：${adaptedPath}`)
      const signaturePath = adaptedPath ?? (directPath && signatureAt(schema, directPath) ? directPath : undefined)
      const sdkValue = fixed[name]?.[prop]
      const sdkBehavior = managed[name]?.[prop] ?? (prop === 'to' && panelOverlay.has(name) ? '面板内浮层容器。'
        : model && prop === `onUpdate:${model}` ? 'SDK 负责校验并回写绑定。' : undefined)
      const mapping = sdkValue !== undefined || sdkBehavior ? 'fixed' : adaptedPath ? 'adapted' : signaturePath ? 'direct' : 'vue'
      if (mapping === 'fixed' && signaturePath) throw new Error(`${name}.${prop} 同时声明了固定值和公开参数。`)
      const reason = mapping !== 'vue' ? undefined : /^(?:on[A-Z]|onUpdate:)/.test(prop) ? '本地 Vue 事件回调'
        : /(?:theme|^to$|^teleport)/i.test(prop) ? '主题或挂载由面板和本地 Vue 负责' : '未进入此版本的 OpenUI 参数契约，可在本地 Vue 使用'
      return { name: prop, type: symbol ? format(typeAt(native.props, symbol)) : item?.type ?? '运行时声明无公开类型',
        mapping, ...(signaturePath ? { signaturePath } : {}), ...(reason ? { reason } : {}),
        ...(sdkValue !== undefined ? { sdkValue } : {}), ...(sdkBehavior ? { sdkBehavior } : {}),
        ...(restricted[name]?.[prop] ? { restriction: restricted[name][prop] } : {}),
        ...(item?.default === undefined ? {} : { default: item.default }) }
    }),
    slots: [...new Set([...(doc?.slots?.map(slot => slot.name) ?? []), ...(native.slots?.getProperties().map(item => item.name) ?? [])])]
      .filter(slot => !slot.startsWith('$')).sort().map(slot => {
        const symbol = native.slots?.getProperty(slot)
        const inheritedDefault = slot === 'default' && (schema.children || schema.items) && name !== 'NDrawer'
        return { name: slot, ...(symbol ? { type: format(typeAt(native.slots, symbol)) } : {}),
          mapping: Object.hasOwn(schema.slots?.properties ?? {}, slot) || inheritedDefault ? 'adapted' : 'vue' }
      }),
    events: (doc?.js?.events ?? []).map(({ name, type }) => ({ name, ...(type ? { type } : {}) })),
    methods: publicType(`${name.slice(1)}Inst`)?.getProperties().map(symbol => ({ name: symbol.name,
      type: format(checker.getTypeOfSymbolAtLocation(symbol, symbol.valueDeclaration ?? source)) })) ?? [],
  }
  components.push(record)
}

const totals = { components: components.length, openuiComponents: components.filter(item => item.status === 'OpenUI').length,
  panelComponents: components.filter(item => item.status === 'panel').length, props: 0, direct: 0, adapted: 0, fixed: 0, vue: 0 }
for (const item of components) for (const prop of item.props) { totals.props++; totals[prop.mapping]++ }

const file = new URL('../coverage.json', import.meta.url)
const inventory = { version: 2, naive: version, sdk: sdk.UI_SDK_VERSION, totals, components, signatures }
const output = JSON.stringify(inventory, null, 2) + '\n'
const compared = process.argv.indexOf('--compare')
if (process.argv.includes('--check')) {
  if (readFileSync(file, 'utf8').replaceAll('\r\n', '\n') !== output) throw new Error('组件覆盖清单已过期，请重新生成。')
} else if (compared < 0) writeFileSync(file, output)

if (compared >= 0) {
  const previous = JSON.parse(readFileSync(process.argv[compared + 1], 'utf8'))
  const flatten = items => new Map(items.flatMap(item => [[item.name, 'component'],
    ...item.props.map(prop => [`${item.name}.${prop.name}`, prop.type])]))
  const before = flatten(previous.components)
  const after = flatten(components)
  console.log(JSON.stringify({
    added: [...after.keys()].filter(key => !before.has(key)),
    removed: [...before.keys()].filter(key => !after.has(key)),
    changed: [...after].filter(([key, type]) => before.has(key) && before.get(key) !== type)
      .map(([key, type]) => ({ key, before: before.get(key), after: type })),
  }, null, 2))
}
console.log(JSON.stringify(totals))
