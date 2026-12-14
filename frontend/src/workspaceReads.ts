// Only share reads from the same workspace and generation. Keep the wire JSON
// so two editors never receive references to the same mutable document.
const pending = new Map<string, Promise<unknown>>()
const snapshots = new Map<string, { text: string; at: number }>()
const pageReads = new Set([
  'engagement/overview', 'files/tree', 'documents', 'sign-off/queue', 'planning', 'report',
  'report/context', 'rcm/files', 'findings', 'findings/consolidation', 'registers',
  'planning?view=memo', 'planning?view=matrix', 'planning?view=tests',
  'findings?compact=true', 'data-tests?compact=true', 'report/page',
  'analyses', 'data-tests', 'doc-tests/summary', 'rulesets',
])

function canSnapshot(url: string) {
  const path = url.match(/^\/api\/workspaces\/[^/]+\/(.+)$/)?.[1]
  return !!path && (pageReads.has(path) || /^registers\/[^/?]+$/.test(path)
    || path.startsWith('table-facts?') || /^tables\/[^/]+\/profile$/.test(path))
}

const maxChars = 4_000_000
let size = 0

function forget(url: string) {
  size -= snapshots.get(url)?.text.length ?? 0
  snapshots.delete(url)
}

export function invalidateReads(id?: string) {
  const matches = (url: string) => !id || decodeURIComponent(url.split(/[/?]/)[3]) === id
  for (const url of pending.keys()) if (matches(url)) pending.delete(url)
  for (const url of snapshots.keys()) if (matches(url)) forget(url)
}

// Snapshots only seed a page while its fresh request runs.
export function snapshot<T>(url: string, maxAge = 60_000): T | null {
  const entry = snapshots.get(url)
  return entry && Date.now() - entry.at < maxAge ? JSON.parse(entry.text) : null
}

export function sharedRead<T>(url: string, load: (remember: (text: string) => void) => Promise<T>): Promise<T> {
  const existing = pending.get(url)
  if (existing) return existing.then(value => structuredClone(value) as T)
  const task: Promise<T> = load(text => {
    if (pending.get(url) !== task || !canSnapshot(url)) return
    forget(url)
    if (text.length > maxChars) return
    while (size + text.length > maxChars || snapshots.size >= 48) forget(snapshots.keys().next().value!)
    snapshots.set(url, { text, at: Date.now() })
    size += text.length
  }).finally(() => {
    if (pending.get(url) === task) pending.delete(url)
  })
  pending.set(url, task)
  return task
}
