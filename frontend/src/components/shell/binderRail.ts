/**
 * The binder rail's model (docs/ui-redesign.md §3–4): the engagement's files,
 * as `GET /files/tree` serves them, under the rail's fixed headings.
 *
 * The rail has two content sections. Sources is the auditee's material, what
 * was received; Workpapers is everything the audit team or the agent prepared,
 * ending in Working files for the team's own files. Every heading is drawn whether or
 * not a file of its kind exists: an empty one is one muted row with a `+`, so
 * the auditor sees what the engagement could hold.
 *
 * Which page opens a file is the backend's (`artifact_kinds`, carried on each
 * tree item as `viewer`). What this owns is the one thing the backend does not
 * declare: which rail heading each file kind sits under. `RAIL_HEADING` is
 * that table, and `binderRail.test.ts` holds it to the kinds the backend
 * declares, so a kind added there cannot fall out of the rail unnoticed.
 */
import type { RouteLocationRaw } from 'vue-router'
import { filesIn, viewerFor } from '../files/fileTree'
import type { FileNode, FileTree } from '../files/fileTree'
import type { Crumb } from '../../composables/useShell'
import type { WorkspaceDestination } from '../../composables/useWorkspaceNavigation'

export type RailHeading =
  | 'files'
  | 'documents'
  | 'data'
  | 'planning'
  | 'analysis'
  | 'rcm'
  | 'registers'
  | 'testing'
  | 'findings'
  | 'report'
  | 'other'
  | 'skills'

/**
 * The heading each file kind the tree serves sits under, or `null` for a kind
 * the rail deliberately does not list: it is reached through the page of the
 * file it belongs to.
 */
export const RAIL_HEADING: Record<string, RailHeading | null> = {
  document: 'documents',
  table: 'data',
  // Table validation rules are read on the Data page, beside their table.
  ruleset: null,
  planning: 'planning',
  analysis: 'analysis',
  analysis_summary: 'analysis',
  rcm: 'rcm',
  requirement_register: 'registers',
  datatest: 'testing',
  doctest: 'testing',
  // The legacy work program and evidence requests are fieldwork; listed
  // under Testing only when an engagement still holds them.
  procedure: 'testing',
  evidence_request: 'testing',
  // Observations and working papers are the matrix's roll-up, read on the
  // matrix page against the row they belong to.
  observation: null,
  working_paper: null,
  finding: 'findings',
  report: 'report',
  file: 'other',
  skill: 'skills',
}

/** Where a rail row goes: a destination and the state that opens it. */
export interface RailLink {
  /** The audit workspace page. A rail given its own `routeFor` (the plan's) reads `state` instead. */
  destination: WorkspaceDestination
  state?: Record<string, string>
}

export interface RailEntry {
  id: string
  label: string
  icon: string
  /** The page the row opens; a grouping row with no page of its own has none. */
  link: RailLink | null
  /** A bare count beside the label, or none. */
  count?: number | null
  /** No file of this heading's kind yet: drawn muted, one row, with a `+`. */
  empty?: boolean
  /** The heading whose additions the row's `+` offers (`binderCreate`). */
  create?: Exclude<RailHeading, 'skills'>
  /** A heading that holds several files by name, so keeps its `+` once filled. */
  multi?: boolean
  /** A grouping row of headings (Criteria), drawn as a label rather than a page. */
  group?: boolean
  /** Waiting on a person's sign-off (a file under Other). */
  awaiting?: boolean
  children?: RailEntry[]
}

export interface RailSection {
  id: 'pulse' | 'sources' | 'workpapers' | 'toolkit'
  label: string
  entries: RailEntry[]
}

const AWAITING = new Set(['open', 'partly', 'changed_since'])

function nodesOf(tree: FileTree | null): FileNode[] {
  return (tree?.folders ?? []).flatMap(filesIn)
}

/** The count shown in the rail: prefer backend `item_count` over raw `member_count`. */
function countOf(node: FileNode): number {
  return node.item_count ?? node.member_count ?? 0
}

/** A bundle's record count, or `null` when the bundle does not exist. */
function membersOf(nodes: FileNode[], kind: string): number | null {
  const bundles = nodes.filter(node => node.kind === kind)
  return bundles.length ? bundles.reduce((sum, node) => sum + countOf(node), 0) : null
}

function linkFor(node: FileNode, fallback: WorkspaceDestination): RailLink {
  const viewer = viewerFor(node)
  if (viewer) return viewer
  return { destination: fallback, state: { file: node.id } }
}

function heading(
  id: string,
  label: string,
  icon: string,
  link: RailLink,
  options: Partial<RailEntry> = {},
): RailEntry {
  // An empty heading opens the page saying what it holds and how to add one,
  // not the page of a work product that does not exist.
  const opened = options.empty && options.create && id !== 'files' ? { destination: 'start' as const, state: { heading: options.create } } : link
  return { id, label, icon, link: opened, ...options }
}

/** A matrix's own page: the matrix page with that matrix on screen. */
function matrixLink(node: FileNode): RailLink {
  return { destination: 'rcm', state: { matrix: node.id.slice('rcm.'.length) || 'default' } }
}

/**
 * The rail for one engagement: its files under the fixed headings, in the
 * order the binder holds them, with the review queue's count on Review.
 */
export function buildRail(tree: FileTree | null, reviewCount: number | null): RailSection[] {
  const nodes = nodesOf(tree)
  const of = (railHeading: RailHeading) => nodes.filter(node => RAIL_HEADING[node.kind] === railHeading)

  const documents = of('documents').length
  const tables = of('data').length

  // The planning record always projects a memorandum, and holds the planning
  // context as a second file; only a written memorandum fills the heading.
  const memorandum = nodes.find(node => node.id === 'planning.apm') ?? null
  const planning = memorandum && !memorandum.empty ? memorandum : null

  const memos = nodes.filter(node => node.kind === 'analysis_summary')
  const analyses = membersOf(nodes, 'analysis')

  const matrices = of('rcm')
  const registers = of('registers')

  const dataTests = membersOf(nodes, 'datatest')
  const docTests = membersOf(nodes, 'doctest')
  const tests = (dataTests ?? 0) + (docTests ?? 0)

  const findings = membersOf(nodes, 'finding')
  const report = of('report')[0] ?? null

  const filesFolder = (tree?.folders ?? []).find(folder => folder.id === 'files') ?? null
  const otherFiles = filesFolder ? filesIn(filesFolder).length : 0
  // A kind the table does not name is not lost: it is kept under Files so the
  // generic viewer can still open it.
  const unplaced: RailEntry[] = nodes
    .filter(node => !(node.kind in RAIL_HEADING))
    .map(node => ({ id: node.id, label: node.title, icon: 'aw-icon aw-icon-file', link: linkFor(node, 'files') }))
  const totalFiles = documents + otherFiles + unplaced.length
  const filesAwaiting = (filesFolder ? filesIn(filesFolder) : []).some(node => AWAITING.has(node.sign_off))
  const skills = of('skills')

  const pulse: RailSection = {
    id: 'pulse',
    label: 'Pulse',
    entries: [
      heading('overview', 'Overview', 'aw-icon aw-icon-layout-dashboard', { destination: 'record' }),
      heading('review', 'Review', 'aw-icon aw-icon-clipboard-check', { destination: 'review' }, {
        count: reviewCount || null,
      }),
    ],
  }

  const fileChildren: RailEntry[] = [
    heading('files:sources', 'Sources', 'aw-icon aw-icon-file-text', { destination: 'files', state: { scope: 'sources' } }, {
      count: documents || null,
      empty: documents === 0,
    }),
    heading('files:working', 'Working papers', 'aw-icon aw-icon-folder-tree', { destination: 'files', state: { scope: 'working' } }, {
      count: otherFiles || null,
      empty: otherFiles === 0,
      awaiting: filesAwaiting,
    }),
    ...unplaced,
  ]

  const sources: RailSection = {
    id: 'sources',
    label: 'Sources',
    entries: [
      heading('files', 'Files', 'aw-icon aw-icon-folder-open', { destination: 'files' }, {
        count: totalFiles,
        empty: totalFiles === 0,
        create: 'files',
        multi: true,
        awaiting: filesAwaiting,
        children: fileChildren,
      }),
      heading('data', 'Data', 'aw-icon aw-icon-database', { destination: 'data' }, {
        count: tables,
        empty: tables === 0,
        create: 'data',
        // Until Phase 3 makes them one workspace, Tables and Query are two pages.
        children: tables ? [
          heading('data:tables', 'Tables', 'aw-icon aw-icon-table-2', { destination: 'data' }),
          heading('data:query', 'Query', 'aw-icon aw-icon-search', { destination: 'query' }),
        ] : undefined,
      }),
    ],
  }

  const analysisChildren: RailEntry[] = [
    ...memos.map(node => heading(node.id, node.title, 'aw-icon aw-icon-file-chart-column',
      { destination: 'analysis', state: { memo: node.id.slice('analysis_summary.'.length) } })),
    ...(analyses ? [heading('analysis:saved', 'Saved analyses', 'aw-icon aw-icon-chart-column',
      { destination: 'analysis', state: { view: 'procedures' } }, { count: analyses })] : []),
  ]

  const workpapers: RailSection = {
    id: 'workpapers',
    label: 'Workpapers',
    entries: [
      heading('planning', 'Planning memorandum', 'aw-icon aw-icon-map',
        planning ? linkFor(planning, 'apm') : { destination: 'apm' }, {
          empty: !planning,
          create: 'planning',
        }),
      heading('analysis', 'Data analysis', 'aw-icon aw-icon-chart-column', { destination: 'analysis' }, {
        count: memos.length || null,
        empty: analysisChildren.length === 0,
        create: 'analysis',
        multi: true,
        children: analysisChildren.length ? analysisChildren : undefined,
      }),
      {
        id: 'criteria',
        label: 'Criteria',
        icon: 'aw-icon aw-icon-list-checks',
        link: null,
        group: true,
        children: [
          // Single-matrix engagements draw the one matrix directly under
          // Criteria instead of nesting `Risk & control matrix` inside itself.
          matrices.length === 1
            ? heading(matrices[0].id, matrices[0].title, 'aw-icon aw-icon-table', matrixLink(matrices[0]), {
                count: countOf(matrices[0]) || null,
                create: 'rcm',
                multi: true,
                children: [
                  heading(`${matrices[0].id}:matrix`, 'Matrix', 'aw-icon aw-icon-table', matrixLink(matrices[0])),
                  heading(`${matrices[0].id}:cycle`, 'Cycle', 'aw-icon aw-icon-network', { destination: 'cycle' }),
                  heading(`${matrices[0].id}:chain`, 'Chain', 'aw-icon aw-icon-share-2', { destination: 'chain' }),
                ],
              })
            : heading('rcm', 'Risk & control matrix', 'aw-icon aw-icon-table', { destination: 'rcm' }, {
                empty: matrices.length === 0,
                create: 'rcm',
                multi: true,
                // Until Phase 3 folds them into the matrix as tabs, the cycle and
                // the chain are pages of their own, reached from each matrix.
                children: matrices.length ? matrices.map(node => heading(node.id, node.title, 'aw-icon aw-icon-table',
                  matrixLink(node), {
                    count: countOf(node) || null,
                    children: [
                      heading(`${node.id}:matrix`, 'Matrix', 'aw-icon aw-icon-table', matrixLink(node)),
                      heading(`${node.id}:cycle`, 'Cycle', 'aw-icon aw-icon-network', { destination: 'cycle' }),
                      heading(`${node.id}:chain`, 'Chain', 'aw-icon aw-icon-share-2', { destination: 'chain' }),
                    ],
                  })) : undefined,
              }),
          heading('registers', 'Requirement registers', 'aw-icon aw-icon-list-checks', { destination: 'registers' }, {
            empty: registers.length === 0,
            create: 'registers',
            multi: true,
            children: registers.length ? registers.map(node => heading(node.id, node.title, 'aw-icon aw-icon-list-checks',
              linkFor(node, 'registers'), {
                count: node.item_count || null,
              })) : undefined,
          }),
        ],
      },
      heading('testing', 'Testing', 'aw-icon aw-icon-shield', { destination: 'data-tests' }, {
        count: tests || null,
        empty: tests === 0,
        create: 'testing',
        children: tests ? [
          heading('testing:data', 'Data tests', 'aw-icon aw-icon-shield', { destination: 'data-tests' }, { count: dataTests }),
          heading('testing:documents', 'Document tests', 'aw-icon aw-icon-badge-check', { destination: 'doc-tests' }, { count: docTests }),
        ] : undefined,
      }),
      heading('findings', 'Findings', 'aw-icon aw-icon-flag', { destination: 'findings' }, {
        count: findings || null,
        empty: !findings,
        create: 'findings',
      }),
      heading('report', 'Draft report', 'aw-icon aw-icon-file-pen', report ? linkFor(report, 'report') : { destination: 'report' }, {
        empty: !report,
        create: 'report',
      }),
    ],
  }

  const toolkit: RailSection = {
    id: 'toolkit',
    label: 'Toolkit & setup',
    entries: [
      heading('skills', 'Skills', 'aw-icon aw-icon-wand-sparkles', { destination: 'skills' }, {
        count: skills.length || null,
      }),
      heading('setup', 'Engagement setup', 'aw-icon aw-icon-sliders-horizontal', { destination: 'setup' }),
    ],
  }

  return [pulse, sources, workpapers, toolkit]
}

/** Every row of the rail, nested rows included. */
export function railEntries(sections: RailSection[]): RailEntry[] {
  const out: RailEntry[] = []
  const walk = (entries: RailEntry[]) => {
    for (const entry of entries) {
      out.push(entry)
      if (entry.children) walk(entry.children)
    }
  }
  for (const section of sections) walk(section.entries)
  return out
}

/**
 * Hierarchical header crumbs for the active rail path (e.g.
 * `Workpapers > Criteria > ISO 27001 gap`). Overview returns `[]` because the
 * engagement name itself is the Overview crumb.
 */
export function binderBreadcrumbs(
  sections: RailSection[],
  activePath: string[],
  routeFor: (link: RailLink) => RouteLocationRaw,
): Crumb[] {
  if (!activePath.length || activePath[0] === 'overview') return []
  for (const section of sections) {
    let entries = section.entries
    const chain: RailEntry[] = []
    for (const id of activePath) {
      const match = entries.find(entry => entry.id === id)
      if (!match) { chain.length = 0; break }
      chain.push(match)
      entries = match.children ?? []
    }
    if (!chain.length) continue
    const crumbs: Crumb[] = []
    // Pulse has no visible section heading in the rail, so omit it from the trail.
    if (section.id !== 'pulse') crumbs.push({ label: section.label })
    chain.forEach((entry, index) => {
      const isLeaf = index === chain.length - 1
      crumbs.push({
        label: entry.label,
        ...(!isLeaf && entry.link ? { to: routeFor(entry.link) } : {}),
      })
    })
    return crumbs
  }
  return []
}
