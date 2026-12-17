export interface FloatingMeme {
  id: number
  filename: string
  original_name: string
  favorited: boolean
  is_animated: boolean
}

export interface FloatingGroup {
  id: number
  name: string
  parent_id: number | null
  cover: number | null
  cover_filename: string
}

export type FloatingAction = 'default' | 'copy' | 'paste' | 'send' | 'drag' | 'favorite' |
  'main' | 'hide' | 'pin' | 'focus' | 'preview' | 'move' | 'resize'

export interface FloatingGroupState {
  fixed: number[]
  recent: number[]
  last: number | null
}

interface FloatingBridge {
  floating_init(): Promise<{
    session: number
    settings: Record<string, unknown>
    pinned: boolean
    groups: FloatingGroup[]
    visible: boolean
    windows: boolean
    group_state: Omit<FloatingGroupState, 'last'> & { last?: number | null }
  }>
  floating_search(keyword: string, collection_id: number | null, offset: number, limit: number): Promise<{
    items: FloatingMeme[]
    total: number
  }>
  floating_action(session: number, action: FloatingAction, id?: number, value?: number): Promise<string>
  floating_memberships(id: number): Promise<number[]>
  floating_save_groups(session: number, fixed: number[], recent: number[], last: number | null): Promise<boolean>
}

export function floatingBridge() {
  const api = window.pywebview?.api as unknown as Partial<FloatingBridge> | undefined
  if (typeof api?.floating_init === 'function' && typeof api.floating_search === 'function' &&
    typeof api.floating_action === 'function' && typeof api.floating_memberships === 'function' &&
    typeof api.floating_save_groups === 'function') return api as FloatingBridge
}

export function floatingSettings(settings: Record<string, unknown>) {
  const size = settings['floating_size']
  const delay = settings['floating_delay']
  const action = settings['floating_action']
  const collection = settings['floating_default']
  const animation = settings['floating_animation']
  return {
    action: action === 'send' ? 'send' : action === 'copy' ? 'copy' : 'paste',
    collection: collection === 'favorites' ? -2 : collection === 'all' ? null : -3,
    rememberGroup: settings['floating_remember_group'] === true,
    size: typeof size === 'number' && Number.isFinite(size) ? Math.max(40, Math.min(size, 240)) : 72,
    bar: settings['floating_bar'] !== false,
    preview: settings['floating_preview'] !== false,
    delay: typeof delay === 'number' && Number.isFinite(delay) ? Math.max(0, Math.min(delay, 5000)) : 350,
    animation: animation === 'always' || animation === 'never' ? animation : 'hover',
  }
}

export function mediaUrl(meme: Pick<FloatingMeme, 'id' | 'filename'>, original = false) {
  return `/api/${original ? 'original' : 'thumb'}/${meme.id}/${encodeURIComponent(meme.filename)}`
}
