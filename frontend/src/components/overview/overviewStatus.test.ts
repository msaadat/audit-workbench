import { describe, expect, it } from 'vitest'

import type { FileFolder, FileNode, FileTree } from '../files/fileTree'
import { buildRail } from '../shell/binderRail'
import { barSegments, nextRow, overviewSections, reviewGroupLink, strip, suggestions } from './overviewStatus'
import type { OverviewPayload, OverviewRowPayload } from './overviewStatus'

function node(id: string, kind: string, title: string, extra: Partial<FileNode> = {}): FileNode {
  return {
    id, ref: `${kind}:${id}`, kind, title, mode: 'projected',
    grain: 'item', viewer: null, member_count: 0, updated: null, sign_off: 'not_applicable', ...extra,
  }
}

function folder(id: string, items: FileNode[], folders: FileFolder[] = [], extra: Partial<FileFolder> = {}): FileFolder {
  return { id, label: id, items, folders, ...extra }
}

const TREE: FileTree = {
  count: 0,
  folders: [
    folder('inputs', [
      node('document.D1', 'document', 'Expense SOP.docx', { viewer: 'documents' }),
      node('table.claims', 'table', 'claims', { viewer: 'data' }),
    ]),
    folder('planning', [
      node('rcm.default', 'rcm', 'Main RCM', { viewer: 'rcm', grain: 'bundle', member_count: 3 }),
    ]),
    folder('files', [], [], { path: '' }),
  ],
}

function row(id: string, label: string, state: OverviewRowPayload['state'], extra: Partial<OverviewRowPayload> = {}): OverviewRowPayload {
  return { id, label, state, figures: [], ...extra }
}

function payload(overrides: Partial<OverviewPayload> = {}, workpapers?: OverviewRowPayload[]): OverviewPayload {
  return {
    name: 'Treasury FY25',
    entity: 'Acme',
    period: 'FY25',
    needs_a_person: { count: 0, items: [] },
    next: null,
    fork: false,
    sections: [
      { id: 'sources', label: 'Sources', rows: [
        row('documents', 'Documents', 'done', { figures: ['1'] }),
        row('data', 'Data', 'done', { figures: ['1 table'] }),
      ] },
      { id: 'workpapers', label: 'Workpapers', rows: workpapers ?? [
        row('planning', 'Planning memorandum', 'not_started'),
        row('criteria', 'Criteria', null, { children: [
          row('rcm.default', 'Main RCM', 'waiting', { kind: 'rcm', figures: ['3 rows', '1 concluded'], bar: { met: 1, no_conclusion: 2 } }),
          row('registers', 'Requirement registers', 'not_started', { kind: 'register', empty: true }),
        ] }),
        row('testing', 'Testing', 'next', { figures: ['0/2 run', '0 exceptions'] }),
        row('findings', 'Findings', 'waiting'),
        row('report', 'Draft report', 'waiting'),
      ] },
    ],
    ...overrides,
  }
}

const rail = buildRail(TREE, 0)

describe('overviewSections', () => {
  it('joins each row to the page the rail opens and the + it offers', () => {
    const sections = overviewSections(payload({ next: 'testing' }), rail)
    const workpapers = sections[1].rows
    const criteria = workpapers.find(item => item.id === 'criteria')!
    expect(criteria.group).toBe(true)
    expect(criteria.children[0].link).toEqual({ destination: 'rcm', state: { matrix: 'default' } })
    // An empty heading is a `+`, opening its additions rather than a page.
    expect(workpapers.find(item => item.id === 'planning')!.create).toBe('planning')
    expect(criteria.children[1].create).toBe('registers')
    // Waiting on something earlier offers nothing to add.
    expect(workpapers.find(item => item.id === 'findings')!.create).toBeNull()
  })

  it('links the Documents status row to the source documents view', () => {
    const sections = overviewSections(payload(), rail)
    expect(sections[0].rows[0].link).toEqual({ destination: 'documents' })
    expect(sections[1].rows.find(item => item.id === 'other')).toBeUndefined()
  })

  it('finds the one next row wherever it sits', () => {
    expect(nextRow(overviewSections(payload({ next: 'testing' }), rail))?.id).toBe('testing')
  })
})

describe('barSegments', () => {
  it('says a matrix and a register in their own words, skipping zeros', () => {
    expect(barSegments({ met: 14, not_met: 4, no_control: 2, partly_met: 0 }, 'rcm').map(s => `${s.count} ${s.word}`))
      .toEqual(['14 effective', '4 ineffective', '2 no control'])
    expect(barSegments({ met: 30, partly_met: 10, not_met: 8 }, 'register').map(s => `${s.count} ${s.word}`))
      .toEqual(['30 covered', '10 partly covered', '8 gaps'])
  })
})

describe('suggestions', () => {
  it('leads with the next step when the files imply one', () => {
    const data = payload({ next: 'testing' })
    expect(suggestions(data, overviewSections(data, rail))[0].label).toBe('Run the untested tests')
  })

  it('offers each branch at the post-sources fork and chooses none', () => {
    const data = payload({ fork: true }, [
      row('planning', 'Planning memorandum', 'not_started'),
      row('testing', 'Testing', 'waiting'),
    ])
    const labels = suggestions(data, overviewSections(data, rail)).map(item => item.label)
    expect(labels).toEqual(['Draft planning memorandum', 'Start a gap assessment', 'Build a checklist', 'Run data analysis'])
  })

  it('counts the unread documents into the suggestion', () => {
    const data = payload({ next: 'documents' })
    data.sections[0].rows[0] = row('documents', 'Documents', 'next', { figures: ['84', '12 unread'] })
    expect(suggestions(data, overviewSections(data, rail))[0].label).toBe('Read the 12 unread documents')
  })

  it('says Draft remaining findings when findings already exist', () => {
    const data = payload({ next: 'findings' })
    data.sections[1].rows[3] = row('findings', 'Findings', 'next', { figures: ['18', '18 confirmed', '0 draft'] })
    expect(suggestions(data, overviewSections(data, rail))[0].label).toBe('Draft remaining findings')
  })
})

describe('strip', () => {
  it('names the next step, who is waiting and the run in one line', () => {
    const data = payload({ next: 'testing', needs_a_person: { count: 4, items: [] } })
    expect(strip(data, overviewSections(data, rail), { status: 'running' }))
      .toEqual(['Testing next', '4 need a person', 'Running'])
    expect(strip(data, overviewSections(data, rail), { status: 'awaiting_approval' }).at(-1)).toBe('Run waiting for you')
  })
})

describe('reviewGroupLink', () => {
  it('routes consolidated review groups straight to their work product page', () => {
    expect(reviewGroupLink({ kind: 'finding', act: 'confirmed', id: 'finding', title: 'Confirmed for reporting', count: 29, state: 'open' }))
      .toEqual({ destination: 'findings', state: {} })
    expect(reviewGroupLink({ kind: 'file', act: 'signed_off', id: 'FILE-1', title: 'Notes', count: 1, state: 'open' }))
      .toEqual({ destination: 'files', state: { file: 'FILE-1' } })
    expect(reviewGroupLink({ kind: 'file', act: 'signed_off', id: 'file', title: 'Signed off', count: 3, state: 'open' }))
      .toEqual({ destination: 'files', state: {} })
    expect(reviewGroupLink({ kind: 'rcm_matrix', act: 'reviewed', id: 'default', title: 'Risk and control matrix', count: 1, state: 'open' }))
      .toEqual({ destination: 'rcm', state: {} })
    expect(reviewGroupLink({ kind: 'cycle_ruleset', act: 'approved', id: 'R1', title: 'Ruleset', count: 1, state: 'open' }))
      .toEqual({ destination: 'cycle', state: {} })
    expect(reviewGroupLink({ kind: 'skill', act: 'accepted', id: 'row-count', title: 'Row count', count: 1, state: 'open' }))
      .toEqual({ destination: 'skills', state: { skill: 'row-count' } })
  })
})
