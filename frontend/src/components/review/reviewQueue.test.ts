import { describe, expect, it } from 'vitest'

import { narrowed, pageFor, preparedWords, standing } from './reviewQueue'
import type { QueueItem, ReviewQueue } from './reviewQueue'

function item(over: Partial<QueueItem>): QueueItem {
  return {
    ref: 'rcm:RCM-1', kind: 'rcm', id: 'RCM-1', title: 'Duplicate payments', act: 'reviewed',
    label: 'Reviewed', state: 'open', prepared_by: null, signed_at: null, sha1: 'abc', ...over,
  }
}

describe('the review queue', () => {
  it('opens each item on the page that shows it', () => {
    expect(pageFor(item({}))).toEqual({ destination: 'rcm-row', state: { rcm: 'RCM-1' } })
    expect(pageFor(item({ kind: 'rcm_matrix', id: 'default' }))).toEqual({ destination: 'rcm', state: {} })
    expect(pageFor(item({ kind: 'finding', id: 'F-1' }))).toEqual({ destination: 'findings', state: { finding: 'F-1' } })
    expect(pageFor(item({ kind: 'document_analysis', id: 'D1' }))).toEqual({ destination: 'documents', state: { doc: 'D1' } })
    expect(pageFor(item({ kind: 'file', id: 'FILE-1' }))).toEqual({ destination: 'files', state: { file: 'FILE-1' } })
    expect(pageFor(item({ kind: 'skill', id: 'row-count' }))).toEqual({ destination: 'files', state: { file: 'skill.row-count' } })
    expect(pageFor(item({ kind: 'cycle_ruleset', id: 'R1' }))).toEqual({ destination: 'cycle', state: {} })
  })

  it('says where an item stands in its own act', () => {
    expect(standing(item({}))).toEqual({ state: 'not_started', label: 'Not yet reviewed' })
    expect(standing(item({ state: 'changed_since', act: 'signed_off' }))).toEqual({
      state: 'attention', label: 'Changed since signed off',
    })
    expect(standing(item({ kind: 'finding', act: 'confirmed', blocked: ['no criteria reference'] })).label)
      .toBe('Not yet supported')
  })

  it('names who prepared it', () => {
    expect(preparedWords(item({ prepared_by: { by: 'agent', run_id: 'run_1' } }))).toBe('Prepared by the agent')
    expect(preparedWords(item({ prepared_by: { by: 'person', name: 'Ayesha' } }))).toBe('Prepared by Ayesha')
    expect(preparedWords(item({}))).toBe('')
  })

  it('narrows to one act', () => {
    const queue: ReviewQueue = {
      count: 2,
      groups: [
        { kind: 'finding', act: 'confirmed', label: 'Confirmed for reporting', count: 1, items: [item({ kind: 'finding' })] },
        { kind: 'rcm', act: 'reviewed', label: 'Reviewed', count: 1, items: [item({})] },
      ],
    }
    expect(narrowed(queue, '').map(group => group.kind)).toEqual(['finding', 'rcm'])
    expect(narrowed(queue, 'rcm').map(group => group.kind)).toEqual(['rcm'])
    expect(narrowed(null, '')).toEqual([])
  })
})
