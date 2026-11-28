import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import type { CycleShape, RcmRow } from '../../types'
import RcmCycleMap from './RcmCycleMap.vue'

function makeRow(overrides: Partial<RcmRow> = {}): RcmRow {
  return {
    id: 'RCM-1', semantic_id: 'R1', created_by: 'agent', agent_run_id: null,
    process: 'Raise requisition', risk: 'Risk', risk_rating: 'high', business_cycle: 'Procure-to-pay',
    control_attributes: [], control: 'Control', control_type: '', control_owner: '',
    criteria: '', criteria_refs: [], test_refs: ['datatest:DAT-1'],
    execution_rollup: { tests: 1, completed: 0, exceptions: 0, test_rollups: [] },
    finding_refs: [], evidence_refs: [], prepared_by: null,
    review_status: 'draft', updated: '',
    ...overrides,
  } as unknown as RcmRow
}

const cycle: CycleShape = {
  name: 'Procure-to-pay',
  steps: [
    { name: 'Raise requisition', roles: [], populations: [], themes: [] },
    { name: 'Issue PO', roles: [], populations: [], themes: [] },
    { name: 'Release payment', roles: [], populations: [], themes: [] },
  ],
  cross_cutting: { name: 'Override & segregation', themes: [] },
  created_by: 'agent',
  agent_run_id: null,
  apm_sha1: 'sha',
  updated: null,
}

describe('RcmCycleMap', () => {
  it('lists every stage in cycle order, with how its controls concluded', () => {
    const rows = [
      makeRow({ id: 'RCM-1', process: 'Issue PO', execution_rollup: { tests: 1, completed: 1, control_conclusion: 'ineffective', test_rollups: [] } }),
      makeRow({ id: 'RCM-4', process: 'Issue PO', execution_rollup: { tests: 1, completed: 1, control_conclusion: 'partially_effective', test_rollups: [] } }),
      makeRow({ id: 'RCM-2', process: 'Raise requisition', execution_rollup: { tests: 1, completed: 1, control_conclusion: 'effective', test_rollups: [] } }),
      makeRow({ id: 'RCM-3', process: 'Override & segregation' }),
    ]

    const wrapper = mount(RcmCycleMap, {
      props: { cycle, rows, selectedProcess: null },
    })

    expect(wrapper.text()).toContain('Procure-to-pay · 3 stages')
    // Every step is listed, the empty one too; what sits outside the steps
    // comes after them under its own heading.
    const names = wrapper.findAll('.stage-card .stage-name').map(n => n.text())
    expect(names).toEqual(['Raise requisition', 'Issue PO', 'Release payment', 'Override & segregation'])
    expect(wrapper.text()).toContain('Outside the cycle steps')

    const notes = wrapper.findAll('.stage-note').map(n => n.text())
    expect(notes).toEqual(['All effective', '1 ineffective · 1 partially', 'No risks', 'Not concluded'])
    // The engagement's totals, over the same rows.
    expect(wrapper.findAll('.legend > span').map(n => n.text())).toEqual(['1 effective', '1 partially', '1 ineffective', '1 open'])
  })

  it('toggles stage selection on click and clears via All stages', async () => {
    const rows = [
      makeRow({ id: 'RCM-1', process: 'Raise requisition' }),
      makeRow({ id: 'RCM-2', process: 'Issue PO' }),
    ]

    const wrapper = mount(RcmCycleMap, {
      props: { cycle, rows, selectedProcess: null },
    })

    await wrapper.findAll('.stage-card')[1].trigger('click')
    expect(wrapper.emitted('select')?.[0]).toEqual(['Issue PO'])

    await wrapper.setProps({ selectedProcess: 'Issue PO' })
    await wrapper.find('.clear-btn').trigger('click')
    expect(wrapper.emitted('select')?.[1]).toEqual([null])
  })
})
