// How the plan workspace says dates and execution states. Shared by the Plan
// tab, the line drawer and the change log so the three cannot drift apart.

import type { PlanExecutionStatus } from '../../planTypes'

/** `14 Aug 2026` from an ISO date or timestamp; the input itself when unparseable. */
export function planDate(value: string | null | undefined): string {
  if (!value) return '—'
  const date = new Date(value.length === 10 ? `${value}T00:00:00` : value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })
}

/** `14:05` from an ISO timestamp, for entries already grouped by day. */
export function planTime(value: string | null | undefined): string {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })
}

/** The calendar day of a timestamp, as a sortable key (`2026-08-14`). */
export function planDayKey(value: string | null | undefined): string {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value.slice(0, 10)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
}

/**
 * An execution state is an icon and a word, coloured by what it asks of the
 * reader: done is quiet green, work under way is the accent, a blocked line is
 * a warning, and anything that will not happen recedes.
 */
export type StatusTone = 'done' | 'active' | 'idle' | 'warn' | 'gone'

export const STATUS_META: Record<PlanExecutionStatus, { label: string; icon: string; tone: StatusTone }> = {
  not_started: { label: 'Not started', icon: 'aw-icon-circle', tone: 'idle' },
  planning: { label: 'Planning', icon: 'aw-icon-circle-dot', tone: 'active' },
  fieldwork: { label: 'Fieldwork', icon: 'aw-icon-circle-dot', tone: 'active' },
  reporting: { label: 'Reporting', icon: 'aw-icon-circle-dot', tone: 'active' },
  completed: { label: 'Completed', icon: 'aw-icon-circle-check', tone: 'done' },
  completed_outside: { label: 'Completed outside', icon: 'aw-icon-circle-check', tone: 'done' },
  deferred: { label: 'Deferred', icon: 'aw-icon-clock', tone: 'gone' },
  cancelled: { label: 'Cancelled', icon: 'aw-icon-circle-x', tone: 'gone' },
  inaccessible: { label: 'No access', icon: 'aw-icon-triangle-alert', tone: 'warn' },
}

export const OVERDUE_META = { label: 'Overdue', icon: 'aw-icon-triangle-alert', tone: 'warn' as StatusTone }

export function isCompleted(status: PlanExecutionStatus): boolean {
  return status === 'completed' || status === 'completed_outside'
}

export function isActive(status: PlanExecutionStatus): boolean {
  return status === 'planning' || status === 'fieldwork' || status === 'reporting'
}

/** The engine's default reason for a due line, which says nothing the row does not. */
export const DEFAULT_DUE_REASON = 'Due under coverage cycle'
