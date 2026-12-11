import { describe, expect, it } from 'vitest'

import type { AuditDocument, RegisterColumn, RegisterItem } from '../../types'
import {
  assessableTargets,
  cellAuthorship,
  filterCounts,
  likelyChecklistSource,
  matchesFilter,
  matchesQuery,
  sectionRuns,
  valueLabel,
} from './registerStatus'

const coverage: RegisterColumn = {
  id: 'design', title: 'Design coverage', type: 'result', scale: 'coverage',
  assessment: { kind: 'gap', target_document_ids: ['POL'] },
}
const response: RegisterColumn = { id: 'response', title: 'Response', type: 'result', scale: 'response' }

function item(id: string, overrides: Partial<RegisterItem> = {}): RegisterItem {
  return {
    id,
    requirement: `Requirement ${id}`,
    cells: {},
    cell_states: {},
    ref: `requirement:REG-1/${id}`,
    procedures: [],
    result: { source: 'tests', state: 'no_conclusion' },
    ...overrides,
  }
}

const items: RegisterItem[] = [
  item('R-1', {
    section: 'Board',
    cells: { design: { value: 'covered', state: 'met', by: 'model', at: '' } },
    cell_states: { design: 'current' },
    result: { source: 'answers', state: 'met' },
  }),
  item('R-2', {
    section: 'Board',
    cells: { design: { value: 'not_found', state: 'not_met', by: 'model', at: '', note: 'No exit plan.' } },
    cell_states: { design: 'stale' },
    result: { source: 'answers', state: 'not_met' },
  }),
  item('R-3', {
    section: 'Vendors',
    cells: { design: { value: 'covered', state: 'met', by: 'auditor', at: '' } },
    cell_states: { design: 'auditor' },
    result: { source: 'answers', state: 'met' },
  }),
  // Tested, not answered: the tests decide it, but it is still unanswered.
  item('R-4', { section: 'Board', result: { source: 'tests', state: 'not_met' } }),
]

describe('registerStatus', () => {
  it('counts each filter by the predicate that filters it', () => {
    const counts = filterCounts(items)
    expect(counts).toMatchObject({ all: 4, met: 2, not_met: 1, open: 1, stale: 1, partly_met: 0 })
    for (const [key, value] of Object.entries(counts)) {
      expect(items.filter(entry => matchesFilter(entry, key as never))).toHaveLength(value)
    }
  })

  it('says who stands behind a cell, and whether a model answer is out of date', () => {
    expect(items.map(entry => cellAuthorship(entry, coverage))).toEqual([
      'model', 'model_stale', 'auditor', 'empty',
    ])
    expect(cellAuthorship(items[0], response)).toBe('empty')
  })

  it('searches the requirement and what the cells say', () => {
    expect(items.filter(entry => matchesQuery(entry, 'exit plan')).map(entry => entry.id)).toEqual(['R-2'])
    expect(items.filter(entry => matchesQuery(entry, '  ')).length).toBe(4)
  })

  it('heads each run of one section once, keeping register order', () => {
    expect(sectionRuns(items).map(run => [run.section, run.items.length])).toEqual([
      ['Board', 2], ['Vendors', 1], ['Board', 1],
    ])
  })

  it('labels a value from the register scales', () => {
    const scales = {
      response: [{ value: 'yes', label: 'Yes', state: 'met' as const }],
      coverage: [{ value: 'not_found', label: 'Not found', state: 'not_met' as const }],
      scope: [],
    }
    expect(valueLabel({ scales }, coverage, 'not_found')).toBe('Not found')
    expect(valueLabel({ scales }, { id: 'n', title: 'Notes', type: 'text', scale: null }, 'free')).toBe('free')
  })

  it('offers neither the regulation nor transaction evidence as a target', () => {
    const docs = [
      { id: 'REG', category: 'regulation' },
      { id: 'POL', category: 'policy' },
      { id: 'INV', category: 'evidence' },
    ] as AuditDocument[]
    expect(assessableTargets(docs, 'REG').map(doc => doc.id)).toEqual(['POL'])
  })
})

describe('likelyChecklistSource', () => {
  const doc = (id: string, category: string) => ({ id, category, title: id }) as unknown as AuditDocument

  it('starts from a policy, then a regulation, and never from evidence', () => {
    expect(likelyChecklistSource([doc('V', 'evidence'), doc('R', 'regulation'), doc('P', 'policy')])?.id).toBe('P')
    expect(likelyChecklistSource([doc('V', 'evidence'), doc('R', 'regulation')])?.id).toBe('R')
    expect(likelyChecklistSource([doc('V', 'evidence')])).toBeUndefined()
  })
})
