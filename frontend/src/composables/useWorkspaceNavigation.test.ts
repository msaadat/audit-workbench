import { describe, expect, it } from 'vitest'

import {
  BENCH_SECTIONS,
  FILE_SECTIONS,
  destinationForSection,
  destinationLabel,
  routeForTarget,
  sectionLabel,
  surfacePath,
  workspaceRoute,
} from './useWorkspaceNavigation'

/**
 * Navigation is destination-keyed, so a destination moving between surfaces is
 * a one-line change here and a broken link everywhere else. These pin the two
 * paths that carry the most inbound links — the workspace root and the chat —
 * and the invariant that every rail section resolves back to a destination.
 */

describe('surfacePath', () => {
  it('puts the engagement record at the workspace root', () => {
    expect(surfacePath('procurement', 'home')).toBe('/workspace/procurement')
  })

  it('names a work product directly under the workspace', () => {
    // The audit file is a host, not a surface, so it contributes no segment:
    // a reader sees the work product they asked for and nothing else.
    expect(surfacePath('procurement', 'file', 'coverage')).toBe('/workspace/procurement/coverage')
    expect(surfacePath('procurement', 'file', 'apm')).toBe('/workspace/procurement/apm')
  })

  it('keeps bench sections under the bench, which is still a surface', () => {
    expect(surfacePath('procurement', 'bench', 'documents')).toBe('/workspace/procurement/bench/documents')
    expect(surfacePath('procurement', 'bench')).toBe('/workspace/procurement/bench')
  })
})

describe('workspaceRoute', () => {
  it('routes the record destination to the root', () => {
    expect(workspaceRoute('procurement', 'record')).toEqual({
      path: '/workspace/procurement', query: {},
    })
  })

  it('routes the console destination to the record the panel opens over', () => {
    expect(workspaceRoute('procurement', 'console')).toEqual({
      path: '/workspace/procurement', query: {},
    })
  })

  it('lets any destination carry the panel and the chat it should open', () => {
    expect(workspaceRoute('procurement', 'console', { assistant: 'full', chat: 'c1' })).toEqual({
      path: '/workspace/procurement', query: { assistant: 'full', chat: 'c1' },
    })
  })

  it('carries only the query keys the destination owns', () => {
    expect(workspaceRoute('procurement', 'rcm', { rcm: 'RCM-F08A71', test: 'DT-1' })).toEqual({
      path: '/workspace/procurement/coverage',
      query: { rcm: 'RCM-F08A71' },
    })
  })

  it('gives the record no query state to carry', () => {
    expect(workspaceRoute('procurement', 'record', { rcm: 'RCM-F08A71' })).toEqual({
      path: '/workspace/procurement', query: {},
    })
  })
})

describe('rail sections', () => {
  it('no longer lists the record, which is a surface of its own', () => {
    expect(FILE_SECTIONS).not.toContain('record')
  })

  it('resolves every file section back to a destination', () => {
    for (const section of FILE_SECTIONS) {
      expect(destinationForSection('file', section), section).not.toBeNull()
    }
  })

  it('resolves every bench section back to a destination', () => {
    for (const section of BENCH_SECTIONS) {
      expect(destinationForSection('bench', section), section).not.toBeNull()
    }
  })
})

describe('server-supplied targets', () => {
  /**
   * The backend names destinations directly now. These pin the two phase
   * targets that used to arrive as `planning` and `planning?view=rcm`, because
   * nothing translates that vocabulary any more — a backend that still sent it
   * would route the whole planning phase to the assistant, silently.
   */
  it('routes a phase target to the work product it names', () => {
    expect(routeForTarget('procurement', { tab: 'apm' })).toEqual({
      path: '/workspace/procurement/apm', query: {},
    })
    expect(routeForTarget('procurement', { tab: 'rcm', query: { rcm: 'RCM-F08A71' } })).toEqual({
      path: '/workspace/procurement/coverage', query: { rcm: 'RCM-F08A71' },
    })
  })

  it('sends an unknown target to the assistant rather than nowhere', () => {
    expect(routeForTarget('procurement', { tab: 'not-a-destination' })).toEqual({
      path: '/workspace/procurement', query: {},
    })
  })
})

describe('a row as a place of its own', () => {
  it('puts the row id in the path, and the rest in the query', () => {
    expect(workspaceRoute('procurement', 'rcm-row', { rcm: 'RCM-FBB3A7', tab: 'paper' })).toEqual({
      path: '/workspace/procurement/coverage/RCM-FBB3A7', query: { tab: 'paper' },
    })
  })

  it('falls back to the matrix when no row is named', () => {
    // A link to "some row" is a link to the matrix.
    expect(workspaceRoute('procurement', 'rcm-row')).toEqual({
      path: '/workspace/procurement/coverage', query: {},
    })
  })

  it('leaves the matrix itself addressed by query, since the drawer is a state of it', () => {
    expect(workspaceRoute('procurement', 'rcm', { rcm: 'RCM-FBB3A7' })).toEqual({
      path: '/workspace/procurement/coverage', query: { rcm: 'RCM-FBB3A7' },
    })
  })

  it('resolves the coverage section to the matrix, not to one of its rows', () => {
    expect(destinationForSection('file', 'coverage')).toBe('rcm')
  })
})

/**
 * The shell's trail is the only thing that names the page you are on, and the
 * names used to be kept in two hand-written maps — one in each routed host —
 * that disagreed with each other and with the pages they named. One map now,
 * beside the destinations it names.
 */
describe('what a destination is called', () => {
  it('names a work product as its own page names itself', () => {
    // The two that disagreed: the bar said `Test programme` over a page
    // headed `Data tests`, and `Document test results` over `Document tests`.
    expect(sectionLabel('file', 'data-tests')).toBe('Data tests')
    expect(sectionLabel('file', 'doc-tests')).toBe('Document tests')
    expect(sectionLabel('file', 'coverage')).toBe('Risk and control matrix')
    expect(sectionLabel('bench', 'tables')).toBe('Source tables')
  })

  it('says nothing for a section no surface answers for', () => {
    expect(sectionLabel('file', 'dashboard')).toBe('')
    expect(destinationLabel(null)).toBe('')
  })
})

describe('shared Files browser', () => {
  it('keeps the cited page and drops unrelated state on a document link', () => {
    expect(routeForTarget('audit', { tab: 'documents', query: { doc: 'D1', page: '7', file: 'F1' } }))
      .toEqual({ path: '/workspace/audit/files', query: { scope: 'sources', doc: 'D1', page: '7' } })
    expect(workspaceRoute('audit', 'files', { scope: 'working', file: 'F1' }))
      .toEqual({ path: '/workspace/audit/files', query: { scope: 'working', file: 'F1' } })
    expect(destinationForSection('file', 'files')).toBe('files')
  })
})
