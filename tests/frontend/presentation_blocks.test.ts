import { describe, expect, it, vi } from 'vitest'
import { flushPromises, shallowMount } from '@vue/test-utils'
import StartupOverlay from '../../src/ohmymeme/presentation/frontend/main/components/StartupOverlay.vue'
import ImportMenu from '../../src/ohmymeme/presentation/frontend/main/components/ImportMenu.vue'
import SyncOverlay from '../../src/ohmymeme/presentation/frontend/main/components/SyncOverlay.vue'
import BackupGroup from '../../src/ohmymeme/presentation/frontend/settings-vue/features/backup/BackupGroup.vue'

const backupMocks = vi.hoisted(() => ({ api: vi.fn(), warning: vi.fn() }))
vi.mock('../../src/ohmymeme/presentation/frontend/settings-vue/shared/bridge', () => ({ api: backupMocks.api }))
vi.mock('../../src/ohmymeme/presentation/frontend/settings-vue/shared/store', () => ({ showToast: vi.fn() }))
vi.mock('naive-ui', async (importOriginal) => ({
  ...await importOriginal<typeof import('naive-ui')>(),
  useDialog: () => ({ warning: backupMocks.warning }),
}))

describe('presentation block contracts', () => {
  it('forwards startup video completion and click to the parent', async () => {
    const wrapper = shallowMount(StartupOverlay, { props: { visible: true, videoReady: true, videoSrc: '/video.mp4', background: '#000' } })
    await wrapper.get('video').trigger('ended')
    await wrapper.get('#startup-anim').trigger('click')
    expect(wrapper.emitted('dismiss')).toHaveLength(2)
  })

  it('emits import actions and group changes without owning state', async () => {
    const wrapper = shallowMount(ImportMenu, { props: { visible: true, pending: false, makeGroup: true }, global: { stubs: { Modal: { template: '<div><slot /></div>' } } } })
    const buttons = wrapper.findAllComponents({ name: 'Button' })
    buttons[1]!.vm.$emit('click')
    expect(wrapper.emitted('folder')).toHaveLength(1)
    wrapper.getComponent({ name: 'Checkbox' }).vm.$emit('update:checked', false)
    expect(wrapper.emitted('update:makeGroup')?.[0]).toEqual([false])
  })

  it('forwards sync actions and warning preference', async () => {
    const wrapper = shallowMount(SyncOverlay, { props: { progressVisible: true, progressTitle: '上传中', progressFile: '', progressValue: 20, progressPct: '20%', progressSpeed: '', doneVisible: false, doneTitle: '', doneDetail: '', warningVisible: true, warnHide: false }, global: { stubs: { Modal: { template: '<div><slot /></div>' } } } })
    await wrapper.get('#sync-progress-overlay').trigger('keydown.esc')
    expect(wrapper.emitted('hideProgress')).toHaveLength(1)
    wrapper.getComponent({ name: 'Checkbox' }).vm.$emit('update:checked', true)
    expect(wrapper.emitted('update:warnHide')?.[0]).toEqual([true])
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
