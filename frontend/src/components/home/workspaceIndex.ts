import type { WorkspaceListItem } from '../../types'

/** How the index orders workspaces. */
export type WorkspaceSort = 'modified' | 'name' | 'created'
export type WorkspaceView = 'grid' | 'list'

export const SORT_OPTIONS: { label: string; value: WorkspaceSort }[] = [
  { label: 'Last modified', value: 'modified' },
  { label: 'Name', value: 'name' },
  { label: 'Date created', value: 'created' },
]

/** Words a search matches against: name, description, entity and period. */
function haystack(ws: WorkspaceListItem): string {
  return [ws.name, ws.description, ws.entity, ws.period].filter(Boolean).join(' ').toLocaleLowerCase()
}

/** Every whitespace-separated term must appear somewhere, in any order. */
export function matchesQuery(ws: WorkspaceListItem, query: string): boolean {
  const terms = query.toLocaleLowerCase().split(/\s+/).filter(Boolean)
  if (!terms.length) return true
  const text = haystack(ws)
  return terms.every(term => text.includes(term))
}

const collator = new Intl.Collator(undefined, { sensitivity: 'base', numeric: true })

function stamp(ws: WorkspaceListItem, key: 'modified' | 'created'): string {
  return (key === 'modified' ? ws.modified || ws.created : ws.created) || ''
}

/** Newest first for dates, A to Z for names; ties fall back to the name. */
export function sortWorkspaces(items: WorkspaceListItem[], sort: WorkspaceSort): WorkspaceListItem[] {
  const byName = (a: WorkspaceListItem, b: WorkspaceListItem) => collator.compare(a.name, b.name)
  return [...items].sort((a, b) => {
    if (sort === 'name') return byName(a, b)
    // ISO strings: a date-only `created` sorts before any time on that day.
    const order = stamp(b, sort).localeCompare(stamp(a, sort))
    return order || byName(a, b)
  })
}

export function indexWorkspaces(items: WorkspaceListItem[], query: string, sort: WorkspaceSort) {
  return sortWorkspaces(items.filter(ws => matchesQuery(ws, query)), sort)
}

/** The engagement's entity and period on one line, or ''. */
export function briefLine(ws: Pick<WorkspaceListItem, 'entity' | 'period'>): string {
  return [ws.entity, ws.period].map(v => (v || '').trim()).filter(Boolean).join(' · ')
}

function parse(value: string): Date | null {
  if (!value) return null
  // A bare date is a local calendar day, not UTC midnight.
  const date = /^\d{4}-\d{2}-\d{2}$/.test(value) ? new Date(`${value}T00:00:00`) : new Date(value)
  return Number.isNaN(date.getTime()) ? null : date
}

const dayFormat = new Intl.DateTimeFormat(undefined, { day: 'numeric', month: 'short', year: 'numeric' })

function startOfDay(date: Date): number {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime()
}

/**
 * When something happened, as a person says it: "Just now", "5 min ago",
 * "3 h ago" today, "Yesterday", "4 days ago" within the week, then the date.
 * A bare date (no time) never claims minutes or hours.
 */
export function formatWhen(value: string | undefined, now: Date = new Date()): string {
  const date = parse(value || '')
  if (!date) return '—'
  const dateOnly = /^\d{4}-\d{2}-\d{2}$/.test(value || '')
  const days = Math.round((startOfDay(now) - startOfDay(date)) / 86_400_000)
  if (days <= 0) {
    if (dateOnly) return 'Today'
    const minutes = Math.floor((now.getTime() - date.getTime()) / 60_000)
    if (minutes < 1) return 'Just now'
    if (minutes < 60) return `${minutes} min ago`
    return `${Math.floor(minutes / 60)} h ago`
  }
  if (days === 1) return 'Yesterday'
  if (days < 7) return `${days} days ago`
  return dayFormat.format(date)
}

/** The full timestamp, for a tooltip. */
export function formatExact(value: string | undefined): string {
  const date = parse(value || '')
  if (!date) return ''
  return /^\d{4}-\d{2}-\d{2}$/.test(value || '')
    ? dayFormat.format(date)
    : date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
}

/** The name a duplicate is offered under: "X (copy)", then "X (copy 2)", ... */
export function copyName(name: string, taken: Iterable<string>): string {
  const used = new Set([...taken].map(n => n.trim().toLocaleLowerCase()))
  const base = name.replace(/ \(copy(?: \d+)?\)$/, '')
  let candidate = `${base} (copy)`
  for (let n = 2; used.has(candidate.toLocaleLowerCase()); n += 1) candidate = `${base} (copy ${n})`
  return candidate
}

function readStored<T extends string>(key: string, allowed: readonly T[], fallback: T): T {
  try {
    const value = window.localStorage.getItem(key) as T | null
    return value && allowed.includes(value) ? value : fallback
  } catch {
    return fallback
  }
}

function writeStored(key: string, value: string) {
  try {
    window.localStorage.setItem(key, value)
  } catch {
    // Private mode or a full store: the choice simply is not remembered.
  }
}

const VIEW_KEY = 'aw.home.view'
const SORT_KEY = 'aw.home.sort'

export const storedView = () => readStored<WorkspaceView>(VIEW_KEY, ['grid', 'list'], 'grid')
export const storedSort = () => readStored<WorkspaceSort>(SORT_KEY, ['modified', 'name', 'created'], 'modified')
export const rememberView = (view: WorkspaceView) => writeStored(VIEW_KEY, view)
export const rememberSort = (sort: WorkspaceSort) => writeStored(SORT_KEY, sort)
