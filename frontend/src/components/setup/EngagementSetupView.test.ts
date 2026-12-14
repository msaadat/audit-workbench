import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import PrimeVue from 'primevue/config'
import ConfirmationService from 'primevue/confirmationservice'
import ToastService from 'primevue/toastservice'

import { api } from '../../api'
import type { WorkspaceSummary } from '../../types'
import EngagementSetupView from './EngagementSetupView.vue'

async function render(query: Record<string, string> = {}) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/workspace/:id/setup', component: EngagementSetupView }],
  })
  await router.push({ path: '/workspace/demo/setup', query })
  const wrapper = mount(EngagementSetupView, {
    props: { workspace: { id: 'demo', revision: 1 } as WorkspaceSummary },
    global: {
      plugins: [router, PrimeVue, ConfirmationService, ToastService],
      stubs: {
        CriteriaSources: {
          props: ['workspaceId'],
          template: '<div class="criteria-sources-stub">{{ workspaceId }}</div>',
        },
        Dialog: {
          props: ['visible', 'header'],
          template: '<div v-if="visible" class="dialog-stub"><h3>{{ header }}</h3><slot /></div>',
        },
      },
    },
  })
  await flushPromises()
  return { wrapper, router }
}

beforeEach(() => {
  vi.restoreAllMocks()
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  vi.spyOn(api, 'get').mockImplementation(async url => {
    if (url.endsWith('/planning?view=memo')) {
      return { planning: { context: { entity: 'Acme Corp', period: 'FY26' } } } as never
    }
    if (url.includes('/templates/')) {
      const name = url.split('/templates/')[1]
      return {
        name,
        source: name === 'finding' ? 'workspace' : 'default',
        markdown: `# ${name}\nDefault body`,
      } as never
    }
    if (url.includes('/knowledge-packs/search')) {
      return { items: [{ citation: 'Methodology §2', excerpt: 'Sample size guidance' }] } as never
    }
    if (url.endsWith('/knowledge-packs')) {
      return {
        items: [{ id: 'kp1', name: 'Firm Sampling Guide', scope: 'reusable', version: 2, updated: '2026-04-01' }],
      } as never
    }
    return {} as never
  })
})

describe('EngagementSetupView', () => {
  it('loads and saves the engagement brief alongside CriteriaSources on the Scope tab', async () => {
    const patchSpy = vi.spyOn(api, 'patch').mockResolvedValue({} as never)
    const { wrapper } = await render()

    expect(wrapper.find('.criteria-sources-stub').text()).toBe('demo')
    const inputs = wrapper.findAll('.brief-grid input')
    expect((inputs[0].element as HTMLInputElement).value).toBe('Acme Corp')
    expect((inputs[1].element as HTMLInputElement).value).toBe('FY26')

    await inputs[0].setValue('Global Bank')
    await wrapper.find('.brief-form').trigger('submit')
    await flushPromises()

    expect(patchSpy).toHaveBeenCalledWith('/api/workspaces/demo/planning', {
      context: { entity: 'Global Bank', period: 'FY26' },
    })
    wrapper.unmount()
  })

  it('lists all 8 templates, switches between them, and saves or resets overrides', async () => {
    const putSpy = vi.spyOn(api, 'put').mockResolvedValue({
      name: 'finding',
      source: 'workspace',
      markdown: '## Condition\n## Criteria',
    } as never)
    const { wrapper, router } = await render({ tab: 'templates', template: 'finding' })

    expect(wrapper.findAll('.template-item')).toHaveLength(8)
    expect(wrapper.get('.template-head h2').text()).toBe('Finding narrative')
    expect(wrapper.text()).toContain('Workspace override')

    await wrapper.find('textarea').setValue('## Condition\n## Criteria')
    await wrapper.findAll('button').find(button => button.text().includes('Save template'))!.trigger('click')
    await flushPromises()

    expect(putSpy).toHaveBeenCalledWith('/api/workspaces/demo/templates/finding', {
      markdown: '## Condition\n## Criteria',
      reset: false,
    })

    await wrapper.findAll('.template-item')[0].trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ tab: 'templates', template: 'apm' })
    wrapper.unmount()
  })

  it('lists and searches knowledge packs on the Knowledge packs tab', async () => {
    const { wrapper } = await render({ tab: 'knowledge' })

    expect(wrapper.findAll('.pack-row')).toHaveLength(1)
    expect(wrapper.text()).toContain('Firm Sampling Guide')

    await wrapper.find('input[type="search"]').setValue('sampling')
    await wrapper.findAll('button').find(button => button.text().includes('Search'))!.trigger('click')
    await flushPromises()

    expect(api.get).toHaveBeenCalledWith('/api/workspaces/demo/knowledge-packs/search?q=sampling')
    expect(wrapper.text()).toContain('Methodology §2')
    expect(wrapper.text()).toContain('Sample size guidance')
    wrapper.unmount()
  })
})
