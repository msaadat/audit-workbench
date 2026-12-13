import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import type { LocationQueryRaw, RouteLocationRaw } from 'vue-router'

type QueryValue = string | number | null | undefined

/**
 * Workspace navigation is destination-keyed, not path-keyed. Callers name where
 * they want to go ("rcm", "doc-tests") and this module owns which surface that
 * destination currently lives on. Destinations are the only vocabulary: the
 * `?tab=` queries they replaced are gone from the router, from the backend's
 * navigation targets, and from this module.
 */

/**
 * `home` is the engagement record at the workspace root: the landing question
 * is "what was done here". The assistant answers a different one, and is no
 * longer a surface at all — it is a panel over whichever page you are on, so
 * it contributes no path.
 *
 * `file` is a host rather than a place: it names which component answers for a
 * work product, and its sections sit directly under the workspace. The audit
 * file stopped being a surface when the record became the index, and the
 * `/file/` segment outlived the thing it named.
 */
export type WorkspaceSurface = 'home' | 'file' | 'bench'

export type WorkspaceDestination =
  | 'console'
  | 'record'
  | 'apm'
  | 'cycle'
  | 'rcm'
  | 'rcm-row'
  | 'registers'
  | 'chain'
  | 'doc-tests'
  | 'data-tests'
  | 'findings'
  | 'report'
  | 'files'
  | 'skills'
  | 'setup'
  | 'review'
  | 'documents'
  | 'data'
  | 'query'
  | 'analysis'
  | 'start'

interface DestinationSpec {
  surface: WorkspaceSurface
  /** Path segment under the surface; the record and the panel have none. */
  section: string
  /** Query keys this destination owns, so deep links can be normalized. */
  keys: readonly string[]
  /**
   * The state key that becomes a path segment rather than a query parameter.
   *
   * One work product per route is the rule everywhere else here; a single RCM
   * row is the first thing that is *inside* a work product and still deserves
   * its own address, because it is what a reviewer is sent. Without the key's
   * value the destination collapses to its section, which is the matrix — a
   * link to "some row" is a link to the matrix.
   */
  param?: string
}

const DESTINATIONS: Record<WorkspaceDestination, DestinationSpec> = {
  /**
   * The assistant is a panel now, not a place. The key stays — the backend
   * names `console` as a navigation target in milestones and suggestions — but
   * it resolves to the record with the panel expanded, which is what the route
   * itself redirects to.
   */
  console: { surface: 'home', section: '', keys: ['chat', 'assistant'] },
  // What the engagement holds, keyed by work product rather than by the chat
  // that asked for it. Drawn from the audit graph, with run history layered on.
  record: { surface: 'home', section: '', keys: [] },
  // `create` asks the page to open its editor on a memorandum not yet written.
  apm: { surface: 'file', section: 'apm', keys: ['create'] },
  // The shape of the process, between the memorandum it is read from and the
  // matrix that takes its process names from it.
  cycle: { surface: 'file', section: 'cycle', keys: [] },
  // `paper` names the row whose working paper is open, so a rendered paper is
  // a link someone can send rather than a dialog only they can see.
  // `matrix` names the matrix on screen, where the engagement holds several;
  // `create=matrix` opens the dialog that makes another.
  rcm: { surface: 'file', section: 'coverage', keys: ['rcm', 'observation', 'paper', 'matrix', 'create'] },
  // One row as a page: `?rcm=` opens the drawer over the matrix, this opens
  // the row itself. `tab` picks which of its tabs — definition, attributes,
  // tests, the working paper, or where the row came from.
  'rcm-row': { surface: 'file', section: 'coverage', keys: ['rcm', 'tab'], param: 'rcm' },
  // Requirement registers: checklists and gap assessments. `register` names
  // the open one. Under planning beside the matrix for now — both are
  // criteria files, and where they sit is due to be reorganized.
  registers: { surface: 'file', section: 'registers', keys: ['register'] },
  // The derivation spine for one risk, source through to finding.
  chain: { surface: 'file', section: 'chain', keys: ['rcm'] },
  'doc-tests': { surface: 'file', section: 'doc-tests', keys: ['test', 'item', 'create', 'rcm'] },
  'data-tests': { surface: 'file', section: 'data-tests', keys: ['test', 'create', 'rcm'] },
  findings: { surface: 'file', section: 'findings', keys: ['finding'] },
  report: { surface: 'file', section: 'report', keys: [] },
  // Every file of the engagement in its folder (framework 1g). `file` names
  // the one selected; a file no page shows opens here, in the generic viewer.
  files: { surface: 'file', section: 'files', keys: ['scope', 'file', 'doc', 'page', 'edit'] },
  // Workspace and reusable skills (browse, author, accept, run).
  skills: { surface: 'file', section: 'skills', keys: ['skill'] },
  // Engagement-wide configuration: Scope & criteria, Templates, Knowledge packs.
  setup: { surface: 'file', section: 'setup', keys: ['tab', 'template'] },
  // Everything a person still owes a sign-off, across the six acts. `kind`
  // narrows it to one act.
  review: { surface: 'file', section: 'review', keys: ['kind'] },
  documents: { surface: 'file', section: 'files', keys: ['doc', 'page'] },
  data: { surface: 'bench', section: 'tables', keys: ['table'] },
  query: { surface: 'bench', section: 'query', keys: [] },
  // `view` picks Summary vs. Procedures; `filter` and `analysis` are
  // Procedures-only (a triage bucket and the open procedure); `memo` names the
  // memo the Summary shows, where there are several.
  analysis: { surface: 'bench', section: 'analysis', keys: ['filter', 'analysis', 'view', 'memo'] },
  // The binder layout's page for a heading that holds nothing yet: what the
  // workpaper is and the ways to add one. `heading` names the rail heading.
  start: { surface: 'file', section: 'start', keys: ['heading'] },
}

/** Every destination this build can route to. */
export const WORKSPACE_DESTINATIONS = Object.keys(DESTINATIONS) as WorkspaceDestination[]

/** Sections in rail order, per surface. */
export const FILE_SECTIONS = [
  'apm', 'cycle', 'coverage', 'registers', 'data-tests', 'doc-tests', 'findings', 'chain', 'report', 'files', 'skills', 'setup', 'review',
] as const
export const BENCH_SECTIONS = ['tables', 'query', 'analysis'] as const
/** Sections only the binder layout links to, so the section switcher omits them. */
export const BINDER_SECTIONS = ['start'] as const

export function isDestination(value: string): value is WorkspaceDestination {
  return value in DESTINATIONS
}

/** Reverse lookup used by the surface rails to mark the active entry. */
export function destinationForSection(
  surface: WorkspaceSurface,
  section: string,
): WorkspaceDestination | null {
  const found = (Object.keys(DESTINATIONS) as WorkspaceDestination[]).find(
    key => DESTINATIONS[key].surface === surface && DESTINATIONS[key].section === section,
  )
  return found ?? null
}

/**
 * What a destination is called where a reader can see it.
 *
 * One map, because there were two and they disagreed with each other and with
 * the pages they named: the bar over the data tests said `Test programme`
 * while the page's own `h1` said `Data tests`, and the bar over the document
 * tests said `Document test results` over a page titled `Document tests`. The
 * names here are each page's own title, so the trail and the heading directly
 * under it cannot say different things.
 *
 * These are page names, not the record's row labels. The record names the
 * *artifact* a stage filed — `Test programme`, `Document test results`,
 * `Fieldwork results` — and three of its rows can point at one page, so its
 * vocabulary is a different one and stays where it is.
 */
const DESTINATION_LABEL: Record<WorkspaceDestination, string> = {
  console: 'Assistant',
  record: 'Engagement record',
  apm: 'Audit planning memorandum',
  cycle: 'Cycle design',
  rcm: 'Risk and control matrix',
  'rcm-row': 'Risk and control matrix',
  registers: 'Requirement registers',
  chain: 'Chain',
  'doc-tests': 'Document tests',
  'data-tests': 'Data tests',
  findings: 'Findings',
  report: 'Draft audit report',
  files: 'Files',
  skills: 'Skills',
  setup: 'Engagement setup',
  review: 'Review',
  documents: 'Documents',
  data: 'Source tables',
  query: 'Query',
  analysis: 'Analysis',
  start: 'Start',
}

/** The label for a destination, or nothing for one this build cannot name. */
export function destinationLabel(destination: WorkspaceDestination | null): string {
  return destination ? DESTINATION_LABEL[destination] ?? '' : ''
}

/** The label for a section of a surface, which is what the routed hosts hold. */
export function sectionLabel(surface: WorkspaceSurface, section: string): string {
  return destinationLabel(destinationForSection(surface, section))
}

export function surfacePath(workspaceId: string, surface: WorkspaceSurface, section = ''): string {
  const base = `/workspace/${workspaceId}`
  if (surface === 'home') return base
  // Work products are named directly: `/workspace/x/apm`, not `/x/file/apm`.
  if (surface === 'file') return `${base}/${section}`
  return section ? `${base}/${surface}/${section}` : `${base}/${surface}`
}

/** Keep only the state a destination owns; drop keys left over from other tabs. */
function ownedQuery(
  destination: WorkspaceDestination,
  state: Record<string, QueryValue>,
  skip?: string,
): LocationQueryRaw {
  const query: LocationQueryRaw = {}
  for (const [key, value] of Object.entries(state)) {
    if (value === undefined || value === null || value === '') continue
    if (key === skip) continue
    if (!DESTINATIONS[destination].keys.includes(key)) continue
    query[key] = value
  }
  return query
}

/** Build a workspace deep link from destination-owned state only. */
export function workspaceRoute(
  workspaceId: string,
  destination: WorkspaceDestination,
  state: Record<string, QueryValue> = {},
): RouteLocationRaw {
  const spec = DESTINATIONS[destination]
  const param = spec.param ? String(state[spec.param] ?? '') : ''
  const base = surfacePath(workspaceId, spec.surface, spec.section)
  const query = ownedQuery(destination, state, param ? spec.param : undefined)
  if (destination === 'documents') query.scope = 'sources'
  return {
    path: param ? `${base}/${encodeURIComponent(param)}` : base,
    query,
  }
}

/**
 * Resolve a server-supplied navigation target. The backend names destinations,
 * so this is a validation step rather than a translation: a target this build
 * does not know falls back to the console instead of routing nowhere.
 */
export function routeForTarget(
  workspaceId: string,
  target: { tab: string; query?: Record<string, string> },
): RouteLocationRaw {
  const query = target.query ?? {}
  return workspaceRoute(workspaceId, isDestination(target.tab) ? target.tab : 'console', query)
}

/**
 * Navigation bound to the workspace in the current route. Components inside a
 * workspace never need to thread the id through to reach another destination.
 */
export function useWorkspaceNav() {
  const route = useRoute()
  const router = useRouter()
  const workspaceId = computed(() => String(route.params.id ?? ''))

  function to(destination: WorkspaceDestination, state: Record<string, QueryValue> = {}) {
    return workspaceRoute(workspaceId.value, destination, state)
  }
  return {
    workspaceId,
    to,
    push: (destination: WorkspaceDestination, state: Record<string, QueryValue> = {}) =>
      router.push(to(destination, state)),
    replace: (destination: WorkspaceDestination, state: Record<string, QueryValue> = {}) =>
      router.replace(to(destination, state)),
    target: (value: { tab: string; query?: Record<string, string> }) =>
      routeForTarget(workspaceId.value, value),
    replaceTarget: (value: { tab: string; query?: Record<string, string> }) =>
      router.replace(routeForTarget(workspaceId.value, value)),
  }
}
