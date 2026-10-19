import { afterEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import ExtensionManager from '../../src/ohmymeme/presentation/frontend/settings-vue/features/plugins/ExtensionManager.vue'
import { installFailureText } from '../../src/ohmymeme/presentation/frontend/settings-vue/features/plugins/installFailure'
import { dirty, settings } from '../../src/ohmymeme/presentation/frontend/settings-vue/shared/store'

const wrappers: VueWrapper[] = []
const plugins = [
  { id: 'vendor.missing', label: 'Missing dependency', version: '1', schema_version: 2, can_use: false, reason: 'runtime_missing', dependencies: { declared: true, materialized: false } },
  { id: 'vendor.ready', label: 'Ready dependency', version: '1', schema_version: 2, can_use: false, reason: 'runtime_missing', dependencies: { declared: true, materialized: true } },
  { id: 'vendor.plain', label: 'No dependency', version: '1', schema_version: 2, can_use: false, reason: 'runtime_missing' },
]
const mirrorUrl = 'https://mirror.example'
const officialUrl = 'https://pypi.org'

// 只挂载内存展示桩；所有 HTTP 与桥接调用都是替身，不访问网络或真实应用。
const stubs = {
  ExtensionSlot: true,
  Button: defineComponent({ props: ['disabled'], setup: (props, { slots }) => () => h('button', { disabled: props['disabled'] }, slots['default']?.()) }),
  Input: defineComponent({ inheritAttrs: false, props: ['value', 'type', 'disabled', 'autosize'], emits: ['update:value'], setup: (props, { attrs, emit }) => () => h(props['type'] === 'textarea' ? 'textarea' : 'input', {
    ...attrs, value: props['value'], disabled: props['disabled'], onInput: (event: Event) => emit('update:value', (event.target as HTMLInputElement).value),
  }) }),
  Select: true,
  Checkbox: defineComponent({ props: ['checked', 'disabled'], emits: ['update:checked'], setup: (props, { emit, slots }) => () => h('label', [
    h('input', { type: 'checkbox', checked: props['checked'], disabled: props['disabled'], onChange: (event: Event) => emit('update:checked', (event.target as HTMLInputElement).checked) }),
    slots['default']?.(),
  ]) }),
  Switch: defineComponent({ props: ['value', 'disabled'], emits: ['update:value'], setup: (props, { emit }) => () => h('button', { type: 'button', 'data-switch': String(props['value']), disabled: props['disabled'], onClick: () => emit('update:value', !props['value']) }) }),
}

function response(data: unknown, ok = true) { return { ok, status: ok ? 200 : 400, json: async () => data } }

interface FixtureState { installError: string; rejectIndex: boolean }
let state: FixtureState
let stored: string[] | null
const saves: Record<string, unknown>[] = []

// 假 HTTP：安装、镜像列表、探测与插件目录，全部不联网。
function fixture(): ReturnType<typeof vi.fn> {
  state = { installError: '', rejectIndex: false }
  stored = null
  const fetcher = vi.fn(async (url: string) => {
    if (url === '/api/extensions') return response({ api_version: 2, plugins })
    if (url === '/api/extensions/dependency-indexes') return response({ ok: true, indexes: [{ id: 'custom', name: 'Custom mirror', url: mirrorUrl }, { id: 'pypi', name: 'PyPI', url: officialUrl }], defaults: [{ id: 'pypi', name: 'PyPI', url: officialUrl }] })
    if (url === '/api/extensions/dependency-indexes/probe') return response({ ok: true, indexes: [{ id: 'custom', name: 'Custom mirror', url: mirrorUrl, latency: 0.1234 }, { id: 'pypi', name: 'PyPI', url: officialUrl, error: 'network_failed' }] })
    if (url === '/api/extensions/install' || url === '/api/extensions/install?allow_build=1') {
      return state.installError ? response({ ok: false, error: state.installError }, false) : response({ ok: true, plugin: 'vendor.missing', version: '1' })
    }
    throw new Error('unexpected endpoint: ' + url)
  })
  vi.stubGlobal('fetch', fetcher)
  // 设置窗口公共保存通道：记录补丁并保留后端真值，用于回读校验。
  vi.stubGlobal('pywebview', { api: {
    save_settings: (patch: Record<string, unknown>) => {
      saves.push(patch)
      if ('dependency_indexes' in patch && !state.rejectIndex) stored = patch['dependency_indexes'] as string[] | null
    },
    get_settings: () => ({ ...settings, dependency_indexes: stored }),
  } })
  return fetcher
}

function manager(): VueWrapper {
  const wrapper = mount(ExtensionManager, { global: { stubs } })
  wrappers.push(wrapper)
  return wrapper
}

function button(wrapper: VueWrapper, text: string) { return wrapper.findAll('button').find(value => value.text() === text)! }

async function upload(wrapper: VueWrapper, name: string) {
  const file = new File(['zip'], name, { type: 'application/zip' })
  Object.defineProperty(file, 'arrayBuffer', { value: async () => new ArrayBuffer(8) })
  const input = wrapper.get('input[type="file"]')
  Object.defineProperty(input.element, 'files', { configurable: true, value: [file] })
  await input.trigger('change')
  await flushPromises()
}

afterEach(() => {
  for (const wrapper of wrappers.splice(0)) wrapper.unmount()
  for (const key of Object.keys(settings) as (keyof typeof settings)[]) delete settings[key]
  saves.splice(0)
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('安装失败原因文案', () => {
  const failures: [string, string][] = [
    ['invalid_package', '插件 ZIP 无效或已损坏，请重新获取。'],
    ['build_required', '此插件缺少当前平台的预编译依赖。可勾选‘允许运行构建脚本’后重试，或向插件作者索取完整平台包。'],
    ['wheel_missing', '依赖包不在插件内，也未能从镜像找到。'],
    ['hash_mismatch', '依赖包校验失败，已拒绝，请换镜像或检查插件。'],
    ['tag_mismatch', '依赖包与当前平台不匹配。'],
    ['wheel_unsafe', '依赖包内容不安全，已拒绝。'],
    ['network_failed', '无法连接依赖镜像，请检查网络或更换镜像源。'],
    ['lock_invalid', '插件依赖锁无效。'],
    ['cancelled', '安装已取消。'],
    ['target_exists', '依赖目录已存在，请重试。'],
  ]
  it.each(failures)('maps %s to a Chinese explanation', (reason, text) => {
    expect(installFailureText(reason)).toBe(text)
  })

  it('keeps unknown reasons readable and never reports an empty reason as success', () => {
    expect(installFailureText('payload_build_required')).toBe('payload_build_required')
    expect(installFailureText('')).toBe('安装失败')
    expect(installFailureText(undefined)).toBe('安装失败')
  })
})

describe('本地 ZIP 安装与依赖状态', () => {
  it('requests allow_build only while the build checkbox is checked', async () => {
    const fetcher = fixture()
    const wrapper = manager()
    await flushPromises()
    await upload(wrapper, 'first.zip')
    await wrapper.get('input[type="checkbox"]').setValue(true)
    await flushPromises()
    await upload(wrapper, 'second.zip')
    const urls = fetcher.mock.calls.map(call => call[0])
    expect(urls).toContain('/api/extensions/install')
    expect(urls).toContain('/api/extensions/install?allow_build=1')
  })

  it('shows the mapped Chinese text when the server refuses the package', async () => {
    fixture()
    const wrapper = manager()
    await flushPromises()
    state.installError = 'build_required'
    await upload(wrapper, 'missing.zip')
    expect(wrapper.text()).toContain('缺少当前平台的预编译依赖')
    expect(wrapper.text()).toContain('允许运行构建脚本')
  })

  it('distinguishes declared dependencies from materialized ones', async () => {
    fixture()
    const wrapper = manager()
    await flushPromises()
    expect(wrapper.text()).toContain('依赖尚未安装，请重新安装该插件的完整 ZIP。')
    expect(wrapper.text()).toContain('依赖已就绪')
    const declared = wrapper.findAll('article').filter(article => article.text().includes('依赖'))
    expect(declared).toHaveLength(2)
  })
})

describe('依赖镜像', () => {
  it('renders the read-only mirror rows and probe latencies', async () => {
    fixture()
    const wrapper = manager()
    await flushPromises()
    expect(wrapper.text()).toContain('Custom mirror · ' + mirrorUrl)
    expect(wrapper.text()).toContain('PyPI · ' + officialUrl)
    await button(wrapper, '测速').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('123 ms')
    expect(wrapper.text()).toContain('错误：network_failed')
  })

  it('trims custom lines, falls back to null for an empty list, and keeps https only', async () => {
    fixture()
    const wrapper = manager()
    await flushPromises()
    const area = wrapper.get('textarea[aria-label="自定义依赖镜像"]')
    await area.setValue('https://a.example\n\n  https://b.example  \n')
    await button(wrapper, '保存镜像').trigger('click')
    await flushPromises()
    expect(saves.at(-1)?.['dependency_indexes']).toEqual(['https://a.example', 'https://b.example'])
    expect(wrapper.text()).toContain('镜像设置已保存')

    await area.setValue('   ')
    await button(wrapper, '保存镜像').trigger('click')
    await flushPromises()
    expect(saves.at(-1)?.['dependency_indexes']).toBeNull()

    const count = saves.length
    await area.setValue('http://insecure.example')
    await button(wrapper, '保存镜像').trigger('click')
    await flushPromises()
    expect(saves).toHaveLength(count)
    expect(wrapper.text()).toContain('镜像地址无效，仅支持 https 地址')
  })

  it('reports a backend rejection when the saved value never takes effect', async () => {
    fixture()
    const wrapper = manager()
    await flushPromises()
    state.rejectIndex = true
    await wrapper.get('textarea[aria-label="自定义依赖镜像"]').setValue('https://a.example')
    await button(wrapper, '保存镜像').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('镜像地址无效，仅支持 https 地址')
    expect(wrapper.text()).not.toContain('镜像设置已保存')
  })

  it('binds the probe switch to the shared setting and saves it with the mirror list', async () => {
    fixture()
    const wrapper = manager()
    await flushPromises()
    const switcher = wrapper.get('button[data-switch]')
    expect(switcher.attributes('data-switch')).toBe('true')
    await switcher.trigger('click')
    await flushPromises()
    expect(settings.dependency_probe).toBe(false)
    expect(dirty.value).toBe(true)
    await button(wrapper, '保存镜像').trigger('click')
    await flushPromises()
    expect(saves.at(-1)?.['dependency_probe']).toBe(false)
  })
})
