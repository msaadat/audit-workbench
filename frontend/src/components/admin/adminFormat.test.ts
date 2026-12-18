import { describe, expect, it } from 'vitest'

import { eventLabel, eventTone, inviteState, usageTable } from './adminFormat'

describe('admin format', () => {
  const now = new Date('2026-12-17T12:00:00Z')

  it('reads an invite as accepted, pending or expired', () => {
    const base = { email: 'a@b.co', created_at: '2026-12-10T00:00:00Z', expires_at: '2026-12-20T00:00:00Z' }
    expect(inviteState({ ...base, accepted_at: '2026-12-11T00:00:00Z' }, now)).toBe('accepted')
    expect(inviteState({ ...base, accepted_at: null }, now)).toBe('pending')
    expect(inviteState({ ...base, expires_at: '2026-12-15T00:00:00Z', accepted_at: null }, now)).toBe('expired')
  })

  it('names events in words and flags the ones to look at', () => {
    expect(eventLabel('login.failed')).toBe('Sign-in failed')
    expect(eventLabel('something.new')).toBe('something.new')
    expect(eventTone('login.failed')).toBe('warn')
    expect(eventTone('login')).toBe('plain')
  })

  it('fills missing usage, orders by tokens and totals', () => {
    const { rows, total } = usageTable([
      { user_id: 'a', email: 'a@x.co' },
      { user_id: 'b', email: 'b@x.co', calls: 2, turns: 3, prompt_tokens: 100, completion_tokens: 20 },
    ])
    expect(rows.map(r => r.email)).toEqual(['b@x.co', 'a@x.co'])
    expect(rows[1].prompt_tokens).toBe(0)
    expect(total).toEqual({ calls: 2, turns: 3, prompt_tokens: 100, completion_tokens: 20 })
  })
})
