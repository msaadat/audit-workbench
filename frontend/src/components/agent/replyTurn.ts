import type { AssistantRunProjection } from '../../types'

/**
 * A turn of the chat's own agent that has only read so far (and wrote no plan).
 *
 * It is a reply, not a job: the transcript draws it as a reply bubble, and
 * nothing that shows a plan (the rail's plan card) treats it as the run to
 * show, since it has no steps to show. It becomes a job the moment it starts
 * a run, takes an action (`acted`), or writes a checklist (`plan_steps`).
 */
export function isReplyTurn(
  item: Pick<AssistantRunProjection, 'conversational' | 'acted' | 'plan_steps'>,
): boolean {
  return Boolean(item.conversational && !item.acted && !item.plan_steps?.count)
}
