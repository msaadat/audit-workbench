/**
 * The review queue's model: what `GET /sign-off/queue` returns, which page
 * each item or consolidated group opens on, and the words for its act.
 *
 * The backend decides what is owed — six acts, each its own kind's
 * (`app/sign_off.py`) — and keeps them apart. The review tab presents one
 * consolidated row per act so a person can either jump straight to that
 * surface (e.g. Findings, Files, Matrices) or approve all ready items in the
 * group from here.
 */
import type { WorkspaceDestination } from '../../composables/useWorkspaceNavigation'
import { plural } from '../../format'
import type { UiState } from '../ui/UiStateIcon.vue'

/**
 * The queue owes a matrix review as a whole (`rcm_matrix`); single rows and
 * document readings are never owed, but stay in the type for older payloads.
 */
export type QueueKind =
  | 'finding' | 'rcm_matrix' | 'rcm' | 'cycle_ruleset' | 'document_analysis' | 'file' | 'skill'

export interface PreparedBy {
  by: 'agent' | 'person'
  user_id?: string
  name?: string
  run_id?: string
  capability?: string
}

export interface QueueItem {
  ref: string
  kind: QueueKind
  id: string
  title: string
  act: string
  label: string
  state: 'open' | 'changed_since'
  prepared_by: PreparedBy | null
  signed_at: string | null
  sha1: string | null
  /** A matrix's row counts; a finding's reason for being blocked is `blocked`. */
  detail?: { rows?: number; reviewed?: number; changed_since?: string[] }
  /** A finding's support issues: confirming it would be refused until they are met. */
  blocked?: string[]
}

export interface QueueGroup {
  kind: QueueKind
  act: string
  label: string
  count: number
  items: QueueItem[]
}

export interface ReviewQueue {
  groups: QueueGroup[]
  count: number
}

export interface BatchSignOffResult {
  signed: Array<Record<string, unknown>>
  signed_count: number
  skipped: Array<{ ref: string; reason: string; conflict: boolean }>
  skipped_count: number
}

/** Each act's heading, as the work a person has to do. */
export const GROUP_TITLE: Record<QueueKind, string> = {
  finding: 'Findings',
  rcm_matrix: 'Matrices',
  rcm: 'Matrix rows',
  cycle_ruleset: 'Cycle rules',
  document_analysis: 'Document readings',
  file: 'Files',
  skill: 'Skills',
}

/** Singular and plural nouns for items within each act. */
export const GROUP_UNIT: Record<QueueKind, [string, string]> = {
  finding: ['finding', 'findings'],
  rcm_matrix: ['matrix', 'matrices'],
  rcm: ['matrix row', 'matrix rows'],
  cycle_ruleset: ['ruleset', 'rulesets'],
  document_analysis: ['reading', 'readings'],
  file: ['file', 'files'],
  skill: ['skill', 'skills'],
}

/** The button that performs a single-item act: the kind's own verb. */
export const ACT_BUTTON: Record<QueueKind, string> = {
  finding: 'Confirm',
  rcm_matrix: 'Mark reviewed',
  rcm: 'Mark reviewed',
  cycle_ruleset: 'Approve',
  document_analysis: 'Mark reviewed',
  file: 'Sign off',
  skill: 'Accept',
}

const ACT_PAST: Record<string, string> = {
  reviewed: 'reviewed',
  confirmed: 'confirmed',
  approved: 'approved',
  signed_off: 'signed off',
  accepted: 'accepted',
}

/** The page that shows an item, opened on it. */
export function pageFor(item: QueueItem): { destination: WorkspaceDestination; state: Record<string, string> } {
  switch (item.kind) {
    case 'finding':
      return { destination: 'findings', state: { finding: item.id } }
    case 'rcm_matrix':
      return { destination: 'rcm', state: {} }
    case 'rcm':
      return { destination: 'rcm-row', state: { rcm: item.id } }
    case 'cycle_ruleset':
      return { destination: 'cycle', state: {} }
    case 'document_analysis':
      return { destination: 'documents', state: { doc: item.id } }
    case 'file':
      return { destination: 'files', state: { file: item.id } }
    case 'skill':
      return { destination: 'skills', state: { skill: item.id } }
  }
}

/** The page a consolidated group opens on. */
export function groupPageFor(group: QueueGroup): { destination: WorkspaceDestination; state: Record<string, string> } {
  const single = group.items.length === 1 ? group.items[0] : null
  switch (group.kind) {
    case 'finding':
      return { destination: 'findings', state: {} }
    case 'rcm_matrix':
      return {
        destination: 'rcm',
        state: single && single.id && single.id !== 'default' ? { matrix: single.id } : {},
      }
    case 'rcm':
      return { destination: 'rcm', state: {} }
    case 'cycle_ruleset':
      return { destination: 'cycle', state: {} }
    case 'document_analysis':
      return { destination: 'documents', state: {} }
    case 'file':
      return { destination: 'files', state: single ? { file: single.id } : {} }
    case 'skill':
      return { destination: 'skills', state: single ? { skill: single.id } : {} }
  }
}

/** Items in a group that can currently be signed off (not blocked). */
export function signableItems(group: QueueGroup): QueueItem[] {
  return group.items.filter(item => !item.blocked?.length)
}

/** Items in a group that are currently blocked from sign-off. */
export function blockedItems(group: QueueGroup): QueueItem[] {
  return group.items.filter(item => Boolean(item.blocked?.length))
}

/** Where an item stands, as the five audit-file states draw it, and in words. */
export function standing(item: QueueItem): { state: UiState; label: string } {
  if (item.state === 'changed_since') {
    return { state: 'attention', label: `Changed since ${ACT_PAST[item.act] ?? 'signed off'}` }
  }
  if (item.blocked?.length) return { state: 'waiting', label: 'Not yet supported' }
  return { state: 'not_started', label: `Not yet ${ACT_PAST[item.act] ?? 'signed off'}` }
}

/** Where a consolidated group stands as a whole. */
export function groupStanding(group: QueueGroup): { state: UiState; label: string } {
  if (group.items.some(item => item.state === 'changed_since')) {
    return { state: 'attention', label: `Changed since ${ACT_PAST[group.act] ?? 'signed off'}` }
  }
  if (group.items.length > 0 && signableItems(group).length === 0) {
    return { state: 'waiting', label: 'Not yet supported' }
  }
  return { state: 'not_started', label: `Not yet ${ACT_PAST[group.act] ?? 'signed off'}` }
}

/** Who made it: the agent's work is what a person most needs to read. */
export function preparedWords(item: QueueItem): string {
  const prepared = item.prepared_by
  if (!prepared) return ''
  if (prepared.by === 'agent') return 'AI drafted'
  return `By ${prepared.name || prepared.user_id || 'auditor'}`
}

/** Concise metadata line describing a consolidated group. */
export function groupSummary(group: QueueGroup): string {
  const [one, many] = GROUP_UNIT[group.kind]
  const parts: string[] = []
  if (group.items.length === 1) {
    const item = group.items[0]
    if (item.title && item.title.toLowerCase() !== GROUP_TITLE[group.kind].toLowerCase()) {
      parts.push(item.title)
    }
    if (item.kind === 'rcm_matrix' && item.detail?.rows) {
      parts.push(plural(item.detail.rows, 'row'))
    }
    if (item.state === 'changed_since') {
      parts.push(standing(item).label)
    }
    const prepared = preparedWords(item)
    if (prepared) parts.push(prepared)
    return parts.join(' · ')
  }

  const ready = signableItems(group).length
  const blocked = blockedItems(group).length
  if (blocked > 0 && ready > 0) {
    parts.push(`${plural(ready, 'ready', 'ready')}`, `${plural(blocked, 'blocked', 'blocked')}`)
  } else {
    parts.push(`${plural(group.count, one, many)} pending`)
  }

  const changed = group.items.filter(item => item.state === 'changed_since').length
  if (changed > 0) {
    parts.push(`${changed} changed since ${ACT_PAST[group.act] ?? 'signed off'}`)
  }

  if (group.kind === 'rcm_matrix') {
    const totalRows = group.items.reduce((sum, item) => sum + (item.detail?.rows ?? 0), 0)
    if (totalRows > 0) parts.push(plural(totalRows, 'row'))
  }

  const allAi = group.items.length > 0 && group.items.every(item => item.prepared_by?.by === 'agent')
  if (allAi) parts.push('AI drafted')

  return parts.join(' · ')
}

/** Blocked explanation for a group, when one or more items cannot be signed yet. */
export function groupBlockedNote(group: QueueGroup): string {
  const blocked = blockedItems(group)
  if (!blocked.length) return ''
  if (group.items.length === 1) {
    return `Blocked: ${(blocked[0].blocked ?? []).join(' · ')}`
  }
  const [one, many] = GROUP_UNIT[group.kind]
  if (blocked.length === group.items.length) {
    return `Blocked: ${plural(blocked.length, one, many)} missing required support`
  }
  return `${plural(blocked.length, one, many)} blocked and will be skipped`
}

/** Button label for approving/signing off a consolidated group. */
export function groupActionLabel(group: QueueGroup): string {
  const ready = signableItems(group).length
  if (ready <= 0) return ''
  if (group.items.length === 1) return ACT_BUTTON[group.kind]
  if (ready < group.items.length) return `Approve ${ready}`
  return 'Approve all'
}

/** The groups narrowed to one act, or all of them. */
export function narrowed(queue: ReviewQueue | null, kind: string): QueueGroup[] {
  const groups = queue?.groups ?? []
  return kind ? groups.filter(group => group.kind === kind) : groups
}
