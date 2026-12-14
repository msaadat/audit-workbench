import { describe, expect, it } from 'vitest'

import { firstSentence, humanizeColumn, plainCondition, recordNoun } from './plainCondition'

describe('plainCondition', () => {
  it('reads a run’s own column labels in words', () => {
    expect(plainCondition('SUPERVISOR_APPROVAL_ID is missing')).toBe('Supervisor approval ID is missing')
    expect(plainCondition('linked_receipt_found is missing')).toBe('Linked receipt found is missing')
  })

  it('reads a text comparison, dropping the clean-ups that change nothing', () => {
    expect(plainCondition(
      "(pl.col('VERIFIER_JOB_TITLE').str.strip_chars().str.to_lowercase() != 'finance officer').fill_null(True)",
    )).toBe('Verifier job title is not “finance officer”')
  })

  it('drops a presence guard that the comparison beside it already implies', () => {
    expect(plainCondition(
      "(pl.col('MAX_APPROVAL_AMOUNT').is_not_null() & (pl.col('INVOICE_AMOUNT') > pl.col('MAX_APPROVAL_AMOUNT'))).fill_null(False)",
    )).toBe('Invoice amount is above max approval amount')
  })

  it('joins alternatives with or', () => {
    expect(plainCondition(
      "pl.col('VERIFICATION_DATE').is_null() | (pl.col('VERIFICATION_DATE') >= pl.col('SUPERVISOR_APPROVAL_DATE'))",
    )).toBe('Verification date is missing, or verification date is at least supervisor approval date')
  })

  it('humanizes natural-language reasons and keeps plain prose out of monospace', () => {
    expect(plainCondition('GRN_DATE is later than SUPERVISOR_APPROVAL_DATE'))
      .toBe('GRN date is later than supervisor approval date')
    expect(plainCondition('INVOICE_AMOUNT does not equal PO_TOTAL_AMOUNT'))
      .toBe('Invoice amount does not equal PO total amount')
    expect(plainCondition('Identify requisitions without matching purchase orders'))
      .toBe('Identify requisitions without matching purchase orders')
  })

  it('declines a shape it cannot read rather than guessing', () => {
    expect(plainCondition("pl.col('A').str.contains('x').any()")).toBeNull()
    expect(plainCondition('tables["x"].height > 0')).toBeNull()
  })
})

describe('recordNoun', () => {
  it('names records after their key, then their table', () => {
    expect(recordNoun('INVOICE_ID')).toBe('invoices')
    expect(recordNoun('INVOICE_ID', null, 1)).toBe('invoice')
    expect(recordNoun('PO_NUMBER')).toBe('POs')
    expect(recordNoun(null, 'requisitions')).toBe('requisitions')
    expect(recordNoun(null, 'vendor_master_file')).toBe('vendor masters')
    expect(recordNoun(null, null)).toBe('records')
  })
})

describe('helpers', () => {
  it('humanizes column names and keeps acronyms', () => {
    expect(humanizeColumn('GRN_ID_LINK')).toBe('GRN ID link')
  })

  it('takes the first sentence of an instruction', () => {
    expect(firstSentence('For every invoice, check this. Then that.')).toBe('For every invoice, check this.')
  })
})
