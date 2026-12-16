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

async function render(doc?: string) {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
  vi.spyOn(api, 'get').mockImplementation(async url => {
    if (url.endsWith('/documents')) return { items: [policy, receipt] } as never
    if (url.endsWith('/analysis')) return { document_id: doc, review: {}, status: {} } as never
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
        Select: true, VisionSettingsDrawer: true, MarkdownView: true, MarkdownEditor: true,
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

  it('explains why a receipt has no reading or evidence schema actions', async () => {
    const wrapper = await render('D2')
    expect(wrapper.text()).toContain('Transaction evidence is analysed in audit engagements')
    expect(wrapper.text()).not.toContain('Analyse document')
    expect(wrapper.find('.ai-class-type-btn').exists()).toBe(false)
    wrapper.unmount()
  })
})
