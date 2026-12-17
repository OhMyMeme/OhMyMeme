<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref } from 'vue'
import { NButton, NInput, NModal } from 'naive-ui'
import { X } from '@lucide/vue'
import { api } from '../../shared/bridge'
import type { MemeInfo } from '../../shared/generated/bridge'
import { trapTabFocus } from '../../../shared/focus'

const emit = defineEmits<{ saved: [] }>()
const visible = ref(false)
const saving = ref(false)
const error = ref('')
const info = ref<MemeInfo | null>(null)
const previewFailed = ref(false)
const previewRoute = ref('original')
const allTags = ref<string[]>([])
const query = ref('')
const box = ref<HTMLElement | null>(null)
const nameInput = ref<InstanceType<typeof NInput> | null>(null)
let generation = 0
let currentId = 0

const suggestions = computed(() => {
  const key = query.value.trim().toLowerCase()
  const used = new Set(info.value?.tags)
  return allTags.value.filter(tag => !used.has(tag) && tag.toLowerCase().includes(key))
})

// 文件大小使用二进制单位，缺少测量值时不推断。
function fileSize(bytes: number) {
  if (bytes <= 0) return '未知大小'
  if (bytes < 1024) return `${bytes} B`
  return bytes < 1048576 ? `${(bytes / 1024).toFixed(1)} KiB` : `${(bytes / 1048576).toFixed(2)} MiB`
}

// 只允许本次打开的详情和标签建议回填，关闭后丢弃迟到响应。
async function open(id: number) {
  if (saving.value) return
  const token = ++generation
  currentId = id
  info.value = null
  previewFailed.value = false
  previewRoute.value = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'thumb' : 'original'
  query.value = error.value = ''
  allTags.value = []
  visible.value = true
  void api('get_tags').then(tags => {
    if (token === generation && tags) allTags.value = [...tags]
  }).catch(() => {})
  const result = await api('get_meme_info', id).catch(() => null)
  if (token !== generation) return
  if (!result || result.id !== id) {
    error.value = '无法读取图片信息，请重试或检查图片是否还在图库中。'
    return
  }
  info.value = { ...result, tags: [...result.tags] }
  await nextTick()
  if (token === generation) nameInput.value?.focus()
}

// 取消只丢弃弹窗草稿，写入期间防止重复提交或关闭。
function close() {
  if (saving.value) return
  generation++
  visible.value = false
}
onBeforeUnmount(() => { generation++ })

// 标签搜索词只在明确添加后进入草稿。
function addTag(value: string) {
  const tag = value.trim()
  const tags = info.value?.tags
  if (!tags || !tag || saving.value) return
  if (!tags.some(item => item.toLowerCase() === tag.toLowerCase())) tags.push(tag)
  query.value = ''
}

// 保存失败保留全部输入，允许原地重试。
async function save() {
  const draft = info.value
  if (!draft?.name.trim() || saving.value) return
  if ([...draft.name.trim()].some(char => char.charCodeAt(0) < 32)) {
    error.value = '请移除展示名称中的制表符或其他控制字符。'
    nameInput.value?.focus()
    return
  }
  const token = generation
  saving.value = true
  error.value = ''
  const ok = await api('save_meme_info', draft.id, draft.file_hash, draft.name.trim(), draft.description, [...draft.tags]).catch(() => false)
  if (token !== generation) return
  saving.value = false
  if (!ok) {
    error.value = '未能确认保存，请重试。若图片已更换，请重新打开图片信息。'
    return
  }
  close()
  emit('saved')
}

// 中文输入法确认候选词时不触发添加或保存。
function onKeydown(event: KeyboardEvent) {
  if (event.isComposing || event.keyCode === 229) return
  trapTabFocus(box.value, event)
  if (event.key === 'Escape') {
    event.stopPropagation()
    close()
  } else if (event.key === 'Enter' && event.ctrlKey) {
    event.preventDefault()
    void save()
  } else if (event.key === 'Enter' && event.target instanceof HTMLInputElement && event.target.id === 'image-tag') {
    event.preventDefault()
    addTag(query.value)
  }
}

defineExpose({ open })
</script>

<template>
  <NModal :show="visible" :mask-closable="false" :close-on-esc="false" transform-origin="center">
    <section ref="box" class="image-info" role="dialog" aria-modal="true" aria-labelledby="image-info-title" @keydown="onKeydown">
      <header>
        <h2 id="image-info-title">图片信息</h2>
        <NButton quaternary size="small" aria-label="关闭图片信息" :disabled="saving" @click="close"><X :size="16" /></NButton>
      </header>
      <div v-if="info" class="details">
        <div class="original">
          <div class="preview">
            <span v-if="previewFailed">无法预览原图</span>
            <img v-else :src="`/api/${previewRoute}/${info.id}/${encodeURIComponent(info.filename)}`" :alt="info.name" draggable="false" @error="previewFailed = true" />
          </div>
          <p class="specs">{{ info.mime_type.replace(/^image\//, '').toUpperCase() || '未知格式' }} · {{ info.width > 0 && info.height > 0 ? `${info.width} × ${info.height}` : '未知尺寸' }} · {{ fileSize(info.file_size) }}</p>
          <dl>
            <dt>文件名</dt><dd>{{ info.filename }}</dd>
            <dt>所属分组</dt>
            <dd v-if="!info.groups.length">未分类</dd>
            <dd v-for="path in info.groups" :key="path">{{ path }}</dd>
          </dl>
        </div>
        <div class="fields">
          <label for="image-name">展示名称</label>
          <NInput ref="nameInput" v-model:value="info.name" :input-props="{ id: 'image-name', autocomplete: 'off' }" placeholder="输入展示名称" :disabled="saving" />
          <label for="image-description">图片描述</label>
          <NInput v-model:value="info.description" type="textarea" :input-props="{ id: 'image-description' }" :rows="3" placeholder="描述画面、配文或适合发送的场景" :disabled="saving" />
          <label for="image-tag">标签</label>
          <div v-if="info.tags.length" class="tags selected">
            <button v-for="(tag, index) in info.tags" :key="tag" type="button" :aria-label="`移除标签 ${tag}`" :disabled="saving" @click="info.tags.splice(index, 1)">{{ tag }}<X :size="12" aria-hidden="true" /></button>
          </div>
          <div class="tag-entry">
            <NInput v-model:value="query" :input-props="{ id: 'image-tag', autocomplete: 'off' }" placeholder="搜索或输入标签，回车添加" :disabled="saving" />
            <NButton :disabled="saving || !query.trim()" @click="addTag(query)">添加</NButton>
          </div>
          <div v-if="suggestions.length" class="tags suggestions">
            <button v-for="tag in suggestions" :key="tag" type="button" :disabled="saving" @click="addTag(tag)">{{ tag }}</button>
          </div>
        </div>
      </div>
      <p v-else-if="!error" class="status" role="status">正在读取图片信息…</p>
      <p v-if="error" class="status error" role="alert">{{ error }}</p>
      <footer>
        <NButton :disabled="saving" @click="close">取消</NButton>
        <NButton v-if="!info && error" type="primary" @click="open(currentId)">重试</NButton>
        <NButton v-else type="primary" class="save-info" :disabled="!info?.name.trim() || saving" :loading="saving" title="Ctrl + Enter" @click="save">保存</NButton>
      </footer>
    </section>
  </NModal>
</template>

<style scoped>
.image-info {
  width: min(650px, calc(100vw - 24px));
  max-height: calc(100vh - 24px);
  overflow: auto;
  overscroll-behavior: contain;
  color: var(--gray-12);
  background: var(--gray-2);
  border: 1px solid var(--gray-6);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-lg);
  font-size: 13px;
  line-height: 1.5;
}
header, footer, .tag-entry, .tags, .tags button { display: flex; align-items: center; gap: 8px; }
header, footer { padding: 12px 20px; }
header { justify-content: space-between; border-bottom: 1px solid var(--gray-6); }
h2 { font-size: 16px; font-weight: 600; }
footer { justify-content: flex-end; border-top: 1px solid var(--gray-6); flex-wrap: wrap; }
.details { display: grid; grid-template-columns: 38% minmax(0, 1fr); gap: 22px; padding: 20px; }
.original, .fields, .tag-entry :deep(.n-input) { min-width: 0; }
.original { overflow-wrap: anywhere; user-select: text; }
.preview { display: grid; place-items: center; height: 192px; background: var(--gray-1); border-radius: var(--radius-sm); }
.preview img { width: 100%; height: 192px; object-fit: contain; min-width: 0; }
.specs, dt, .status, .preview { color: var(--gray-11); }
.specs { margin-top: 8px; font-size: 12px; font-variant-numeric: tabular-nums; }
dt { margin: 12px 0 2px; font-size: 12px; }
.fields { display: flex; flex-direction: column; gap: 6px; }
label { font-weight: 500; }
label:not(:first-child) { margin-top: 8px; }
.tags { flex-wrap: wrap; gap: 5px; }
.suggestions { max-height: 86px; overflow: auto; padding: 3px; }
.tags button {
  max-width: 100%; min-height: 25px; padding: 3px 8px; gap: 4px; cursor: pointer;
  border: 0; border-radius: var(--radius-sm); font: inherit; font-size: 12px;
  background: var(--gray-4); color: var(--gray-12); overflow-wrap: anywhere;
}
.selected button { background: var(--blue-4); color: var(--blue-12); }
.tags button:hover:enabled { background: var(--gray-6); }
.selected button:hover:enabled { background: var(--blue-6); }
.tags svg { flex: none; }
.status { padding: 16px 20px; }
.error { color: var(--red-11); }
@media (max-width: 560px) {
  .details { grid-template-columns: minmax(0, 1fr); gap: 14px; padding: 14px; }
  .preview, .preview img { height: 120px; }
  header, footer { padding: 10px 14px; }
}
</style>
