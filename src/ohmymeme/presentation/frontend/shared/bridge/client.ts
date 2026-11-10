import { BridgeError, PartialBridgeError } from './errors'
import { reactive } from 'vue'

export type Readiness = 'idle' | 'loading' | 'ready' | 'error'
export interface BridgeReadiness { bridge: Readiness; data: Readiness; extensions: Readiness; connection: Readiness }
export const readiness = reactive<BridgeReadiness>({ bridge: 'idle', data: 'idle', extensions: 'idle', connection: 'idle' })
export function setReadiness(part: keyof BridgeReadiness, state: Readiness): void { readiness[part] = state }
export function bridgeReady(): boolean {
  const ready = !!(globalThis as unknown as { pywebview?: { api?: unknown } }).pywebview?.api
  setReadiness('bridge', ready ? 'ready' : 'loading')
  return ready
}

function object(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

export function decode<T>(value: unknown): T {
  if (!object(value) || typeof value['ok'] !== 'boolean' || typeof value['status'] !== 'string') throw new BridgeError('contract_violation', 'Invalid bridge response', false)
  if (value['ok'] === true && 'data' in value && Array.isArray(value['failures']) && !('error' in value)) {
    if (value['status'] === 'success' && value['failures'].length === 0) return value['data'] as T
    if (value['status'] === 'partial' && value['failures'].length > 0) throw new PartialBridgeError(value['data'] as T, value['failures'])
  }
  if (value['ok'] === false && value['status'] === 'error' && !('data' in value) && object(value['error'])) {
    const error = value['error']
    if (typeof error['code'] === 'string' && typeof error['message'] === 'string' && typeof error['retryable'] === 'boolean' && object(error['details'])) throw new BridgeError(error['code'], error['message'], error['retryable'], error['details'])
  }
  throw new BridgeError('contract_violation', 'Invalid bridge response', false)
}

export async function invoke<T>(method: string, ...args: unknown[]): Promise<T> {
  const runtime = (globalThis as unknown as { pywebview?: { api?: Record<string, (...values: unknown[]) => unknown> } }).pywebview?.api
  const initialData = method === 'get_init_data' || method === 'get_settings'
  if (!runtime || typeof runtime[method] !== 'function') {
    setReadiness('bridge', 'error')
    if (initialData) setReadiness('data', 'error')
    throw new BridgeError('bridge_unavailable', 'Bridge unavailable', true)
  }
  setReadiness('bridge', 'ready')
  if (initialData) setReadiness('data', 'loading')
  try {
    const result = decode<T>(await runtime[method](...args))
    if (initialData) setReadiness('data', 'ready')
    return result
  } catch (error) {
    if (initialData) setReadiness('data', 'error')
    throw error
  }
}
