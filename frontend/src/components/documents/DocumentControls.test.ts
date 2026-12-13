import { mount } from '@vue/test-utils'
import PrimeVue from 'primevue/config'
import { describe, expect, it } from 'vitest'

import type { AuditDocument } from '../../types'
import DocumentControls from './DocumentControls.vue'

function controls() {
  return mount(DocumentControls, {
    props: {
      workspaceId: 'W', document: { id: 'D', sha1: 'v1' } as AuditDocument,
      page: 3, pages: 8, pdf: true, paged: true, sheet: true, zoom: 'width', scale: 83,
    },
    global: { plugins: [PrimeVue], directives: { tooltip: {} }, stubs: { Popover: true } },
  })
}

describe('Document controls', () => {
  it('jumps directly to a valid page and clamps out-of-range input', async () => {
    const wrapper = controls()
    const input = wrapper.get('input')
    await input.setValue('unknown')
    expect(input.element.value).toBe('3')
    await input.setValue('99')
    await input.setValue('-1')
    await input.setValue('5')
    expect(wrapper.emitted('update:page')).toEqual([[8], [1], [5]])
    wrapper.unmount()
  })

  it('steps out of fit mode from the displayed size and offers fit page only for sheets', async () => {
    const wrapper = controls()
    await wrapper.get('[aria-label="Zoom in"]').trigger('click')
    await wrapper.get('[aria-label="Zoom out"]').trigger('click')
    expect(wrapper.emitted('update:zoom')).toEqual([['90'], ['75']])
    await wrapper.setProps({ sheet: false, paged: false })
    expect(wrapper.find('input').exists()).toBe(false)
    expect(wrapper.find('option[value=page]').exists()).toBe(false)
    wrapper.unmount()
  })
})
