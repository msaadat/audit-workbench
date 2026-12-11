/**
 * The transcript as turns: one message the auditor typed, and what it brought
 * about, sorted into what stays in the reading flow and what folds away.
 *
 * The backend stamps every item with its `turn_id` and sorts by turn
 * (`assistant_chats._assign_turns`). This decides, within a turn, what a
 * reader sees without a click — their message, a decision still owed, what
 * the turn delivered, and its answer — and what is the turn's working
 * (run cards, context reads, narration, the plan line, milestones that found
 * nothing), which `TurnActivity` holds: live while the turn runs, one line
 * once it has settled.
 */

import type {
  AssistantApprovalProjection,
  AssistantChat,
  AssistantChatMessage,
  AssistantInteractionProjection,
  AssistantMilestoneProjection,
  AssistantRunProjection,
} from '../../types'

export type TranscriptItem = AssistantChat['transcript'][number]
export type AttentionItem = AssistantInteractionProjection | AssistantApprovalProjection

export interface ChatTurn {
  id: string
  /** The auditor's message, absent for activity no message started. */
  message: AssistantChatMessage | null
  /** Run cards, a run the loop drove for itself nested under its parent. */
  runs: AssistantRunProjection[]
  /** The turn's working, folded once it settles. */
  activity: TranscriptItem[]
  /** Decisions still owed: drawn in full. */
  attention: AttentionItem[]
  /** Decisions made: one line each. */
  receipts: AttentionItem[]
  /** What the turn delivered. */
  milestones: AssistantMilestoneProjection[]
  /** What the turn says: its last reply, and any reply carrying results. */
  answers: AssistantChatMessage[]
}

export interface TurnOptions {
  /** A run drawn as a reply rather than a card (a turn that only read). */
  isReply: (run: AssistantRunProjection) => boolean
  /** A milestone that found nothing: a line in the activity, not a card. */
  isEmptyMilestone: (item: AssistantMilestoneProjection) => boolean
}

function emptyTurn(id: string): ChatTurn {
  return { id, message: null, runs: [], activity: [], attention: [], receipts: [], milestones: [], answers: [] }
}

function keepsAnswer(message: AssistantChatMessage): boolean {
  return Boolean(
    !message.derived
    || message.kind === 'error'
    || message.artifact_ids?.length
    || message.citations?.length,
  )
}

export function groupTurns(transcript: TranscriptItem[], options: TurnOptions): ChatTurn[] {
  const turns: ChatTurn[] = []
  let current: ChatTurn | null = null
  let currentKey: string | null = null
  for (const item of transcript) {
    const key = item.turn_id ?? `orphan:${item.id}`
    if (!current || key !== currentKey) {
      current = emptyTurn(item.turn_id ?? item.id)
      currentKey = key
      turns.push(current)
    }
    const turn: ChatTurn = current
    if (item.type === 'run') {
      if (!options.isReply(item)) turn.runs.push(item)
    } else if (item.type === 'interaction' || item.type === 'approval') {
      const pending = item.type === 'interaction'
        ? item.interaction.status === 'pending'
        : item.approval.status === 'pending'
      ;(pending ? turn.attention : turn.receipts).push(item)
    } else if (item.type === 'milestone') {
      if (options.isEmptyMilestone(item)) turn.activity.push(item)
      else turn.milestones.push(item)
    } else if (item.type === 'context') {
      turn.activity.push(item)
    } else if (item.role === 'user') {
      if (!item.derived && item.id === item.turn_id && !turn.message) turn.message = item
      else if (!item.derived) turn.answers.push(item)
      else turn.activity.push(item)
    } else if (item.id.endsWith(':plan_line')) {
      turn.activity.push(item)
    } else {
      turn.answers.push(item)
    }
  }
  // Only the last reply is the answer; an earlier one is the turn talking
  // while it worked, unless it carries what the turn found.
  for (const turn of turns) {
    const last = turn.answers.filter(item => item.role === 'assistant').at(-1)
    const [kept, folded] = turn.answers.reduce<[AssistantChatMessage[], AssistantChatMessage[]]>(
      ([keep, fold], item) => {
        ;(item === last || item.role === 'user' || keepsAnswer(item) ? keep : fold).push(item)
        return [keep, fold]
      },
      [[], []],
    )
    turn.answers = kept
    turn.activity.push(...folded)
  }
  return turns
}

/** A one-line account of a decision already made. */
export function receiptLine(item: AttentionItem): string {
  if (item.type === 'approval') {
    const decided = item.approval.items.filter(entry => entry.decision)
    const approved = decided.filter(entry => entry.decision !== 'rejected').length
    const rejected = decided.length - approved
    const parts = [
      approved ? `Approved ${approved}` : '',
      rejected ? `rejected ${rejected}` : '',
    ].filter(Boolean)
    return parts.length ? parts.join(', ') : 'Decided'
  }
  const response = item.interaction.response ?? {}
  const choice = response.text ?? response.choice ?? response.decision ?? response.answer ?? response.value
  const prompt = item.interaction.prompt.length > 80 ? `${item.interaction.prompt.slice(0, 77)}…` : item.interaction.prompt
  return choice != null && String(choice).trim()
    ? `${prompt} — ${String(choice).trim()}`
    : `${prompt} — answered`
}
