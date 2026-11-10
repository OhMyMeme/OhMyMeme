import { describe, expect, it } from 'vitest'
import { shallowMount } from '@vue/test-utils'
import StartupOverlay from '../../src/ohmymeme/presentation/frontend/main/components/StartupOverlay.vue'
import ImportMenu from '../../src/ohmymeme/presentation/frontend/main/components/ImportMenu.vue'
import SyncOverlay from '../../src/ohmymeme/presentation/frontend/main/components/SyncOverlay.vue'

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
})
