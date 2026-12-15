import { describe, expect, it } from 'vitest'

import type { DocTestSummaryEntry, EvidenceRequest, RcmRow } from '../../types'
import {
  agreeingRuling,
  coverageSentence,
  documentNoun,
  groupByStage,
  plainAnswer,
  plainCitation,
  plainQuestion,
  requestGroups,
  requestListText,
  rulingOptions,
  settledAgreeingRuling,
  testRows,
} from './docTestReading'

describe('plain words', () => {
  it('drops the field names a generated question puts in brackets', () => {
    expect(plainQuestion(
      'Is this goods receipt note signed by the receiving department (received_by_name) and free of any signature by the vendor or a vendor representative (vendor_representative_signature)?',
    )).toBe('Is this goods receipt note signed by the receiving department and free of any signature by the vendor or a vendor representative?')
  })

  it('puts the field names left in an answer into words', () => {
    expect(plainAnswer('The note names Hina Raza as received_by_name, so it is signed.'))
      .toBe('The note names Hina Raza as received by name, so it is signed.')
  })

  it('names documents and citations in words', () => {
    expect(documentNoun('goods_receipt')).toBe('goods receipts')
    expect(documentNoun('treasury_deal_ticket', 1)).toBe('treasury deal ticket')
    expect(plainCitation('procurement_sop_extracts §Goods Receipt Note')).toBe('Procurement SOP extracts · Goods Receipt Note')
  })
})

describe('rulings', () => {
  it('labels “confirmed” for what it means on the record', () => {
    // On a record the AI failed, confirming it explains the exception away.
    expect(rulingOptions('exception').map(option => [option.value, option.label]))
      .toEqual([['exception', 'Exception'], ['confirmed', 'Explained'], ['needs_review', 'Needs evidence']])
    expect(rulingOptions('accepted').map(option => [option.value, option.label]))
      .toEqual([['confirmed', 'Passes'], ['exception', 'Exception'], ['needs_review', 'Needs evidence']])
  })

  it('agrees with the AI by keeping its call', () => {
    expect(agreeingRuling('accepted')).toBe('confirmed')
    expect(agreeingRuling('exception')).toBe('exception')
    expect(agreeingRuling('needs_manual_check')).toBe('needs_review')
  })

  it('only treats decisive AI verdicts as settled for bulk acceptance', () => {
    expect(settledAgreeingRuling('accepted')).toBe('confirmed')
    expect(settledAgreeingRuling('exception')).toBe('exception')
    expect(settledAgreeingRuling('needs_manual_check')).toBeNull()
  })
})

describe('coverageSentence', () => {
  it('says how little a targeted test reached', () => {
    expect(coverageSentence({ population_rows: 41, selected_rows: 1, selection_basis: 'evidence_linked' }, 'DEAL_ID'))
      .toBe('Tested 1 of 41 deals (evidence-linked, not a sample; 40 untested).')
    expect(coverageSentence({ population_rows: 4, selected_rows: 4 }, 'DEAL_ID')).toBe('All 4 deals were tested.')
    expect(coverageSentence({}, 'DEAL_ID')).toBe('')
  })
})

function item(testId: string, classification: string, extra: Record<string, unknown> = {}) {
  return {
    entry_type: 'item', test_id: testId, test_title: `Test ${testId}`, test_kind: 'qa',
    rcm_id: `RCM-${testId}`, classification, conclusion_state: 'none', ...extra,
  } as unknown as DocTestSummaryEntry
}

describe('the list', () => {
  it('reads a worklist of items as one row per test, by what it needs', () => {
    const rows = testRows([
      item('A', 'exception'), item('A', 'confirmed'),
      item('B', 'awaiting_evidence'), item('B', 'awaiting_evidence'),
      item('C', 'confirmed', { conclusion_state: 'auditor' }),
      item('D', 'not_run'),
      item('E', 'confirmed', { conclusion_state: 'agent' }),
    ])
    expect(rows.map(row => [row.id, row.need, row.open])).toEqual([
      ['A', 'rule', 1], ['B', 'waiting', 0], ['C', 'done', 0], ['D', 'unrun', 0], ['E', 'ai', 0],
    ])
  })

  it('groups tests under their risk’s stage in cycle order, unlinked last', () => {
    const rows = testRows([item('A', 'confirmed'), item('B', 'exception'), item('C', 'confirmed', { rcm_id: null })])
    const rcm = [{ id: 'RCM-A', process: 'Pay' }, { id: 'RCM-B', process: 'Order' }] as unknown as RcmRow[]
    const groups = groupByStage(rows, rcm, ['Order', 'Pay'])
    expect(groups.map(group => [group.stage, group.rows.map(row => row.id), group.summary])).toEqual([
      ['Order', ['B'], '1 · 1 to rule'],
      ['Pay', ['A'], '1'],
      ['Not linked to a risk', ['C'], '1'],
    ])
  })
})

describe('evidence to request', () => {
  const request = (id: string, testId: string, fields: string[], status = 'open') => ({
    id, document_test_id: testId, item_id: '', reason: '', missing_document_types: [], status,
    missing_fields: { document_type: 'treasury_deal_ticket', fields },
  }) as unknown as EvidenceRequest

  it('makes one ask of the requests that wait on the same field', () => {
    const groups = requestGroups([
      request('1', 'T1', ['discrepancy_resolution_record']),
      request('2', 'T2', ['discrepancy_resolution_record']),
      request('3', 'T3', ['delegated_instrument_authority']),
      request('4', 'T4', ['alco_minutes'], 'received'),
    ])
    expect(groups.map(group => [group.ask, group.from, group.testIds])).toEqual([
      ['Discrepancy resolution record', 'Not stated on any treasury deal ticket', ['T1', 'T2']],
      ['Delegated instrument authority', 'Not stated on any treasury deal ticket', ['T3']],
    ])
    expect(requestListText(groups, new Map([['T1', 'First'], ['T2', 'Second']]))).toBe(
      '1. Discrepancy resolution record (not stated on any treasury deal ticket)\n   For: First; Second\n'
      + '2. Delegated instrument authority (not stated on any treasury deal ticket)\n   For: T3',
    )
  })

  it('leaves out requests for tests that are no longer waiting', () => {
    expect(requestGroups([request('1', 'T1', ['x_y'])], new Set(['T2']))).toEqual([])
  })
})
