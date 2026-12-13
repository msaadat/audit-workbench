/**
 * The folder view's model (framework 1g): the tree `GET /files/tree` returns,
 * which page opens each file, and what its sign-off state is called.
 *
 * Which folder a file sits in, and which page shows it, are the backend's —
 * declared once per kind in `artifact_kinds` — so nothing here restates a kind
 * list. What this owns is the one translation the backend cannot make: from a
 * file to the destination state that opens that file rather than its page.
 */
import { isDestination } from '../../composables/useWorkspaceNavigation'
import type { WorkspaceDestination } from '../../composables/useWorkspaceNavigation'
import type { UiState } from '../ui/UiStateIcon.vue'

/** One file's sign-off, summed over its records for a file of records. */
export type FileSignOff =
  | 'open'
  | 'signed'
  | 'partly'
  | 'changed_since'
  | 'unverified'
  | 'not_applicable'

export interface FileNode {
  id: string
  ref: string
  kind: string
  title: string
  mode: 'native' | 'projected'
  grain: 'bundle' | 'item'
  /** A destination, or none: the generic viewer shows it. */
  viewer: string | null
  member_count: number
  /** Human-facing count for the rail (e.g. RCM rows without cycle/ruleset, active findings). */
  item_count?: number | null
  updated: string | null
  sign_off: FileSignOff
  /** Listed but not yet written: the planning record always projects a memorandum. */
  empty?: boolean
  content_type?: string | null
  output_kind?: string | null
  /** A document pack's vouchers, cut from it by segmentation. */
  children?: FileNode[]
}

export interface FileFolder {
  id: string
  label: string
  items: FileNode[]
  folders: FileFolder[]
  count?: number
  /**
   * A folder under Files: its path there (`''` for Files itself). Only these
   * hold a person's files, and only these are written to from this page.
   */
  path?: string
  /** A folder a person made: renamed and removed; the two default ones are not. */
  editable?: boolean
}

/** What can be done to a folder from its row in the tree. */
export type FolderAction = 'new-folder' | 'new-file' | 'upload' | 'rename' | 'remove' | 'import'


export interface FileTree {
  folders: FileFolder[]
  count: number
}

/** A file's sign-off as the five audit-file states draw it, and its word. */
export const SIGN_OFF: Record<FileSignOff, { state: UiState; label: string } | null> = {
  open: { state: 'not_started', label: 'Awaits sign-off' },
  signed: { state: 'done', label: 'Signed off' },
  // A sign-off from before the hash was kept: signed, but whether it has
  // moved since cannot be said, so it is not drawn as plainly done.
  unverified: { state: 'done', label: 'Signed off, unverified' },
  partly: { state: 'next', label: 'Partly signed off' },
  changed_since: { state: 'attention', label: 'Changed since sign-off' },
  not_applicable: null,
}

/**
 * A file's sign-off in its kind's own words. A skill is not signed off but
 * accepted: the agent drafts one, and a draft is what no person has accepted
 * (framework S6).
 */
export function signOffFor(node: FileNode): { state: UiState; label: string } | null {
  const base = SIGN_OFF[node.sign_off]
  if (!base || node.kind !== 'skill') return base
  const words: Partial<Record<FileSignOff, string>> = {
    open: 'Draft, awaits acceptance',
    signed: 'Accepted',
    unverified: 'Accepted',
    changed_since: 'Changed since accepted',
  }
  return { ...base, label: words[node.sign_off] ?? base.label }
}

/** The skill a file in the Skills folder is, or `null` for any other file. */
export function skillName(node: FileNode | null): string | null {
  return node?.kind === 'skill' ? instance(node) : null
}

/** The record id inside a projected file's id: `document.D1` → `D1`. */
function instance(node: FileNode): string {
  const dot = node.id.indexOf('.')
  return dot === -1 ? node.id : node.id.slice(dot + 1)
}

/**
 * The page that shows a file, and the state that opens this file on it, or
 * `null` when no page does — the generic viewer shows it in place.
 */
export function viewerFor(
  node: FileNode,
): { destination: WorkspaceDestination; state: Record<string, string> } | null {
  if (node.kind === 'skill') return { destination: 'skills', state: { skill: instance(node) } }
  if (!node.viewer || !isDestination(node.viewer)) return null
  const destination = node.viewer
  if (node.kind === 'document') return { destination, state: { doc: instance(node) } }
  if (node.kind === 'table') return { destination, state: { table: instance(node) } }
  if (node.kind === 'analysis') return { destination, state: { view: 'procedures' } }
  if (node.kind === 'requirement_register') return { destination, state: { register: instance(node) } }
  if (node.kind === 'analysis_summary') return { destination, state: { view: 'summary', memo: instance(node) } }
  if (node.kind === 'rcm') return { destination, state: { matrix: instance(node) } }
  return { destination, state: {} }
}

/** Every file in a folder, its subfolders' and its packs' included. */
export function filesIn(folder: FileFolder): FileNode[] {
  const out: FileNode[] = []
  const walk = (nodes: FileNode[]) => {
    for (const node of nodes) {
      out.push(node)
      if (node.children) walk(node.children)
    }
  }
  walk(folder.items)
  for (const child of folder.folders) out.push(...filesIn(child))
  return out
}

/** The file with this id anywhere in the tree. */
export function findFile(tree: FileTree | null, id: string): FileNode | null {
  if (!tree || !id) return null
  for (const folder of tree.folders) {
    const found = filesIn(folder).find(node => node.id === id)
    if (found) return found
  }
  return null
}

/** How many files in a folder await a person: open, partly or moved since. */
export function awaiting(folder: FileFolder): number {
  return filesIn(folder).filter(node => ['open', 'partly', 'changed_since'].includes(node.sign_off)).length
}

/** A folder narrowed to files whose title holds the text; packs keep a match inside. */
export function filterFolder(folder: FileFolder, text: string): FileFolder {
  const needle = text.trim().toLowerCase()
  if (!needle) return folder
  const keep = (nodes: FileNode[]): FileNode[] =>
    nodes.flatMap(node => {
      const children = node.children ? keep(node.children) : []
      if (node.title.toLowerCase().includes(needle) || children.length) {
        return [{ ...node, ...(node.children ? { children } : {}) }]
      }
      return []
    })
  return {
    ...folder,
    items: keep(folder.items),
    folders: folder.folders.map(child => filterFolder(child, text)),
  }
}

/** The icon a file is drawn with, by what it holds rather than by kind name. */
export function fileIcon(node: FileNode): string {
  if (node.kind === 'table') return 'aw-icon-table'
  if (node.kind === 'document') return node.children?.length ? 'aw-icon-files' : 'aw-icon-file-text'
  if (node.kind === 'skill') return 'aw-icon-sparkles'
  if (node.content_type === 'table') return 'aw-icon-file-spreadsheet'
  if (node.content_type === 'json') return 'aw-icon-file-code'
  if (node.grain === 'bundle') return 'aw-icon-folder-open'
  return 'aw-icon-file'
}

/** A folder a person files into: under Files, and not Files itself. */
export function holdsFiles(folder: FileFolder): boolean {
  return typeof folder.path === 'string' && folder.path !== ''
}

/** What a folder's row offers, in the order it is drawn. */
export function folderActions(folder: FileFolder): FolderAction[] {
  if (folder.id === 'inputs') return ['import']
  if (typeof folder.path !== 'string') return []
  if (folder.path === '') return ['new-folder']
  const actions: FolderAction[] = ['new-file', 'upload', 'new-folder']
  if (folder.editable) actions.push('rename')
  if (folder.editable && !filesIn(folder).length) actions.push('remove')
  return actions
}

/** A free file: the one kind a person files, moves and deletes here. */
export function isFreeFile(node: FileNode | null): boolean {
  return node?.kind === 'file' && node.mode === 'native'
}

/** Every folder a file can be filed in, by path, in tree order. */
export function folderPaths(tree: FileTree | null): string[] {
  const out: string[] = []
  const walk = (folder: FileFolder) => {
    if (holdsFiles(folder)) out.push(folder.path!)
    folder.folders.forEach(walk)
  }
  tree?.folders.forEach(walk)
  return out
}

/** The folder under Files that holds this file, or `null`. */
export function folderOf(tree: FileTree | null, id: string): string | null {
  let found: string | null = null
  const walk = (folder: FileFolder) => {
    if (holdsFiles(folder) && folder.items.some(node => node.id === id)) found = folder.path!
    folder.folders.forEach(walk)
  }
  tree?.folders.forEach(walk)
  return found
}

/** The path a new folder takes inside `parent`: Files itself is no prefix. */
export function childPath(parent: string, name: string): string {
  const clean = name.trim()
  return parent ? `${parent}/${clean}` : clean
}

/** The path a folder takes once renamed: same parent, new last name. */
export function renamedPath(path: string, name: string): string {
  const slash = path.lastIndexOf('/')
  return childPath(slash === -1 ? '' : path.slice(0, slash), name)
}
