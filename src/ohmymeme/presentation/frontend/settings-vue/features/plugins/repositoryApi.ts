import { extensionRequest, isObject } from '../../../shared/extension-state'
import type { ExtensionPlugin } from '../../../shared/extension-state'

export interface Repository { id: string; url: string; name: string; builtin: boolean }
export interface RepositoryAsset { tag: string; ref: string; name: string }
export interface RepositoryPlugin {
  id: string; name: string; description: string; version: string; engine: string
  compatible: boolean; reason: string; asset: RepositoryAsset | null
}
interface RepositoryCache {
  state: 'fresh' | 'stale'; fetched_at: number
  reason?: 'github_rate_limited' | 'github_request_failed'; retry_at?: number
}

const path = '/repositories'
const invalid = () => new Error('仓库响应格式无效，请重试。')
const text = (value: unknown): value is string => typeof value === 'string' && !!value.trim()
const fingerprint = (value: unknown): value is string => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value)

function repositoryKey(value: unknown) {
  if (!text(value)) return ''
  const match = /^https:\/\/github\.com\/([a-z0-9_-]{1,100})\/([a-z0-9_.-]{1,100})\/?$/i.exec(value.trim())
  const name = match?.[2]?.replace(/\.git$/i, '')
  return match && name && name !== '.' && name !== '..' ? `${match[1]}/${name}`.toLowerCase() : ''
}

export function installedRepository(repositories: Repository[], source: ExtensionPlugin['source']) {
  if (source?.kind !== 'plugin-repository') return undefined
  const byId = repositories.find(row => row.id === source.repository_id)
  if (!source.repository_url) return byId
  // 仓库配置可改地址或重新添加，已记录的安装地址优先约束仓库身份。
  const key = repositoryKey(source.repository_url)
  if (!key) return undefined
  if (byId && repositoryKey(byId.url) === key) return byId
  return repositories.find(row => repositoryKey(row.url) === key)
}

function repository(value: unknown, draft = false): Repository {
  if (!isObject(value) || typeof value['id'] !== 'string' || (!draft && !value['id'])
    || !text(value['url']) || !text(value['name']) || typeof value['builtin'] !== 'boolean') throw invalid()
  return { id: value['id'], url: value['url'], name: value['name'], builtin: value['builtin'] }
}

function asset(value: unknown): RepositoryAsset {
  if (!isObject(value) || !text(value['tag']) || !text(value['ref']) || !text(value['name'])) throw invalid()
  return { tag: value['tag'], ref: value['ref'], name: value['name'] }
}

function candidate(value: unknown): RepositoryPlugin {
  if (!isObject(value) || !text(value['id']) || !text(value['name']) || typeof value['description'] !== 'string'
    || !text(value['version']) || !text(value['engine']) || typeof value['compatible'] !== 'boolean'
    || typeof value['reason'] !== 'string') throw invalid()
  return { id: value['id'], name: value['name'], description: value['description'], version: value['version'], engine: value['engine'],
    compatible: value['compatible'], reason: value['reason'], asset: value['asset'] === null ? null : asset(value['asset']) }
}

function distinct<T extends { id: string }>(value: unknown, parse: (row: unknown) => T) {
  if (!Array.isArray(value)) throw invalid()
  const rows = value.map(parse)
  if (new Set(rows.map(row => row.id)).size !== rows.length) throw invalid()
  return rows
}

export async function listRepositories() {
  return distinct((await extensionRequest(path))['repositories'], row => repository(row))
}

export async function previewRepository(url: string) {
  const data = await extensionRequest(path + '/preview', { url })
  if (!fingerprint(data['preview'])) throw invalid()
  return { repository: repository(data['repository'], true), plugins: distinct(data['plugins'], candidate), fingerprint: data['preview'] }
}

export async function saveRepository(preview: Awaited<ReturnType<typeof previewRepository>>, editing: string) {
  return repository((await extensionRequest(path, { url: preview.repository.url, preview: preview.fingerprint,
    ...(editing ? { repository_id: editing } : {}),
  }))['repository'])
}

export async function removeRepository(id: string) {
  if ((await extensionRequest(path + '/remove', { repository_id: id }))['ok'] !== true) throw invalid()
}

// 缓存和错误详情均使用 Unix 秒，限制在 Date 能显示的范围内。
export function isUnixTime(value: unknown): value is number {
  return typeof value === 'number' && value >= 0 && value <= 8_640_000_000_000
}

function parseCache(value: unknown): RepositoryCache | undefined {
  if (value === undefined) return undefined
  if (!isObject(value)) throw invalid()
  const { state, fetched_at, reason, retry_at } = value
  if ((state !== 'fresh' && state !== 'stale') || !isUnixTime(fetched_at)
    || (reason !== undefined && reason !== 'github_rate_limited' && reason !== 'github_request_failed')
    || (retry_at !== undefined && !isUnixTime(retry_at))) throw invalid()
  return { state, fetched_at, ...(reason === undefined ? {} : { reason }), ...(retry_at === undefined ? {} : { retry_at }) }
}

export async function discoverRepository(source: Repository, force = false) {
  const data = await extensionRequest(path + '/discover', { repository_id: source.id, ...(force ? { force: true } : {}) })
  const actual = repository(data['repository'])
  if (actual.id !== source.id || actual.url !== source.url) throw invalid()
  return { plugins: distinct(data['plugins'], candidate), cache: parseCache(data['cache']) }
}

export async function inspectRepositoryPlugin(source: Repository, plugin: RepositoryPlugin) {
  const data = await extensionRequest(path + '/inspect', { repository_id: source.id, plugin_id: plugin.id, version: plugin.version })
  const actualSource = repository(data['repository'])
  const actualPlugin = candidate(data['plugin'])
  const actualAsset = asset(data['asset'])
  if (!isObject(data['asset'])) throw invalid()
  const { size, sha256 } = data['asset']
  if (actualSource.id !== source.id || actualSource.url !== source.url || actualSource.builtin !== source.builtin
    || actualPlugin.id !== plugin.id || !fingerprint(sha256)
    || actualPlugin.version !== plugin.version || !actualPlugin.compatible || !plugin.asset
    || actualAsset.tag !== plugin.asset.tag || actualAsset.ref !== plugin.asset.ref || actualAsset.name !== plugin.asset.name
    || typeof size !== 'number' || !Number.isSafeInteger(size) || size <= 0
    || !fingerprint(data['preview']) || typeof data['requires_source_confirmation'] !== 'boolean') throw invalid()
  return { repository: actualSource, plugin: actualPlugin, asset: actualAsset, size, sha256, fingerprint: data['preview'], confirmSource: data['requires_source_confirmation'] }
}

export async function installRepositoryPlugin(preview: Awaited<ReturnType<typeof inspectRepositoryPlugin>>) {
  const data = await extensionRequest(path + '/install', { repository_id: preview.repository.id, plugin_id: preview.plugin.id,
    version: preview.plugin.version, preview: preview.fingerprint, ...(preview.confirmSource ? { confirm_source: true } : {}),
  })
  if (data['ok'] !== true || data['plugin'] !== preview.plugin.id || data['version'] !== preview.plugin.version) throw invalid()
}

// 主版本缺省分量按零补齐。旧安装版本无法比较时由宿主预览并要求确认。
export function isVersionNewer(candidate: string, installed: string) {
  const parse = (version: string) => /^(0|[1-9]\d*)(?:\.(0|[1-9]\d*))?(?:\.(0|[1-9]\d*))?(?:-([\da-z-]+(?:\.[\da-z-]+)*))?(?:\+[\da-z-]+(?:\.[\da-z-]+)*)?$/i.exec(version)
  const left = parse(candidate)
  const right = parse(installed)
  if (!left || !right || right[4]?.split('.').some(part => /^0\d+$/.test(part))) return true
  for (let i = 1; i <= 3; i++) {
    const a = BigInt(left[i] ?? '0'), b = BigInt(right[i] ?? '0')
    if (a !== b) return a > b
  }
  if (!left[4] || !right[4]) return !left[4] && !!right[4]
  const a = left[4].split('.'), b = right[4].split('.')
  for (let i = 0; i < Math.min(a.length, b.length); i++) {
    const first = a[i]!, second = b[i]!
    if (first === second) continue
    const numericA = /^\d+$/.test(first), numericB = /^\d+$/.test(second)
    if (numericA && numericB) return BigInt(first) > BigInt(second)
    if (numericA !== numericB) return !numericA
    return first > second
  }
  return a.length > b.length
}
