import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

import { WORKSPACE_DESTINATIONS } from '../../composables/useWorkspaceNavigation'
import type { FileFolder, FileNode, FileTree } from '../files/fileTree'
import { createFacts, createOptions } from './binderCreate'
import { RAIL_HEADING, binderBreadcrumbs, buildRail, railEntries } from './binderRail'
import type { RailEntry, RailSection } from './binderRail'

function node(id: string, kind: string, title: string, extra: Partial<FileNode> = {}): FileNode {
  return {
    id, ref: `${kind}:${id}`, kind, title, mode: kind === 'file' ? 'native' : 'projected',
    grain: 'item', viewer: null, member_count: 0, updated: null, sign_off: 'not_applicable', ...extra,
  }
}

function folder(id: string, items: FileNode[], folders: FileFolder[] = [], extra: Partial<FileFolder> = {}): FileFolder {
  return { id, label: id, items, folders, ...extra }
}

/** A tree holding one of everything, the way `GET /files/tree` serves it. */
const FULL: FileTree = {
  count: 0,
  folders: [
    folder('inputs', [
      node('document.D1', 'document', 'Expense SOP.docx', { viewer: 'documents' }),
      node('document.D2', 'document', 'Voucher pack.pdf', { viewer: 'documents' }),
      node('table.claims', 'table', 'claims', { viewer: 'data' }),
    ]),
    folder('planning', [
      node('planning.apm', 'planning', 'Audit planning memorandum', { viewer: 'apm' }),
      node('rcm.default', 'rcm', 'Risk and control matrix', { viewer: 'rcm', grain: 'bundle', member_count: 32 }),
      node('rcm.MTX-2', 'rcm', 'Payroll matrix', { viewer: 'rcm', grain: 'bundle', member_count: 4 }),
      node('requirement_register.R1', 'requirement_register', 'ISO 27001 gap', { viewer: 'registers', member_count: 48 }),
    ]),
    folder('analysis', [
      node('analysis', 'analysis', 'Saved analyses', { viewer: 'analysis', grain: 'bundle', member_count: 24 }),
      node('analysis_summary.current', 'analysis_summary', 'EDA memo', { viewer: 'analysis' }),
      node('ruleset', 'ruleset', 'Validation rulesets', { viewer: 'data', grain: 'bundle', member_count: 2 }),
    ]),
    folder('fieldwork', [
      node('datatest', 'datatest', 'Data tests', { viewer: 'data-tests', grain: 'bundle', member_count: 30 }),
      node('doctest', 'doctest', 'Document tests', { viewer: 'doc-tests', grain: 'bundle', member_count: 24 }),
      node('observation', 'observation', 'Observations', { viewer: 'rcm', grain: 'bundle', member_count: 9 }),
      node('working_paper', 'working_paper', 'Working papers', { viewer: 'rcm', grain: 'bundle', member_count: 9 }),
    ]),
    folder('reporting', [
      node('finding', 'finding', 'Findings register', { viewer: 'findings', grain: 'bundle', member_count: 6 }),
      node('report', 'report', 'Report', { viewer: 'report', grain: 'bundle', member_count: 1 }),
    ]),
    folder('files', [], [
      folder('files/Working files', [
        node('F1', 'file', 'Walkthrough.md', { sign_off: 'open' }),
        node('F2', 'file', 'Year-end totals', { content_type: 'table', output_kind: 'totals' }),
      ], [], { path: 'Working files', label: 'Working files', count: 2 }),
    ], { path: '' }),
    folder('skills', [node('skill.approval-limits', 'skill', 'approval-limits')]),
  ],
}

/** A new engagement: just the empty default folder. */
const EMPTY: FileTree = {
  count: 0,
  folders: [
    folder('inputs', []), folder('planning', []), folder('analysis', []), folder('fieldwork', []),
    folder('reporting', []),
    folder('files', [], [
      folder('files/Working files', [], [], { path: 'Working files', label: 'Working files', count: 0 }),
    ], { path: '' }),
    folder('skills', []),
  ],
}

function find(sections: RailSection[], id: string): RailEntry {
  const found = railEntries(sections).find(entry => entry.id === id)
  if (!found) throw new Error(`no rail entry ${id}`)
  return found
}

describe('binder rail', () => {
  it('places every file kind the backend serves under one heading, or lists it as deliberately unplaced', () => {
    // The kinds a file of the engagement can be: each projected or native mode
    // `artifact_kinds.FILE_MODES` declares. A kind added there and not here
    // would otherwise reach the rail only through the Other fallback.
    const source = readFileSync(resolve(process.cwd(), '../backend/app/artifact_kinds.py'), 'utf8')
    const start = source.indexOf('FILE_MODES: dict')
    const block = source.slice(start, source.indexOf('\n}\n', start))
    const declared = [...block.matchAll(/"([a-z_]+)": FileMode\(\s*"(projected|native)"/g)].map(match => match[1])
    expect(declared.length).toBeGreaterThan(10)
    expect(Object.keys(RAIL_HEADING).sort()).toEqual([...new Set(declared)].sort())
  })

  it('reaches every workspace destination from the rail alone', () => {
    // From a row, or from the additions its `+` offers; an engagement holding
    // everything and one holding nothing between them draw every row there is.
    const reached = new Set([FULL, EMPTY].flatMap(tree => railEntries(buildRail(tree, 4)).flatMap(entry => [
      entry.link?.destination,
      ...(entry.create ? createOptions(entry.create, createFacts(tree)) : [])
        .map(option => (option.action.kind === 'navigate' ? option.action.link.destination : undefined)),
    ])))
    // A row of the matrix is opened from the matrix, the assistant is a panel,
    // and `documents` is a scoped alias into the consolidated `files` browser.
    const owed = WORKSPACE_DESTINATIONS.filter(
      destination => destination !== 'rcm-row' && destination !== 'console' && destination !== 'documents',
    )
    expect(owed.filter(destination => !reached.has(destination))).toEqual([])
  })

  it('draws every heading of a new engagement, each empty with a way to add one', () => {
    const rail = buildRail(EMPTY, 0)
    expect(rail.map(section => section.label)).toEqual(['Pulse', 'Sources', 'Workpapers', 'Toolkit & setup'])
    for (const id of ['files', 'data', 'planning', 'analysis', 'rcm', 'registers', 'testing', 'findings', 'report']) {
      const entry = find(rail, id)
      expect(entry.empty, id).toBe(true)
      expect(entry.create, id).toBeTruthy()
      if (id === 'files') {
        expect(entry.link).toEqual({ destination: 'files' })
        expect(entry.children?.map(child => child.label)).toEqual(['Sources', 'Working papers'])
        expect(entry.children?.every(child => child.empty)).toBe(true)
      } else {
        expect(entry.link, id).toEqual({ destination: 'start', state: { heading: entry.create } })
        expect(entry.children, id).toBeUndefined()
      }
    }
    expect(find(rail, 'review').count).toBeNull()
  })

  it('treats a memorandum the tree lists as empty as not written', () => {
    const tree: FileTree = {
      count: 2,
      folders: [folder('planning', [
        node('planning.apm', 'planning', 'Audit planning memorandum', { viewer: 'apm', empty: true }),
        node('planning.context', 'planning', 'Planning context', { viewer: 'apm' }),
      ])],
    }
    expect(find(buildRail(tree, 0), 'planning').empty).toBe(true)
  })

  it('lists workpapers by name and consolidates source documents and working files into one Files entry', () => {
    const rail = buildRail(FULL, 4)
    expect(find(rail, 'files')).toMatchObject({
      label: 'Files',
      count: 4,
      empty: false,
      awaiting: true,
      link: { destination: 'files' },
    })
    expect(find(rail, 'files').children).toMatchObject([
      { id: 'files:sources', label: 'Sources', count: 2, empty: false, link: { destination: 'files', state: { scope: 'sources' } } },
      { id: 'files:working', label: 'Working papers', count: 2, empty: false, awaiting: true, link: { destination: 'files', state: { scope: 'working' } } },
    ])
    expect(railEntries(rail).find(entry => entry.id === 'documents')).toBeUndefined()
    expect(railEntries(rail).find(entry => entry.id === 'other')).toBeUndefined()
    expect(find(rail, 'data').count).toBe(1)
    expect(find(rail, 'rcm').children?.map(entry => entry.label)).toEqual(['Risk and control matrix', 'Payroll matrix'])
    expect(find(rail, 'rcm.MTX-2').link).toEqual({ destination: 'rcm', state: { matrix: 'MTX-2' } })
    expect(find(rail, 'analysis_summary.current').link).toEqual({ destination: 'analysis', state: { memo: 'current' } })
    expect(find(rail, 'registers').children?.map(entry => entry.link)).toEqual([
      { destination: 'registers', state: { register: 'R1' } },
    ])
    expect(find(rail, 'testing').count).toBe(54)
    expect(find(rail, 'findings').count).toBe(6)
    expect(find(rail, 'review').count).toBe(4)
    expect(find(rail, 'skills').count).toBe(1)
  })

  it('lists a kind it does not know under Files rather than dropping it', () => {
    const tree: FileTree = { count: 1, folders: [folder('planning', [node('timeline.T1', 'timeline', 'Investigation timeline')])] }
    const files = find(buildRail(tree, 0), 'files')
    expect(files.empty).toBe(false)
    expect(files.children?.map(entry => entry.label)).toEqual(['Sources', 'Working papers', 'Investigation timeline'])
  })

  it('flattens a single matrix directly under Criteria and prefers item_count', () => {
    const tree: FileTree = {
      count: 2,
      folders: [
        folder('planning', [
          node('rcm.default', 'rcm', 'Risk and control matrix', { viewer: 'rcm', grain: 'bundle', member_count: 33, item_count: 31 }),
        ]),
        folder('reporting', [
          node('finding', 'finding', 'Findings register', { viewer: 'findings', grain: 'bundle', member_count: 28, item_count: 18 }),
        ]),
      ],
    }
    const rail = buildRail(tree, 0)
    const criteria = find(rail, 'criteria')
    expect(criteria.children?.map(entry => entry.id)).toEqual(['rcm.default', 'registers'])
    expect(find(rail, 'rcm.default').count).toBe(31)
    expect(find(rail, 'findings').count).toBe(18)
  })

  it('builds hierarchical header breadcrumbs from the active rail path', () => {
    const rail = buildRail(FULL, 4)
    const routeFor = (link: { destination: string; state?: Record<string, string> }) => ({
      path: `/${link.destination}`,
      query: link.state ?? {},
    })

    expect(binderBreadcrumbs(rail, ['overview'], routeFor)).toEqual([])
    expect(binderBreadcrumbs(rail, ['review'], routeFor)).toEqual([{ label: 'Review' }])
    expect(binderBreadcrumbs(rail, ['files'], routeFor)).toEqual([
      { label: 'Sources' },
      { label: 'Files' },
    ])
    expect(binderBreadcrumbs(rail, ['files', 'files:sources'], routeFor)).toEqual([
      { label: 'Sources' },
      { label: 'Files', to: { path: '/files', query: {} } },
      { label: 'Sources' },
    ])
    expect(binderBreadcrumbs(rail, ['files', 'files:working'], routeFor)).toEqual([
      { label: 'Sources' },
      { label: 'Files', to: { path: '/files', query: {} } },
      { label: 'Working papers' },
    ])
    expect(binderBreadcrumbs(rail, ['criteria', 'registers', 'requirement_register.R1'], routeFor)).toEqual([
      { label: 'Workpapers' },
      { label: 'Criteria' },
      { label: 'Requirement registers', to: { path: '/registers', query: {} } },
      { label: 'ISO 27001 gap' },
    ])
    expect(binderBreadcrumbs(rail, ['skills'], routeFor)).toEqual([
      { label: 'Toolkit & setup' },
      { label: 'Skills' },
    ])
    expect(binderBreadcrumbs(rail, ['setup'], routeFor)).toEqual([
      { label: 'Toolkit & setup' },
      { label: 'Engagement setup' },
    ])
  })
})
