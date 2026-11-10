import { ref } from 'vue'
import { useMessage } from 'naive-ui'
import { api } from '../../shared/bridge'
import type { ImportResult } from '../../shared/generated/bridge'

// 导入操作及对话框状态由 feature 持有。
export function useImportMenu(imported: () => void) {
  const message = useMessage()
  const visible = ref(false)
  const pending = ref(false)
  const makeGroup = ref(true)
  function open() { visible.value = true }
  function close() { visible.value = false }
  function showToast(msg: string) { message.info(msg, { duration: 1600 }) }
  function appendRejected(msg: string, count?: number) { return count ? msg + '，跳过 ' + count + ' 个超限文件' : msg }
  async function importLocal() {
    close()
    if (pending.value) return
    pending.value = true
    try {
      const result = await api('import_memes') as unknown as ImportResult | null
      if (result?.ok) {
        imported()
        showToast(appendRejected((result.imported ?? 0) > 0 ? '导入完成' : '未导入文件', result.rejected ?? undefined))
      } else if (!result?.cancelled) showToast('导入失败')
    } finally { pending.value = false }
  }
  async function importFolder() {
    close()
    if (pending.value) return
    const makeGroupValue = makeGroup.value
    pending.value = true
    try {
      const r = await api('import_folder', makeGroupValue) as unknown as (ImportResult & { collection_name?: string | null }) | null
      if (!r) return
      if (!r.ok) { if (!r.cancelled) showToast(r.error || '导入失败'); return }
      let msg = appendRejected((r.imported ?? 0) > 0 ? '导入完成，共 ' + r.imported + ' 个表情' : '未导入文件', r.rejected ?? undefined)
      if (r.collection_name) msg += '，已加入分组「' + r.collection_name + '」'
      imported()
      showToast(msg)
    } finally { pending.value = false }
  }
  async function importClipboard() {
    close()
    if (pending.value) return
    pending.value = true
    try {
      const result = await api('import_from_clipboard') as unknown as (ImportResult & { id?: number }) | null
      if (!result) { showToast('导入失败'); return }
      if (!result.ok) { showToast(result.error || '导入失败'); return }
      if ((result.id ?? 0) > 0) { imported(); showToast(appendRejected('导入完成', result.rejected ?? undefined)) }
      else showToast(appendRejected('未导入文件', result.rejected ?? undefined))
    } finally { pending.value = false }
  }
  return { visible, pending, makeGroup, open, close, importLocal, importFolder, importClipboard }
}
