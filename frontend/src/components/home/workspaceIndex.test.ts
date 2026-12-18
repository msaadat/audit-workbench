import { describe, expect, it } from 'vitest'

import type { WorkspaceListItem } from '../../types'
import { briefLine, copyName, formatWhen, indexWorkspaces, matchesQuery, sortWorkspaces } from './workspaceIndex'

function ws(partial: Partial<WorkspaceListItem>): WorkspaceListItem {
  return {
    id: partial.name ?? 'x',
    revision: 0,
    name: 'Untitled',
    description: '',
    created: '2026-01-01',
    table_count: 0,
    ...partial,
  }
}

describe('workspace index', () => {
  const items = [
    ws({ name: 'Procurement', created: '2026-11-16', modified: '2026-12-10T09:00:00+00:00', entity: 'Acme', period: 'FY26' }),
    ws({ name: 'expenses', created: '2026-09-06', modified: '2026-12-16T09:00:00+00:00' }),
    ws({ name: 'Treasury 10', created: '2026-12-01' }),
    ws({ name: 'Treasury 9', created: '2026-12-01', description: 'Cash and bank' }),
  ]

  it('matches every term across name, description, entity and period', () => {
    expect(matchesQuery(items[0], 'acme fy26')).toBe(true)
    expect(matchesQuery(items[0], 'acme fy25')).toBe(false)
    expect(matchesQuery(items[3], 'BANK')).toBe(true)
    expect(matchesQuery(items[1], '   ')).toBe(true)
  })

  it('sorts by last modified, falling back to the creation date', () => {
    expect(sortWorkspaces(items, 'modified').map(w => w.name)).toEqual([
      'expenses', 'Procurement', 'Treasury 9', 'Treasury 10',
    ])
  })

  it('sorts names without case and with numbers in order', () => {
    expect(sortWorkspaces(items, 'name').map(w => w.name)).toEqual([
      'expenses', 'Procurement', 'Treasury 9', 'Treasury 10',
    ])
  })

  it('filters before sorting', () => {
    expect(indexWorkspaces(items, 'treasury', 'created').map(w => w.name)).toEqual(['Treasury 9', 'Treasury 10'])
  })

  it('joins entity and period', () => {
    expect(briefLine({ entity: 'Acme', period: '' })).toBe('Acme')
    expect(briefLine({ entity: ' Acme ', period: 'FY26' })).toBe('Acme · FY26')
    expect(briefLine({})).toBe('')
  })

  it('says when in words, and never gives a bare date hours', () => {
    const now = new Date('2026-12-17T12:00:00')
    expect(formatWhen(new Date('2026-12-17T11:59:40').toISOString(), now)).toBe('Just now')
    expect(formatWhen(new Date('2026-12-17T11:15:00').toISOString(), now)).toBe('45 min ago')
    expect(formatWhen(new Date('2026-12-17T08:00:00').toISOString(), now)).toBe('4 h ago')
    expect(formatWhen('2026-12-17', now)).toBe('Today')
    expect(formatWhen('2026-12-16', now)).toBe('Yesterday')
    expect(formatWhen('2026-12-13', now)).toBe('4 days ago')
    expect(formatWhen('2026-11-01', now)).toMatch(/2026/)
    expect(formatWhen('', now)).toBe('—')
  })

  it('offers a copy name nobody uses', () => {
    expect(copyName('Audit', ['Audit'])).toBe('Audit (copy)')
    expect(copyName('Audit', ['Audit', 'audit (copy)'])).toBe('Audit (copy 2)')
    expect(copyName('Audit (copy)', ['Audit (copy)'])).toBe('Audit (copy 2)')
  })
})
