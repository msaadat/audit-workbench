import { flushPromises, shallowMount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const { apiGet, apiPost, apiPatch } = vi.hoisted(() => ({
  apiGet: vi.fn(),
  apiPost: vi.fn(),
  apiPatch: vi.fn(),
}))

vi.mock('../../api', () => ({
  api: {
    get: apiGet,
    post: apiPost,
    patch: apiPatch,
  },
}))

vi.mock('primevue/button', () => ({
  default: {
    name: 'Button',
    props: ['label', 'disabled', 'loading'],
    emits: ['click'],
    template: '<button :disabled="disabled || undefined" @click="$emit(\'click\', $event)">{{ label }}</button>',
  },
}))
vi.mock('primevue/select', () => ({
  default: { name: 'Select', template: '<div />' },
}))
vi.mock('primevue/textarea', () => ({
  default: { name: 'Textarea', template: '<textarea />' },
}))
vi.mock('primevue/inputtext', () => ({
  default: { name: 'InputText', template: '<input />' },
}))
vi.mock('primevue/popover', () => ({
  default: {
    name: 'Popover',
    methods: { toggle() {}, hide() {} },
    template: '<div class="popover"><slot /></div>',
  },
}))

import type { DocTest, EvidenceRequest } from '../../types'
import DocTestView from './DocTestView.vue'

function mountView(props: { test: DocTest; requests?: EvidenceRequest[] }) {
  return shallowMount(DocTestView, {
    props: {
      test: props.test,
      workspaceId: 'ws-1',
      findings: [],
      requests: props.requests ?? [],
      documents: [{ id: 'doc-1', title: 'Policy.pdf' }] as never[],
    },
    global: {
      stubs: {
        UiOverflowMenu: true,
        CycleVouchGrid: true,
        PopulationGrid: true,
        Button: {
          props: ['label', 'disabled', 'loading'],
          emits: ['click'],
          template: '<button :disabled="disabled || undefined" @click="$emit(\'click\', $event)">{{ label }}</button>',
        },
        Popover: {
          methods: { toggle() {}, hide() {} },
          template: '<div class="popover"><slot /></div>',
        },
      },
    },
  })
}

describe('DocTestView', () => {
  beforeEach(() => {
    apiGet.mockReset()
    apiPost.mockReset()
    apiPatch.mockReset()
  })

  it('offers Clear request and Mark received on waiting items and keeps Item details reachable', async () => {
    const test = {
      id: 'DT-WAIT',
      title: 'Support for purchase order pricing',
      kind: 'qa',
      status: 'blocked',
      control_conclusion: 'no_conclusion',
      items: [{
        id: 'ITEM-1',
        label: 'Obtain pricing basis',
        question: 'Does the pricing basis justify the price?',
        document_ids: [],
        evidence_request_ids: ['ER-1'],
        evaluation: { state: 'not_run' },
        disposition: { state: 'pending' },
      }],
    } as unknown as DocTest
    const requests = [{
      id: 'ER-1',
      document_test_id: 'DT-WAIT',
      item_id: 'ITEM-1',
      status: 'open',
      missing_fields: { document_type: 'purchase_order', fields: ['pricing_basis'] },
    }] as unknown as EvidenceRequest[]

    const wrapper = mountView({ test, requests })
    await flushPromises()

    expect(wrapper.text()).toContain('Waiting for evidence')
    const clearBtn = wrapper.findAll('button').find(b => b.text().trim() === 'Clear request')
    const receiveBtn = wrapper.findAll('button').find(b => b.text().trim() === 'Mark received')
    const detailLink = wrapper.findAll('button').find(b => b.text().includes('Item details & attachments'))
    const footerConclude = wrapper.findAll('button').find(b => b.text().trim() === 'Conclude…')

    expect(clearBtn).toBeTruthy()
    expect(receiveBtn).toBeTruthy()
    expect(detailLink).toBeTruthy()
    expect(footerConclude).toBeTruthy()

    await clearBtn!.trigger('click')
    expect(wrapper.emitted('updateEvidenceRequest')?.[0]).toEqual(['ER-1', 'cancelled'])

    await receiveBtn!.trigger('click')
    expect(wrapper.emitted('updateEvidenceRequest')?.[1]).toEqual(['ER-1', 'received'])
  })

  it('does not show Waiting for evidence once requests are closed and allows manual ruling without a document', async () => {
    apiPatch.mockResolvedValue({})
    const test = {
      id: 'DT-CLEARED',
      title: 'Cleared evidence gap',
      kind: 'qa',
      status: 'in_progress',
      control_conclusion: 'no_conclusion',
      items: [{
        id: 'ITEM-1',
        label: 'Obtain pricing basis',
        question: 'Does the pricing basis justify the price?',
        document_ids: [],
        // Closed request id remains on item for audit trail, but `requests` (open) is empty.
        evidence_request_ids: ['ER-1'],
        evaluation: { state: 'not_run' },
        disposition: { state: 'pending' },
      }],
    } as unknown as DocTest

    const wrapper = mountView({ test, requests: [] })
    await flushPromises()

    expect(wrapper.text()).not.toContain('Waiting for evidence')
    const confirmBtn = wrapper.findAll('button').find(b => b.text().trim() === 'Confirmed')
    expect(confirmBtn).toBeTruthy()
    await confirmBtn!.trigger('click')
    await flushPromises()

    expect(apiPatch).toHaveBeenCalledWith(
      '/api/workspaces/ws-1/doc-tests/DT-CLEARED/items/ITEM-1',
      { state: 'confirmed' },
    )
  })

  it('bulk-agrees only with settled AI verdicts and does not mark unclear records as Needs evidence', async () => {
    apiGet.mockResolvedValue({
      test_id: 'DT-POP',
      item_id: 'ITEM-1',
      question: 'Is the cost estimate supported?',
      document_type: 'purchase_requisition',
      identifier_columns: ['req_no'],
      rows: [
        {
          key: 'doc-a#0',
          document_id: 'doc-a',
          document_title: 'PR-1',
          values: { req_no: 'PR-001' },
          outcome: 'accepted',
          answer: 'Supported.',
          evidence_refs: [],
          disposition: 'pending',
          disposition_note: '',
        },
        {
          key: 'doc-b#0',
          document_id: 'doc-b',
          document_title: 'PR-2',
          values: { req_no: 'PR-002' },
          outcome: 'needs_manual_check',
          answer: 'Basis not stated.',
          evidence_refs: [],
          disposition: 'pending',
          disposition_note: '',
        },
      ],
    })
    apiPost.mockResolvedValue({})

    const test = {
      id: 'DT-POP',
      title: 'Supportability of cost estimate',
      kind: 'qa',
      status: 'review_required',
      control_conclusion: 'no_conclusion',
      sha1: 'sha1:1',
      items: [{
        id: 'ITEM-1',
        label: 'Assess estimate basis',
        question: 'Is the cost estimate supported?',
        population: { document_type: 'purchase_requisition' },
        evaluation: { state: 'inconclusive' },
        disposition: { state: 'pending' },
      }],
    } as unknown as DocTest

    const wrapper = mountView({ test })
    await flushPromises()

    const bulkBtn = wrapper.findAll('button').find(b => b.text().includes('Agree with the AI on 1 settled'))
    expect(bulkBtn).toBeTruthy()
    await bulkBtn!.trigger('click')
    await flushPromises()

    expect(apiPost).toHaveBeenCalledWith(
      '/api/workspaces/ws-1/doc-tests/DT-POP/items/ITEM-1/record-dispositions',
      { dispositions: [{ key: 'doc-a#0', state: 'confirmed' }] },
    )
    // Conclude button stays disabled because doc-b#0 is unclear and must be ruled explicitly.
    const concludeBtn = wrapper.findAll('button').find(b => b.text().includes('Conclude Effective'))
    expect(concludeBtn?.attributes('disabled')).toBeDefined()
  })

  it('lets clean cycle_vouch tests confirm all agreeing deals and conclude in one click', async () => {
    apiGet.mockResolvedValue({
      population: { column: 'INVOICE_ID' },
      roles: [],
      columns: [],
      rows: [
        { item_id: 'ITEM-A', label: 'INV-1', evaluation_state: 'passed', disposition_state: 'pending', cells: {} },
        { item_id: 'ITEM-B', label: 'INV-2', evaluation_state: 'passed', disposition_state: 'pending', cells: {} },
      ],
      coverage: { population_rows: 2, selected_rows: 2, selection_basis: 'full' },
    })
    apiPatch.mockResolvedValue({})

    const test = {
      id: 'DT-CYCLE',
      title: 'Preservation of requisition details',
      kind: 'cycle_vouch',
      status: 'review_required',
      control_conclusion: 'no_conclusion',
      sha1: 'sha1:2',
      items: [],
    } as unknown as DocTest

    const wrapper = mountView({ test })
    await flushPromises()

    const concludeBtn = wrapper.findAll('button').find(b => b.text().trim() === 'Confirm all & Conclude Effective')
    expect(concludeBtn).toBeTruthy()
    expect(concludeBtn?.attributes('disabled')).toBeUndefined()

    await concludeBtn!.trigger('click')
    await flushPromises()

    expect(apiPatch).toHaveBeenNthCalledWith(
      1,
      '/api/workspaces/ws-1/doc-tests/DT-CYCLE/items/ITEM-A',
      { state: 'confirmed' },
    )
    expect(apiPatch).toHaveBeenNthCalledWith(
      2,
      '/api/workspaces/ws-1/doc-tests/DT-CYCLE/items/ITEM-B',
      { state: 'confirmed' },
    )
    expect(wrapper.emitted('saveConclusion')?.[0]).toEqual([{ control_conclusion: 'effective' }])
  })

  it('pre-selects the suggested conclusion when opening Change and shows unclear headline for inconclusive Q&A', async () => {
    const test = {
      id: 'DT-UNCLEAR',
      title: 'Authorization of vendor bank-detail changes',
      kind: 'qa',
      status: 'review_required',
      control_conclusion: 'no_conclusion',
      items: [{
        id: 'ITEM-1',
        label: 'Inspect documented authorization requirements',
        question: 'Does the SOP require authorization?',
        document_ids: ['doc-1'],
        response: 'The extract does not state this.',
        evaluation: { state: 'inconclusive' },
        disposition: { state: 'pending' },
      }],
    } as unknown as DocTest

    const wrapper = mountView({ test })
    await flushPromises()

    expect(wrapper.text()).toContain('1 of 1 question unclear')
    expect(wrapper.text()).toContain('Needs your ruling')

    const changeBtn = wrapper.findAll('button').find(b => b.text().trim() === 'Change')
    expect(changeBtn).toBeTruthy()
    await changeBtn!.trigger('click')

    const saveBtn = wrapper.findAll('button').find(b => b.text().trim() === 'Save')
    expect(saveBtn).toBeTruthy()
    await saveBtn!.trigger('click')

    expect(wrapper.emitted('saveConclusion')?.[0]).toEqual([{ control_conclusion: 'effective' }])
  })
})
