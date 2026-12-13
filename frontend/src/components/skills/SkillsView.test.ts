import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { ref } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import PrimeVue from 'primevue/config'
import ConfirmationService from 'primevue/confirmationservice'
import ToastService from 'primevue/toastservice'

import { api } from '../../api'
import type { WorkspaceSummary } from '../../types'
import SkillsView from './SkillsView.vue'

const openRunMock = vi.fn().mockResolvedValue(undefined)
const openPanelMock = vi.fn()

vi.mock('../../composables/useAgentRun', () => ({
  useAgentRun: () => ({
    isActive: ref(false),
    openRun: openRunMock,
    openPanel: openPanelMock,
  }),
}))

const SKILLS = [
  {
    name: 'approval-limits',
    scope: 'workspace',
    description: 'Check invoices against delegation of authority limits.',
    mode: 'script',
    version: 'v1',
    versions: 1,
    status: 'accepted',
  },
  {
    name: 'contract-summary',
    scope: 'reusable',
    description: 'Extract renewal dates and termination clauses.',
    mode: 'single',
    version: 'v1',
    versions: 1,
    status: 'draft',
  },
]

async function render(query: Record<string, string> = {}) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/workspace/:id/skills', component: SkillsView },
      { path: '/workspace/:id/files', component: { template: '<div />' } },
    ],
  })
  await router.push({ path: '/workspace/demo/skills', query })
  const wrapper = mount(SkillsView, {
    props: { workspace: { id: 'demo', revision: 1 } as WorkspaceSummary },
    global: {
      plugins: [router, PrimeVue, ConfirmationService, ToastService],
      stubs: {
        SkillPanel: {
          props: ['workspaceId', 'name'],
          template: '<div class="skill-panel-stub">{{ name }}</div>',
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
  openRunMock.mockClear()
  openPanelMock.mockClear()
  vi.spyOn(api, 'get').mockResolvedValue({ items: SKILLS } as never)
})

describe('SkillsView', () => {
  it('lists skills, filters by search, and opens a skill detail in SkillPanel', async () => {
    const { wrapper, router } = await render()
    expect(wrapper.findAll('.skill-row')).toHaveLength(2)
    expect(wrapper.text()).toContain('2 skills · 1 awaiting acceptance')

    await wrapper.find('input[type="search"]').setValue('contract')
    expect(wrapper.findAll('.skill-row')).toHaveLength(1)
    expect(wrapper.get('.skill-row__name').text()).toBe('contract-summary')

    await wrapper.get('.skill-row').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ skill: 'contract-summary' })
    expect(wrapper.get('.skill-panel-stub').text()).toBe('contract-summary')
    wrapper.unmount()
  })

  it('creates a new skill via PUT /skills and selects it', async () => {
    const putSpy = vi.spyOn(api, 'put').mockResolvedValue({ name: 'vendor-check' } as never)
    const { wrapper, router } = await render()

    await wrapper.findAll('button').find(button => button.text().includes('New skill'))!.trigger('click')
    await flushPromises()
    const dialog = wrapper.get('.dialog-stub')
    await dialog.find('input').setValue('Vendor Check')
    await dialog.find('textarea').setValue('Compare vendor master against payments.')
    await dialog.find('form').trigger('submit')
    await flushPromises()

    expect(putSpy).toHaveBeenCalledWith(
      '/api/workspaces/demo/skills',
      expect.objectContaining({
        scope: 'workspace',
        skill_md: expect.stringContaining('name: vendor-check'),
      }),
    )
    expect(router.currentRoute.value.query).toEqual({ skill: 'vendor-check' })
    wrapper.unmount()
  })

  it('runs the selected skill via POST /skills/:name/run and opens the agent run', async () => {
    const postSpy = vi.spyOn(api, 'post').mockResolvedValue({ id: 'run_99' } as never)
    const { wrapper } = await render({ skill: 'approval-limits' })

    await wrapper.findAll('button').find(button => button.text().includes('Run skill'))!.trigger('click')
    await flushPromises()
    const dialog = wrapper.get('.dialog-stub')
    await dialog.find('textarea').setValue('Focus on Q4 invoices')
    await dialog.find('input').setValue('table:claims, document:D1')
    await dialog.find('form').trigger('submit')
    await flushPromises()

    expect(postSpy).toHaveBeenCalledWith('/api/workspaces/demo/skills/approval-limits/run', {
      instruction: 'Focus on Q4 invoices',
      inputs: ['table:claims', 'document:D1'],
    })
    expect(openRunMock).toHaveBeenCalledWith('run_99')
    expect(openPanelMock).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })
})
