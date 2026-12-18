/** Pure helpers for the Administration page. */

export interface AdminUser {
  id: string
  email: string
  display_name: string
  is_admin: boolean
  status: 'active' | 'disabled' | string
  created_at: string
  workspace_count: number
  last_sign_in: string | null
  managed_by_env: boolean
}

export interface AdminInvite {
  email: string
  created_at: string
  expires_at: string
  accepted_at: string | null
}

export interface AdminUsage {
  user_id: string
  email: string
  calls?: number
  turns?: number
  prompt_tokens?: number
  completion_tokens?: number
}

export interface AdminEvent {
  user_id: string | null
  email: string
  event: string
  detail: string
  at: string
}

export type InviteState = 'accepted' | 'pending' | 'expired'

export function inviteState(invite: AdminInvite, now: Date = new Date()): InviteState {
  if (invite.accepted_at) return 'accepted'
  return new Date(invite.expires_at).getTime() <= now.getTime() ? 'expired' : 'pending'
}

const EVENT_LABELS: Record<string, string> = {
  login: 'Signed in',
  'login.failed': 'Sign-in failed',
  logout: 'Signed out',
  'user.created': 'Account created',
  'user.disabled': 'Account disabled',
  'user.active': 'Account enabled',
  'user.password_reset': 'Password reset',
  'user.admin_granted': 'Made administrator',
  'user.admin_revoked': 'Administrator role removed',
  'invite.created': 'Invitation sent',
  'invite.accepted': 'Invitation accepted',
  'admin.adopt_local': 'Local account promoted to administrator',
  'admin.env_adopt_local': 'Local account promoted to administrator (.env)',
  'admin.env_created': 'Administrator created (.env)',
  'admin.env_updated': 'Administrator reset from .env',
}

export function eventLabel(event: string): string {
  return EVENT_LABELS[event] ?? event
}

/** A failure or a removal reads as a warning in the log. */
export function eventTone(event: string): 'warn' | 'plain' {
  return event === 'login.failed' || event === 'user.disabled' || event === 'user.admin_revoked'
    ? 'warn'
    : 'plain'
}

const numberFormat = new Intl.NumberFormat()

export function formatCount(value: number | undefined): string {
  return numberFormat.format(value ?? 0)
}

/** Usage rows with every figure present, heaviest first, and their total. */
export function usageTable(rows: AdminUsage[]) {
  const filled = rows.map(row => ({
    ...row,
    calls: row.calls ?? 0,
    turns: row.turns ?? 0,
    prompt_tokens: row.prompt_tokens ?? 0,
    completion_tokens: row.completion_tokens ?? 0,
  }))
  filled.sort((a, b) => (b.prompt_tokens + b.completion_tokens) - (a.prompt_tokens + a.completion_tokens)
    || a.email.localeCompare(b.email))
  const total = filled.reduce(
    (sum, row) => ({
      calls: sum.calls + row.calls,
      turns: sum.turns + row.turns,
      prompt_tokens: sum.prompt_tokens + row.prompt_tokens,
      completion_tokens: sum.completion_tokens + row.completion_tokens,
    }),
    { calls: 0, turns: 0, prompt_tokens: 0, completion_tokens: 0 },
  )
  return { rows: filled, total }
}
