import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import type { FindingRollups, RcmRow } from '../../types'
import RcmGrid from './RcmGrid.vue'

function row(overrides: Partial<RcmRow> = {}): RcmRow {
  return {
    id: 'RCM-R1', semantic_id: 'R1', created_by: 'agent', agent_run_id: null,
    process: 'Requisition initiation', risk: 'A risk statement.', risk_rating: 'high',
    business_cycle: '', control_attributes: [], control: 'A control statement.',
    control_type: '', control_owner: '', criteria: '', criteria_refs: [], test_refs: [],
    execution_rollup: { tests: 1, completed: 1, exceptions: 0, test_rollups: [] },
    finding_refs: [], evidence_refs: [], prepared_by: null,
    review_status: 'draft', updated: '',
    ...overrides,
  } as unknown as RcmRow
}

function mountGrid(rows: RcmRow[], props: Record<string, unknown> = {}) {
  return mount(RcmGrid, { props: { rows, ...props } })
}

describe('RcmGrid', () => {
  it('reads rather than edits: no cell is a form control', () => {
    const wrapper = mountGrid([row()])

    // Twelve columns of textareas and selects made the matrix read as a form.
    // Editing is the drawer's job; the row is one control, which opens it.
    expect(wrapper.findAll('textarea')).toHaveLength(0)
    expect(wrapper.findAll('select')).toHaveLength(0)
    expect(wrapper.findAll('input')).toHaveLength(0)
  })

  it('opens the row it was clicked on', async () => {
    const wrapper = mountGrid([row()])

    await wrapper.find('.row').trigger('click')

    expect(wrapper.emitted('open')?.[0]).toEqual([expect.objectContaining({ id: 'RCM-R1' })])
  })

  it('reads risk and control in full, with the rating as a mark', () => {
    const wrapper = mountGrid([row({ control_owner: 'procurement approver', control_type: 'preventive' })])

    expect(wrapper.find('.statement').text()).toBe('A risk statement.')
    expect(wrapper.find('.control').text()).toBe('A control statement.')
    expect(wrapper.find('.control-meta').text()).toBe('Procurement approver · preventive')
    // The rating is a dot with a name, not a word in the row.
    const dot = wrapper.find('.rating-dot')
    expect(dot.attributes('data-rating')).toBe('high')
    expect(dot.attributes('aria-label')).toBe('High risk')
    expect(wrapper.find('.row-id').exists()).toBe(false)
  })

  it('draws each test as a chip carrying its own result, and opens it', async () => {
    const rollup = (id: string, status: string, exceptions: number, kind = 'datatest') => ({
      test_id: id, kind, title: `Test ${id}`, status, exception_count: exceptions,
      open_exception_count: exceptions, executed_count: 1, evidence_count: 0,
      result_summary: '', conclusion: '', control_conclusion: 'ineffective',
      scope_limitations: '', finding_refs: [],
    })
    const wrapper = mountGrid([row({
      execution_rollup: {
        tests: 3, completed: 2, exceptions: 52, control_conclusion: 'ineffective',
        test_rollups: [
          rollup('DAT-1', 'completed_with_exception', 52),
          rollup('DAT-2', 'completed_no_exception', 0),
          rollup('DOC-1', 'not_started', 0, 'doctest'),
        ],
      },
    } as Partial<RcmRow>)])

    const chips = wrapper.findAll('.test-chip')
    expect(chips.map(chip => [chip.attributes('data-tone'), chip.text()])).toEqual([
      ['bad', '52'], ['ok', '✓'], ['open', '–'],
    ])
    expect(chips[0].attributes('title')).toBe('Test DAT-1 — 52 exceptions')
    // No sentence restating the chips underneath them.
    expect(wrapper.text()).not.toContain('exceptions ·')

    await chips[0].trigger('click')
    expect(wrapper.emitted('test')?.[0]?.[0]).toMatchObject({ test_id: 'DAT-1' })
    // The test, not the row's drawer.
    expect(wrapper.emitted('open')).toBeUndefined()
  })

  it('says why a conclusion stopped short, and who set it', () => {
    const wrapper = mountGrid([row({
      execution_rollup: {
        tests: 2, completed: 2, exceptions: 0, control_conclusion: 'partially_effective', test_rollups: [],
        evidence_ceiling: 'No executed test names the subject of 2 control requirements: a, b.',
      },
    } as Partial<RcmRow>), row({ id: 'RCM-R2', review_status: 'reviewed' })])

    expect(wrapper.findAll('.verdict')[0].text()).toBe('Partially effective')
    expect(wrapper.find('.limit').text()).toBe('2 requirements not tested')
    // A reviewed row carries no per-row mark: the matrix is reviewed as a whole.
    expect(wrapper.findAll('.by').map(node => node.text())).toEqual(['AI draft'])
  })
  it('names a risk with nothing written against it', () => {
    const wrapper = mountGrid([row({ control: '   ' })])

    // An empty control cell was indistinguishable from one that had scrolled
    // out of view.
    expect(wrapper.find('.no-control').text()).toBe('No control identified')
  })

  it('opens a row from the keyboard as a click does', async () => {
    // The row is a focusable div now, so it no longer gets Enter and Space
    // from being a button.
    const wrapper = mountGrid([row()])

    await wrapper.find('.row').trigger('keydown', { key: 'Enter' })
    await wrapper.find('.row').trigger('keydown', { key: ' ' })

    expect(wrapper.emitted('open')).toHaveLength(2)
  })

  it('flags a finding instead of printing its id, and goes to it', async () => {
    const wrapper = mountGrid([row({
      execution_rollup: { tests: 1, completed: 1, exceptions: 3, control_conclusion: 'ineffective', test_rollups: [] },
    }), row({
      id: 'RCM-R2',
      execution_rollup: { tests: 1, completed: 1, exceptions: 3, control_conclusion: 'ineffective', test_rollups: [] },
    })], {
      findingRollups: {
        by_rcm: {
          'RCM-R1': [
            { id: 'F-1', severity: 'medium', title: 'Approvals out of order' },
            { id: 'F-2', severity: 'high', title: 'Approver lacks the role' },
          ],
        },
      } as unknown as FindingRollups,
    })

    const flag = wrapper.find('.finding-flag')
    expect(flag.text()).toBe('2 findings')
    expect(flag.attributes('data-severity')).toBe('high')
    expect(flag.attributes('title')).toBe('Medium: Approvals out of order\nHigh: Approver lacks the role')
    expect(wrapper.text()).not.toContain('F-1')
    // An adverse row with nothing drafted says so.
    expect(wrapper.find('.finding-owed').text()).toBe('Not drafted')

    await flag.trigger('click')
    expect(wrapper.emitted('finding')?.[0]?.[0]).toMatchObject({ id: 'F-1' })
    expect(wrapper.emitted('open')).toBeUndefined()
  })
})

describe('RcmGrid groups', () => {
  const rows = [
    row({ id: 'RCM-A', execution_rollup: { control_conclusion: 'ineffective', tests: 1, completed: 1, test_rollups: [] } }),
    row({ id: 'RCM-B', control: '' }),
    row({ id: 'RCM-C', process: 'Purchase order' }),
  ]

  it('groups by process, in the order the matrix stores them', () => {
    const wrapper = mountGrid(rows)

    expect(wrapper.findAll('.group-name').map(node => node.text()))
      .toEqual(['Requisition initiation', 'Purchase order'])
  })

  it('says how much each group tested and found, and drops the clauses counting nothing', () => {
    const wrapper = mountGrid(rows)
    const summaries = wrapper.findAll('.group-summary').map(node => node.text())

    expect(summaries[0]).toBe('2 risks · 2 tests · 1 without a control')
    expect(summaries[1]).toBe('1 risk · 1 test')
  })

  it('collapses a group without losing the ones beside it', async () => {
    const wrapper = mountGrid(rows)
    expect(wrapper.findAll('.row')).toHaveLength(3)

    await wrapper.findAll('.group')[0].trigger('click')

    expect(wrapper.findAll('.row')).toHaveLength(1)
    expect(wrapper.findAll('.group')).toHaveLength(2)
  })

  it('files a row with no process under one heading rather than none', () => {
    const wrapper = mountGrid([row({ process: '  ' })])

    expect(wrapper.find('.group-name').text()).toBe('Unassigned')
  })
})
