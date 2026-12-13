import { NAlert, NButton, NFlex, NProgress } from 'naive-ui'
import { defineComponent, h, ref, type PropType } from 'vue'
import {
  Alert, Card, CustomHtml, DataTable, Modal, PathSelect, Stack, Toggle,
  createPanelLibrary, mountPanel, type FrameClient,
} from '@ohmymeme/plugin-ui-sdk'

export const source = `
$path = null
$checked = []
$details = false
root = Stack([card])
card = Card({title: "导入图片"}, {default: [path, table, preview, details, modal]})
path = PathSelect("directory", $path, "选择图片目录", "pick-path", {}, false, "path")
table = DataTable({columns: [{type: "selection"}, {key: "filename", title: "文件", sorter: "default", template: "filename"}], data: [{id: "sample", filename: "sample.webp"}], rowKey: "id", pagination: {pageSize: 10}}, "checked", $checked)
preview = CustomHtml("importTask", {path: $path, selected: $checked})
details = Toggle("查看导入说明", "details", $details)
modal = Modal("details", $details, [Alert({type: "info", title: "导入后会保留原文件"})], {title: "导入说明"})
`

const library = createPanelLibrary(Stack, Card, PathSelect, DataTable, CustomHtml, Toggle, Modal, Alert)

interface Task {
  task_id: string
  state: string
  progress?: { percent?: number }
}

const taskState: Record<string, string> = { succeeded: '导入完成', failed: '导入失败', cancelled: '导入已取消', running: '正在导入', queued: '等待导入' }
const terminal = new Set(['succeeded', 'completed', 'done', 'failed', 'error', 'cancelled'])

const ImportTask = defineComponent({
  props: {
    client: { type: Object as PropType<FrameClient>, required: true },
    data: { type: Object as PropType<{ path?: string | null; selected?: string[] }>, required: true },
  },
  setup(props) {
    const task = ref<Task>()
    const error = ref('')
    const busy = ref(false)
    async function update(operation: () => Promise<Task>) {
      if (busy.value) return
      error.value = ''
      busy.value = true
      try { task.value = await operation() }
      catch (reason) { error.value = reason instanceof Error ? reason.message : String(reason) }
      finally { busy.value = false }
    }
    return () => {
      const current = task.value
      const running = !!current && !terminal.has(current.state)
      return h('section', { 'aria-label': '导入任务' }, [
        h(NFlex, {}, { default: () => [
          h(NButton, { type: 'primary', disabled: busy.value || running || !props.data.path,
            onClick: () => update(() => props.client.call('import', { path: props.data.path ?? '', selected: props.data.selected ?? [] })),
          }, { default: () => '开始导入' }),
          running && h(NButton, { disabled: busy.value, onClick: () => update(() => props.client.getTask(current.task_id)) }, { default: () => '刷新进度' }),
          running && h(NButton, { disabled: busy.value, onClick: () => update(() => props.client.cancelTask(current.task_id)) }, { default: () => '取消导入' }),
        ] }),
        current && h('p', { role: 'status' }, taskState[current.state] ?? current.state),
        current && typeof current.progress?.percent === 'number' && h(NProgress, { percentage: current.progress.percent, 'aria-label': '导入进度' }),
        error.value && h(NAlert, { type: 'error', role: 'alert' }, { default: () => error.value }),
      ])
    }
  },
})

export function mount(target: HTMLElement, client?: FrameClient) {
  return mountPanel(target, { source, library, client, extensions: {
    importTask: ImportTask,
    filename: defineComponent({ props: { data: Object }, setup: props => () => h('span', String(props.data?.filename ?? '')) }),
  } })
}
