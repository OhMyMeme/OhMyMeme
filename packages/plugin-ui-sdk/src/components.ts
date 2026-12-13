import { componentRenderProps, defineComponent, isReactiveAssign, reactive, useStateField, type ComponentRenderProps, type StateField } from '@openuidev/vue-lang'
import {
  NAlert, NAutoComplete, NBadge, NBlockquote, NBreadcrumb, NBreadcrumbItem, NButton, NButtonGroup, NCard,
  NCascader, NCheckbox, NCheckboxGroup, NCode, NCol, NDataTable, NDatePicker, NDescriptions, NDescriptionsItem, NDivider,
  NDrawer, NDrawerContent, NDropdown, NDynamicTags, NEmpty, NFlex, NForm, NFormItem, NGrid, NGi,
  NH1, NH2, NH3, NH4, NH5, NH6, NHighlight, NHr, NImage, NInput, NInputGroup, NInputGroupLabel,
  NInputNumber, NLayout, NLayoutContent, NLayoutFooter, NLayoutHeader, NLi, NList, NListItem, NMenu,
  NModal, NOl, NP, NPagination, NPopover, NProgress, NRadioGroup, NResult, NRow, NSelect, NSkeleton,
  NSpace, NSpin, NStatistic, NStep, NSteps, NSwitch, NTable, NTabPane, NTabs, NTag, NTbody, NTd, NText,
  NTh, NThead, NThing, NTime, NTimeline, NTimelineItem, NTr, NTransfer, NTree, NTreeSelect, NUl, NUpload,
  type DataTableColumns, type DataTableSortState, type UploadFileInfo,
} from 'naive-ui'
import { defineComponent as vueComponent, h, inject, ref, useId, type Component, type PropType } from 'vue'
import { z } from 'zod'
import { panelKey } from './context.js'
import type { JsonObject } from './client.js'

const text = z.string()
const flag = z.boolean()
const number = z.number()
const key = z.union([text, number])
const keys = z.array(key)
const size = z.enum(['small', 'medium', 'large'])
const tone = z.enum(['default', 'primary', 'info', 'success', 'warning', 'error'])
const feedbackTone = tone.exclude(['primary'])
const depth = z.union([z.literal(1), z.literal(2), z.literal(3), z.enum(['1', '2', '3'])])
/* @__NO_SIDE_EFFECTS__ */
function opts<T extends z.ZodRawShape>(shape: T) { return z.strictObject(shape).partial() }
const values = z.record(z.string(), z.json())
const nodes = z.array(z.unknown())
const fieldProps = { disabled: flag, placeholder: text, 'aria-label': text, size }
const choices = z.array(z.record(z.string(), z.json()))
const extent = z.union([text, number])
const pair = z.tuple([number, number])
const nonNegativeInt = number.int().nonnegative()
const positiveInt = number.int().positive()
const scalar = z.union([text, number, flag])
const validation = z.enum(['success', 'warning', 'error'])
const fieldStatus = validation.exclude(['success'])
const expandable = { defaultExpandAll: flag, disabledField: text, childrenField: text, labelField: text }
const selectorOptions = { bordered: flag, clearFilterAfterSelect: flag, maxTagCount: z.union([nonNegativeInt, z.literal('responsive')]), virtualScroll: flag, status: fieldStatus }
const placement = z.enum(['top', 'top-start', 'top-end', 'bottom', 'bottom-start', 'bottom-end', 'left', 'left-start', 'left-end', 'right', 'right-start', 'right-end'])
const dayActions = z.array(z.enum(['now', 'confirm', 'clear'])).nullable()
const displayDirective = z.enum(['if', 'show'])
const displayWidth = z.union([number, z.literal('trigger')])

// 让公开声明通过 Vue OpenUI 的类型出口引用 StateField。
/* @__NO_SIDE_EFFECTS__ */
function binding<S extends z.ZodType>(schema: S): z.ZodType<StateField<z.output<S>>> {
  return reactive(schema)
}

// 新选项既要列入声明 schema，也要通过锁定版本的 Vue 公共 prop 类型检查。
/* @__NO_SIDE_EFFECTS__ */
function nativeOptions<P, S extends z.ZodRawShape, E extends z.ZodRawShape = {}, R extends z.ZodRawShape = {}>(
  _component: abstract new (...args: never[]) => { $props: P }, shape: S & {
  [K in keyof S]: K extends keyof P ? z.ZodType<Exclude<P[K], undefined>> : never
}, extra?: E, required?: R) {
  return opts<S & E>(Object.assign({}, shape, extra)).extend(required ?? {} as R)
}

function register<T extends z.ZodObject>(name: string, props: T, setup: (p: ComponentRenderProps<T>) => () => unknown, binding?: keyof z.infer<T>) {
  return defineComponent({ name, description: name, props, component: vueComponent({
    props: { ...componentRenderProps, props: { type: Object as PropType<z.infer<T>>, required: true } },
    setup(p) {
      const render = setup(p as unknown as ComponentRenderProps<T>)
      return () => {
        const raw = p.props as Record<PropertyKey, unknown>
        const input = binding !== undefined && isReactiveAssign(raw[binding as PropertyKey]) ? { ...raw, [binding]: undefined } : raw
        const result = props.safeParse(input)
        if (!result.success) {
          const paths = result.error.issues.flatMap(issue => issue.code === 'unrecognized_keys'
            ? issue.keys.map(key => [...issue.path, key].join('.'))
            : [issue.path.join('.') || '根参数'])
          throw new Error(`${name} 参数无效：${paths.join('、')}`)
        }
        return render() as ReturnType<typeof h>
      }
    },
  }) })
}

function controlled<S extends z.ZodType>(name: string, label: () => string, input: () => unknown, schema: S) {
  const state = useStateField(label, input)
  return {
    get value(): z.infer<S> | undefined {
      const current = state.value === undefined && !isReactiveAssign(input()) ? input() : state.value
      if (current === undefined) return
      const result = schema.safeParse(current)
      if (!result.success) throw new Error(`${name} 的绑定值无效。`)
      return result.data
    },
    set value(next: z.infer<S> | undefined) { state.value = next },
  }
}

function surface(name: string, component: Component, options: z.ZodObject, slotNames: string[] = ['default'], fixed?: Record<string, boolean>) {
  const slots = z.strictObject(Object.fromEntries(slotNames.map(slot => [slot, nodes.optional()])))
  return register(name, z.object({ options: options.optional(), slots: slots.optional() }), p => () => {
    const children = Object.fromEntries(Object.entries(p.props.slots ?? {}).map(([slot, node]) => [slot, () => p.renderNode(node)]))
    return h(component, fixed ? { ...p.props.options, ...fixed } : p.props.options, children)
  })
}

function field<S extends z.ZodType>(name: string, component: Component, value: S, options: z.ZodObject, model = 'value', overlay = false) {
  return register(name, z.object({ name: text, value: binding(value.optional()), options: options.optional(), children: nodes.optional() }), p => {
    const bound = controlled(name, () => p.props.name, () => p.props.value, value)
    const panel = inject(panelKey)
    const radioName = name === 'RadioGroup' ? useId() : undefined
    return () => {
      const { 'aria-label': accessibleName, ...attributes } = p.props.options ?? {}
      const aria = accessibleName === undefined ? {} : name === 'Input' || name === 'InputNumber' || name === 'Select' || name === 'AutoComplete'
        ? { inputProps: { 'aria-label': accessibleName }, 'aria-label': accessibleName }
        : name === 'DynamicTags' ? { inputProps: { inputProps: { 'aria-label': accessibleName } }, 'aria-label': accessibleName }
          : { 'aria-label': accessibleName }
      return h(component, {
        ...attributes, ...aria,
        ...(radioName ? { name: radioName, role: 'radiogroup' } : {}),
        ...(overlay && panel ? { to: panel.overlay() ?? false } : {}),
        [model]: bound.value,
        [`onUpdate:${model}`]: (next: typeof bound.value) => {
          if (!attributes.disabled && attributes.readonly !== true && value.safeParse(next).success && !sameValue(next, bound.value)) bound.value = next
        },
      }, p.props.children ? { default: () => p.renderNode(p.props.children) } : undefined)
    }
  }, 'value')
}

function sameValue(a: unknown, b: unknown) {
  return Object.is(a, b) || ((Array.isArray(a) || Array.isArray(b)) && JSON.stringify(a) === JSON.stringify(b))
}

export const Stack = /* @__PURE__ */ register('Stack', z.object({ children: nodes }), p => () =>
  h(NFlex, { vertical: true }, { default: () => p.renderNode(p.props.children) }))
export const Text = /* @__PURE__ */ register('Text', z.object({ text, options: opts({ strong: flag, depth, type: tone, code: flag, delete: flag, italic: flag, underline: flag }).optional() }),
  p => () => h(NText, p.props.options, { default: () => p.props.text }))
const headingOptions = opts({ alignText: flag, prefix: text, type: feedbackTone })
export const H1 = /* @__PURE__ */ surface('H1', NH1, headingOptions)
export const H2 = /* @__PURE__ */ surface('H2', NH2, headingOptions)
export const H3 = /* @__PURE__ */ surface('H3', NH3, headingOptions)
export const H4 = /* @__PURE__ */ surface('H4', NH4, headingOptions)
export const H5 = /* @__PURE__ */ surface('H5', NH5, headingOptions)
export const H6 = /* @__PURE__ */ surface('H6', NH6, headingOptions)
export const P = /* @__PURE__ */ surface('P', NP, opts({ depth }))
export const Blockquote = /* @__PURE__ */ surface('Blockquote', NBlockquote, opts({ alignText: flag }))
export const Ol = /* @__PURE__ */ surface('Ol', NOl, opts({ alignText: flag }))
export const Ul = /* @__PURE__ */ surface('Ul', NUl, opts({ alignText: flag }))
export const Li = /* @__PURE__ */ surface('Li', NLi, opts({}))
export const Grid = /* @__PURE__ */ register('Grid', z.object({
  options: nativeOptions(NGrid, { cols: extent, xGap: extent, yGap: extent, collapsed: flag, collapsedRows: nonNegativeInt,
    itemResponsive: flag, layoutShiftDisabled: flag, responsive: z.enum(['self', 'screen']) }).optional(),
  items: z.array(nativeOptions(NGi, { span: extent, offset: extent, suffix: flag }, {}, { children: nodes })),
}), p => () => h(NGrid, p.props.options, { default: () => p.props.items.map(({ children, ...options }, index) =>
  h(NGi, { ...options, key: index }, { default: () => p.renderNode(children) })) }))
const flexOptions = { vertical: flag, wrap: flag, inline: flag, reverse: flag, size: z.union([number, size, z.tuple([number, number])]), align: text, justify: text }
export const Space = /* @__PURE__ */ surface('Space', NSpace, opts({ ...flexOptions, wrapItem: flag }))
export const Flex = /* @__PURE__ */ surface('Flex', NFlex, opts(flexOptions))
const cardSegments = z.union([flag, opts({ content: z.union([flag, z.literal('soft')]), footer: z.union([flag, z.literal('soft')]), action: z.union([flag, z.literal('soft')]) })])
export const Card = /* @__PURE__ */ surface('Card', NCard, nativeOptions(NCard, { title: text, size, bordered: flag,
  hoverable: flag, content: text, contentScrollable: flag, embedded: flag, segmented: cardSegments }), ['default', 'header', 'header-extra', 'footer', 'action', 'cover'])
export const Divider = /* @__PURE__ */ surface('Divider', NDivider, opts({ dashed: flag, vertical: flag, titlePlacement: z.enum(['left', 'center', 'right']) }))
const formLayout = { size, showFeedback: flag, showLabel: flag, showRequireMark: flag,
  labelPlacement: z.enum(['left', 'top']), labelAlign: z.enum(['left', 'center', 'right']), labelWidth: z.union([text, number]),
  requireMarkPlacement: z.enum(['left', 'right', 'right-hanging']) }
export const Form = /* @__PURE__ */ surface('Form', NForm, opts({ ...formLayout, disabled: flag, inline: flag }))
export const FormItem = /* @__PURE__ */ surface('FormItem', NFormItem, opts({ ...formLayout, label: text, required: flag,
  feedback: text, validationStatus: z.enum(['error', 'warning', 'success']) }), ['default', 'label', 'feedback'])
const inputChrome = { bordered: flag, round: flag, loading: flag, readonly: flag, status: fieldStatus }
export const Input = /* @__PURE__ */ field('Input', NInput, text.nullable(), nativeOptions(NInput, {
  ...inputChrome, clearable: flag, maxlength: extent, minlength: extent, type: z.enum(['text', 'password', 'textarea']),
  attrSize: positiveInt, rows: extent, autosize: z.union([flag, opts({ minRows: positiveInt, maxRows: positiveInt })]),
  resizable: flag, showCount: flag, showPasswordOn: z.enum(['click', 'mousedown']), showPasswordToggle: flag,
}, fieldProps))
export const InputNumber = /* @__PURE__ */ field('InputNumber', NInputNumber, number.nullable(), nativeOptions(NInputNumber, {
  ...inputChrome, min: number, max: number, step: number, clearable: flag, buttonPlacement: z.enum(['right', 'both']),
  precision: nonNegativeInt.max(100), showButton: flag, updateValueOnInput: flag,
}, fieldProps))
export const Checkbox = /* @__PURE__ */ field('Checkbox', NCheckbox, scalar, nativeOptions(NCheckbox, {
  disabled: flag, label: text, indeterminate: flag, size, checkedValue: scalar, uncheckedValue: scalar,
}), 'checked')
export const Switch = /* @__PURE__ */ field('Switch', NSwitch, scalar, nativeOptions(NSwitch, {
  disabled: flag, size, loading: flag, round: flag, rubberBand: flag, checkedValue: scalar, uncheckedValue: scalar,
}, { 'aria-label': text }))
const selectedValue = z.union([key, keys]).nullable()
const multiSelect = { ...fieldProps, options: choices, multiple: flag, clearable: flag, filterable: flag }
const checkStrategy = z.enum(['all', 'parent', 'child'])
export const Select = /* @__PURE__ */ field('Select', NSelect, selectedValue, nativeOptions(NSelect, {
  ...selectorOptions, loading: flag, consistentMenuWidth: flag, displayDirective, labelField: text, valueField: text,
  childrenField: text, menuSize: size, placement, showArrow: flag, showCheckmark: flag, showOnFocus: flag,
  fallbackOption: z.literal(false), tag: flag, clearCreatedOptionsOnClear: flag, resetMenuOnOptionsChange: flag,
}, multiSelect), 'value', true)
export const TreeSelect = /* @__PURE__ */ field('TreeSelect', NTreeSelect, selectedValue, nativeOptions(NTreeSelect, {
  ...selectorOptions, ...expandable, checkable: flag, cascade: flag, checkStrategy, placement,
  consistentMenuWidth: flag, defaultExpandedKeys: keys, indent: number, keyField: text, leafOnly: flag,
  loading: flag, separator: text, showLine: flag, showPath: flag,
}, multiSelect), 'value', true)
export const Cascader = /* @__PURE__ */ field('Cascader', NCascader, selectedValue, nativeOptions(NCascader, {
  ...selectorOptions, cascade: flag, checkStrategy, disabledField: text, childrenField: text, labelField: text, leafOnly: flag,
  placement, separator: text, showPath: flag, valueField: text, expandTrigger: z.enum(['click', 'hover']),
}, multiSelect), 'value', true)
export const DatePicker = /* @__PURE__ */ field('DatePicker', NDatePicker, z.union([number, pair]).nullable(), nativeOptions(NDatePicker, {
  type: z.enum(['date', 'datetime', 'daterange', 'datetimerange', 'month', 'monthrange', 'year', 'yearrange', 'quarter', 'quarterrange', 'week']),
  actions: dayActions, bindCalendarMonths: flag, bordered: flag, calendarDayFormat: text, calendarHeaderMonthBeforeYear: flag,
  calendarHeaderMonthFormat: text, calendarHeaderMonthYearSeparator: text, calendarHeaderYearFormat: text, clearable: flag,
  closeOnSelect: flag, dateFormat: text, defaultCalendarEndTime: number, defaultCalendarStartTime: number, endPlaceholder: text,
  fastMonthSelect: flag, fastYearSelect: flag, format: text, inputReadonly: flag, monthFormat: text, panel: flag, placement,
  quarterFormat: text, ranges: z.record(text, pair), separator: text, startPlaceholder: text, status: fieldStatus,
  timePickerFormat: text, updateValueOnClose: flag, yearFormat: text, yearRange: pair,
}, fieldProps), 'value', true)
const fileMetadata = z.array(z.strictObject({ id: text, name: text, size: number, type: text }))
export const Upload = /* @__PURE__ */ register('Upload', z.object({
  name: text, label: text, selection: binding(fileMetadata.optional()),
  options: nativeOptions(NUpload, { accept: text, multiple: flag, disabled: flag, max: positiveInt, showFileList: flag,
    directory: flag, directoryDnd: flag, showRemoveButton: flag, showTrigger: flag, showPreviewButton: z.literal(false),
  }).optional(),
}), p => {
  const selection = controlled('Upload', () => p.props.name, () => p.props.selection, fileMetadata)
  return () => h(NUpload, { ...p.props.options, defaultUpload: false,
    'onUpdate:fileList': (files: UploadFileInfo[]) => {
      if (p.props.options?.disabled) return
      const metadata = files.flatMap(({ id, name, file }) => file ? [{ id, name, size: file.size, type: file.type }] : [])
      if (!sameValue(metadata, selection.value)) selection.value = metadata
    },
  }, { default: () => h(NButton, { attrType: 'button', disabled: p.props.options?.disabled }, { default: () => p.props.label }) })
}, 'selection')
export const Menu = /* @__PURE__ */ field('Menu', NMenu, key.nullable(), nativeOptions(NMenu, {
  ...expandable, mode: z.enum(['vertical', 'horizontal']), disabled: flag, collapsed: flag, accordion: flag,
  collapsedIconSize: number, collapsedWidth: number, iconSize: number, indent: number, inverted: flag, keyField: text,
  rootIndent: number, responsive: flag, defaultExpandedKeys: keys,
}, { options: choices }))
export const Tabs = /* @__PURE__ */ register('Tabs', z.object({
  name: text, value: binding(key.optional()),
  options: nativeOptions(NTabs, { type: z.enum(['bar', 'line', 'card', 'segment']), size, animated: flag,
    barWidth: number, centerActiveTab: flag, justifyContent: z.enum(['center', 'start', 'end', 'space-around', 'space-between', 'space-evenly']),
    placement: z.enum(['top', 'bottom', 'left', 'right', 'start', 'end']), showScrollButton: flag, tabsPadding: number }).optional(),
  items: z.array(nativeOptions(NTabPane, { disabled: flag, displayDirective: z.enum(['if', 'show', 'show:lazy']) }, {}, { name: key, tab: text, children: nodes })),
}), p => {
  const value = controlled('Tabs', () => p.props.name, () => p.props.value, key)
  function select(next: string | number) { if (next !== value.value) value.value = next }
  return () => {
    const active = value.value ?? p.props.items.find(item => !item.disabled)?.name
    return h(NTabs, { ...p.props.options, value: active, 'onUpdate:value': select }, {
      default: () => p.props.items.map(({ children, ...item }) => h(NTabPane, { ...item, key: item.name,
        tabProps: { role: 'button', tabindex: item.disabled ? -1 : 0, 'aria-pressed': active === item.name,
          'aria-disabled': item.disabled || undefined,
          onKeydown(event: KeyboardEvent) {
            if (item.disabled || (event.key !== 'Enter' && event.key !== ' ')) return
            event.preventDefault()
            select(item.name)
          },
        },
      }, { default: () => p.renderNode(children) })),
    })
  }
}, 'value')
export const Tree = /* @__PURE__ */ field('Tree', NTree, keys, nativeOptions(NTree, {
  ...expandable, blockLine: flag, checkable: flag, selectable: flag, multiple: flag, accordion: flag, animated: flag,
  blockNode: flag, cancelable: flag, cascade: flag, checkOnClick: flag, checkStrategy, checkboxPlacement: z.enum(['left', 'right']),
  defaultExpandedKeys: keys, defaultCheckedKeys: keys, disabled: flag, ellipsis: flag, expandOnClick: flag, indent: number,
  keyField: text, leafOnly: flag, pattern: text, showIrrelevantNodes: flag, showLine: flag, virtualScroll: flag,
}, { data: choices }), 'selectedKeys')
const stepStatus = z.enum(['process', 'finish', 'error', 'wait'])
export const Steps = /* @__PURE__ */ register('Steps', z.object({
  options: nativeOptions(NSteps, { current: number, vertical: flag, status: stepStatus, size: size.exclude(['large']), contentPlacement: z.enum(['bottom', 'right']) }).optional(),
  items: z.array(nativeOptions(NStep, { description: text, disabled: flag, status: stepStatus }, {}, { title: text })),
}), p => () => h(NSteps, p.props.options, { default: () => p.props.items.map((item, index) => h(NStep, { ...item, key: index })) }))
export const Pagination = /* @__PURE__ */ field('Pagination', NPagination, number, nativeOptions(NPagination, {
  pageCount: number, pageSize: number, itemCount: number, disabled: flag, simple: flag, size,
  defaultPage: positiveInt, pageSlot: positiveInt, showQuickJumper: flag, showQuickJumpDropdown: flag,
  displayOrder: z.array(z.enum(['pages', 'size-picker', 'quick-jumper'])),
}), 'page')
export const List = /* @__PURE__ */ surface('List', NList, nativeOptions(NList, { bordered: flag, hoverable: flag, clickable: flag, showDivider: flag, size }), ['default', 'header', 'footer'])
export const ListItem = /* @__PURE__ */ surface('ListItem', NListItem, opts({}), ['default', 'prefix', 'suffix'])
export const Descriptions = /* @__PURE__ */ register('Descriptions', z.object({
  options: nativeOptions(NDescriptions, { title: text, column: number, bordered: flag, size, labelPlacement: z.enum(['left', 'top']),
    labelAlign: z.enum(['left', 'center', 'right']), separator: text }).optional(),
  items: z.array(z.strictObject({ label: text, span: number.optional(), children: nodes })),
}), p => () => h(NDescriptions, p.props.options, { default: () => p.props.items.map(({ children, ...options }, index) =>
  h(NDescriptionsItem, { ...options, key: index }, { default: () => p.renderNode(children) })) }))
export const Image = /* @__PURE__ */ register('Image', z.object({ src: text.regex(/^(?![a-z]+:|[/\\]|.*(?:^|[/\\])\.\.(?:[/\\]|$))/i), alt: text,
  options: nativeOptions(NImage, { width: extent, height: extent, lazy: flag, loadDescription: text,
    objectFit: z.enum(['fill', 'contain', 'cover', 'none', 'scale-down']) }).optional() }),
p => () => h(NImage, { ...p.props.options, src: p.props.src, alt: p.props.alt, previewDisabled: true }))
export const Tag = /* @__PURE__ */ surface('Tag', NTag, nativeOptions(NTag, { type: tone, size, bordered: flag, round: flag, strong: flag, disabled: flag }))
export const Alert = /* @__PURE__ */ surface('Alert', NAlert, nativeOptions(NAlert, { title: text, type: feedbackTone, showIcon: flag, bordered: flag, closable: flag }), ['default', 'header', 'icon'])
export const Progress = /* @__PURE__ */ register('Progress', z.object({ label: text, percentage: number.min(0).max(100), options: nativeOptions(NProgress, {
  type: z.enum(['line', 'circle', 'dashboard']), status: feedbackTone, processing: flag, showIndicator: flag,
  borderRadius: extent, fillBorderRadius: extent, gapDegree: number, gapOffsetDegree: number, height: number,
  indicatorPlacement: z.enum(['outside', 'inside']), strokeWidth: number, unit: text,
}).optional() }),
  p => () => h(NProgress, { ...p.props.options, percentage: p.props.percentage, role: 'progressbar', 'aria-label': p.props.label, 'aria-valuenow': p.props.percentage, 'aria-valuemin': 0, 'aria-valuemax': 100 }))

const actionSchema = z.object({ action: text, arguments: values.optional(), disabled: flag.optional() })
const buttonAppearance = nativeOptions(NButton, { size: z.enum(['tiny', 'small', 'medium', 'large']),
  block: flag, bordered: flag, dashed: flag, ghost: flag, round: flag, strong: flag, secondary: flag, tertiary: flag, quaternary: flag, text: flag,
})
export const ActionButton = /* @__PURE__ */ register('ActionButton', z.object({ label: text, ...actionSchema.shape, type: tone.optional(),
  options: buttonAppearance.optional() }), p => {
  const panel = inject(panelKey)
  const busy = ref(false)
  async function invoke() {
    if (!panel || p.props.disabled || busy.value) return
    busy.value = true
    try { await panel.run(p.props.action, p.props.arguments ?? {}) }
    catch (error) { panel.error(error) }
    finally { busy.value = false }
  }
  return () => h(NButton, { ...p.props.options, type: p.props.type, attrType: 'button', disabled: p.props.disabled || !panel, loading: busy.value, onClick: invoke }, { default: () => p.props.label })
})

export const PathSelect = /* @__PURE__ */ register('PathSelect', z.object({ name: text, value: binding(text.nullable().optional()), label: text, ...actionSchema.shape, resultKey: text.optional() }), p => {
  const bound = controlled('PathSelect', () => p.props.name, () => p.props.value, text.nullable())
  const panel = inject(panelKey)
  const busy = ref(false)
  async function select() {
    if (!panel || p.props.disabled || busy.value) return
    busy.value = true
    try {
      const result = await panel.run(p.props.action, p.props.arguments ?? {})
      const value = p.props.resultKey && result && typeof result === 'object'
        ? (result as Record<string, unknown>)[p.props.resultKey] : result
      if (typeof value === 'string' && value !== bound.value) bound.value = value
    } catch (error) { panel.error(error) }
    finally { busy.value = false }
  }
  return () => h(NFlex, { align: 'center' }, { default: () => [
    h(NButton, { attrType: 'button', disabled: p.props.disabled || !panel, loading: busy.value, onClick: select }, { default: () => p.props.label }),
    h('output', { class: 'oom-path-value' }, bound.value ?? ''),
  ] })
}, 'value')

const tableAppearance = { bordered: flag, bottomBordered: flag, singleColumn: flag, singleLine: flag, striped: flag, size }
export const DataTable = /* @__PURE__ */ register('DataTable', z.object({
  options: nativeOptions(NDataTable, { ...tableAppearance, loading: flag, cascade: flag, childrenKey: text, defaultExpandAll: flag,
    flexHeight: flag, headerHeight: number, indent: number, maxHeight: extent, minHeight: extent, minRowHeight: number,
    paginateSinglePage: flag, paginationBehaviorOnFilter: z.enum(['current', 'first']), scrollX: extent, stickyExpandedRows: flag,
    summaryPlacement: z.enum(['top', 'bottom']), tableLayout: z.enum(['fixed', 'auto']), virtualScroll: flag, virtualScrollHeader: flag,
  }, { data: z.array(values), columns: z.array(opts({ key: text, title: text, type: z.literal('selection'),
    sorter: z.literal('default'), template: text, align: z.enum(['left', 'center', 'right']), width: extent, minWidth: extent,
    maxWidth: extent, fixed: z.enum(['left', 'right']), ellipsis: flag })),
  pagination: z.union([z.literal(false), opts({ pageSize: positiveInt, pageSizes: z.array(positiveInt), showSizePicker: flag, showQuickJumper: flag })]),
  rowKey: text }).optional(),
  selectionName: text.optional(), selection: binding(keys.optional()), sortAction: text.optional(),
}), p => {
  const panel = inject(panelKey)
  const selected = controlled('DataTable', () => p.props.selectionName ?? '', () => p.props.selection, keys)
  return () => {
    const { columns, rowKey, ...options } = p.props.options ?? {}
    return h(NDataTable, { ...options,
      columns: (columns ?? []).map<DataTableColumns<JsonObject>[number]>(({ template, type, ...column }) => {
        if (type === 'selection') return { type: 'selection', width: column.width, fixed: column.fixed }
        if (!column.key) throw new Error('DataTable 列需要 key。')
        const renderer = template && panel?.extensions[template]
        if (template && !renderer) throw new Error(`未注册单元格模板：${template}`)
        return { ...column, key: column.key, title: column.title ?? column.key,
          ...(renderer ? { render: (row: JsonObject, index: number) => h(renderer, { data: row, index }) } : {}) }
      }),
      rowKey: rowKey ? row => key.parse(row[rowKey]) : undefined,
      ...(p.props.selectionName ? { checkedRowKeys: selected.value, 'onUpdate:checkedRowKeys': (next: (string | number)[]) => {
        if (!sameValue(next, selected.value)) selected.value = next
      } } : {}),
      'onUpdate:sorter': (sorter: DataTableSortState | DataTableSortState[] | null) => {
        const project = ({ columnKey, order }: DataTableSortState) => ({ columnKey, order })
        const payload = Array.isArray(sorter) ? sorter.map(project) : sorter ? project(sorter) : null
        if (p.props.sortAction && panel) void panel.run(p.props.sortAction, { sorter: payload }).catch(panel.error)
      },
    })
  }
}, 'selection')

const dialogOptions = { maskClosable: flag, closeOnEsc: flag, displayDirective, autoFocus: flag }
const dialogTitle = { title: text, closable: flag }
const modalOptions = nativeOptions(NModal, { ...dialogOptions, bordered: flag, contentScrollable: flag, embedded: flag,
  hoverable: flag, segmented: cardSegments, showMask: flag, size, transformOrigin: z.enum(['center', 'mouse']),
}, dialogTitle)
const drawerOptions = nativeOptions(NDrawer, { ...dialogOptions, width: extent, height: extent, nativeScrollbar: flag,
  placement: z.enum(['top', 'right', 'bottom', 'left']), showMask: z.union([flag, z.literal('transparent')]),
}, dialogTitle)
function dialog<T extends typeof drawerOptions | typeof modalOptions>(name: string, component: Component, options: T, drawer = false) {
  return register(name, z.object({ name: text, show: binding(flag.optional()), children: nodes, options: options.optional() }), p => {
    const panel = inject(panelKey)
    const show = controlled(name, () => p.props.name, () => p.props.show, flag)
    return () => {
      const { title, closable, ...attributes } = p.props.options ?? {}
      const content = () => p.renderNode(p.props.children)
      return h(component, { ...attributes, ...(drawer ? {} : { title, closable, preset: 'card', class: 'oom-dialog' }), show: show.value ?? false,
        to: panel?.overlay() ?? undefined, 'onUpdate:show': (value: boolean) => { if (value !== show.value) show.value = value },
      }, { default: drawer ? () => h(NDrawerContent, { title, closable }, { default: content }) : content })
    }
  }, 'show')
}
export const Modal = /* @__PURE__ */ dialog('Modal', NModal, modalOptions)
export const Drawer = /* @__PURE__ */ dialog('Drawer', NDrawer, drawerOptions, true)

export const Toggle = /* @__PURE__ */ register('Toggle', z.object({ label: text, name: text, value: binding(flag.optional()), disabled: flag.optional() }), p => {
  const value = controlled('Toggle', () => p.props.name, () => p.props.value, flag)
  return () => h(NButton, { attrType: 'button', disabled: p.props.disabled, 'aria-pressed': !!value.value,
    onClick: () => { if (!p.props.disabled) value.value = !value.value },
  }, { default: () => p.props.label })
}, 'value')

const overlayAppearance = { animated: flag, arrowPointToCenter: flag, disabled: flag, displayDirective, flip: flag,
  maxWidth: number, minWidth: number, placement, scrollable: flag, showArrow: flag, width: displayWidth }
export const Popover = /* @__PURE__ */ register('Popover', z.object({ label: text, children: nodes,
  options: nativeOptions(NPopover, overlayAppearance).optional() }), p => {
  const panel = inject(panelKey)
  return () => h(NPopover, { ...p.props.options, trigger: 'click', to: panel?.overlay() ?? false }, {
    trigger: () => h(NButton, { attrType: 'button', disabled: p.props.options?.disabled }, { default: () => p.props.label }),
    default: () => p.renderNode(p.props.children),
  })
})

export const Dropdown = /* @__PURE__ */ register('Dropdown', z.object({ label: text, options: choices, action: text,
  appearance: nativeOptions(NDropdown, { ...overlayAppearance, childrenField: text, inverted: flag, keyField: text, labelField: text, size }).optional(),
}), p => {
  const panel = inject(panelKey)
  return () => h(NDropdown, { ...p.props.appearance, options: p.props.options, to: panel?.overlay() ?? false, trigger: 'click',
    onSelect: (selected: string | number) => { if (panel) void panel.run(p.props.action, { key: selected }).catch(panel.error) },
  }, { default: () => h(NButton, { attrType: 'button', disabled: p.props.appearance?.disabled }, { default: () => p.props.label }) })
})

export const Badge = /* @__PURE__ */ surface('Badge', NBadge, nativeOptions(NBadge, { dot: flag, max: nonNegativeInt,
  offset: z.tuple([extent, extent]), processing: flag, show: flag, showZero: flag, type: feedbackTone, value: extent }), ['default', 'value'])
export const Breadcrumb = /* @__PURE__ */ surface('Breadcrumb', NBreadcrumb, nativeOptions(NBreadcrumb, { separator: text }))
export const BreadcrumbItem = /* @__PURE__ */ surface('BreadcrumbItem', NBreadcrumbItem, nativeOptions(NBreadcrumbItem, {
  separator: text, showSeparator: flag,
}), ['default', 'separator'], { clickable: false })
export const ButtonGroup = /* @__PURE__ */ surface('ButtonGroup', NButtonGroup, nativeOptions(NButtonGroup, { size: z.enum(['tiny', 'small', 'medium', 'large']), vertical: flag }))
export const Code = /* @__PURE__ */ surface('Code', NCode, nativeOptions(NCode, { code: text, inline: flag, trim: flag, wordWrap: flag }), [])
export const Empty = /* @__PURE__ */ surface('Empty', NEmpty, nativeOptions(NEmpty, { description: text, showDescription: flag, showIcon: flag,
  size: z.enum(['tiny', 'small', 'medium', 'large', 'huge']) }), ['default', 'extra', 'icon'])
export const Highlight = /* @__PURE__ */ surface('Highlight', NHighlight, nativeOptions(NHighlight, { text, patterns: z.array(text), caseSensitive: flag }), [], { autoEscape: true })
export const Hr = /* @__PURE__ */ surface('Hr', NHr, opts({}), [])
export const InputGroup = /* @__PURE__ */ surface('InputGroup', NInputGroup, opts({}))
export const InputGroupLabel = /* @__PURE__ */ surface('InputGroupLabel', NInputGroupLabel, nativeOptions(NInputGroupLabel, { bordered: flag, size }))

const layoutOptions = { position: z.enum(['static', 'absolute']), embedded: flag, nativeScrollbar: flag, hasSider: flag,
  siderPlacement: z.enum(['left', 'right']) }
const layoutBandOptions = { position: layoutOptions.position, bordered: flag, inverted: flag }
export const Layout = /* @__PURE__ */ surface('Layout', NLayout, nativeOptions(NLayout, layoutOptions))
export const LayoutContent = /* @__PURE__ */ surface('LayoutContent', NLayoutContent, nativeOptions(NLayoutContent, layoutOptions))
export const LayoutFooter = /* @__PURE__ */ surface('LayoutFooter', NLayoutFooter, nativeOptions(NLayoutFooter, layoutBandOptions))
export const LayoutHeader = /* @__PURE__ */ surface('LayoutHeader', NLayoutHeader, nativeOptions(NLayoutHeader, layoutBandOptions))
export const Row = /* @__PURE__ */ surface('Row', NRow, nativeOptions(NRow, { alignItems: text, gutter: z.union([extent, pair]), justifyContent: text }))
const colSpan = z.literal([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24])
export const Col = /* @__PURE__ */ surface('Col', NCol, nativeOptions(NCol, { span: colSpan, offset: colSpan, pull: colSpan, push: colSpan }))

export const Result = /* @__PURE__ */ surface('Result', NResult, nativeOptions(NResult, { description: text, size, title: text,
  status: z.enum(['info', 'warning', 'error', 'success', '404', '403', '500', '418']) }), ['default', 'footer', 'icon'])
export const Skeleton = /* @__PURE__ */ surface('Skeleton', NSkeleton, nativeOptions(NSkeleton, { animated: flag, circle: flag, height: extent,
  repeat: positiveInt.max(100), round: flag, sharp: flag, size, text: flag, width: extent }), [])
export const Spin = /* @__PURE__ */ surface('Spin', NSpin, nativeOptions(NSpin, { delay: nonNegativeInt, description: text, radius: number,
  rotate: flag, scale: number, show: flag, size: z.union([number, size]), strokeWidth: number }), ['default', 'description', 'icon'])
export const Statistic = /* @__PURE__ */ surface('Statistic', NStatistic, nativeOptions(NStatistic, { label: text, tabularNums: flag, value: extent }), ['default', 'label', 'prefix', 'suffix'])
export const Thing = /* @__PURE__ */ surface('Thing', NThing, nativeOptions(NThing, { content: text, contentIndented: flag, description: text,
  title: text, titleExtra: text }), ['action', 'avatar', 'default', 'description', 'footer', 'header', 'header-extra'])
export const Time = /* @__PURE__ */ surface('Time', NTime, nativeOptions(NTime, { format: text, text: flag, time: number,
  type: z.enum(['date', 'datetime']), unix: flag }), [])
export const Timeline = /* @__PURE__ */ surface('Timeline', NTimeline, nativeOptions(NTimeline, { horizontal: flag, iconSize: number,
  itemPlacement: z.enum(['left', 'right']), size: size.exclude(['small']) }))
export const TimelineItem = /* @__PURE__ */ surface('TimelineItem', NTimelineItem, nativeOptions(NTimelineItem, { content: text,
  lineType: z.enum(['default', 'dashed']), time: extent, title: text, type: feedbackTone }), ['default', 'footer', 'header', 'icon'])
export const Table = /* @__PURE__ */ surface('Table', NTable, nativeOptions(NTable, tableAppearance))
export const Thead = /* @__PURE__ */ surface('Thead', NThead, opts({}))
export const Tbody = /* @__PURE__ */ surface('Tbody', NTbody, opts({}))
export const Tr = /* @__PURE__ */ surface('Tr', NTr, opts({}))
export const Th = /* @__PURE__ */ surface('Th', NTh, opts({}))
export const Td = /* @__PURE__ */ surface('Td', NTd, opts({}))

export const AutoComplete = /* @__PURE__ */ field('AutoComplete', NAutoComplete, text, nativeOptions(NAutoComplete, {
  append: flag, blurAfterSelect: flag, bordered: flag, clearAfterSelect: flag, clearable: flag, loading: flag,
  options: z.array(z.union([text, z.strictObject({ label: text.optional(), value: text, disabled: flag.optional() })])),
  placement, showEmpty: flag, status: fieldStatus,
}, fieldProps), 'value', true)
export const DynamicTags = /* @__PURE__ */ field('DynamicTags', NDynamicTags, z.array(text), nativeOptions(NDynamicTags, {
  closable: flag, disabled: flag, max: positiveInt, round: flag, size, type: tone,
}, { 'aria-label': text }))
const choiceOptions = z.array(z.strictObject({ label: text, value: key, disabled: flag.optional() }))
export const RadioGroup = /* @__PURE__ */ field('RadioGroup', NRadioGroup, key.nullable(), nativeOptions(NRadioGroup, {
  disabled: flag, size, options: choiceOptions,
}, { 'aria-label': text }))
export const CheckboxGroup = /* @__PURE__ */ field('CheckboxGroup', NCheckboxGroup, keys.nullable(), nativeOptions(NCheckboxGroup, {
  disabled: flag, min: nonNegativeInt, max: nonNegativeInt, size, options: choiceOptions,
}, { 'aria-label': text }))
export const Transfer = /* @__PURE__ */ field('Transfer', NTransfer, keys.nullable(), nativeOptions(NTransfer, {
  options: choiceOptions, clearText: text, disabled: flag, filterable: flag, selectAllText: text, showSelected: flag,
  size, sourceFilterable: flag, sourceFilterPlaceholder: text, sourceTitle: text, targetFilterable: flag,
  targetFilterPlaceholder: text, targetTitle: text, virtualScroll: flag,
}))

export const CustomHtml = /* @__PURE__ */ register('CustomHtml', z.object({ name: text, data: values.optional(), changeAction: text.optional() }), p => {
  const panel = inject(panelKey)
  return () => {
    const component = panel?.extensions[p.props.name]
    if (!component) throw new Error(`未注册本地模板：${p.props.name}`)
    return h('div', { class: 'oom-custom-html' }, [h(component, {
      data: p.props.data ?? {}, client: panel.client,
      onChange: (data: JsonObject) => {
        const result = values.safeParse(data)
        if (p.props.changeAction && result.success) void panel.run(p.props.changeAction, result.data).catch(panel.error)
      },
    })])
  }
})
