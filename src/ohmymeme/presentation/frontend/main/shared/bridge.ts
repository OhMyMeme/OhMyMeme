import type {
  Collection,
  CollectionDeletePreviewResult,
  CollectionDeleteResult,
  JsonObjectModel,
  JsonValue,
  Meme,
  MemeInfo,
} from './generated/bridge'
import { invoke, bridgeReady as ready, setReadiness } from '../../shared/bridge/client'
import { BridgeError } from '../../shared/bridge/errors'

export { esc, renderMarkdown } from '../../shared/markdown'

// 已知方法 → 返回类型映射：只列有静态契约的方法，动态回退由 `api(method: string, ...)`
// 重载承担，因此不设字符串索引签名（其值域无法同时容纳 readonly 数组与 JsonValue）。
export type MainBridgeResults = {
  readonly search_memes: readonly Meme[]
  readonly count_memes: number
  readonly get_tags: readonly string[]
  readonly get_meme_tags: readonly string[]
  readonly get_meme_info: MemeInfo
  readonly save_meme_info: boolean
  readonly get_meme_collection_paths: readonly string[]
  readonly delete_collection_memes: boolean
  readonly get_init_data: JsonObjectModel
  readonly get_collections: readonly Collection[]
  readonly get_child_collections: readonly Collection[]
  readonly get_collection_members: readonly JsonValue[]
  readonly collection_add_progress: JsonObjectModel
  readonly preview_collection_delete: CollectionDeletePreviewResult
  readonly confirm_collection_delete: CollectionDeleteResult
  readonly get_meme_path: string
  readonly get_meme_paths: JsonObjectModel
  readonly sync_test: string
  readonly get_current_version: string
  readonly start_native_drag: boolean
  readonly copy_meme: JsonObjectModel
  readonly open_settings: boolean
  readonly open_project_page: boolean
  readonly resize_main_window: boolean
  readonly start_window_resize: boolean
}

type RuntimeApi = {
  readonly [method: string]: (...args: JsonValue[]) => JsonValue | Promise<JsonValue>
}

declare global {
  var pywebview: { readonly api?: RuntimeApi } | undefined
}

const listMethods = [
  'search_memes', 'get_tags', 'get_meme_tags', 'get_collections',
  'get_child_collections', 'get_collection_members', 'get_meme_collection_paths',
] as const
const stringMethods = ['sync_test', 'get_current_version'] as const
const booleanMethods = [
  'save_meme_info',
  'delete_collection_memes',
  'start_native_drag', 'open_settings', 'open_project_page', 'resize_main_window', 'start_window_resize',
] as const
const objectMethods = [
  'get_init_data', 'get_meme_paths', 'copy_meme', 'get_settings', 'collection_add_progress',
  'get_download_progress', 'get_sync_progress', 'sync_push', 'sync_pull', 'sync_preview',
  'run_auto_sync', 'import_memes', 'import_folder', 'import_from_clipboard',
  'download_update', 'download_original_image',
  'preview_collection_delete', 'confirm_collection_delete',
] as const

function includes<T extends string>(values: readonly T[], value: string): boolean {
  return values.some((item) => item === value)
}

// 缺失字段不能作为空草稿保存，尤其是标签和描述。
function validMemeInfo(value: JsonValue) {
  if (!value || Array.isArray(value) || typeof value !== 'object') return false
  return ['name', 'description', 'filename', 'file_hash', 'mime_type'].every(key => typeof value[key] === 'string')
    && ['id', 'width', 'height', 'file_size'].every(key => Number.isSafeInteger(value[key]))
    && [value['tags'], value['groups']].every(list => Array.isArray(list) && list.every(item => typeof item === 'string'))
}

function decodeMainResult(method: string, value: JsonValue | undefined): JsonValue | null {
  if (value === undefined
    || (method === 'get_meme_info' && !validMemeInfo(value))
    || (includes(listMethods, method) && !Array.isArray(value))
    || (method === 'get_meme_collection_paths' && Array.isArray(value) && value.some(path => typeof path !== 'string' || !path.trim()))
    || (includes(stringMethods, method) && typeof value !== 'string')
    || (includes(booleanMethods, method) && typeof value !== 'boolean')
    || (includes(objectMethods, method) && (value === null || Array.isArray(value) || typeof value !== 'object'))) {
    if (method === 'get_init_data') setReadiness('data', 'error')
    throw new BridgeError('contract_violation', 'Invalid bridge result', false)
  }
  return value
}

// 已知方法取映射中的精确类型；未列出的方法（含 string 变量）落到第二条重载，
// 其返回注解与 decodeMainResult 的 `JsonValue | null` 保持一致
export async function api<M extends keyof MainBridgeResults>(
  method: M,
  ...args: JsonValue[]
): Promise<MainBridgeResults[M] | null>
export async function api(method: string, ...args: JsonValue[]): Promise<JsonValue | null>
export async function api(method: string, ...args: JsonValue[]): Promise<JsonValue | null> {
  const result = await invoke<JsonValue>(method, ...args)
  return decodeMainResult(method, result)
}

export function bridgeReady(): boolean {
  return ready()
}
