import { describe, expect, it } from 'vitest'

import type { DataTest, DataTestResult } from '../../types'
import { readChecks, recordFrame, restateWarning, valueCounts } from './checkResults'

const TITLE = "(pl.col('VERIFIER_JOB_TITLE').str.strip_chars().str.to_lowercase() != 'finance officer').fill_null(True)"
const LIMIT = "(pl.col('MAX_APPROVAL_AMOUNT').is_not_null() & (pl.col('INVOICE_AMOUNT') > pl.col('MAX_APPROVAL_AMOUNT'))).fill_null(False)"
const LABELS = ['Finance officer verification', 'Verification precedes approval', 'Approval limit', 'Approver is independent']

/** The shape of DAT-D6FEBA3EAB: one check flags everything, the rest flag five invoices between them. */
function fixture() {
  const invoices = Array.from({ length: 10 }, (_, index) => `INV${index}`)
  const rows: Array<Array<string | number | null>> = []
  const push = (invoice: string, check: number, reason: string, title: string | null, amount: number, limit: number | null) =>
    rows.push([invoice, title, amount, limit, `S${check}`, LABELS[check - 1], reason])
  invoices.forEach((invoice, index) => push(invoice, 1, TITLE, index % 2 ? 'Senior Accountant' : 'Processing Specialist', 10, null))
  for (const invoice of ['INV1', 'INV2']) push(invoice, 2, 'SUPERVISOR_APPROVAL_DATE is missing', null, 10, null)
  for (const invoice of ['INV1', 'INV2']) push(invoice, 3, 'SUPERVISOR_APPROVAL_ID is missing', null, 10, null)
  push('INV7', 3, LIMIT, null, 900, 100)
  for (const invoice of ['INV1', 'INV2']) push(invoice, 4, 'SUPERVISOR_APPROVAL_ID is missing', null, 10, null)

  const test = {
    steps: LABELS.map(label => ({ label, instruction: `For every invoice, ${label}. Return the rest.`, code: 'result = x' })),
    semantic_warnings: [],
  } as unknown as DataTest
  const result = {
    exception_frame: {
      columns: ['INVOICE_ID', 'VERIFIER_JOB_TITLE', 'INVOICE_AMOUNT', 'MAX_APPROVAL_AMOUNT', '_step_id', '_step_label', '_reason'],
      dtypes: ['String', 'String', 'Int64', 'Int64', 'String', 'String', 'String'],
      rows,
    },
    exception_profile: {
      entity_key: 'INVOICE_ID', record_count: 10, row_count: rows.length, population: 10,
      population_table: 'invoice_data', reason_source: 'predicate',
      reasons: [
        { label: TITLE, rows: 10, records: 10, columns: ['VERIFIER_JOB_TITLE'] },
        { label: LIMIT, rows: 1, records: 1, columns: ['INVOICE_AMOUNT', 'MAX_APPROVAL_AMOUNT'] },
      ],
    },
    step_results: LABELS.map((label, index) => ({
      step_id: `S${index + 1}`, step_label: label, status: 'completed_with_exception',
      exception_count: rows.filter(row => row[5] === label).length, error: null,
    })),
    semantic_issues: [
      `Step '${LABELS[0]}' flags 10 of 10 rows in the tables it reads.`,
      `Steps '${LABELS[1]}' and '${LABELS[3]}' excepted the same 2 rows.`,
      'The supplied data has no ACCOUNT_CODE column.',
    ],
  } as unknown as DataTestResult
  return { test, result }
}

describe('readChecks', () => {
  it('counts each check in records and leaves a doubted one out of the total', () => {
    const { test, result } = fixture()
    const reading = readChecks(test, result)

    expect(reading.noun).toBe('invoices')
    expect(reading.checks.map(check => check.records.length)).toEqual([10, 2, 3, 2])
    expect(reading.checks.map(check => check.doubted)).toEqual([true, false, false, false])
    // Five rows of failure in checks 2-4 are three invoices.
    expect(reading.failing.sort()).toEqual(['INV1', 'INV2', 'INV7'])
  })

  it('puts each warning on the check it names, in check numbers', () => {
    const { test, result } = fixture()
    const reading = readChecks(test, result)

    expect(reading.checks[0].warnings).toEqual(['Check 1 flags 10 of 10 rows in the tables it reads.'])
    expect(reading.checks[1].warnings).toEqual(['Checks 2 and 4 excepted the same 2 rows.'])
    expect(reading.checks[3].warnings).toEqual(reading.checks[1].warnings)
    expect(reading.general).toEqual(['The supplied data has no account code column.'])
  })

  it('says a check flagged the same records as an earlier one, and where a reason recurs', () => {
    const { test, result } = fixture()
    const [, two, three, four] = readChecks(test, result).checks

    expect(two.sameAs).toBeNull()
    expect(four.sameAs).toBe(2)
    expect(three.reasons.map(reason => [reason.words, reason.records.length, reason.alsoIn]))
      .toEqual([
        ['Supervisor approval ID is missing', 2, [4]],
        ['Invoice amount is above max approval amount', 1, []],
      ])
    expect(three.description).toBe('For every invoice, Approval limit.')
    expect(three.instruction).toBe('Return the rest.')
  })

  it('groups records by the conditions they failed, whichever checks saw them', () => {
    const { test, result } = fixture()
    expect(readChecks(test, result).findings).toEqual([
      {
        records: ['INV1', 'INV2'],
        reasons: ['Supervisor approval ID is missing', 'Supervisor approval date is missing'],
        checks: [2, 3, 4],
      },
      { records: ['INV7'], reasons: ['Invoice amount is above max approval amount'], checks: [3] },
    ])
  })

  it('shows a check the columns its conditions read and the ones its own code added', () => {
    const { test, result } = fixture()
    const [one, , three] = readChecks(test, result).checks

    expect(one.columns).toEqual(['INVOICE_ID', 'VERIFIER_JOB_TITLE'])
    expect(three.columns).toEqual(['INVOICE_ID', 'INVOICE_AMOUNT', 'MAX_APPROVAL_AMOUNT'])
    expect(valueCounts(one, 'VERIFIER_JOB_TITLE')).toEqual([
      { value: 'Processing Specialist', count: 5 },
      { value: 'Senior Accountant', count: 5 },
    ])
  })

  it('lists records with the most checks failed first', () => {
    const { test, result } = fixture()
    const reading = readChecks(test, result)
    const frame = recordFrame({ ...reading, checks: reading.checks.filter(check => !check.doubted) })

    expect(frame.columns).toEqual(['INVOICE_ID', 'Checks failed', 'Why'])
    expect(frame.rows[0]).toEqual(['INV1', '2, 3, 4', 'Supervisor approval ID is missing; supervisor approval date is missing'])
    expect(frame.rows.at(-1)?.[0]).toBe('INV7')
  })
})

describe('restateWarning', () => {
  it('leaves a warning naming no check as it is, bar the column names', () => {
    expect(restateWarning('VERIFIED_BY_ID never matches.', ['A'])).toBe('verified by ID never matches.')
  })
})
