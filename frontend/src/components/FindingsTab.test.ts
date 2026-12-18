import { flushPromises, mount } from '@vue/test-utils'
import * as PrimeVueConfirm from 'primevue/useconfirm'
import * as PrimeVueToast from 'primevue/usetoast'
import { describe, expect, it, vi } from 'vitest'

import PrimeVue from 'primevue/config'

import { api } from '../api'
import type { AuditFinding, FindingsPayload, WorkspaceSummary } from '../types'
import FindingsTab from './FindingsTab.vue'

const PrimeVueConfirmSymbol = (
  PrimeVueConfirm as unknown as { PrimeVueConfirmSymbol: symbol }
).PrimeVueConfirmSymbol
const PrimeVueToastSymbol = (
  PrimeVueToast as unknown as { PrimeVueToastSymbol: symbol }
).PrimeVueToastSymbol

const { navReplace, routeState, events } = vi.hoisted(() => ({
  navReplace: vi.fn(),
  events: { invalidate: () => {} },
  routeState: { query: {} as Record<string, string>, params: { id: 'WS-1' } },
}))

vi.mock('vue-router', async () => {
  const actual = await vi.importActual<typeof import('vue-router')>('vue-router')
  return { ...actual, useRoute: () => routeState }
})

vi.mock('../composables/useWorkspaceNavigation', () => ({
  useWorkspaceNav: () => ({ replace: navReplace, push: vi.fn() }),
}))

vi.mock('../composables/useAgentRun', async () => {
  const { ref } = await import('vue')
  return {
    useAgentRun: () => ({
      isActive: ref(false),
      launchMode: ref('auto'),
      state: { panelMode: 'closed', status: { configured: true } },
      openPanel: vi.fn(),
      togglePanel: vi.fn(),
      onWorkspaceInvalidated: (listener: () => void) => { events.invalidate = listener; return () => {} },
    }),
  }
})

const assistant = vi.hoisted(() => ({ createChat: vi.fn(), send: vi.fn() }))

vi.mock('../composables/useAssistantChat', () => ({
  useAssistantChat: () => ({ state: { busy: false }, ...assistant }),
}))

globalThis.ResizeObserver ??= class {
  observe() {} unobserve() {} disconnect() {}
} as unknown as typeof ResizeObserver

// The real Select binds a matchMedia listener on mount, which jsdom has not
// implemented; the severity picker only needs to hold a value here.
vi.mock('primevue/select', () => ({
  default: {
    props: ['modelValue', 'options'],
    emits: ['update:modelValue'],
    template: '<button class="select-stub" @click="$emit(\'update:modelValue\', \'critical\')">{{ modelValue }}</button>',
  },
}))

/** A Popover that renders inline, so what it holds is reachable in the DOM. */
vi.mock('primevue/popover', () => ({
  default: {
    template: '<div class="popover"><slot /></div>',
    methods: {
      toggle(this: { $emit: (event: string) => void }) { this.$emit('show') },
      hide(this: { $emit: (event: string) => void }) { this.$emit('hide') },
    },
  },
}))

function finding(id: string, overrides: Partial<AuditFinding> = {}): AuditFinding {
  return {
    id, semantic_id: id, created_by: 'agent', agent_run_id: null,
    title: `Finding ${id}`, severity: 'high',
    narrative: '## Condition\n\nApprovals exceeded the limit.\n\n## Root Cause\n\n',
    management_response: 'Management accepts the point.',
    rcm_refs: ['RCM-1'], test_refs: ['DAT-1'], procedure_refs: [],
    execution_refs: ['datatest:DAT-1'],
    evidence_refs: [{ id: 'EV-1', source_kind: 'datatest', source_id: 'DAT-1', source_sha1: 'b20d295d99' }],
    evidence_warnings: [],
    cause_pending: false, auditor_confirmed: true, source: 'agent',
    created: '2026-09-01T19:02:00Z', updated: '2026-09-03T11:54:00Z',
    ...overrides,
  } as AuditFinding
}

function payload(items: AuditFinding[]): FindingsPayload {
  return {
    items,
    rcm: [{ id: 'RCM-1', risk: 'Commitments made outside delegated authority' }],
    procedures: [], data_tests: [], document_tests: [],
    rollups: { by_rcm: {}, by_procedure: {} },
    evidence_options: [],
  } as unknown as FindingsPayload
}

const workspace = { id: 'WS-1', name: 'Procurement' } as WorkspaceSummary

async function mountTab(items: AuditFinding[], extra: Partial<FindingsPayload> = {}) {
  vi.spyOn(api, 'get').mockResolvedValue({ ...payload(items), ...extra })
  const wrapper = mount(FindingsTab, {
    props: { workspace },
    global: {
      plugins: [PrimeVue],
      provide: {
        [PrimeVueToastSymbol]: { add: vi.fn() },
        [PrimeVueConfirmSymbol]: { require: vi.fn(), close: vi.fn() },
      },
      stubs: { EvidenceAnchorDialog: true, ProvenanceRail: true, MarkdownEditor: true },
    },
  })
  await flushPromises()
  return wrapper
}

describe('FindingsTab', () => {
  it('loads evidence on demand, allows retry and excludes existing links', async () => {
    const wrapper = await mountTab([finding('F-1')])
    const get = vi.mocked(api.get)
    expect(get).toHaveBeenCalledWith('/api/workspaces/WS-1/findings?compact=true')
    expect(get.mock.calls.some(([url]) => url.endsWith('/evidence-options'))).toBe(false)
    get.mockRejectedValueOnce(new Error('unavailable')).mockResolvedValueOnce({ items: [
      { anchor: { id: 'EV-1' }, label: 'Already linked' },
      { anchor: { id: 'EV-2' }, label: 'Another test' },
    ] })
    await wrapper.findAll('button').find(button => button.text() === 'Add evidence')!.trigger('click')
    await flushPromises()
    expect(get).toHaveBeenCalledWith('/api/workspaces/WS-1/findings/evidence-options', expect.anything())
    expect(wrapper.get('.evidence-picker').text()).toContain('Retry')
    await wrapper.get('.evidence-picker button').trigger('click')
    await flushPromises()
    expect(wrapper.get('.evidence-picker').text()).toBe('Another test')
    wrapper.unmount()
  })

  it('preserves a response being edited during background invalidation', async () => {
    const wrapper = await mountTab([finding('F-1')])
    await wrapper.get('[aria-label="Management response"] .part-bar button').trigger('click')
    const response = wrapper.get('textarea')
    await response.setValue('An unsaved reply')
    vi.mocked(api.get).mockClear()
    events.invalidate()
    await flushPromises()
    expect(api.get).not.toHaveBeenCalled()
    expect((response.element as HTMLTextAreaElement).value).toBe('An unsaved reply')
    wrapper.unmount()
  })

  it('clears a search independently and resets filters from an empty register', async () => {
    const wrapper = await mountTab([finding('F-1'), finding('F-2', { auditor_confirmed: false })])
    const search = wrapper.get('input[aria-label="Search findings"]')
    const rows = () => wrapper.findAll('.list-body .row')
    await wrapper.findAll('.chip').find(chip => chip.text().includes('Unconfirmed'))!.trigger('click')
    await search.setValue('absent')
    expect(rows()).toHaveLength(0)
    await wrapper.get('[aria-label="Clear search"]').trigger('click')
    expect(rows()).toHaveLength(1)
    expect(rows()[0].text()).toContain('F-2')
    await search.setValue('absent')
    await wrapper.get('.list-body .empty button').trigger('click')
    expect(rows()).toHaveLength(2)
    expect((search.element as HTMLInputElement).value).toBe('')
  })

  it('opens a new finding at the top and marks its register row as current', async () => {
    const wrapper = await mountTab([finding('F-1'), finding('F-2')])
    wrapper.get('.detail-body').element.scrollTop = 180
    await wrapper.findAll('.list-body .row')[1].trigger('click')
    expect(wrapper.get('.detail-body').element.scrollTop).toBe(0)
    expect(wrapper.get('.row[aria-current="true"]').text()).toContain('F-2')
  })

  it('discards title and severity edits on cancel without moving the register row', async () => {
    const wrapper = await mountTab([finding('F-1')])
    const menu = wrapper.findAllComponents({ name: 'UiOverflowMenu' })
      .find(node => node.props('tooltip') === 'Finding actions')!
    const items = menu.props('items') as Array<{ label: string; command: () => void }>
    items.find(item => item.label === 'Edit title and severity')!.command()
    await flushPromises()
    await wrapper.get('.head-edit input').setValue('Unsaved changes')
    await wrapper.get('.head-edit .select-stub').trigger('click')
    expect(wrapper.get('.group .severity').text()).toBe('High')
    await wrapper.findAll('.head-edit button').find(btn => btn.text() === 'Cancel')!.trigger('click')
    expect(wrapper.get('.detail-title').text()).toBe('Finding F-1')
    expect(wrapper.get('.detail-meta .sev').text()).toBe('High')
  })

  it('groups the list by severity and says what each finding still owes', async () => {
    const wrapper = await mountTab([
      finding('F-1', { severity: 'critical', rcm_refs: [], cause_pending: true }),
      finding('F-2'),
    ])

    expect(wrapper.findAll('.group .severity').map(node => node.text()))
      .toEqual(['Critical', 'High'])
    const rows = wrapper.findAll('.list-body .row')
    // The first thing owed, and no id.
    expect(rows[0].find('.meta').text()).toBe('No risk')
    // A finding owing nothing says nothing, and is marked ready.
    expect(rows[1].find('.meta').exists()).toBe(false)
    expect(rows[1].find('.done').exists()).toBe(true)
  })

  it('does not repeat on every row what every finding owes', async () => {
    const wrapper = await mountTab([
      finding('F-1', { management_response: '', rcm_refs: [] }),
      finding('F-2', { management_response: '' }),
    ])

    const metas = wrapper.findAll('.list-body .row').map(row => row.find('.meta'))
    expect(metas[0].text()).toBe('No risk')
    expect(metas[1].exists()).toBe(false)
  })

  it('renders the narrative as the document the report copies, not an editor', async () => {
    const wrapper = await mountTab([finding('F-1')])

    expect(wrapper.findAll('.narrative h3').map(node => node.text()))
      .toEqual(['Condition', 'Root Cause'])
    expect(wrapper.find('.narrative').text()).toContain('Approvals exceeded the limit.')
    expect(wrapper.findComponent({ name: 'MarkdownEditor' }).exists()).toBe(false)
  })

  it('states the deferred root cause on the section it defers, and opens the editor there', async () => {
    const wrapper = await mountTab([finding('F-1', { cause_pending: true })])

    const pending = wrapper.find('.narrative .pending')
    expect(pending.text()).toContain('omitted from the report until recorded')

    await pending.find('button').trigger('click')
    expect(wrapper.findComponent({ name: 'MarkdownEditor' }).exists()).toBe(true)
  })

  it('marks a confirmed finding on its title, and says once what keeps it out of the report', async () => {
    const wrapper = await mountTab([finding('F-1', { rcm_refs: [], cause_pending: true })])

    expect(wrapper.find('.detail-title .confirmed-mark').attributes('data-ready')).toBe('false')
    const held = wrapper.find('[data-testid="held-out"]').text()
    expect(held).toContain('no risk')
    expect(held).toContain('cause pending')
    // No reporting bar of its own.
    expect(wrapper.find('.decision').exists()).toBe(false)
    // The checkboxes the confirmation used to live in are gone.
    expect(wrapper.findAll('input[type="checkbox"]')).toHaveLength(0)
  })

  it('writes a confirmation as soon as it is made', async () => {
    const patch = vi.spyOn(api, 'patch').mockResolvedValue(finding('F-1'))
    const wrapper = await mountTab([finding('F-1', { auditor_confirmed: false })])

    expect(wrapper.find('.confirmed-mark').exists()).toBe(false)
    const confirmButton = wrapper.findAll('.detail-head button')
      .find(node => node.text() === 'Confirm')
    await confirmButton?.trigger('click')
    await flushPromises()

    expect(patch).toHaveBeenCalledWith(
      '/api/workspaces/WS-1/findings/F-1',
      expect.objectContaining({ auditor_confirmed: true }),
    )
    // Links are written as typed criteria refs; the server derives the rows.
    const sent = patch.mock.calls[0][1] as Record<string, unknown>
    expect(sent.criteria_refs).toEqual(['rcm:RCM-1'])
    expect(sent).not.toHaveProperty('rcm_refs')
  })

  it('resolves a cited criterion from the criteria the payload carries', async () => {
    const wrapper = await mountTab([finding('F-1', { rcm_refs: [], criteria_refs: ['rcm:RCM-2'] })], {
      criteria: [{
        ref: 'rcm:RCM-2', kind: 'rcm', id: 'RCM-2', file_id: 'rcm.default',
        criterion: 'Two people release each payment.', title: 'Payments released alone',
        group: 'Payments', semantic_id: '', rating: 'high', procedures: [],
        result: { state: 'no_conclusion', label: '', procedures: 0, completed: 0, exceptions: 0, open_exceptions: 0, limitation: '' },
      }],
    })

    const link = wrapper.find('.detail-meta .quiet-link')
    expect(link.text()).toBe('For risk RCM-2')
    expect(link.attributes('title')).toBe('Payments released alone')
    expect(wrapper.find('.missing-link').exists()).toBe(false)
  })

  it('offers the re-affirm beside the drift it settles, and re-pins the anchor', async () => {
    const post = vi.spyOn(api, 'post').mockResolvedValue(finding('F-1'))
    const wrapper = await mountTab([finding('F-1', {
      evidence_warnings: ["Evidence source 'datatest:DAT-1' has changed since this finding was drafted."],
    })])

    expect(wrapper.find('.detail > .stale').text())
      .toContain('changed since drafting')
    expect(wrapper.find('.support .pill').text()).toBe('Changed')

    const reaffirm = wrapper.findAll('.detail > .stale button')
      .find(node => node.text().includes('Re-affirm'))
    await reaffirm?.trigger('click')
    await flushPromises()

    expect(post).toHaveBeenCalledWith('/api/workspaces/WS-1/findings/F-1/evidence/reaffirm')
  })

  it('names the missing risk where the link is made', async () => {
    const linked = await mountTab([finding('F-1')])
    expect(linked.find('.detail-meta .quiet-link').text()).toBe('For risk RCM-1')
    expect(linked.find('.missing-link').exists()).toBe(false)

    const unlinked = await mountTab([finding('F-1', { rcm_refs: [] })])
    expect(unlinked.find('.missing-link').text()).toBe('Not linked to a risk')
  })

  it('offers a redraft for a lead whose narrative is still pending', async () => {
    // The redraft is queued automatically on accept. When that run does not
    // land, the pending pill is the only trace of it — without an action
    // beside it the lead is stuck reading as one member's draft.
    assistant.send.mockClear()
    const decided = { group_id: 'CG-1', relation: 'shared_cause' as const, basis_sha1: 'b', decided_by: 'auditor' as const, decided_at: '2026-09-09T00:00:00Z' }
    const wrapper = await mountTab([
      finding('F-1', { consolidation: { ...decided, role: 'lead', members: ['F-2'], narrative_pending: true } }),
    ])

    const redraft = wrapper.find('[data-testid="redraft-lead"]')
    expect(redraft.exists()).toBe(true)

    await redraft.trigger('click')
    await flushPromises()

    expect(assistant.send).toHaveBeenCalledWith(
      'Redraft finding F-1 from its consolidated observations.',
      'act', expect.anything(),
      expect.objectContaining({ command: 'draft_findings', runContext: { finding_id: 'F-1' } }),
    )
  })

  it('offers no redraft once the lead has been redrafted', async () => {
    const decided = { group_id: 'CG-1', relation: 'shared_cause' as const, basis_sha1: 'b', decided_by: 'auditor' as const, decided_at: '2026-09-09T00:00:00Z' }
    const wrapper = await mountTab([
      finding('F-1', { consolidation: { ...decided, role: 'lead', members: ['F-2'], narrative_pending: false } }),
    ])

    expect(wrapper.find('[data-testid="narrative-pending"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="redraft-lead"]').exists()).toBe(false)
  })

  it('badges a consolidated lead, lists what it absorbed, and hides the absorbed by default', async () => {
    const decided = { group_id: 'CG-1', relation: 'shared_cause' as const, basis_sha1: 'b', decided_by: 'auditor' as const, decided_at: '2026-09-09T00:00:00Z' }
    const wrapper = await mountTab([
      finding('F-1', { consolidation: { ...decided, role: 'lead', members: ['F-2'], narrative_pending: true } }),
      finding('F-2', { title: 'Inactive vendor paid', consolidation: { ...decided, role: 'absorbed', into: 'F-1' } }),
      finding('F-3', { auditor_confirmed: false }),
    ])

    // The register carries the lead and the ordinary draft; the absorbed one
    // is reported under its lead and stays behind the toggle.
    const titles = () => wrapper.findAll('.list-body .row .title').map(node => node.text())
    expect(titles()).toEqual(['Finding F-1', 'Finding F-3'])
    expect(wrapper.find('.absorbed-toggle').text()).toBe('Show absorbed (1)')
    expect(wrapper.find('[data-testid="lead-badge"]').text()).toContain('Consolidates 1 procedure')
    expect(wrapper.find('[data-testid="narrative-pending"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="lead-members"]').text()).toContain('Inactive vendor paid')
    // Confirm-all counts the register, never the absorbed: one draft is owed.
    expect(wrapper.find('.page-head').text()).toContain('Confirm 1')

    await wrapper.find('.absorbed-toggle').trigger('click')
    expect(titles()).toEqual(['Finding F-1', 'Inactive vendor paid', 'Finding F-3'])
    await wrapper.findAll('.list-body .row')[1].trigger('click')
    await flushPromises()
    const bar = wrapper.find('[data-testid="absorbed-into"]')
    expect(bar.text()).toContain('Finding F-1')
    expect(wrapper.findAll('button').some(node => node.text() === 'Restore')).toBe(true)
    expect(wrapper.findAll('.detail-head button').some(node => node.text() === 'Confirm')).toBe(false)
  })

  it('lists the observations a group drafted once reports, and separates one on request', async () => {
    // Grouped before drafting: the members never had findings, so the lead
    // names their observations and offers the way back out.
    const decided = { group_id: 'CG-1', relation: 'same_condition' as const, basis_sha1: 'b', decided_by: 'agent' as const, decided_at: '2026-09-09T00:00:00Z' }
    const wrapper = await mountTab([
      finding('F-1', { consolidation: { ...decided, role: 'lead', members: [], observations: ['OBS-2'], narrative_pending: false } }),
    ])
    const post = vi.spyOn(api, 'post').mockResolvedValue({})

    expect(wrapper.find('[data-testid="lead-badge"]').text()).toContain('Consolidates 1 procedure')
    const member = wrapper.find('[data-testid="lead-member-observation"]')
    expect(member.text()).toContain('OBS-2')
    await member.findAll('button').find(node => node.text() === 'Separate')!.trigger('click')
    await flushPromises()

    expect(post).toHaveBeenCalledWith('/api/workspaces/WS-1/findings/consolidation/observations/OBS-2/ungroup')
  })

  it('opens read-first, keeps ids and authorship under More, and edits title and severity from the menu', async () => {
    const patch = vi.spyOn(api, 'patch').mockResolvedValue(finding('F-1', { severity: 'critical' }))
    const wrapper = await mountTab([finding('F-1')], {
      data_tests: [{ id: 'DAT-1', title: 'Approval limit check' }],
    } as unknown as Partial<FindingsPayload>)

    expect(wrapper.find('.detail-title').text()).toBe('Finding F-1')
    expect(wrapper.find('.detail-meta .sev').text()).toBe('High')
    expect(wrapper.find('.detail-meta').text()).not.toContain('F-1')
    expect(wrapper.find('.detail-head').text()).not.toContain('AI drafted')
    expect(wrapper.find('.head-edit').exists()).toBe(false)
    // The test it cites, by name, once: the anchor folds into the test's line.
    const support = wrapper.findAll('.support li')
    expect(support).toHaveLength(1)
    expect(support[0].text()).toContain('Approval limit check')
    expect(support[0].text()).toContain('cited')

    await wrapper.find('.more .disclosure-link').trigger('click')
    expect(wrapper.find('.more .about').text()).toContain('F-1 · AI drafted')

    const menu = wrapper.findAllComponents({ name: 'UiOverflowMenu' })
      .find(node => node.props('tooltip') === 'Finding actions')!
    const items = menu.props('items') as Array<{ label: string; command: () => void }>
    items.find(item => item.label === 'Edit title and severity')!.command()
    await flushPromises()
    expect(wrapper.find('.head-edit').exists()).toBe(true)

    await wrapper.find('.head-edit .select-stub').trigger('click')
    const saveBtn = wrapper.findAll('.head-edit button').find(btn => btn.text().includes('Save'))
    await saveBtn?.trigger('click')
    await flushPromises()

    expect(patch).toHaveBeenCalledWith(
      '/api/workspaces/WS-1/findings/F-1',
      expect.objectContaining({ severity: 'critical' }),
    )
    expect(wrapper.find('.head-edit').exists()).toBe(false)
  })

  it('offers pending consolidation suggestions as one header button that opens a slide-over drawer', async () => {
    vi.spyOn(api, 'get').mockImplementation(async (url: string) => {
      if (url.endsWith('/findings/consolidation')) {
        return {
          basis_sha1: 'abc',
          current: true,
          candidates: 3,
          groupable: 3,
          drafts: 2,
          stale_suggestion: null,
          undecided: 1,
          suggestion: {
            basis_sha1: 'abc',
            singletons: ['OBS-3'],
            groups: [{
              group_id: 'CG-1',
              observation_ids: ['OBS-1', 'OBS-2'],
              lead_observation_id: 'OBS-1',
              relation: 'shared_cause',
              basis: 'entity',
              proposed_title: 'Payments without GRN',
              root_cause_hypothesis: 'GRN not checked before release.',
              rationale: 'Both share INV-1.',
              shared_entities: { INVOICE_ID: ['INV-1'] },
              decision: null,
            }],
          },
        }
      }
      return payload([finding('F-1')])
    })
    const wrapper = mount(FindingsTab, {
      props: { workspace },
      global: {
        plugins: [PrimeVue],
        provide: {
          [PrimeVueToastSymbol]: { add: vi.fn() },
          [PrimeVueConfirmSymbol]: { require: vi.fn(), close: vi.fn() },
        },
        stubs: {
          EvidenceAnchorDialog: true,
          ProvenanceRail: true,
          MarkdownEditor: true,
          Drawer: {
            props: ['visible', 'header'],
            template: '<div v-if="visible" class="drawer-stub" :data-header="header"><slot /></div>',
          },
        },
      },
    })
    await flushPromises()

    const banner = wrapper.find('[data-testid="consolidation-banner"]')
    expect(banner.exists()).toBe(true)
    expect(banner.text()).toBe('Review 1 consolidation')
    expect(banner.attributes('title')).toBe('1 consolidation suggestion (2 observations)')
    expect(wrapper.find('[data-testid="consolidation-group"]').exists()).toBe(false)

    await banner.trigger('click')
    await flushPromises()

    expect(wrapper.find('.drawer-stub[data-header="Finding consolidations"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="consolidation-group"]').exists()).toBe(true)

    // Clicking "Review again" when a current suggestion already exists forces a fresh pass.
    await wrapper.findAll('.drawer-stub button').find(node => node.text() === 'Review again')!.trigger('click')
    await flushPromises()
    expect(assistant.send).toHaveBeenCalledWith(
      'Review the exceptions for consolidation.',
      'act', expect.anything(),
      expect.objectContaining({
        requestedOutcomes: ['findings.consolidated'],
        runContext: { generation_mode: 'force', requested_only: true },
      }),
    )
  })

  it('confirms all unconfirmed findings in one batch call after confirmation', async () => {
    const requireConfirm = vi.fn((options: { accept?: () => Promise<void> }) => {
      void options.accept?.()
    })
    const toastAdd = vi.fn()
    const post = vi.spyOn(api, 'post').mockResolvedValue({
      confirmed: ['F-1'],
      skipped: [{ id: 'F-2', reason: 'A finding cannot be confirmed: no evidence.' }],
    })
    vi.spyOn(api, 'get').mockImplementation(async (url: string) => {
      if (url.endsWith('/findings/consolidation')) return { basis_sha1: 'abc', current: false, candidates: 0, groupable: 0, drafts: 2, suggestion: null, stale_suggestion: null, undecided: 0 }
      return payload([
        finding('F-1', { auditor_confirmed: false }),
        finding('F-2', { auditor_confirmed: false }),
      ])
    })
    const wrapper = mount(FindingsTab, {
      props: { workspace },
      global: {
        plugins: [PrimeVue],
        provide: {
          [PrimeVueToastSymbol]: { add: toastAdd },
          [PrimeVueConfirmSymbol]: { require: requireConfirm, close: vi.fn() },
        },
        stubs: { EvidenceAnchorDialog: true, ProvenanceRail: true, MarkdownEditor: true, Drawer: true },
      },
    })
    await flushPromises()

    const button = wrapper.findAll('.page-head button').find(node => node.text() === 'Confirm 2')
    await button!.trigger('click')
    await flushPromises()

    expect(requireConfirm).toHaveBeenCalledTimes(1)
    expect(post).toHaveBeenCalledWith('/api/workspaces/WS-1/findings/confirm', {
      finding_ids: ['F-1', 'F-2'],
    })
    expect(toastAdd).toHaveBeenCalledWith(expect.objectContaining({ severity: 'success', summary: '1 finding confirmed' }))
    expect(toastAdd).toHaveBeenCalledWith(expect.objectContaining({ severity: 'warn', summary: '1 finding could not be confirmed' }))
  })
})
