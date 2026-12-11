import type { AssistantRunProjection } from '../../types'

/**
 * A turn of the chat's own agent that has only read so far.
 *
 * It is a reply, not a job: the transcript draws it as a reply bubble, and
 * nothing that shows a plan (the rail's plan card, the drawer's plan strip)
 * treats it as the run to show, since it has no stages to show. It becomes a
 * job the moment it starts a run or takes an action (`acted`).
 */
export function isReplyTurn(item: Pick<AssistantRunProjection, 'conversational' | 'acted'>): boolean {
  return Boolean(item.conversational && !item.acted)
}
