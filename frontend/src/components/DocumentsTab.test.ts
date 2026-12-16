import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import PrimeVue from 'primevue/config'
import ConfirmationService from 'primevue/confirmationservice'
import ToastService from 'primevue/toastservice'
import Tooltip from 'primevue/tooltip'

import { api } from '../api'
import type { WorkspaceSummary } from '../types'
import DocumentsTab from './DocumentsTab.vue'

const { send } = vi.hoisted(() => ({ send: vi.fn() }))
vi.mock('../composables/useAssistantChat', () => ({
  useAssistantChat: () => ({ createChat: vi.fn(), send }),
}))
vi.mock('../composables/useAgentRun', () => ({
  useAgentRun: () => ({
    state: {}, launchMode: { value: 'auto' }, openPanel: vi.fn(), onWorkspaceInvalidated: vi.fn(),
  }),
  TERMINAL_STATUSES: ['completed'],
}))

const policy = { id: 'D1', file: 'D1.txt', source: 'Policy.txt', title: 'Policy', category: 'policy', text_state: 'extracted', pages: 1 }
const receipt = { ...policy, id: 'D2', file: 'D2.txt', category: 'evidence', source: 'Receipt.txt', title: 'Receipt' }

async function render(doc?: string, detail = {}, status = {}) {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
  vi.spyOn(api, 'get').mockImplementation(async url => {
    if (url.endsWith('/documents')) return { items: [{ ...policy, ...status }, receipt] } as never
    if (url.endsWith('/analysis')) return { document_id: doc, review: {}, status, ...detail } as never
    return { pages: [], items: [] } as never
  })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/plan/:id', component: DocumentsTab }],
  })
  await router.push({ path: '/plan/demo', query: { tab: 'documents', doc } })
  const wrapper = mount(DocumentsTab, {
    props: { workspace: { id: 'demo', kind: 'audit_plan' } as WorkspaceSummary },
    global: {
      plugins: [router, PrimeVue, ConfirmationService, ToastService],
      directives: { tooltip: Tooltip },
      stubs: {
        Select: true, VisionSettingsDrawer: true, MarkdownEditor: true,
        DocumentControls: true, UiOverflowMenu: true,
      },
    },
  })
  await flushPromises()
  return wrapper
}

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  send.mockReset()
})

describe('Annual Plan document readings', () => {
  it.each(['inventory', 'reader'])('starts a scoped reading from the %s', async view => {
    const wrapper = await render(view === 'reader' ? 'D1' : undefined)
    await wrapper.get(view === 'reader' ? '.ui-empty-state__actions button' : '.pipeline button').trigger('click')
    await flushPromises()
    expect(send).toHaveBeenCalledWith(expect.any(String), 'act', 'auto', {
      command: 'analyze_documents', source: 'tab_button',
      runContext: { document_ids: ['D1'], action: 'analyze' },
    })
    expect(api.get).not.toHaveBeenCalledWith(expect.stringContaining('/documents/vocabulary'))
    wrapper.unmount()
  })

  const reading = {
    id: 'plan', reading_profile: 'annual_planning',
    summary_markdown: '## Outlook and indicators',
    audit_notes_markdown: '- If imports are material, costs could rise. Which units import inputs?',
    citations: [], coverage: { state: 'complete' },
  }

  it('presents planning implications and the questions editor', async () => {
    const wrapper = await render('D1', { effective: reading, generated: reading })
    expect(wrapper.text()).toContain('1 planning implication')
    expect(wrapper.text()).toContain('Which units import inputs?')
    expect(wrapper.text()).not.toContain('AI noted')
    await wrapper.get('.observations-head button').trigger('click')
    expect(wrapper.text()).toContain('Planning implications')
    expect(wrapper.text()).not.toContain('control-test evidence')
    wrapper.unmount()
  })

  it('keeps a no-implications response out of the count', async () => {
    const quiet = { ...reading, audit_notes_markdown: 'No specific planning implications identified.' }
    const wrapper = await render('D1', { effective: quiet, generated: quiet })
    expect(wrapper.find('.observations-card').exists()).toBe(false)
    wrapper.unmount()
  })

  it('can compare an annual planning candidate while the earlier reading is stale', async () => {
    const old = { ...reading, id: 'old', reading_profile: undefined, audit_notes_markdown: 'Earlier observation' }
    const candidate = {
      ...reading, summary_markdown: 'Higher import prices. [ac01-c1]',
      citations: [{ id: 'ac01-c1', page: 1, excerpt: 'Prices increased.' }],
    }
    const wrapper = await render('D1', { effective: old, generated: old, candidate }, {
      analysis_validity_state: 'stale', candidate_analysis_id: reading.id, planning_candidate_current: true,
    })
    expect(wrapper.text()).toContain('A planning reading is ready')
    await wrapper.get('.strip.info button').trigger('click')
    const comparison = wrapper.get('.candidate-compare')
    expect(comparison.text()).toContain('Planning implications')
    expect(comparison.text()).toContain('Which units import inputs?')
    expect(comparison.text()).toContain('Accept it as the reading')
    expect(comparison.text()).not.toContain('Earlier observation')
    await comparison.get('a[href="#cite-ac01-c1"]').trigger('click')
    expect(comparison.get('blockquote').text()).toContain('Prices increased.')
    wrapper.unmount()
  })

  it('explains why a receipt has no reading or evidence schema actions', async () => {
    const wrapper = await render('D2')
    expect(wrapper.text()).toContain('Transaction evidence is analysed in audit engagements')
    expect(wrapper.text()).not.toContain('Analyse document')
    expect(wrapper.find('.ai-class-type-btn').exists()).toBe(false)
    wrapper.unmount()
  })
})
