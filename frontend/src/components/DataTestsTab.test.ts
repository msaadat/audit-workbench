import { flushPromises, mount } from '@vue/test-utils'
import * as PrimeVueConfirm from 'primevue/useconfirm'
import * as PrimeVueToast from 'primevue/usetoast'
import { afterEach, describe, expect, it, vi } from 'vitest'

import PrimeVue from 'primevue/config'

import { api } from '../api'
import type { DataTest, WorkspaceSummary } from '../types'
import DataTestsTab from './DataTestsTab.vue'

const PrimeVueConfirmSymbol = (
  PrimeVueConfirm as unknown as { PrimeVueConfirmSymbol: symbol }
).PrimeVueConfirmSymbol
const PrimeVueToastSymbol = (
  PrimeVueToast as unknown as { PrimeVueToastSymbol: symbol }
).PrimeVueToastSymbol

const { navReplace, routeState } = vi.hoisted(() => ({
  navReplace: vi.fn(),
  routeState: { query: {} as Record<string, string>, params: { id: 'WS-1' } },
}))

vi.mock('vue-router', async () => {
  const actual = await vi.importActual<typeof import('vue-router')>('vue-router')
  return { ...actual, useRoute: () => routeState }
})

vi.mock('../composables/useWorkspaceNavigation', () => ({
  useWorkspaceNav: () => ({ replace: navReplace }),
}))

vi.mock('../composables/useAgentRun', async () => {
  const { ref } = await import('vue')
  return {
    useAgentRun: () => ({
      isActive: ref(false),
      launchMode: ref('auto'),
      state: { panelMode: 'closed' },
      openPanel: vi.fn(),
      togglePanel: vi.fn(),
      onWorkspaceInvalidated: () => () => undefined,
    }),
  }
})

vi.mock('../composables/useAssistantChat', () => ({
  useAssistantChat: () => ({ state: { busy: false }, createChat: vi.fn(), send: vi.fn() }),
}))

globalThis.ResizeObserver ??= class {
  observe() {} unobserve() {} disconnect() {}
} as unknown as typeof ResizeObserver

// A Select we can drive: the real one needs a live overlay.
vi.mock('primevue/select', () => ({
  default: {
    props: ['modelValue', 'options', 'optionLabel', 'optionValue'],
    emits: ['update:modelValue'],
    template: '<button class="select-stub" @click="$emit(\'update:modelValue\', \'ineffective\')">{{ modelValue }}</button>',
  },
}))

/** A Popover that renders inline, so the form behind "Change" is reachable. */
vi.mock('primevue/popover', () => ({
  default: {
    template: '<div class="popover"><slot /></div>',
    methods: { toggle() {}, hide() {} },
  },
}))

function dataTest(id: string, overrides: Partial<DataTest> = {}): DataTest {
  return {
    id, semantic_id: id, rcm_id: 'RCM-1', title: `Test ${id}`, objective: 'Objective',
    engine: 'analytics', table_refs: ['invoice_data'], steps: [], spec: {},
    status: 'completed_no_exception', semantic_warnings: [],
    evaluation: {
      state: 'passed', suggested_control_conclusion: 'effective', input_sha1: 'sha',
      exception_count: 0, reasons: [], note: '', ran_at: null,
    },
    exception_dispositions: [],
    conclusion_source: 'none', control_conclusion: 'no_conclusion',
    control_conclusion_source: 'none', control_conclusion_input_sha1: null,
    control_conclusion_stale: false, result_stale: false, semantic_review: null,
    last_run: null, evidence_refs: [], finding_refs: [],
    exception_count: 0, open_exception_count: 0,
    result_summary: '', conclusion: '', scope_limitations: '', next_action: '',
    created_by: 'agent', agent_run_id: null, created: '', updated: '',
    ...overrides,
  } as DataTest
}

const failing = dataTest('DAT-A', {
  status: 'completed_with_exception',
  exception_count: 2,
  open_exception_count: 2,
  control_conclusion: 'ineffective',
  control_conclusion_source: 'agent',
  control_conclusion_stale: true,
  last_run: { id: 'RUN-1', run_at: '2026-09-04T09:26:00Z' } as DataTest['last_run'],
  evaluation: {
    state: 'failed', suggested_control_conclusion: 'ineffective', input_sha1: 'sha',
    exception_count: 2, reasons: [], note: '', ran_at: '2026-09-04T09:26:00Z',
  },
})
const tests = [failing, dataTest('DAT-B'), dataTest('DAT-C', { semantic_warnings: ['Check the join'] })]

function mountTab(findings: unknown[] = [], records = tests) {
  vi.spyOn(api, 'get').mockImplementation(async (url: string) => {
    if (url.endsWith('/data-tests?compact=true')) return { items: records.map(item => ({ ...item })) }
    if (url.endsWith('/planning?view=tests')) {
      return {
        rcm: [{ id: 'RCM-1', process: 'Invoice', risk: 'Risk', control: 'Control', execution_rollup: {} }],
        planning: { cycle: { steps: [{ name: 'Order' }, { name: 'Invoice' }] } },
        findings,
      }
    }
    if (url.includes('/runs/')) return { exception_profile: null, statistics: [], step_results: [], semantic_issues: [] }
    throw new Error(`Unexpected URL: ${url}`)
  })
  return mount(DataTestsTab, {
    attachTo: document.body,
    props: { workspace: { id: 'WS-1', name: 'Fixture', tables: [] } as unknown as WorkspaceSummary },
    global: {
      provide: {
        [PrimeVueToastSymbol as symbol]: { add: vi.fn() },
        [PrimeVueConfirmSymbol as symbol]: { require: vi.fn() },
      },
      plugins: [PrimeVue],
      directives: { tooltip: () => undefined },
      stubs: { Drawer: true, DataTestResultPanel: true },
    },
  })
}

afterEach(() => { vi.restoreAllMocks(); navReplace.mockReset() })

describe('DataTestsTab header', () => {
  it('restores repeated display steps without changing executable step IDs', async () => {
    const step = { label: 'Filter', code: 'result = invoices', instruction: 'Check invoices' }
    const spec = { steps: [{ ...step, step_id: 'S1' }] }
    const wrapper = mountTab([], [dataTest('A', { engine: 'polars', spec, steps: undefined })])
    await flushPromises()
    const panel = wrapper.getComponent({ name: 'DataTestResultPanel' })
    expect(panel.props('test').steps).toEqual([step])
    expect(panel.props('test').spec).toEqual(spec)
    wrapper.unmount()
  })

  it('names the page and leaves the counting to the chips under it', async () => {
    const wrapper = mountTab()
    await flushPromises()

    expect(wrapper.get('.page-head h1').text()).toBe('Data tests')
    // The count sentence went: the review bar's chips and meters already carry
    // every number it restated, one row below.
    expect(wrapper.find('.headline').exists()).toBe(false)
  })

  it('makes the outstanding write-up the primary, and Run all when there is none', async () => {
    const gap = mountTab()
    await flushPromises()
    const primary = gap.findAll('.page-head button').find(node => node.text().includes('Draft'))
    expect(primary?.text()).toContain('Draft 1 finding')

    const covered = mountTab([{ id: 'F-1', test_refs: ['DAT-A'], rcm_refs: ['RCM-1'] }])
    await flushPromises()
    expect(covered.findAll('.page-head button').some(node => node.text().includes('Draft'))).toBe(false)
    expect(covered.findAll('.page-head button').some(node => node.text().includes('Run all'))).toBe(true)
  })
})

describe('DataTestsTab review bar', () => {
  it('shows the meters, quick filter chips, and explicit Filters button', async () => {
    const wrapper = mountTab()
    await flushPromises()
    const chips = wrapper.findAll('.review-bar .chip')

    expect(chips.map(node => node.text())).toContain('3All tests')
    expect(chips.map(node => node.text())).toContain('1Findings to draft')
    expect(chips.map(node => node.text())).toContain('1Exceptions open')
    expect(wrapper.find('.review-bar .filter-trigger').text()).toContain('Filters')
    expect(wrapper.findAll('.review-bar .meter')).toHaveLength(3)
    expect(wrapper.findAll('.review-bar .chip[aria-pressed="true"]').map(node => node.text()))
      .toEqual(['3All tests'])
  })

  it('narrows the list to what a chip counts', async () => {
    const wrapper = mountTab()
    await flushPromises()

    const draftChip = wrapper.findAll('.review-bar .chip').find(node => node.text().includes('Findings to draft'))!
    await draftChip.trigger('click')
    await flushPromises()

    expect(wrapper.findAll('.list .title').map(node => node.text())).toEqual(['Test DAT-A'])
  })
})

describe('DataTestsTab list', () => {
  it('groups the tests by their risk’s cycle stage, most work first inside it', async () => {
    const wrapper = mountTab()
    await flushPromises()

    expect(wrapper.findAll('.list .group-head').map(node => node.text().replace(/\s+/g, ' ')))
      .toEqual(['Invoice3 · 1 to rule'])
    expect(wrapper.findAll('.list .mark').map(node => node.text())).toEqual(['2 exc.', 'Not run', 'Not run'])
    // The run's own doubt about a test is a mark on its row.
    expect(wrapper.findAll('.list .row')[2].find('.warn').exists()).toBe(true)
  })
})

describe('DataTestsTab conclusion', () => {
  it('says who set the conclusion, once, in the bar under the test', async () => {
    const wrapper = mountTab()
    await flushPromises()

    expect(wrapper.get('.decision-state').text().replace(/\s+/g, ' '))
      .toBe('Ineffective · AI suggestion')
    expect(wrapper.findAll('.decision-state')).toHaveLength(1)
  })

  it('states a stale conclusion once, above the test', async () => {
    const wrapper = mountTab()
    await flushPromises()

    expect(wrapper.get('.detail .stale').text()).toContain('Concluded against an earlier run')
    expect(wrapper.findAll('.detail .stale')).toHaveLength(1)
  })

  it('concludes on the run’s reading in one click when nothing is left to rule', async () => {
    const wrapper = mountTab()
    await flushPromises()

    const conclude = wrapper.findAll('.decision button')
      .find(node => node.text().includes('Conclude Ineffective'))
    expect(conclude?.attributes('disabled')).toBeUndefined()
    const patch = vi.spyOn(api, 'patch').mockResolvedValue({})
    await conclude!.trigger('click')
    await flushPromises()

    expect(patch.mock.calls[0]?.[0]).toBe('/api/workspaces/WS-1/data-tests/DAT-A')
    expect(patch.mock.calls[0]?.[1]).toMatchObject({ control_conclusion: 'ineffective' })
  })

  it('waits for a person to rule each exception group, an AI ruling included', async () => {
    const original = tests[0]
    tests[0] = {
      ...failing,
      evaluation: {
        ...failing.evaluation,
        reasons: [{ label: 'Over the limit', rows: 2, records: 2, columns: [] }],
      },
      exception_dispositions: [{
        scope: 'reason', key: 'Over the limit', state: 'exception', note: '', rows: 2, records: 2,
        actor: 'agent', source: 'agent', at: null, evaluated_input_sha1: 'sha', stale: false,
      }],
    }
    const wrapper = mountTab()
    await flushPromises()
    tests[0] = original

    const conclude = wrapper.findAll('.decision button')
      .find(node => node.text().includes('Conclude Ineffective'))
    expect(conclude?.attributes('disabled')).toBeDefined()
    expect(wrapper.get('.decision-hint').text()).toBe('Rule all reasons first')
  })

  it('asks for a reason before concluding on a test the run doubts', async () => {
    const wrapper = mountTab()
    await flushPromises()
    await wrapper.findAll('.list .row').find(node => node.text().includes('Test DAT-C'))!.trigger('click')
    await flushPromises()

    const buttons = wrapper.findAll('.decision button').map(node => node.text())
    // No one-click conclusion: the doubt has to be answered in the form.
    expect(buttons).toContain('Conclude Effective anyway…')
    expect(buttons).not.toContain('Conclude Effective')
    expect(wrapper.get('.decision-hint').text()).toBe('The run doubts this test')
    expect(wrapper.get('.change-form').text()).toContain('The run doubts this test')
  })

  it('records the conclusion on the test being edited, not on whatever the filter reselects', async () => {
    const wrapper = mountTab()
    await flushPromises()

    // Narrow to the tests with no conclusion, then pick the second one.
    await wrapper.getComponent({ name: 'UiReviewBar' }).vm.$emit('filter', ['no_conclusion'])
    await flushPromises()

    const row = wrapper.findAll('.list .row').find(node => node.text().includes('Test DAT-B'))!
    await row.trigger('click')
    await flushPromises()
    expect(wrapper.get('.detail-head h2').text()).toBe('Test DAT-B')

    // Conclude it: exactly what the auditor does behind Change.
    await wrapper.get('.change-form .select-stub').trigger('click')
    await flushPromises()

    // Choosing a value is a draft, so the narrowed list does not re-sort itself
    // out from under the record being written up.
    expect(wrapper.get('.detail-head h2').text()).toBe('Test DAT-B')
    expect(wrapper.findAll('.list .title').some(node => node.text() === 'Test DAT-B')).toBe(true)

    const patch = vi.spyOn(api, 'patch').mockResolvedValue({})
    await wrapper.findAll('.change-form button').find(node => node.text() === 'Save')!.trigger('click')
    await flushPromises()

    expect(patch).toHaveBeenCalledTimes(1)
    expect(patch.mock.calls[0]?.[0]).toBe('/api/workspaces/WS-1/data-tests/DAT-B')
    expect(patch.mock.calls[0]?.[1]).toMatchObject({ control_conclusion: 'ineffective' })
    wrapper.unmount()
  })
})
