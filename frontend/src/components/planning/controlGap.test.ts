import { describe, expect, it } from 'vitest'
import { statesNoControl } from './controlGap'

describe('a row stating its risk has no control', () => {
  it('reads the forms a matrix uses for none, and nothing else', () => {
    expect(statesNoControl('No control identified')).toBe(true)
    expect(statesNoControl('  none. ')).toBe(true)
    expect(statesNoControl('No control identified; the manager reviews weekly.')).toBe(false)
    expect(statesNoControl('')).toBe(false)
    expect(statesNoControl('The approver checks the limit.')).toBe(false)
  })
})
