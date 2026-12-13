import { describe, expect, it, vi } from 'vitest'
import { flushPromises, shallowMount } from '@vue/test-utils'
import { ref } from 'vue'
import StartupOverlay from '../../src/ohmymeme/presentation/frontend/main/components/StartupOverlay.vue'
import ImportMenu from '../../src/ohmymeme/presentation/frontend/main/components/ImportMenu.vue'
import SyncOverlay from '../../src/ohmymeme/presentation/frontend/main/components/SyncOverlay.vue'
import BackupGroup from '../../src/ohmymeme/presentation/frontend/settings-vue/features/backup/BackupGroup.vue'
import NetworkGroup from '../../src/ohmymeme/presentation/frontend/settings-vue/features/network/NetworkGroup.vue'

const backupMocks = vi.hoisted(() => ({ api: vi.fn(), warning: vi.fn() }))
vi.mock('../../src/ohmymeme/presentation/frontend/settings-vue/shared/bridge', () => ({ api: backupMocks.api }))
vi.mock('../../src/ohmymeme/presentation/frontend/settings-vue/shared/store', () => ({ showToast: vi.fn(), settings: {}, markDirty: vi.fn(), activeGroup: 'network' }))
vi.mock('../../src/ohmymeme/presentation/frontend/shared/extension-state', () => ({
  connectionKey: (row: { plugin_id: string }) => row.plugin_id,
  useConnectionState: () => ({
    canUse: ref(true), loading: ref(false), failure: ref(false), reason: ref(''),
    selected: ref({}), reference: networkConnection, connections: ref([]), targets: ref([]), ready: ref(true), refreshing: ref(false),
  }),
}))
vi.mock('naive-ui', async (importOriginal) => ({
  ...await importOriginal<typeof import('naive-ui')>(),
  useDialog: () => ({ warning: backupMocks.warning }),
}))
const networkConnection = ref({ plugin_id: 'store.one', service_id: 'object' })

describe('presentation block contracts', () => {
  it.each([false, true])('hides the startup animation immediately on click (fading=%s)', async (fading) => {
    const wrapper = shallowMount(StartupOverlay, {
      props: { visible: true, videoReady: true, videoSrc: '/video.mp4', background: '#000' },
      global: { stubs: { transition: false } },
    })
    const overlay = wrapper.get<HTMLElement>('#startup-anim')
    try {
      if (fading) {
        await wrapper.get('video').trigger('ended')
        expect(wrapper.emitted('dismiss')).toHaveLength(1)
        await wrapper.setProps({ visible: false })
        expect(overlay.classes()).toContain('startup-fade-leave-active')
      }

      await overlay.trigger('click')
      expect(overlay.element.style.display).toBe('none')
      expect(wrapper.emitted('dismiss')).toHaveLength(fading ? 2 : 1)
      if (!fading) {
        await wrapper.setProps({ visible: false })
        expect(wrapper.find('#startup-anim').exists()).toBe(false)
      }
    } finally {
      wrapper.unmount()
    }
  })

  it('emits import actions and group changes without owning state', async () => {
    const wrapper = shallowMount(ImportMenu, { props: { visible: true, pending: false, makeGroup: true }, global: { stubs: { Modal: { template: '<div><slot /></div>' } } } })
    const buttons = wrapper.findAllComponents({ name: 'Button' })
    buttons[1]!.vm.$emit('click')
    expect(wrapper.emitted('folder')).toHaveLength(1)
    wrapper.getComponent({ name: 'Checkbox' }).vm.$emit('update:checked', false)
    expect(wrapper.emitted('update:makeGroup')?.[0]).toEqual([false])
  })

  it('names the download preview and forwards sync actions', async () => {
    const wrapper = shallowMount(SyncOverlay, { props: { progressVisible: true, progressTitle: '下载中', progressFile: '', progressValue: 20, progressSpeed: '', doneVisible: false, doneTitle: '', doneDetail: '', preview: { direction: 'pull', approval: 'bound', target: 'test.store', transfer_candidates: 5, delete_count: 2, replace_count: 1 } }, global: { stubs: { Modal: { template: '<div><slot /></div>' } } } })
    await wrapper.get('#sync-progress-overlay').trigger('keydown.esc')
    expect(wrapper.emitted('hideProgress')).toHaveLength(1)
    const preview = wrapper.get('[aria-labelledby="sync-preview-title"]')
    expect(preview.text()).toContain('确认从远端下载')
    expect(preview.text()).toContain('计划删除本地独有文件 2 个')
    expect(preview.text()).toContain('test.store')
    await preview.trigger('keydown.esc')
    expect(wrapper.emitted('cancelWarning')).toHaveLength(1)
  })

  it('offers select all for uploads and resets the choice when switching to a download', async () => {
    const options = [{ value: 'one', label: '目标一' }, { value: 'two', label: '目标二' }]
    const wrapper = shallowMount(SyncOverlay, {
      props: {
        progressVisible: false, progressTitle: '', progressFile: '', progressValue: 0, progressSpeed: '',
        doneVisible: false, doneTitle: '', doneDetail: '', preview: null, targetPicker: { direction: 'push', options },
      },
      global: { renderStubDefaultSlot: true, stubs: { Modal: { template: '<div><slot /></div>' } } },
    })
    const picker = () => wrapper.get('[aria-labelledby="sync-target-title"]')
    const button = (text: string) => picker().findAllComponents({ name: 'Button' }).find((node: { text(): string }) => node.text() === text)!
    try {
      expect(button('继续上传').props('disabled')).toBe(true)
      button('全选').vm.$emit('click')
      await flushPromises()
      expect(picker().getComponent({ name: 'CheckboxGroup' }).props('value')).toEqual(['one', 'two'])
      button('继续上传').vm.$emit('click')
      expect(wrapper.emitted('confirmTargets')).toEqual([[['one', 'two']]])

      await wrapper.setProps({ targetPicker: { direction: 'pull', options } })
      expect(button('全选')).toBeUndefined()
      expect(button('继续下载').props('disabled')).toBe(true)
      picker().getComponent({ name: 'RadioGroup' }).vm.$emit('update:value', 'two')
      await flushPromises()
      button('继续下载').vm.$emit('click')
      expect(wrapper.emitted('confirmTargets')).toEqual([[['one', 'two']], [['two']]])
      await picker().trigger('keydown.esc')
      expect(wrapper.emitted('cancelTargets')).toHaveLength(1)
    } finally {
      wrapper.unmount()
    }
  })

  it('checks filenames without saving settings and invalidates an orphan scan when the target changes', async () => {
    backupMocks.api.mockReset()
    backupMocks.api.mockImplementation(async (method: string, deleteFiles: boolean) => {
      if (method === 'check_sync_status') return { synced: true, local_count: 1, remote_count: 1 }
      if (!deleteFiles) return { orphans: ['stray.png'], target: 'store.one', approval: 'scan-bound' }
      return { removed: 0, failed: 1 }
    })
    const wrapper = shallowMount(NetworkGroup, {
      global: { renderStubDefaultSlot: true, stubs: { Modal: { template: '<div><slot /><slot name="action" /></div>' } } },
    })
    const button = (text: string) => wrapper.findAllComponents({ name: 'Button' }).find(node => node.text() === text)!
    try {
      button('检查文件名差异').vm.$emit('click')
      await flushPromises()
      expect(wrapper.text()).toContain('本地与远端文件名一致')
      expect(backupMocks.api.mock.calls).toEqual([['check_sync_status']])
      expect(wrapper.getComponent({ name: 'Select' }).props('inputProps')).toMatchObject({ 'aria-labelledby': 'sync-connection-label' })
      expect(wrapper.getComponent({ name: 'InputNumber' }).props('inputProps')).toMatchObject({ id: 'sync-threads' })
      button('扫描云端孤儿文件').vm.$emit('click')
      await flushPromises()
      expect(backupMocks.api).toHaveBeenCalledWith('get_remote_orphans')
      button('确认清理范围').vm.$emit('click')
      await flushPromises()
      expect(wrapper.text()).toContain('stray.png')
      networkConnection.value = { plugin_id: 'store.two', service_id: 'object' }
      await flushPromises()
      expect(wrapper.text()).not.toContain('stray.png')
      button('删除已列出的文件').vm.$emit('click')
      expect(backupMocks.api).not.toHaveBeenCalledWith('get_remote_orphans', true, 'scan-bound')
    } finally {
      wrapper.unmount()
    }
  })

  it('serializes backup selection, confirmation and restore', async () => {
    const name = 'OhMyMeme-backup-example.zip'
    const externalPath = 'D:\\backups\\external.zip'
    let picked: { ok: false; cancelled: true } | { ok: true; path: string } = { ok: false, cancelled: true }
    backupMocks.warning.mockClear()
    backupMocks.api.mockImplementation(async (method: string) => {
      if (method === 'backup_get_info') return { ok: true, backups: [{ name, size: 1 }] }
      if (method === 'backup_pick_zip') return picked
      return { ok: true }
    })
    const wrapper = shallowMount(BackupGroup, { global: { renderStubDefaultSlot: true } })
    try {
      await flushPromises()
      const buttons = wrapper.findAllComponents({ name: 'Button' })
      const listed = buttons.find(button => button.attributes('aria-label') === `恢复 ${name}`)!
      const external = buttons.find(button => button.text() === '选择备份 ZIP…')!

      external.vm.$emit('click')
      external.vm.$emit('click')
      await flushPromises()
      expect(backupMocks.api.mock.calls.filter(([method]) => method === 'backup_pick_zip')).toHaveLength(1)
      expect(backupMocks.warning).not.toHaveBeenCalled()

      listed.vm.$emit('click')
      external.vm.$emit('click')
      expect(backupMocks.warning).toHaveBeenCalledOnce()
      backupMocks.warning.mock.lastCall![0].onAfterLeave()
      await flushPromises()
      expect(backupMocks.api).not.toHaveBeenCalledWith('backup_restore_listed', name)

      picked = { ok: true, path: externalPath }
      external.vm.$emit('click')
      await flushPromises()
      expect(backupMocks.warning.mock.lastCall![0].content).toContain('external.zip')
      backupMocks.warning.mock.lastCall![0].onAfterLeave()
      await flushPromises()
      expect(backupMocks.api).not.toHaveBeenCalledWith('backup_restore', externalPath)

      listed.vm.$emit('click')
      const confirm = backupMocks.warning.mock.lastCall![0]
      confirm.onPositiveClick()
      await flushPromises()
      expect(backupMocks.api).not.toHaveBeenCalledWith('backup_restore_listed', name)
      confirm.onAfterLeave()
      await flushPromises()
      expect(backupMocks.api.mock.calls.filter(([method]) => method === 'backup_restore_listed')).toEqual([
        ['backup_restore_listed', name],
      ])
      expect(wrapper.getComponent({ name: 'Modal' }).props('show')).toBe(true)
      external.vm.$emit('click')
      expect(backupMocks.warning).toHaveBeenCalledTimes(3)
    } finally {
      wrapper.unmount()
    }
  })
})
