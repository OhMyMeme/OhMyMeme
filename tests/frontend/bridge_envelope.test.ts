import { afterEach, describe, expect, it, vi } from 'vitest'
import { decode, invoke, readiness } from '../../src/ohmymeme/presentation/frontend/shared/bridge/client'
import { BridgeError } from '../../src/ohmymeme/presentation/frontend/shared/bridge/errors'

afterEach(() => { vi.unstubAllGlobals() })

describe('bridge envelope', () => {
  it('rejects raw values and contradictory replies', () => {
    expect(() => decode({ ok: true })).toThrow(BridgeError)
    expect(() => decode({ ok: true, status: 'success', data: false, failures: [], error: {} })).toThrow(BridgeError)
    expect(decode({ ok: true, status: 'success', data: false, failures: [] })).toBe(false)
    expect(() => decode({ ok: true, status: 'success', data: 1, failures: ['failed'] })).toThrow(BridgeError)
    try { decode({ ok: true, status: 'partial', data: 1, failures: ['failed'] }) }
    catch (error) { expect(error).toMatchObject({ code: 'partial_failure', data: 1, failures: ['failed'] }) }
  })
  it('rejects failed saves and allows a later retry', async () => {
    const save = vi.fn().mockResolvedValueOnce({ ok: false, status: 'error', error: { code: 'operation_failed', message: 'failed', retryable: false, details: {} } })
      .mockResolvedValueOnce({ ok: true, status: 'success', data: true, failures: [] })
    vi.stubGlobal('pywebview', { api: { save_settings: save, get_settings: save } })
    await expect(invoke('get_settings')).rejects.toMatchObject({ code: 'operation_failed' })
    expect(readiness.data).toBe('error')
    await expect(invoke('get_settings')).resolves.toBe(true)
    expect(readiness.data).toBe('ready')
  })
})
