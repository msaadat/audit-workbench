/**
 * The review queue's model: what `GET /sign-off/queue` returns, which page
 * each item opens on, and the words for its act.
 *
 * The backend decides what is owed — six acts, each its own kind's
 * (`app/sign_off.py`) — and keeps them apart. What this owns is the one
 * translation it cannot make: from a record to the page that shows it, and to
 * the words a person reads before acting.
 */
import type { WorkspaceDestination } from '../../composables/useWorkspaceNavigation'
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

/** Each act's heading, as the work a person has to do. */
export const GROUP_TITLE: Record<QueueKind, string> = {
  finding: 'Findings to confirm for reporting',
  rcm_matrix: 'Matrices to review',
  rcm: 'Matrix rows to review',
  cycle_ruleset: 'Cycle rules to approve',
  document_analysis: 'Document readings to review',
  file: 'Files to sign off',
  skill: 'Skills to accept',
}

/** The button that performs the act: the kind's own verb. */
export const ACT_BUTTON: Record<QueueKind, string> = {
  finding: 'Confirm',
  rcm_matrix: 'Mark matrix reviewed',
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
      return { destination: 'files', state: { file: `skill.${item.id}` } }
  }
}

/** Where an item stands, as the five audit-file states draw it, and in words. */
export function standing(item: QueueItem): { state: UiState; label: string } {
  if (item.state === 'changed_since') {
    return { state: 'attention', label: `Changed since ${ACT_PAST[item.act] ?? 'signed off'}` }
  }
  if (item.blocked?.length) return { state: 'waiting', label: 'Not yet supported' }
  return { state: 'not_started', label: `Not yet ${ACT_PAST[item.act] ?? 'signed off'}` }
}

/** Who made it: the agent's work is what a person most needs to read. */
export function preparedWords(item: QueueItem): string {
  const prepared = item.prepared_by
  if (!prepared) return ''
  if (prepared.by === 'agent') return 'Prepared by the agent'
  return `Prepared by ${prepared.name || prepared.user_id || 'a person'}`
}

/** The groups narrowed to one act, or all of them. */
export function narrowed(queue: ReviewQueue | null, kind: string): QueueGroup[] {
  const groups = queue?.groups ?? []
  return kind ? groups.filter(group => group.kind === kind) : groups
}
