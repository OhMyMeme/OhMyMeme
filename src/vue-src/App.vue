<script setup lang="ts">
import { ref, onMounted, onUnmounted, computed, watch, nextTick } from 'vue'
import { useMemes } from './composables/useMemes'
import { useDragSort } from './composables/useDragSort'
import { useContextMenu, type MenuItem } from './composables/useContextMenu'
import { useCollectionBuilder, flattenCollections, type CollectionOption } from './composables/useCollectionBuilder'
import ContextMenu from './components/ContextMenu.vue'
import CollectionBuilder from './components/CollectionBuilder.vue'
import CollectionTreeNode from './components/CollectionTreeNode.vue'
import ConfirmDialog from './components/ConfirmDialog.vue'
import ImportMenu from './components/ImportMenu.vue'
import ImportProgressOverlay from './components/ImportProgressOverlay.vue'
import InputDialog from './components/InputDialog.vue'
import Pager from './components/Pager.vue'
import SimilarImportDialog from './components/SimilarImportDialog.vue'
import SetupGuide from './components/SetupGuide.vue'
import SyncOverlay from './components/SyncOverlay.vue'
import SyncStatusBadge from './components/SyncStatusBadge.vue'
import TagEditor from './components/TagEditor.vue'
import UpdateDialog from './components/UpdateDialog.vue'
import UserAgreement from './components/UserAgreement.vue'
import { api, applyTheme } from './utils/api'
import type { Meme } from './types'

const { state, setMemes, search, goToPage, setSearch, setSortMode, toggleTag, setActiveCollection, refreshTags, refreshCollections, copyMeme, reorderMemes, canReorder, startNativeDrag, selectAllVisible, clearSelection, loadInitData, MEME_PAGE } = useMemes()
const ctx = useContextMenu()
const cb = useCollectionBuilder()
const tagEditor = ref<InstanceType<typeof TagEditor> | null>(null)
const updateDialog = ref<InstanceType<typeof UpdateDialog> | null>(null)
const inputDialog = ref<InstanceType<typeof InputDialog> | null>(null)
const confirmDialog = ref<InstanceType<typeof ConfirmDialog> | null>(null)
const similarImportDialog = ref<InstanceType<typeof SimilarImportDialog> | null>(null)
const setupGuide = ref<InstanceType<typeof SetupGuide> | null>(null)
const userAgreement = ref<InstanceType<typeof UserAgreement> | null>(null)

function showSetupGuide() {
  setupGuide.value?.show()
}

// 统一确认对话框（替代原生 confirm，风格与重构主题一致）
async function confirmAsk(title: string, message: string): Promise<boolean> {
  return !!(await confirmDialog.value?.open(title, message))
}

// 检查更新并弹窗：首次 force 发起后台检查；pending 时以非 force 轮询取结果
async function checkUpdateAndPrompt() {
  const upd = await window.pywebview?.api?.check_update(false, true)
  if (upd && upd.pending) {
    setTimeout(checkUpdateResult, 2000)
  } else {
    maybeShowUpdate(upd)
  }
}

// 轮询最近一次后台检查结果（非 force，避免重复触发新检查造成永久 pending）
async function checkUpdateResult() {
  const upd = await window.pywebview?.api?.check_update(false, false)
  if (upd && upd.pending) {
    setTimeout(checkUpdateResult, 2000)
  } else {
    maybeShowUpdate(upd)
  }
}

function maybeShowUpdate(upd) {
  try {
    if (upd && upd.has_update) {
      updateDialog.value?.show(upd.current, upd.latest, upd.download_url, upd.notes, upd.store_url)
    }
  } catch (_) {}
}

// 排序按钮：左块 manifest 正/反向切换，右块名称 A-Z/Z-A 切换
function onManifestSort() {
  if (state.sortMode === 'manifest') setSortMode('manifest_desc')
  else setSortMode('manifest')
}
function onNameSort() {
  if (state.sortMode === 'name_asc') setSortMode('name_desc')
  else setSortMode('name_asc')
}

const sortEnabled = ref(false)
const selectMode = ref(false)
const drag = useDragSort(
  () => state.memes,
  setMemes,
  canReorder,
  () => sortEnabled.value,
  reorderMemes,
  () => { showToast('排序保存失败'); search() },
  onDropToFolder,
)

const sidebarCollapsed = ref(false)
const dragOver = ref(false)
let dragCounter = 0
let nativeDragActive = false
let dragGeneration = 0
let dragState: { sx: number; sy: number; px: number; py: number; raf: number | null } | null = null
let updateInterval: ReturnType<typeof setInterval> | null = null

// 启动动画：仅页面首次加载（启动）时播放一次，快捷键呼出不重载页面故不重复播放
const startupAnim = ref(true)
const startupVideoReady = ref(false)
let startupAnimTimer: ReturnType<typeof setTimeout> | null = null
function dismissStartupAnim() {
  startupAnim.value = false
  document.body.style.background = 'var(--bg)'
  applyTheme(document.documentElement.dataset.theme)
  if (startupAnimTimer) { clearTimeout(startupAnimTimer); startupAnimTimer = null }
}

// 启动媒体可为视频或图片/动图（插件指定 media_type 或按扩展名判定）；图片只展示一次
const startupIsImage = computed(() => {
  if (state.startupMediaType === 'image') return true
  if (state.startupMediaType === 'video') return false
  return /\.(png|jpe?g|gif|webp|bmp|avif)(\?|#|$)/i.test(state.startupVideoSrc)
})
function onStartupImgLoad() {
  if (startupAnimTimer) { clearTimeout(startupAnimTimer); startupAnimTimer = null }
  const dur = Math.min(state.startupMediaDurationMs > 0 ? state.startupMediaDurationMs : 3000, 15000)
  startupAnimTimer = setTimeout(dismissStartupAnim, dur)
}

// ─── 窗口边框拖拽调整大小（window_resize_enabled 开启时）───
const WIN_RESIZE_DIRS: [string, string][] = [
  ['n', 'n-resize'], ['s', 's-resize'], ['w', 'w-resize'], ['e', 'e-resize'],
  ['nw', 'nw-resize'], ['ne', 'ne-resize'], ['sw', 'sw-resize'], ['se', 'se-resize'],
]
let winResizeState: {
  dir: string; sx: number; sy: number; w: number; h: number
  tw: number; th: number; raf: number | null; moved: boolean
} | null = null
function syncWinResizeHandles() {
  let layer = document.getElementById('win-resize-layer')
  if (!state.windowResizeEnabled) {
    if (layer) layer.remove()
    return
  }
  if (layer) return
  layer = document.createElement('div')
  layer.id = 'win-resize-layer'
  layer.setAttribute('aria-hidden', 'true')
  WIN_RESIZE_DIRS.forEach(([dir, cursor]) => {
    const h = document.createElement('div')
    h.className = 'win-resize-handle dir-' + dir
    h.style.cursor = cursor
    h.addEventListener('pointerdown', (e) => {
      if (e.button !== 0) return
      winResizeState = {
        dir, sx: e.screenX, sy: e.screenY,
        w: window.innerWidth, h: window.innerHeight,
        tw: 0, th: 0, raf: null, moved: false,
      }
      h.setPointerCapture(e.pointerId)
      e.preventDefault()
      e.stopPropagation()
    })
    h.addEventListener('pointermove', (e) => {
      const st = winResizeState
      if (!st) return
      const dx = e.screenX - st.sx, dy = e.screenY - st.sy
      if (!st.moved && Math.abs(dx) < 2 && Math.abs(dy) < 2) return
      st.moved = true
      let tw = st.w, th = st.h
      if (st.dir.indexOf('e') !== -1) tw = st.w + dx
      if (st.dir.indexOf('w') !== -1) tw = st.w - dx
      if (st.dir.indexOf('s') !== -1) th = st.h + dy
      if (st.dir.indexOf('n') !== -1) th = st.h - dy
      st.tw = tw
      st.th = th
      if (st.raf) return
      st.raf = requestAnimationFrame(() => {
        if (!winResizeState) return
        winResizeState.raf = null
        window.pywebview?.api?.resize_window?.(winResizeState.tw, winResizeState.th)
      })
    })
    const finish = () => {
      const st = winResizeState
      if (!st) return
      if (st.raf) cancelAnimationFrame(st.raf)
      if (st.moved && st.tw) window.pywebview?.api?.resize_window?.(st.tw, st.th)
      winResizeState = null
    }
    h.addEventListener('pointerup', finish)
    h.addEventListener('pointercancel', finish)
    layer.appendChild(h)
  })
  document.body.appendChild(layer)
}

// 顶栏按钮：核心键默认顺序，插件可经约束覆盖顺序/隐藏（close 不可隐藏）
const CORE_BTN_ORDER: Record<string, number> = {
  sort: 10, select: 20, sync: 25, upload: 30, download: 40, import: 50, refresh: 60, settings: 70, close: 1000,
}
function coreBtnHidden(key: string): boolean {
  return state.pluginButtonConstraints.hide.includes(key)
}
function coreBtnOrder(key: string): number {
  const custom = state.pluginButtonConstraints.order[key]
  return typeof custom === 'number' ? custom : (CORE_BTN_ORDER[key] ?? 100)
}
function pluginBtnOrder(b: { order?: number }): number {
  return typeof b.order === 'number' ? b.order : 100
}
async function onPluginButtonClick(b: { plugin_id: string; key: string; label: string }) {
  try {
    const r = await window.pywebview?.api?.plugin_button_click?.(b.plugin_id, b.key)
    if (r && r.ok === false) showToast(r.error || `插件按钮「${b.label}」执行失败`)
  } catch { /* 桥接失败静默 */ }
}

// 插件脚本约定：await window.ommPluginsReady 表示 Vue 应用与初始化数据已就绪
;(window as any).ommPluginsReady = new Promise<void>(resolve => {
  ;(window as any).__ommPluginsReadyResolve = resolve
})
onMounted(() => {
  // 兜底：视频加载失败或未触发 ended 时最多 6s 后移除遮罩，避免卡死界面
  startupAnimTimer = setTimeout(dismissStartupAnim, 6000)
  // 后端 evaluate_js 刷新入口（设置保存/同步后由 webui.py 调用）
  let settingsRefreshGen = 0
  window.refreshMemes = (settings?: any) => {
    const gen = ++settingsRefreshGen
    // 丢弃较早的设置响应，保存推送直接应用以免再等待桥接。
    const applySettings = (s: any) => {
      if (s && gen === settingsRefreshGen) {
        applyTheme(s.theme)
        if (s.reset_gen > state.zoomResetGen) resetGridZoom(s.grid_zoom, s.reset_gen)
        state.hoverZoom = s.hover_zoom !== false
        state.windowResizeEnabled = s.window_resize_enabled === true
        syncWinResizeHandles()
      }
    }
    if (settings) applySettings(settings)
    else window.pywebview?.api?.get_settings?.().then(applySettings).catch(console.error)
    search()
    syncBadge.value?.refresh()
  }
  window.refreshTags = refreshTags
  window.refreshCollections = refreshCollections
  // 设置页「设置向导」按钮入口（SettingsApi.open_guide 调用）
  window.showGuide = showSetupGuide
  // 云端直接使用：后端预取缩略图/入库后通知，刷新网格+标签+分组
  window.onCloudReady = () => { imgRetries.clear(); thumbRev.value++; search(); refreshTags(); refreshCollections(); syncBadge.value?.refresh() }
  // 插件设置保存后由后端推送：刷新插件 CSS link（改 URL 防缓存）+ 通知插件脚本
  window.ommPluginRefresh = (pid?: string) => {
    document.querySelectorAll<HTMLLinkElement>('link[href*="/plugins/"]').forEach(link => {
      try {
        const url = new URL(link.getAttribute('href') || '', location.href)
        url.searchParams.set('t', String(Date.now()))
        link.href = url.pathname + url.search
      } catch { /* 忽略非法 href */ }
    })
    window.dispatchEvent(new CustomEvent('omm-plugin-refresh', { detail: { plugin_id: pid } }))
  }
})
// 网格列数由 CSS repeat(auto-fill, minmax(var(--grid-size), 1fr)) 随容器宽度自适应

// 当前分组（正 ID）下的子分组列表，用于网格顶部显示文件夹卡片
const folderCards = computed(() => {
  if (!state.activeCollection || state.activeCollection < 0) return []
  const find = (items: any[]): any[] => {
    for (const c of items) {
      if (c.id === state.activeCollection) return c.children || []
      if (c.children && c.children.length) {
        const r = find(c.children)
        if (r.length) return r
      }
    }
    return []
  }
  return find(state.collections)
})

// 左侧栏可见分组：过滤掉用户隐藏的节点（右侧主页面子分组文件夹卡不受影响）
const visibleCollections = computed(() => {
  const filter = (items: any[]): any[] => {
    const out: any[] = []
    for (const c of items) {
      if (state.hiddenCollections.has(c.id)) {
        if (c.children && c.children.length) out.push(...filter(c.children))
        continue
      }
      const node: any = { ...c }
      if (c.children && c.children.length) node.children = filter(c.children)
      else delete node.children
      out.push(node)
    }
    return out
  }
  return filter(state.collections)
})

// 面包屑：当前分组从「全部」到自身的祖先链
const breadcrumb = computed(() => {
  if (!state.activeCollection) return []
  const walk = (items: any[], target: number, trail: any[]): any[] | null => {
    for (const c of items) {
      if (c.id === target) return [...trail, c]
      if (c.children && c.children.length) {
        const r = walk(c.children, target, [...trail, c])
        if (r) return r
      }
    }
    return null
  }
  const path = walk(state.collections, state.activeCollection, [])
  if (path) return [{ id: null, name: '全部' }, ...path]
  const sys = state.collections.find(c => c.id === state.activeCollection)
  return sys ? [{ id: null, name: '全部' }, sys] : []
})

// 图标条祖先高亮：当前分组所属的顶层分组 id（用于折叠时高亮）
const activeTopLevel = computed(() => {
  if (!state.activeCollection || state.activeCollection < 0) return state.activeCollection
  const findTop = (items: any[], target: number, inherited: number | null): number | null => {
    for (const c of items) {
      const thisTop = inherited ?? c.id
      if (c.id === target) return thisTop
      if (c.children && c.children.length) {
        const r = findTop(c.children, target, thisTop)
        if (r != null) return r
      }
    }
    return null
  }
  const r = findTop(state.collections, state.activeCollection, null)
  return r != null ? r : state.activeCollection
})

function onBreadcrumbClick(id: number | null) {
  setActiveCollection(id)
}

function onFolderCardClick(childId: number) {
  setActiveCollection(childId)
}

function onFolderCardContext(e: MouseEvent, childId: number, childName: string) {
  e.preventDefault()
  e.stopPropagation()
  const hidden = state.hiddenCollections.has(childId)
  ctx.show([
    { action: 'export-collection', label: '导出' },
    { action: 'hide-collection', label: hidden ? '显示' : '隐藏' },
    { action: 'delete-folder', label: '删除小分组', danger: true },
  ], { folderId: childId, folderName: childName, isFolder: true }, e.clientX, e.clientY)
}

// #96 拖拽表情落入文件夹（左侧栏分组 / 右侧子分组卡片）
async function onDropToFolder(memeId: number, folderId: number) {
  // 拖到当前分组自身等于没移动，忽略
  if (folderId === state.activeCollection) return
  const fromId = state.activeCollection > 0 ? state.activeCollection : 0
  const r: any = await window.pywebview?.api?.move_meme_to_folder(memeId, folderId, fromId)
  if (r?.ok) {
    showToast('已移入分组')
    await refreshCollections()
    search()
  } else if (r?.error) {
    showToast(r.error)
  }
}

async function handleCopy(meme: Meme, e?: Event) {
  // 云卡点击不冒泡给 drag-select（防止多选模式把云行计入 selectedIds）
  if (meme.cloud) e?.stopPropagation()
  if (ignoreClick) { ignoreClick = false; return }
  // 整理/多选模式：不复制（勾选由 drag-select 处理）
  if (sortEnabled.value || selectMode.value) return
  if (meme.cloud) { await cloudDownload(meme); return }
  const ok = await copyMeme(meme.id)
  if (ok) showToast(`${meme.name} 已复制`)
  else showToast('复制失败')
}

// 云端直接使用：下载中防连点（按文件名）
const cloudBusy = ref<Record<string, boolean>>({})
// 下载成功后的遮罩自上而下退场动画（动画结束才刷新列表）
const cloudWipe = ref<Record<string, boolean>>({})
// 云端缩略图预取完成后递增，触发云端行 img 重载（补回 404 失败的图片）
const thumbRev = ref(0)

const CLOUD_ERR_TEXT: Record<string, string> = {
  busy: '正在下载中',
  not_found: '云端条目不存在',
  download_failed: '下载失败',
  sha_mismatch: '文件校验失败',
  too_large: '文件超出限制',
  invalid_image: '无效图片',
  disabled: '云端直接使用未开启',
  no_sync: '未配置云端同步',
}

// 云端直接使用：点击云卡 → 下载校验入库 → 遮罩退场动画 → 自动复制 → 刷新三件套
async function cloudDownload(meme: Meme) {
  const fname = meme.filename
  if (cloudBusy.value[fname]) return
  cloudBusy.value[fname] = true
  try {
    const r = await window.pywebview?.api?.cloud_download(fname)
    if (r && r.ok) {
      showToast(r.status === 'copied' ? `${meme.name} 已复制` : `${meme.name} 已下载`)
      await refreshTags()
      await refreshCollections()
      cloudWipe.value[fname] = true
      await new Promise(res => setTimeout(res, 480))
      delete cloudWipe.value[fname]
      search()
    } else {
      showToast(CLOUD_ERR_TEXT[r?.status] || '下载失败')
    }
  } catch (_) {
    showToast('下载失败')
  } finally {
    delete cloudBusy.value[fname]
  }
}

// 缩略图加载失败重试计数（按基础 URL，成功/onCloudReady 后清零）
const imgRetries = new Map<string, number>()

// 缩略图加载失败（预取未完成/突发连接被拒等）：隐藏破图标并带 cache-buster 有界重试
function onImgError(e: Event) {
  const img = e.target as HTMLImageElement
  const base = img.src.replace(/([?&])r=\d+/, '')
  img.classList.add('img-error')
  const n = (imgRetries.get(base) || 0) + 1
  if (n > 2) return
  imgRetries.set(base, n)
  setTimeout(() => { img.src = `${base}${base.includes('?') ? '&' : '?'}r=${Date.now()}` }, 300 * n)
}

function onImgLoad(e: Event) {
  const img = e.target as HTMLImageElement
  img.classList.remove('img-error')
  imgRetries.delete(img.src.replace(/([?&])r=\d+/, ''))
}

function showToast(msg: string) {
  const el = document.getElementById('toast')
  if (!el) return
  el.textContent = msg
  el.classList.add('show')
  setTimeout(() => el.classList.remove('show'), 1600)
}

// 超限图片导入：弹窗让用户选择「保留」或「取消导入」，再回传后端决策
async function handleOverlimitImport(token: string) {
  const keep = await confirmDialog.value?.open(
    '图片超出导入限制',
    '该图片的大小或分辨率超出限制，是否仍要保留并导入？',
    { confirmText: '保留', cancelText: '取消导入', variant: 'primary', focusConfirm: true }
  )
  const rr = await window.pywebview?.api?.resolve_overlimit_import(token, keep ? 'keep' : 'cancel')
  if (rr?.ok && rr.imported) { showToast('导入成功'); search(); refreshCollections(); return }
  if (rr?.duplicate) { jumpToMeme(rr.existing_id); return }
  if (rr?.ok) return  // 取消导入：静默
  showToast(rr?.error || '处理失败')
}

// 文件夹层级超过两级：弹窗提醒后带 confirmed=true 重试同一文件夹
async function onImportConfirmDeep(payload: { makeGroup: boolean; folder: string; total: number; deep_count: number }) {
  const go = await confirmDialog.value?.open(
    '文件夹层级超过两级',
    `所选文件夹包含超过两级的子文件夹，目前仅支持两级分类，其中 ${payload.deep_count} 张位于更深层级的图片将并入所属的上级子分组，是否继续导入？`,
    { confirmText: '继续导入', cancelText: '取消', variant: 'primary', focusConfirm: true }
  )
  if (!go) return
  const r = await window.pywebview?.api?.import_folder(payload.makeGroup, true, payload.folder)
  if (!r) return
  if (r.ok && r.async) { importProgress.value?.start(); return }  // 后台导入，覆盖层轮询
  if (r.ok) { onImportDone(); return }
  if (r.cancelled) return
  showToast(r.error || '导入失败')
}

// 卡片悬停快速收藏（右键菜单外的一键入口）
async function quickFavorite(meme: Meme) {
  if (meme.cloud) return
  if (sortEnabled.value || selectMode.value) return
  const ok = await window.pywebview?.api?.toggle_favorite(meme.id)
  if (ok === null || ok === undefined) return
  meme.favorited = ok
  await refreshCollections()
  if (!ok && state.activeCollection === -2) {
    const fav = state.collections.find((c: any) => c.id === -2)
    if (!fav || fav.count === 0) setActiveCollection(-4)
  }
  showToast(ok ? '已收藏' : '已取消收藏')
}

function onSearchInput(e: Event) {
  const q = (e.target as HTMLInputElement).value
  setSearch(q)
  debounceSearch()
}

function clearSearch() {
  setSearch('')
  search()
}

// 清空搜索/标签/分组筛选与当前选择（返回主页与定位跳转共用）
function resetListFilters() {
  setSearch('')
  state.activeTags.clear()
  state.activeCollection = null
  clearSelection()
}

// 点击标题栏 logo 返回主页：清空搜索/标签/分组筛选
function goHome() {
  resetListFilters()
  search()
}

// 相似图决策回执：导入并定位新图，或定位保留的旧图
async function resolveSimilar(token: string, candidates: any[]) {
  const action = await similarImportDialog.value?.open(candidates || [])
  if (!action) return
  const rr = await window.pywebview?.api?.resolve_similar_import(token, action)
  if (rr?.ok && rr.imported) {
    showToast('导入成功'); search(); refreshCollections()
    if (rr.id) jumpToMeme(rr.id, '导入成功')
  } else if (rr?.ok) {
    if (action === 'keep_old') jumpToMeme(rr.existing_id || candidates?.[0]?.id)
    else showToast('已跳过该图片')
  } else {
    showToast(rr?.error || '处理失败')
  }
}

// 定位到指定表情：清空筛选 → 跳到所在页 → 滚动并高亮该卡片
let locateGen = 0
async function jumpToMeme(id?: number | null, note = '已存在相同表情包') {
  const mid = Number(id) || 0
  if (mid <= 0) return
  const gen = ++locateGen
  let pos: any = null
  try { pos = await window.pywebview?.api?.locate_meme(mid, MEME_PAGE) } catch (_) {}
  if (gen !== locateGen) return
  if (!pos || !pos.ok) { showToast(note); return }
  clearTimeout(searchTimer)
  resetListFilters()
  if (sortEnabled.value) { sortEnabled.value = false; drag.disable() }
  if (selectMode.value) { selectMode.value = false }
  await search()
  if (gen !== locateGen) return
  if (pos.page > 1) await goToPage(pos.page)
  if (gen !== locateGen) return
  await nextTick()
  await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))
  const card = document.querySelector<HTMLElement>(`.meme-card[data-meme-id="${mid}"]`)
  if (!card) { showToast(note); return }
  card.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'smooth' })
  card.classList.remove('meme-locate')
  void card.offsetWidth
  card.classList.add('meme-locate')
  setTimeout(() => card.classList.remove('meme-locate'), 1800)
  showToast(`${note}，已定位到第 ${pos.page} 页`)
}

let searchTimer: ReturnType<typeof setTimeout>
function debounceSearch() {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(() => search(), 300)
}

async function openSettings() {
  try {
    const ok = await window.pywebview?.api?.open_settings()
    if (!ok) showToast('无法打开设置窗口')
  } catch (_) {
    showToast('无法打开设置窗口')
  }
}
function toggleSidebar() { sidebarCollapsed.value = !sidebarCollapsed.value }

function toggleSort() {
  sortEnabled.value = !sortEnabled.value
  if (sortEnabled.value) { selectMode.value = false; drag.enable() }
  else drag.disable()
  if (!sortEnabled.value) clearSelection()
}

function toggleSelect() {
  selectMode.value = !selectMode.value
  if (selectMode.value) { sortEnabled.value = false; drag.disable() }
  else clearSelection()
}

const importMenu = ref<InstanceType<typeof ImportMenu> | null>(null)

function showImportMenu() {
  importMenu.value?.open()
}

function onImportDone() {
  search()
  refreshTags()
  refreshCollections()
}

const importProgress = ref<InstanceType<typeof ImportProgressOverlay> | null>(null)

function onImporting() {
  importProgress.value?.start()
}

const syncOverlay = ref<InstanceType<typeof SyncOverlay> | null>(null)
const syncBadge = ref<InstanceType<typeof SyncStatusBadge> | null>(null)

function syncUpload() {
  syncOverlay.value?.start('sync_push', '上传中', 'show_upload_progress', 'show_upload_done')
}

function syncDownload() {
  syncOverlay.value?.start('sync_pull', '下载中', 'show_download_progress', 'show_download_done')
}

function onSyncDone() {
  search()
  refreshTags()
  refreshCollections()
  syncBadge.value?.refresh()
}

async function rescanCache() {
  showToast('缓存刷新中...')
  search()
  refreshCollections()
  // 同步触发云端清单刷新与缩略图预取（开关关闭/刷新中由后端去重）
  try { await window.pywebview?.api?.cloud_refresh() } catch (_) {}
}

function hideWindow() {
  try { window.pywebview?.api?.hide_window() } catch (_) {}
}

async function onTitlebarMouseDown(e: MouseEvent) {
  if (e.button !== 0) return
  if ((e.target as HTMLElement).closest('.title-btn') || (e.target as HTMLElement).closest('.icon-btn') || (e.target as HTMLElement).closest('.sidebar-toggle') || (e.target as HTMLElement).closest('.logo') || (e.target as HTMLElement).closest('.sync-pop')) return
  try {
    const gen = dragGeneration
    const nativeDrag = await window.pywebview?.api?.start_window_drag(e.button + 1, e.screenX, e.screenY)
    if (nativeDrag) return
    // await 期间可能已松开鼠标（onWindowMouseUp 已递增 generation）：此时不再启动拖动
    if (gen !== dragGeneration) return
  } catch (_) {}
  dragState = { sx: e.screenX, sy: e.screenY, px: 0, py: 0, raf: null }
  e.preventDefault()
}

function onWindowMouseMove(e: MouseEvent) {
  if (!dragState) return
  // 记录相对拖动起点的总偏移（屏幕坐标，自愈无累积滞后）
  dragState.px = e.screenX - dragState.sx
  dragState.py = e.screenY - dragState.sy
  // rAF 合并每帧最新位置，避免高回报率鼠标消息风暴堵塞桥接
  if (dragState.raf) return
  dragState.raf = requestAnimationFrame(() => {
    if (!dragState) return
    dragState.raf = null
    const dx = dragState.px
    const dy = dragState.py
    if (dx !== 0 || dy !== 0) {
      try { window.pywebview?.api?.move_window(dx, dy) } catch (_) {}
    }
  })
}

function onWindowMouseUp() {
  if (dragState?.raf) cancelAnimationFrame(dragState.raf)
  try { window.pywebview?.api?.stop_window_drag() } catch (_) {}
  dragState = null
  dragGeneration++  // 使未完成的 mousedown await 失效，防止松手后仍启动拖动
}

function onMemeRightClick(e: MouseEvent, meme: Meme) {
  e.preventDefault()
  e.stopPropagation()
  clearHoverPreview()
  // 云行无本地 id：不弹操作菜单
  if (meme.cloud) return
  const items: MenuItem[] = [
    { action: 'rename', label: '重命名' },
    { action: 'favorite', label: meme.favorited ? '取消收藏' : '收藏' },
    { action: 'tag', label: '打标签' },
    { action: 'collection', label: '添加分组' },
    { action: 'export', label: '导出' },
  ]
  if (state.activeCollection && state.activeCollection > 0) {
    items.push({ action: 'remove-collection', label: '移出该分组' })
  }
  items.push({ action: 'add-to-subgroup', label: '加入分组' })
  if (state.activeCollection === -3) {
    items.push({ action: 'remove-recent', label: '从最近使用中删除' })
  }
  items.push({ action: 'delete', label: '删除', danger: true })
  ctx.show(items, { memeId: meme.id, filename: meme.filename, memeName: meme.name, favorited: meme.favorited }, e.clientX, e.clientY)
}

function onFolderRightClick(e: MouseEvent, folderId: number, folderName: string) {
  e.preventDefault()
  e.stopPropagation()
  const items: MenuItem[] = [{ action: 'rename-collection', label: '重命名' }]
  if (folderId === -3) {
    items.push({ action: 'clear-recent', label: '清空最近使用', danger: true })
  } else if (folderId > 0) {
    items.push({ action: 'add-to-subgroup', label: '新建子分组' })
    items.push({ action: 'export-collection', label: '导出' })
    // 仅子分组（有父分组）可隐藏；顶层分组不受影响
    if (findParentCollection(state.collections, folderId)) {
      items.push({ action: 'hide-collection', label: '隐藏' })
    }
    items.push({ action: 'delete-collection', label: '删除', danger: true })
  }
  ctx.show(items, { folderId, folderName, isFolder: true }, e.clientX, e.clientY)
}

// 右键「加入分组」子菜单：表情上下文任意视图可用，列出全部分组树（子分组带「父/子」路径）
// 文件夹上下文（新建子分组）保持旧行为：仅列当前分组的子分组；均走缓存的 state.collections，无桥接等待
function onShowSubmenu(_items: any[], x: number, y: number) {
  const trigger = ctx.trigger.value
  const targetCol = state.activeCollection && state.activeCollection > 0 ? state.activeCollection : null
  const sub: { action: string; label: string }[] = []
  if (trigger.isFolder) {
    // 文件夹上下文仅保留新建子分组（在右键的分组下创建，见 __new-subgroup__）；
    // 已有分组列表项依赖 t.memeId，对文件夹无意义
    sub.push({ action: '__new-subgroup__', label: '新建子分组' })
    ctx.showSubmenu(sub, x, y)
    return
  }
  sub.push({ action: '__new-subgroup__', label: targetCol ? '新建小分组' : '新建分组' })
  const opts: CollectionOption[] = []
  flattenCollections(state.collections, '', opts)
  for (const o of opts) {
    sub.push({ action: 'subgroup-' + o.id, label: o.depth || o.name })
  }
  ctx.showSubmenu(sub, x, y)
}

async function onCtxAction(action: string) {
  ctx.hide()
  const t = ctx.trigger.value
  switch (action) {
    case 'rename': {
      const name = await inputDialog.value?.open('重命名', t.memeName || '')
      if (name && name !== t.memeName) { await window.pywebview?.api?.rename_meme(t.memeId, name); search() }
      break
    }
    case 'favorite': {
      const ok = await window.pywebview?.api?.toggle_favorite(t.memeId)
      if (ok !== null) {
        await refreshCollections()
        if (!ok && state.activeCollection === -2) {
          const fav = state.collections.find((c: any) => c.id === -2)
          if (!fav || fav.count === 0) setActiveCollection(-4)
        }
        search()
      }
      break
    }
    case 'tag': {
      const tags = await tagEditor.value?.open(t.memeId)
      if (tags === null) break
      await window.pywebview?.api?.set_meme_tags(t.memeId, tags)
      // 同步已激活标签筛选，避免已删除标签继续筛
      refreshTags()
      search()
      break
    }
    case 'collection': { showCollectionBuilder(t.memeId); break }
    case 'add-to-subgroup': { /* 子菜单在 hover 时加载，点击走 subgroup-N / __new-subgroup__ */ break }
    case '__new-subgroup__': {
      // 文件夹上下文：在右键的分组下新建子分组（不涉及表情）
      if (t.isFolder && t.folderId > 0) {
        const name = await inputDialog.value?.open('新建子分组', '', '输入小分组名称')
        if (!name) break
        const r = await window.pywebview?.api?.create_subcollection(name, t.folderId)
        if (r && r.ok) { showToast('分组已创建'); refreshCollections() }
        else showToast(r?.error || '创建失败')
        break
      }
      const isSub = state.activeCollection && state.activeCollection > 0
      const name = await inputDialog.value?.open(isSub ? '新建小分组' : '新建分组', '', isSub ? '输入小分组名称' : '输入分组名称')
      if (!name) break
      const targetCol = isSub ? state.activeCollection : null
      let ok: any
      if (targetCol) {
        const r = await window.pywebview?.api?.create_subcollection(name, targetCol)
        if (r && r.ok) ok = await window.pywebview?.api?.add_to_existing_collection(t.memeId, r.id)
      } else {
        ok = await window.pywebview?.api?.add_to_collection(t.memeId, name)
      }
      if (ok) { showToast('已添加'); refreshCollections(); search() }
      else showToast('添加分组失败')
      break
    }
    case 'remove-collection': {
      const removedFrom = state.activeCollection
      const ok = await window.pywebview?.api?.remove_from_collection(t.memeId, removedFrom)
      if (ok) {
        // 从子分组移除时加回上层大分组
        const parent = findParentCollection(state.collections, removedFrom)
        if (parent) await window.pywebview?.api?.add_to_existing_collection(t.memeId, parent.id)
        await refreshCollections()
        // 递归查找分组节点（子分组不在顶层），据此判断是否清空后再删
        const c = findCollectionNode(state.collections, removedFrom)
        if (!c || c.count === 0) {
          if (removedFrom > 0) await window.pywebview?.api?.delete_collection(removedFrom)
          setActiveCollection(parent ? parent.id : -4)
        }
        search()
      }
      break
    }
    case 'remove-recent': {
      await window.pywebview?.api?.remove_from_recent(t.memeId)
      search()
      break
    }
    case 'delete': {
      if (await confirmAsk('删除表情包', '确定删除这个表情包吗？')) { await window.pywebview?.api?.delete_meme(t.memeId); search(); refreshCollections(); refreshTags() }
      break
    }
    case 'rename-collection': {
      const name = await inputDialog.value?.open('重命名分组', t.folderName || '')
      if (name && name !== t.folderName) { await window.pywebview?.api?.rename_collection(t.folderId, name); refreshCollections() }
      break
    }
    case 'delete-collection': {
      if (await confirmAsk('删除分组', '确定删除这个分组吗？')) {
        // 先移除组内表情到上层，再删组
        const parent = findParentCollection(state.collections, t.folderId)
        const members = (await window.pywebview?.api?.search_memes('', [], t.folderId, 0, 9999)) || []
        for (const mm of members) {
          if (parent) await window.pywebview?.api?.add_to_existing_collection(mm.id, parent.id)
        }
        await window.pywebview?.api?.delete_collection(t.folderId)
        if (state.activeCollection === t.folderId) setActiveCollection(parent ? parent.id : -4)
        refreshCollections(); search()
      }
      break
    }
    case 'delete-folder': {
      if (await confirmAsk('删除小分组', '确定删除小分组「' + t.folderName + '」？分组内表情包将移回上层分组。')) {
        const parent = findParentCollection(state.collections, t.folderId)
        const members = (await window.pywebview?.api?.search_memes('', [], t.folderId, 0, 9999)) || []
        for (const mm of members) {
          if (parent) await window.pywebview?.api?.add_to_existing_collection(mm.id, parent.id)
        }
        await window.pywebview?.api?.delete_collection(t.folderId)
        if (state.activeCollection === t.folderId) setActiveCollection(parent ? parent.id : -4)
        refreshCollections(); search()
      }
      break
    }
    case 'hide-collection': {
      // 隐藏/显示子分组：仅影响左侧栏树，右侧主页面子分组文件夹卡不受影响
      const next = new Set(state.hiddenCollections)
      if (next.has(t.folderId)) next.delete(t.folderId)
      else next.add(t.folderId)
      state.hiddenCollections = next
      try { await window.pywebview?.api?.save_hidden_collections([...next]) } catch { /* bridge failure: ignore */ }
      break
    }
    case 'clear-recent': {
      if (await confirmAsk('清空最近使用', '确定清空最近使用记录吗？')) {
        await window.pywebview?.api?.clear_recent()
        search()
      }
      break
    }
    case 'export': {
      // 单个表情包导出：复用 export_memes（选目录 + 显示名命名）
      try {
        const res = await window.pywebview?.api?.export_memes('', [t.memeId], null)
        if (!res) break
        if (res.ok) {
          const skip = res.skipped ? `，${res.skipped} 个文件缺失已跳过` : ''
          showToast(res.exported ? `已导出 ${res.exported} 个文件到 ${res.dir}${skip}` : '没有可导出的表情包')
        } else if (!res.cancelled) {
          showToast(res.error || '导出失败')
        }
      } catch {
        showToast('导出失败')
      }
      break
    }
    case 'export-collection': {
      const res = await window.pywebview?.api?.export_memes('', null, t.folderId)
      if (res?.ok) {
        showToast(res.exported ? `已导出 ${res.exported} 个文件到 ${res.dir}` : '该分组下没有可导出的表情包')
      } else if (!res?.cancelled) {
        showToast(res?.error || '导出失败')
      }
      break
    }
    default:
      if (action.startsWith('subgroup-')) {
        const cid = Number(action.slice('subgroup-'.length))
        const ok = await window.pywebview?.api?.add_to_existing_collection(t.memeId, cid)
        if (ok) { showToast('已添加到分组'); refreshCollections(); search() }
        else showToast('添加失败')
      } else {
        showToast(`${action} 功能开发中`)
      }
  }
}

// 批量删除选中的表情包（整理模式操作栏）
async function batchDelete() {
  const ids = [...state.selectedIds]
  if (ids.length === 0) return
  if (!await confirmAsk('批量删除', `确定删除选中的 ${ids.length} 个表情包吗？此操作不可恢复。`)) return
  // 后端异常或 pywebview 不可用：报错即中止，不刷新以免 UI 与 DB 不一致
  let result: any
  try {
    result = await window.pywebview?.api?.delete_memes(ids)
  } catch {
    showToast('批量删除失败')
    return
  }
  if (!result?.ok) {
    showToast('批量删除失败')
    return
  }
  if (result.deleted === 0) {
    // 后端一个都没删掉（所选 id 在库中已不存在），刷新以对齐 UI
    showToast('没有删除任何表情包')
    await search(false)
    refreshCollections()
    refreshTags()
    return
  }
  showToast(`已删除 ${result.deleted ?? ids.length} 个表情包`)
  await search(false) // search() 内已清空选择
  // 当前页删空时钳回新末页，避免空页
  if (state.memes.length === 0 && state.page > 1) {
    state.page = Math.max(1, Math.min(state.page, state.pageCount))
    await search(false)
  }
  refreshCollections()
  refreshTags()
}

// 批量导出选中的表情包（显示名命名 + 目录镜像分组结构）
async function batchExport() {
  const ids = [...state.selectedIds]
  if (ids.length === 0) return
  try {
    const res = await window.pywebview?.api?.export_memes('', ids, null)
    if (!res) return
    if (res.ok) {
      const skip = res.skipped ? `，${res.skipped} 个文件缺失已跳过` : ''
      showToast(res.exported ? `已导出 ${res.exported} 个文件到 ${res.dir}${skip}` : '没有可导出的表情包')
    } else if (!res.cancelled) {
      showToast(res.error || '导出失败')
    }
  } catch {
    showToast('导出失败')
  }
}

// 批量加入分组：CollectionBuilder 选择模式，追加语义（不覆盖已有成员）
function batchAddToCollection() {
  const ids = [...state.selectedIds]
  if (ids.length === 0) return
  cb.openPick(async (r) => {
    let result: any
    try {
      result = r.existingId
        ? await window.pywebview?.api?.batch_add_to_collection(ids, r.existingId)
        : await window.pywebview?.api?.batch_add_to_collection(ids, 0, r.name)
    } catch (_) {
      showToast('加入分组失败')
      return
    }
    if (result?.ok) {
      showToast(r.existingId ? `已加入分组：${r.name}` : `已加入新分组「${r.name}」`)
      refreshCollections()
      search()
    } else {
      showToast(result?.error || '加入分组失败')
    }
  }, 'add', ids)
}

// 批量移动分组：从当前分组移出并加入所选分组，原分组移空且无子分组时删除
function batchMoveToCollection() {
  const ids = [...state.selectedIds]
  const fromId = state.activeCollection
  if (ids.length === 0 || !fromId || fromId <= 0) return
  cb.openPick(async (r) => {
    let result: any
    try {
      result = r.existingId
        ? await window.pywebview?.api?.batch_move_to_collection(ids, fromId, r.existingId)
        : await window.pywebview?.api?.batch_move_to_collection(ids, fromId, 0, r.name)
    } catch (_) {
      showToast('移动失败')
      return
    }
    if (!result?.ok) { showToast(result?.error || '移动失败'); return }
    showToast(`已移动 ${result.moved ?? ids.length} 个表情包`)
    await refreshCollections()
    const node = findCollectionNode(state.collections, fromId)
    if (fromId > 0 && (!node || node.count === 0) && !(node?.children || []).length) {
      const parent = findParentCollection(state.collections, fromId)
      await window.pywebview?.api?.delete_collection(fromId)
      setActiveCollection(parent ? parent.id : -4)
      await refreshCollections()
    }
    search()
  }, 'move', ids, fromId)
}

// 批量打标签：合并追加语义（不清空各表情已有标签）
async function batchTag() {
  const ids = [...state.selectedIds]
  if (ids.length === 0) return
  const tags = await tagEditor.value?.openBatch()
  if (tags === null || tags.length === 0) return
  let result: any
  try {
    result = await window.pywebview?.api?.batch_add_tags(ids, tags)
  } catch (_) {
    showToast('批量打标签失败')
    return
  }
  if (result?.ok) {
    showToast(`已为 ${result.count ?? ids.length} 个表情包添加标签`)
    refreshTags()
    search()
  } else {
    showToast('批量打标签失败')
  }
}

// 在 collections 树中查找 target 的父分组
function findParentCollection(items: any[], target: number): any | null {
  for (const c of items) {
    if (c.children) {
      for (const ch of c.children) {
        if (ch.id === target) return c
      }
      const r = findParentCollection(c.children, target)
      if (r) return r
    }
  }
  return null
}

// 递归查找分组节点（含子分组）
function findCollectionNode(items: any[], target: number): any | null {
  for (const c of items) {
    if (c.id === target) return c
    if (c.children && c.children.length) {
      const r = findCollectionNode(c.children, target)
      if (r) return r
    }
  }
  return null
}

async function showCollectionBuilder(memeId?: number) {
  cb.open(async (confirm) => {
    const { name, memeIds, existingId } = confirm
    // 已选已有分组 → 更新其成员；否则新建分组
    const result = existingId
      ? await window.pywebview?.api?.set_collection_members(existingId, memeIds)
      : await window.pywebview?.api?.set_collection_members_new(name, memeIds)
    if (result?.ok || result === true) {
      showToast(existingId ? '已保存到分组：' + name : '分组已创建')
      refreshCollections(); search()
    } else {
      showToast(result?.error || '保存失败')
    }
  }, memeId ? [memeId] : [])
}

const hoverTimers = new Map<number, ReturnType<typeof setTimeout>>()

// 与原始实现一致：auto_play_gif && !hover_to_play 时网格直接播原图；
// hover_to_play 开启时显示缩略图，悬停切原图
function memeSrc(meme: Meme): string {
  if (meme.is_animated && meme.auto_play_gif && !meme.hover_to_play) {
    return `/api/original/${meme.id}/${encodeURIComponent(meme.filename)}`
  }
  if (meme.cloud) return `/api/thumb/${meme.file_hash}?v=${thumbRev.value}`
  return `/api/thumb/${meme.file_hash}`
}

function onCardMouseEnter(meme: Meme, e?: Event) {
  scheduleHoverPreview(meme, (e?.currentTarget as HTMLElement) || null)
  if (!meme.is_animated || !meme.hover_to_play) return
  const timer = setTimeout(() => {
    const img = document.querySelector(`.meme-card[data-meme-id="${meme.id}"] img`) as HTMLImageElement
    if (img) { img.dataset.thumb = img.src; img.src = `/api/original/${meme.id}/${encodeURIComponent(meme.filename)}` }
  }, 150)
  hoverTimers.set(meme.id, timer)
}

function onCardMouseLeave(meme: Meme) {
  clearHoverPreview()
  const timer = hoverTimers.get(meme.id)
  if (timer) { clearTimeout(timer); hoverTimers.delete(meme.id) }
  if (!meme.is_animated || !meme.hover_to_play) return
  const img = document.querySelector(`.meme-card[data-meme-id="${meme.id}"] img`) as HTMLImageElement
  if (img && img.dataset.thumb) img.src = img.dataset.thumb
}

// 悬停 0.5s 放大预览：格子内 object-fit:cover 裁切，横向长图需浮出完整构图
const hoverPreview = ref<Meme | null>(null)
const hoverPreviewPos = ref({ x: 0, y: 0 })
let hoverPreviewTimer: ReturnType<typeof setTimeout> | null = null

function clearHoverPreview() {
  if (hoverPreviewTimer) { clearTimeout(hoverPreviewTimer); hoverPreviewTimer = null }
  hoverPreview.value = null
}

function previewSrc(meme: Meme): string {
  if (meme.cloud) return memeSrc(meme)
  return `/api/original/${meme.id}/${encodeURIComponent(meme.filename)}`
}

function scheduleHoverPreview(meme: Meme, card: HTMLElement | null) {
  clearHoverPreview()
  if (!state.hoverZoom || sortEnabled.value || selectMode.value || !card) return
  hoverPreviewTimer = setTimeout(() => {
    hoverPreviewTimer = null
    if (!card.isConnected) return
    const r = card.getBoundingClientRect()
    // 按预览盒上限 min(72vw,900)×72vh（与 style.css .hover-preview img 一致）夹紧中心，保证整盒可见
    const halfW = Math.min(window.innerWidth * 0.72, 900) / 2
    const halfH = (window.innerHeight * 0.72) / 2
    const clamp = (v: number, min: number, max: number) => Math.min(Math.max(v, min), Math.max(min, max))
    hoverPreviewPos.value = {
      x: clamp(r.left + r.width / 2, halfW + 8, window.innerWidth - halfW - 8),
      y: clamp(r.top + r.height / 2, halfH + 8, window.innerHeight - halfH - 8),
    }
    hoverPreview.value = meme
  }, 500)
}

watch(() => state.memes, clearHoverPreview)

let nativeDragStart: { x: number; y: number; memeId: number } | null = null
let ignoreClick = false

function onCardPointerDown(e: PointerEvent, meme: Meme, card: HTMLElement) {
  clearHoverPreview()
  ignoreClick = false
  // 云行无 id：不参与排序拖拽/原生拖出
  if (meme.cloud) return
  if (sortEnabled.value && canReorder() && !selectMode.value) {
    drag.onPointerDown(e, meme.id, card)
    return
  }
  if (e.button !== 0 || selectMode.value) return
  nativeDragStart = { x: e.clientX, y: e.clientY, memeId: meme.id }
}

function onDocPointerMove(e: PointerEvent) {
  if (drag.dragState.memeId) {
    drag.onPointerMove(e)
    return
  }
  if (!nativeDragStart || sortEnabled.value || selectMode.value) return
  const dist = Math.hypot(e.clientX - nativeDragStart.x, e.clientY - nativeDragStart.y)
  if (dist > 8) {
    const id = nativeDragStart.memeId
    nativeDragStart = null
    // 原生拖拽进行中置标志，回拖到窗口视为取消（不触发 drop 导入）
    nativeDragActive = true
    startNativeDrag(id).then((ok) => {
      nativeDragActive = false
      ignoreClick = true
      if (!ok) showToast('拖拽失败：本地文件不存在')
    }).catch(() => { nativeDragActive = false })
  }
}

async function onDocPointerUp(e: PointerEvent) {
  if (drag.dragState.memeId) {
    const wasActive = await drag.onPointerUp()
    if (wasActive) ignoreClick = true
    return
  }
  nativeDragStart = null
}

function onDocPointerCancel() {
  if (drag.dragState.memeId) drag.cancel()
  nativeDragStart = null
}

function onDragEnter(e: DragEvent) {
  e.preventDefault()
  if (nativeDragActive) return
  dragCounter++
  dragOver.value = true
}

function onDragOver(e: DragEvent) {
  e.preventDefault()
  if (nativeDragActive) return
}

function onDragLeave(e: DragEvent) {
  e.preventDefault()
  if (nativeDragActive) return
  dragCounter--
  if (dragCounter <= 0) { dragCounter = 0; dragOver.value = false }
}

async function onDrop(e: DragEvent) {
  e.preventDefault()
  if (nativeDragActive) { dragCounter = 0; dragOver.value = false; return }
  dragCounter = 0
  dragOver.value = false
  const dt = e.dataTransfer
  if (!dt) return
  let uri = ''
  let file: File | null = null
  if (!uri) { try { uri = dt.getData('text/uri-list') || '' } catch (_) {} }
  if (!uri) { try { uri = dt.getData('text/plain') || '' } catch (_) {} }
  uri = uri.trim()
  if (!uri) {
    try {
      if (dt.items?.length) {
        for (let i = 0; i < dt.items.length; i++) {
          const item = dt.items[i]
          if (item.kind === 'string' && item.type === 'text/html') {
            const html = await new Promise<string>(res => item.getAsString(res))
            if (!html) continue
            const text = html.replace(/<[^>]+>/g, '').trim()
            if (text.startsWith('file://')) { uri = text; break }
          }
        }
      }
    } catch (_) {}
  }
  if (!uri) { try { if (dt.files?.length) file = dt.files[0] } catch (_) {} }
  if (!uri && !file) {
    try {
      if (dt.items?.length) {
        for (let i = 0; i < dt.items.length; i++) {
          const it = dt.items[i]
          if (it.kind === 'file') { file = it.getAsFile(); if (file) break }
        }
      }
    } catch (_) {}
  }
  if (uri) {
    try {
      const r = await window.pywebview?.api?.download_original_image(uri)
      if (r?.ok) { showToast('导入成功'); search(); refreshCollections(); return }
      if (r?.duplicate) { jumpToMeme(r.existing_id); return }
      if (r?.over_limit) { await handleOverlimitImport(r.token); return }
      if (r?.similar_pending) { await resolveSimilar(r.token, r.candidates); return }
      showToast(r?.error || '导入失败')
      return
    } catch (_) {
      showToast('导入失败')
      return
    }
  }
  if (file) {
    let b64: string
    try {
      b64 = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader()
        reader.onload = () => resolve((reader.result as string).split(',')[1])
        reader.onerror = () => reject(reader.error)
        reader.readAsDataURL(file!)
      })
    } catch (_) {
      showToast('导入失败：无法读取文件')
      return
    }
    try {
      const res = await fetch('/api/upload/', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ files: [{ name: file.name, data: b64 }] }) })
      let j: any = null
      try { j = await res.json() } catch (_) { j = null }
      if (j?.similar_pending) { await resolveSimilar(j.token, j.candidates); return }
      if (j?.duplicate) { jumpToMeme(j.existing_id); return }
      if (j?.over_limit) { await handleOverlimitImport(j.token); return }
      if (res.ok || j?.ok) { showToast('导入成功'); search(); refreshCollections() }
      else { showToast(j?.error || '导入失败：服务器返回错误') }
    } catch (_) {
      showToast('导入失败：网络或服务异常')
    }
    return
  }
  showToast('未识别到可导入的内容')
}

const gridSize = computed(() => Math.round(112 * 1.24 ** state.gridZoom) + 'px')
let savingZoom = false
let savedZoom: number | null = null

// 恢复设置后，旧请求的结果不能再修改回滚档位
function resetGridZoom(level: number, gen: number) {
  state.zoomResetGen = gen
  savedZoom = level
  state.gridZoom = level
  clearHoverPreview()
}

// 立即重排，串行保存并合并桥接等待期间的滚轮变化
async function setGridZoom(level: number) {
  if (savedZoom === null || level === state.gridZoom || level < -3 || level > 4) return
  clearHoverPreview()
  state.gridZoom = level
  if (savingZoom) return
  savingZoom = true
  while (true) {
    const gen = state.zoomResetGen
    level = state.gridZoom
    const result = await api('save_grid_zoom', level, gen)
    if (result?.reset_gen > state.zoomResetGen) resetGridZoom(result.grid_zoom, result.reset_gen)
    if (gen !== state.zoomResetGen) {
      if (state.gridZoom === savedZoom) break
      continue
    }
    if (result?.ok) savedZoom = level
    else if (level === state.gridZoom) {
      state.gridZoom = savedZoom
      clearHoverPreview()
      showToast('图片大小保存失败')
      break
    }
    if (level === state.gridZoom) break
  }
  savingZoom = false
}

// 仅拦截图片区的 Ctrl + 滚轮，避免 WebView 缩放整个页面
function onGridWheel(e: WheelEvent) {
  if (!e.ctrlKey || !e.deltaY) return
  e.preventDefault()
  if (!drag.dragState.active) setGridZoom(state.gridZoom - Math.sign(e.deltaY))
}

// Ctrl+0 恢复默认大小，ESC 依次退出菜单、多选、整理模式
function onDocKeydown(e: KeyboardEvent) {
  if (e.ctrlKey && !e.altKey && !e.shiftKey && (e.key === '0' || e.code === 'Numpad0')) {
    e.preventDefault()
    if (!drag.dragState.active) setGridZoom(0)
    return
  }
  if (e.key !== 'Escape') return
  if (ctx.visible.value) { ctx.hide(); return }
  if (syncBadge.value?.isOpen()) { syncBadge.value.close(); return }
  if (hoverPreview.value) { clearHoverPreview(); return }
  if (selectMode.value) { toggleSelect(); return }
  if (sortEnabled.value) { toggleSort(); return }
  hideWindow()
}

// 侧栏滑动手势：折叠态在侧栏条上右滑展开，展开态在侧栏内左滑折叠（对齐安卓端边缘滑动）
let swipeStart: { x: number; y: number; collapsed: boolean } | null = null
let swipeClickGuard = false

function onSidebarSwipeDown(e: PointerEvent) {
  swipeClickGuard = false
  swipeStart = null
  if (e.button !== 0) return
  if (!(e.target as HTMLElement).closest?.('#sidebar')) return
  swipeStart = { x: e.clientX, y: e.clientY, collapsed: sidebarCollapsed.value }
}

function onSidebarSwipeMove(e: PointerEvent) {
  if (!swipeStart) return
  const dx = e.clientX - swipeStart.x
  const dy = e.clientY - swipeStart.y
  if (Math.abs(dx) < 40 || Math.abs(dx) <= Math.abs(dy)) return
  if (swipeStart.collapsed && dx > 0 && sidebarCollapsed.value) sidebarCollapsed.value = false
  else if (!swipeStart.collapsed && dx < 0 && !sidebarCollapsed.value) sidebarCollapsed.value = true
  else return
  swipeClickGuard = true
  swipeStart = null
}

function onSidebarSwipeEnd() { swipeStart = null }

function onSwipeClickCapture(e: MouseEvent) {
  if (!swipeClickGuard || e.detail === 0) return
  swipeClickGuard = false
  e.stopPropagation()
  e.preventDefault()
}

onMounted(() => {
  document.addEventListener('dragenter', onDragEnter)
  document.addEventListener('dragover', onDragOver)
  document.addEventListener('dragleave', onDragLeave)
  document.addEventListener('drop', onDrop)
  document.addEventListener('mousemove', onWindowMouseMove)
  document.addEventListener('mouseup', onWindowMouseUp)
  document.addEventListener('pointermove', onDocPointerMove)
  document.addEventListener('pointerup', onDocPointerUp)
  document.addEventListener('pointercancel', onDocPointerCancel)
  document.addEventListener('keydown', onDocKeydown)
  document.addEventListener('pointerdown', onSidebarSwipeDown)
  document.addEventListener('pointermove', onSidebarSwipeMove)
  document.addEventListener('pointerup', onSidebarSwipeEnd)
  document.addEventListener('pointercancel', onSidebarSwipeEnd)
  document.addEventListener('click', onSwipeClickCapture, true)
  window.addEventListener('blur', onDocPointerCancel)
})

onUnmounted(() => {
  document.removeEventListener('dragenter', onDragEnter)
  document.removeEventListener('dragover', onDragOver)
  document.removeEventListener('dragleave', onDragLeave)
  document.removeEventListener('drop', onDrop)
  document.removeEventListener('mousemove', onWindowMouseMove)
  document.removeEventListener('mouseup', onWindowMouseUp)
  document.removeEventListener('pointermove', onDocPointerMove)
  document.removeEventListener('pointerup', onDocPointerUp)
  document.removeEventListener('pointercancel', onDocPointerCancel)
  document.removeEventListener('keydown', onDocKeydown)
  document.removeEventListener('pointerdown', onSidebarSwipeDown)
  document.removeEventListener('pointermove', onSidebarSwipeMove)
  document.removeEventListener('pointerup', onSidebarSwipeEnd)
  document.removeEventListener('pointercancel', onSidebarSwipeEnd)
  document.removeEventListener('click', onSwipeClickCapture, true)
  window.removeEventListener('blur', onDocPointerCancel)
  if (updateInterval) { clearInterval(updateInterval); updateInterval = null }
  hoverTimers.forEach(t => clearTimeout(t))
  hoverTimers.clear()
  if (hoverPreviewTimer) { clearTimeout(hoverPreviewTimer); hoverPreviewTimer = null }
})

;(async () => {
  await loadInitData()
  savedZoom = state.gridZoom
  syncWinResizeHandles()
  ;(window as any).__ommPluginsReadyResolve?.()
  // 配置无 guide=ok（新装或旧版升级）时启动即弹设置向导；启动动画遮罩 z-index 更高，动画结束后自然露出
  if (!state.guideOk) setupGuide.value?.show()
  // 无协议同意标记（首次运行）或 --debug-init 时弹用户协议（z-index 高于向导，须先完成）
  if (state.agreementRequired) userAgreement.value?.show()
  // 动画开启时：播放期间即加载后续内容（动画天然覆盖桥接稳定时间），去除 300ms 延时；
  // 动画关闭时：不播放动画，降级为 300ms 延时
  const runBackground = async () => {
    await window.pywebview?.api?.rescan_cache()
    await window.pywebview?.api?.run_auto_sync()
    await search()
    await refreshTags()
    await refreshCollections()
  }
  const prefersReducedMotion = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches)
  if (state.showStartupAnimation && !prefersReducedMotion) {
    // 启动遮罩背景贴合视频边缘色（含 html/body 首次渲染）
    document.documentElement.style.background = state.startupBgColor
    document.body.style.background = state.startupBgColor
    startupVideoReady.value = true
    runBackground()
  } else {
    dismissStartupAnim()
    setTimeout(runBackground, 300)
  }
  // 每日更新检测（完整弹窗 + 下载安装，与原始实现一致）
  await checkUpdateAndPrompt()
  updateInterval = setInterval(checkUpdateAndPrompt, 24 * 60 * 60 * 1000)
})()
</script>

<template>
  <div id="app">
    <header id="titlebar" @mousedown="onTitlebarMouseDown">
      <div class="titlebar__left">
        <div class="logo" title="返回主页" @click="goHome">OhMy<span>Meme</span></div>
      </div>
      <span class="spacer"></span>
      <div class="titlebar__actions">
        <button v-if="!coreBtnHidden('sort')" class="icon-btn" :class="{ 'sort-on': sortEnabled }" :style="{ order: coreBtnOrder('sort') }" title="拖拽排序" aria-label="拖拽排序" @click="toggleSort">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M7 10l5-5 5 5M7 14l5 5 5-5"/></svg>
        </button>
        <button v-if="!coreBtnHidden('select')" class="icon-btn" :class="{ 'sort-on': selectMode }" :style="{ order: coreBtnOrder('select') }" title="多选" aria-label="多选" @click="toggleSelect">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 11l3 3L22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>
        </button>
        <SyncStatusBadge v-if="!coreBtnHidden('sync')" ref="syncBadge" :style="{ order: coreBtnOrder('sync') }" />
        <button v-if="!coreBtnHidden('upload')" class="icon-btn" :style="{ order: coreBtnOrder('upload') }" title="上传到远端" aria-label="上传到远端" @click="syncUpload()">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 19V5m-7 7l7-7 7 7"/></svg>
        </button>
        <button v-if="!coreBtnHidden('download')" class="icon-btn" :style="{ order: coreBtnOrder('download') }" title="从远端下载" aria-label="从远端下载" @click="syncDownload()">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 5v14m-7-7l7 7 7-7"/></svg>
        </button>
        <button v-if="!coreBtnHidden('import')" class="title-btn" :style="{ order: coreBtnOrder('import') }" @click="showImportMenu()">导入</button>
        <button v-if="!coreBtnHidden('refresh')" class="title-btn" :style="{ order: coreBtnOrder('refresh') }" @click="rescanCache()">刷新</button>
        <button v-if="!coreBtnHidden('settings')" class="title-btn" :style="{ order: coreBtnOrder('settings') }" @click="openSettings()">设置</button>
        <button
          v-for="b in state.pluginButtons"
          :key="b.plugin_id + ':' + b.key"
          :class="b.icon ? 'icon-btn' : 'title-btn'"
          :style="{ order: pluginBtnOrder(b) }"
          :title="b.label"
          :aria-label="b.label"
          @click="onPluginButtonClick(b)"
        >
          <img v-if="b.icon" class="plugin-btn-icon" :src="b.icon" alt="">
          <span v-else>{{ b.label }}</span>
        </button>
        <button class="title-btn close-btn" :style="{ order: coreBtnOrder('close') }" aria-label="隐藏窗口" @click="hideWindow()">×</button>
      </div>
    </header>

    <div id="content">
      <aside id="sidebar" :class="{ collapsed: sidebarCollapsed }">
        <div id="sidebar-header"><span v-if="!sidebarCollapsed">分组</span></div>
        <div id="tree">
          <CollectionTreeNode
            v-for="c in visibleCollections"
            :key="c.id"
            :node="c"
            :active-id="sidebarCollapsed ? activeTopLevel : state.activeCollection"
            :depth="0"
            :collapsed="sidebarCollapsed"
            @select="setActiveCollection"
            @folder-context="onFolderRightClick"
          />
        </div>
      </aside>

      <div id="main">
        <div id="search-wrap">
          <button class="sidebar-toggle" :class="{ collapsed: sidebarCollapsed }" @click="toggleSidebar" title="折叠/展开侧边栏" aria-label="折叠/展开侧边栏" :aria-expanded="!sidebarCollapsed">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <line x1="3" y1="6" x2="21" y2="6"/><line x1="3" y1="12" x2="21" y2="12"/><line x1="3" y1="18" x2="21" y2="18"/>
            </svg>
          </button>
          <div class="sort-toggle" role="group" aria-label="排序">
            <button
              class="sort-half"
              :class="{ active: state.sortMode.startsWith('manifest'), desc: state.sortMode === 'manifest_desc' }"
              @click="onManifestSort"
              :title="state.sortMode === 'manifest_desc' ? 'manifest 反向排序（点击回到正序）' : 'manifest 排序（点击切换反向）'"
              :aria-label="state.sortMode === 'manifest_desc' ? 'manifest 反向排序' : 'manifest 排序'"
            >
              <svg v-if="state.sortMode !== 'manifest_desc'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <path d="M12 3v6"/><path d="m9.5 6.5 2.5 2.5 2.5-2.5"/>
                <path d="M12 9v6"/><path d="m9.5 12.5 2.5 2.5 2.5-2.5"/>
                <path d="M12 15v6"/><path d="m9.5 18.5 2.5 2.5 2.5-2.5"/>
              </svg>
              <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <path d="M12 3v6"/><path d="m9.5 5.5 2.5-2.5 2.5 2.5"/>
                <path d="M12 9v6"/><path d="m9.5 11.5 2.5-2.5 2.5 2.5"/>
                <path d="M12 15v6"/><path d="m9.5 17.5 2.5-2.5 2.5 2.5"/>
              </svg>
            </button>
            <button
              class="sort-half"
              :class="{ active: state.sortMode.startsWith('name'), desc: state.sortMode === 'name_desc' }"
              @click="onNameSort"
              :title="state.sortMode === 'name_desc' ? '名称 Z-A（点击回到 A-Z）' : '名称 A-Z（点击切换 Z-A）'"
              :aria-label="state.sortMode === 'name_desc' ? '名称 Z 到 A 排序' : '名称 A 到 Z 排序'"
            >
              <span class="sort-letters">{{ state.sortMode === 'name_desc' ? 'Z-A' : 'A-Z' }}</span>
            </button>
          </div>
          <input id="search" type="text" placeholder="搜索表情包..." :value="state.searchQuery" @input="onSearchInput" autofocus spellcheck="false">
          <button v-if="state.searchQuery" class="search-clear" title="清除搜索" aria-label="清除搜索" @click="clearSearch">×</button>
        </div>

        <div id="tagbar">
          <span
            v-for="tag in state.allTags"
            :key="tag"
            class="tag"
            :class="{ active: state.activeTags.has(tag) }"
            role="button"
            tabindex="0"
            :aria-pressed="state.activeTags.has(tag)"
            @click="toggleTag(tag)"
            @keydown.enter.prevent="toggleTag(tag)"
            @keydown.space.prevent="toggleTag(tag)"
          >{{ tag }}</span>
        </div>

        <div v-if="breadcrumb.length > 1" id="breadcrumb">
          <template v-for="(crumb, idx) in breadcrumb" :key="idx">
            <span v-if="idx > 0" class="crumb-sep">›</span>
            <button
              class="crumb"
              :class="{ current: idx === breadcrumb.length - 1 }"
              @click="onBreadcrumbClick(crumb.id)"
            >{{ crumb.name }}</button>
          </template>
        </div>

        <Pager
          v-if="state.pageCount > 1"
          :page="state.page"
          :page-count="state.pageCount"
          @go="goToPage"
        />

        <div v-if="selectMode" id="batch-bar">
          <span class="count">已选 {{ state.selectedIds.size }} 项</span>
          <button class="btn btn-sm" :disabled="state.memes.length === 0" @click="selectAllVisible">全选当前页</button>
          <button class="btn btn-sm btn-secondary" :disabled="state.selectedIds.size === 0" @click="clearSelection">取消选择</button>
          <button class="btn btn-sm" :disabled="state.selectedIds.size === 0" @click="batchAddToCollection">加入分组</button>
          <button class="btn btn-sm" :disabled="state.selectedIds.size === 0" @click="batchTag">打标签</button>
          <button class="btn btn-sm" :disabled="state.selectedIds.size === 0" @click="batchExport">导出</button>
          <button v-if="state.activeCollection && state.activeCollection > 0" class="btn btn-sm" :disabled="state.selectedIds.size === 0" @click="batchMoveToCollection">移动到分组</button>
          <button class="btn btn-sm btn-danger" :disabled="state.selectedIds.size === 0" @click="batchDelete">批量删除</button>
        </div>

        <div id="grid-wrap" :style="{ '--grid-size': gridSize }" @wheel="onGridWheel" @scroll.passive="clearHoverPreview">
          <div v-if="folderCards.length" class="meme-grid folder-grid">
            <div
              v-for="child in folderCards"
              :key="'folder-' + child.id"
              class="meme-card folder-card"
              :data-folder-id="child.id"
              :data-folder-drop="String(child.id)"
              role="button"
              tabindex="0"
              :aria-label="'打开分组 ' + child.name"
              @click="onFolderCardClick(child.id)"
              @contextmenu="onFolderCardContext($event, child.id, child.name)"
              @keydown.enter.prevent="onFolderCardClick(child.id)"
              @keydown.space.prevent="onFolderCardClick(child.id)"
            >
              <div class="folder-preview">
                <svg viewBox="0 0 24 24" width="32" height="32" fill="none" stroke="var(--accent)" stroke-width="1.5"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>
                <span class="folder-name">{{ child.name }}</span>
              </div>
            </div>
          </div>

          <drag-select
            v-model="state.selectedIds"
            :disabled="!sortEnabled && !selectMode"
            :multiple="true"
            :click-option-to-select="selectMode"
            :draggable-on-option="false"
            :click-blank-to-clear="false"
          >
            <TransitionGroup
              id="meme-grid"
              tag="div"
              name="meme-list"
              class="meme-grid"
              :class="{ 'sort-enabled': sortEnabled && canReorder(), 'select-enabled': selectMode }"
            >
              <drag-select-option
                v-for="meme in state.memes"
                :key="meme.cloud ? meme.filename : meme.id"
                :value="meme.cloud ? meme.filename : meme.id"
                :disabled="!!meme.cloud"
              >
                <div
                  class="meme-card"
                  :class="{ 'dragging': drag.dragState.active && drag.dragState.memeId === meme.id, selected: state.selectedIds.has(meme.id), 'cloud-card': !!meme.cloud, 'cloud-downloading': !!cloudBusy[meme.filename], 'cloud-wiping': !!cloudWipe[meme.filename] }"
                  :data-meme-id="meme.id"
                  role="button"
                  tabindex="0"
                  :aria-label="meme.name"
                  @click="handleCopy(meme, $event)"
                  @contextmenu="onMemeRightClick($event, meme)"
                  @pointerdown="onCardPointerDown($event, meme, $event.currentTarget as HTMLElement)"
                  @mouseenter="onCardMouseEnter(meme, $event)"
                  @mouseleave="onCardMouseLeave(meme)"
                  @keydown.enter.prevent="handleCopy(meme)"
                  @keydown.space.prevent="handleCopy(meme)"
                >
                  <img :src="memeSrc(meme)" :alt="meme.name" loading="lazy" @error="onImgError" @load="onImgLoad">
                  <span v-if="state.selectedIds.has(meme.id)" class="select-badge">✓</span>
                  <button
                    v-if="!selectMode && !sortEnabled && !meme.cloud"
                    class="fav-btn"
                    :class="{ active: meme.favorited }"
                    :aria-label="meme.favorited ? '取消收藏' : '收藏'"
                    :title="meme.favorited ? '取消收藏' : '收藏'"
                    @click.stop="quickFavorite(meme)"
                    @pointerdown.stop
                  >
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20.84 4.61a5.5 5.5 0 0 0-7.78 0L12 5.67l-1.06-1.06a5.5 5.5 0 0 0-7.78 7.78l1.06 1.06L12 21.23l7.78-7.78 1.06-1.06a5.5 5.5 0 0 0 0-7.78z"/></svg>
                  </button>
                  <span v-if="meme.from_stego" class="gif-badge stego-badge">隐写导入</span>
                  <span v-else-if="meme.is_animated" class="gif-badge">{{ meme.is_gif ? 'GIF' : 'WebP' }}</span>
                  <span v-if="meme.cloud" class="cloud-badge" aria-label="云端">
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17.5 19H9a7 7 0 1 1 6.71-9h1.79a4.5 4.5 0 1 1 0 9Z"/></svg>
                  </span>
                  <span class="meme-name">{{ meme.name }}</span>
                </div>
              </drag-select-option>
            </TransitionGroup>
          </drag-select>

          <div v-if="state.memes.length === 0 && !state.loading" id="empty">
            <svg class="empty-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
              <path d="M3 7a2 2 0 0 1 2-2h4l2 3h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z"/>
              <path d="M8.5 13.5h7M8.5 16.5h4.5"/>
            </svg>
            <div class="text">还没有表情包</div>
            <button class="btn btn-primary" @click="showImportMenu()">导入表情包</button>
          </div>
        </div>
      </div>
    </div>
  </div>

  <CollectionBuilder />
  <ImportMenu ref="importMenu" @imported="onImportDone" @importing="onImporting" @overlimit="handleOverlimitImport" @locate="jumpToMeme" @confirm-deep="onImportConfirmDeep" />
  <ImportProgressOverlay ref="importProgress" @imported="onImportDone" />
  <SyncOverlay ref="syncOverlay" @synced="onSyncDone" />
  <TagEditor ref="tagEditor" />
  <UpdateDialog ref="updateDialog" />
  <InputDialog ref="inputDialog" />
  <ConfirmDialog ref="confirmDialog" />
  <SimilarImportDialog ref="similarImportDialog" />
  <SetupGuide ref="setupGuide" @open-import-menu="showImportMenu" />
  <UserAgreement ref="userAgreement" />
  <ContextMenu
    :visible="ctx.visible.value" :x="ctx.x.value" :y="ctx.y.value"
    :items="ctx.items.value" :trigger="ctx.trigger.value"
    :submenu-visible="ctx.submenuVisible.value" :submenu-items="ctx.submenuItems.value"
    :submenu-x="ctx.submenuX.value" :submenu-y="ctx.submenuY.value"
    @action="onCtxAction" @close="ctx.hide"
    @show-submenu="onShowSubmenu" @hide-submenu="ctx.hideSubmenu"
  />

  <div id="drop-overlay" :class="{ 'drag-over': dragOver }">
    <div class="drop-content">
      <div class="drop-icon">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/></svg>
      </div>
      <div class="drop-text">拖放图片到此处导入</div>
    </div>
  </div>

  <div id="toast" role="status" aria-live="polite"></div>
  <div id="loading" :class="{ show: state.loading }"><div class="spinner"></div></div>

  <Transition name="hover-preview-fade">
    <div v-if="hoverPreview" class="hover-preview" :style="{ left: hoverPreviewPos.x + 'px', top: hoverPreviewPos.y + 'px' }">
      <img :src="previewSrc(hoverPreview)" :alt="hoverPreview.name">
    </div>
  </Transition>

  <Transition name="startup-fade">
    <div v-if="startupAnim" id="startup-anim" :style="{ background: state.startupBgColor }" @click="dismissStartupAnim">
      <img v-if="startupVideoReady && startupIsImage" :src="state.startupVideoSrc" @load="onStartupImgLoad">
      <video v-else-if="startupVideoReady" :src="state.startupVideoSrc" autoplay muted playsinline @ended="dismissStartupAnim"></video>
    </div>
  </Transition>
</template>
