<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useToast } from 'primevue/usetoast'
import Button from 'primevue/button'
import Checkbox from 'primevue/checkbox'
import Dialog from 'primevue/dialog'
import InputNumber from 'primevue/inputnumber'
import InputText from 'primevue/inputtext'
import MultiSelect from 'primevue/multiselect'
import Drawer from 'primevue/drawer'
import Select from 'primevue/select'
import Textarea from 'primevue/textarea'
import type { MenuItem } from 'primevue/menuitem'

import { api } from '../../api'
import type {
  AvailableEngagement,
  PlanAssessment,
  PlanDashboard,
  PlanDashboardLine,
  PlanDashboardOccurrence,
  PlanExecutionStatus,
  PlanScenarioComparison,
} from '../../planTypes'
import { plural, sentenceCase } from '../../format'
import UiOverflowMenu from '../ui/UiOverflowMenu.vue'
import { ratingTones, toneStyle } from './planTones'
import {
  DEFAULT_DUE_REASON,
  OVERDUE_META,
  STATUS_META,
  isActive,
  isCompleted,
  planDate,
} from './planFormat'

const props = defineProps<{
  workspaceId: string
  assessment: PlanAssessment
  dashboard: PlanDashboard | null
  scenarios: PlanScenarioComparison[]
}>()

const emit = defineEmits<{
  updated: [assessment: PlanAssessment]
  'dashboard-updated': [dashboard: PlanDashboard]
}>()

const router = useRouter()
const toast = useToast()

const ORIGIN_OPTIONS = [
  { label: 'Scope in unit(s)', value: 'scoped_in' },
  { label: 'Other engagement (regulatory / special / ad hoc)', value: 'other' },
]

const FREQ_OPTIONS = [
  { label: 'One-off', value: 'one_off' },
  { label: 'Monthly (12)', value: 'monthly' },
  { label: 'Quarterly (4)', value: 'quarterly' },
  { label: 'Semi-annual (2)', value: 'semi_annual' },
  { label: 'Custom count', value: 'custom' },
]

// Filters
const searchQuery = ref('')
const statusFilter = ref<string>('all')
const ratingFilter = ref<string>('all')
const groupFilter = ref<string>('all')

// Add plan line dialog
const showAddLine = ref(false)
const lineForm = ref({
  origin: 'other' as 'scoped_in' | 'other',
  title: '',
  type: '',
  unit_ids: [] as string[],
  reason: '',
  frequency: 'one_off' as 'one_off' | 'monthly' | 'quarterly' | 'semi_annual' | 'custom',
  occurrence_count: 2 as number | null,
  due_days_after_period: null as number | null,
  entities: 1 as number | null,
  recurring: false,
  notes: '',
})
const savingLine = ref(false)

// Defer / Cancel reason dialog
const showReasonDialog = ref(false)
const reasonDialogTitle = ref('')
const reasonText = ref('')
const reasonAction = ref<(() => Promise<void>) | null>(null)
const runningAction = ref(false)

// Start engagement dialog
const showStartDialog = ref(false)
const startTarget = ref<{ lineId: string; occurrenceId: string | null } | null>(null)
const startName = ref('')
const startDesc = ref('')
const startingEng = ref(false)

// Link existing engagement dialog
const showLinkDialog = ref(false)
const linkTarget = ref<{ lineId: string; occurrenceId: string | null; label: string } | null>(null)
const availableEngagements = ref<AvailableEngagement[]>([])
const selectedEngId = ref<string | null>(null)
const loadingAvailable = ref(false)
const linkingEng = ref(false)

// Complete outside app dialog
const showOutsideDialog = ref(false)
const outsideTarget = ref<{ lineId: string; occurrenceId: string | null; label: string } | null>(null)
const outsideOpinion = ref('')
const outsideReason = ref('')
const savingOutside = ref(false)

// Normalized lines: prefer live dashboard lines, fall back to assessment lines
const dashboardLines = computed<PlanDashboardLine[]>(() => {
  if (props.dashboard) return props.dashboard.plan_lines
  return props.assessment.plan_lines.map(l => ({
    ...l,
    business_groups: [],
    execution_status: (l.status === 'cancelled' ? 'cancelled' : 'not_started') as PlanExecutionStatus,
    progress_summary: null,
    occurrences: l.occurrences.map(o => ({
      ...o,
      execution_status: (o.status === 'cancelled' ? 'cancelled' : 'not_started') as PlanExecutionStatus,
      linked_workspace_id: o.linked_workspace_id || null,
      linked_workspace_name: null,
      audit_rating: null,
      overdue: false,
      status_note: null,
      outside_opinion: null,
      outside_reason: null,
      deleted_note: null,
    })),
    occurrences_total: l.occurrences.length,
    occurrences_completed: 0,
    occurrences_overdue: 0,
    linked_workspace_id: null,
    linked_workspace_name: null,
    audit_rating: null,
    overdue: false,
    status_note: null,
    outside_opinion: null,
    outside_reason: null,
    deleted_note: null,
  }))
})

const ratingFilterOptions = computed(() => [
  { label: 'All ratings', value: 'all' },
  ...props.assessment.methodology.ratings.map(r => ({ label: `${r.id} — ${r.label}`, value: r.id })),
  { label: 'Not risk-rated', value: 'unrated' },
])

const groupFilterOptions = computed(() => {
  const groups = new Set<string>()
  for (const line of dashboardLines.value) {
    for (const bg of line.business_groups) groups.add(bg)
  }
  return [
    { label: 'All business groups', value: 'all' },
    ...[...groups].sort().map(g => ({ label: g, value: g })),
  ]
})

const filteredLines = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  return dashboardLines.value.filter(line => {
    if (statusFilter.value === 'completed_any') {
      if (!isCompleted(line.execution_status)) return false
    } else if (statusFilter.value === 'active') {
      if (!isActive(line.execution_status)) return false
    } else if (statusFilter.value === 'overdue') {
      if (!lineOverdue(line)) return false
    } else if (statusFilter.value !== 'all' && line.execution_status !== statusFilter.value) {
      return false
    }
    if (ratingFilter.value === 'unrated') {
      if (line.rating !== null) return false
    } else if (ratingFilter.value !== 'all' && line.rating !== ratingFilter.value) {
      return false
    }
    if (groupFilter.value !== 'all' && !line.business_groups.includes(groupFilter.value)) {
      return false
    }
    if (q) {
      const hay = `${line.title} ${line.type} ${line.unit_names.join(' ')} ${line.business_groups.join(' ')} ${line.linked_workspace_name || ''}`.toLowerCase()
      if (!hay.includes(q)) return false
    }
    return true
  })
})

const unitOptions = computed(() =>
  props.assessment.units
    .filter(u => u.in_scope)
    .map(u => ({ label: `${u.name} (${u.business_group || 'Unassigned'})`, value: u.id })),
)

const lineTypeOptions = computed(() =>
  props.assessment.methodology.plan_line_types.length
    ? props.assessment.methodology.plan_line_types
    : ['Risk-based', 'Regulatory', 'Special', 'Ad hoc'],
)

// N/A is always offered: some engagements (a certification, a special review)
// issue no rating. The backend accepts it beside any methodology's scale.
const opinionOptions = computed(() => [
  ...(props.assessment.methodology.opinions.length
    ? props.assessment.methodology.opinions
    : ['Satisfactory', 'Fair', 'Marginal', 'Unsatisfactory']),
  'N/A',
])

function openAddLine() {
  lineForm.value = {
    origin: 'other',
    title: '',
    type: lineTypeOptions.value[0] || 'Risk-based',
    unit_ids: [],
    reason: '',
    frequency: 'one_off',
    occurrence_count: 2,
    due_days_after_period: null,
    entities: 1,
    recurring: false,
    notes: '',
  }
  showAddLine.value = true
}

async function submitPlanLine() {
  savingLine.value = true
  try {
    const updated = await api.post<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/plan/lines`,
      lineForm.value,
    )
    showAddLine.value = false
    emit('updated', updated)
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not add plan line', detail: String(error), life: 5000 })
  } finally {
    savingLine.value = false
  }
}

function promptReason(title: string, fn: (reason: string) => Promise<void>) {
  reasonDialogTitle.value = title
  reasonText.value = ''
  reasonAction.value = () => fn(reasonText.value.trim())
  showReasonDialog.value = true
}

async function confirmReasonAction() {
  if (!reasonAction.value || !reasonText.value.trim()) return
  runningAction.value = true
  try {
    await reasonAction.value()
    showReasonDialog.value = false
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Action failed', detail: String(error), life: 5000 })
  } finally {
    runningAction.value = false
  }
}

function deferDueLine(line: PlanDashboardLine) {
  promptReason(`Defer "${line.title}"`, async reason => {
    const updated = await api.post<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/plan/defer`,
      { engagement: line.title, reason },
    )
    emit('updated', updated)
  })
}

async function removeDeferral(deferralId: string) {
  if (props.assessment.locked) {
    promptReason('Restore deferred line (post-approval amendment)', async reason => {
      const updated = await api.del<PlanAssessment>(
        `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/plan/defer/${deferralId}?reason=${encodeURIComponent(reason)}`,
      )
      emit('updated', updated)
    })
    return
  }
  try {
    const updated = await api.del<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/plan/defer/${deferralId}`,
    )
    emit('updated', updated)
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not remove deferral', detail: String(error), life: 5000 })
  }
}

function cancelLine(line: PlanDashboardLine) {
  promptReason(`Cancel "${line.title}"`, async reason => {
    const updated = await api.post<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/plan/lines/${line.id}/cancel`,
      { reason },
    )
    emit('updated', updated)
  })
}

function cancelOccurrence(line: PlanDashboardLine, occ: PlanDashboardOccurrence) {
  if (occ.execution_status === 'cancelled') return
  promptReason(`Cancel occurrence "${occ.label}"`, async reason => {
    const updated = await api.post<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/plan/lines/${line.id}/occurrences/${encodeURIComponent(occ.id)}/cancel`,
      { reason },
    )
    emit('updated', updated)
  })
}

async function activateScenario(scenarioId: string) {
  if (props.assessment.locked) return
  try {
    const updated = await api.put<PlanAssessment>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/scenarios/${encodeURIComponent(scenarioId)}/activate`,
      {},
    )
    emit('updated', updated)
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not switch scenario', detail: String(error), life: 5000 })
  }
}

// --- Phase 5: Start / Link / Unlink / Complete outside ---
function openStartEngagement(line: PlanDashboardLine, occ?: PlanDashboardOccurrence) {
  startTarget.value = { lineId: line.id, occurrenceId: occ ? occ.id : null }
  startName.value = occ ? occ.label : `${line.title} ${props.assessment.year}`
  startDesc.value = ''
  showStartDialog.value = true
}

async function submitStartEngagement() {
  if (!startTarget.value || !startName.value.trim()) return
  startingEng.value = true
  try {
    const res = await api.post<{ workspace: { id: string; name: string }; dashboard: PlanDashboard }>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/plan/lines/${encodeURIComponent(startTarget.value.lineId)}/start-engagement`,
      {
        name: startName.value.trim(),
        description: startDesc.value.trim() || undefined,
        occurrence_id: startTarget.value.occurrenceId || undefined,
      },
    )
    showStartDialog.value = false
    emit('dashboard-updated', res.dashboard)
    toast.add({ severity: 'success', summary: `Started "${res.workspace.name}"`, life: 3000 })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not start engagement', detail: String(error), life: 5000 })
  } finally {
    startingEng.value = false
  }
}

async function openLinkEngagement(line: PlanDashboardLine, occ?: PlanDashboardOccurrence) {
  linkTarget.value = {
    lineId: line.id,
    occurrenceId: occ ? occ.id : null,
    label: occ ? occ.label : line.title,
  }
  selectedEngId.value = null
  showLinkDialog.value = true
  loadingAvailable.value = true
  try {
    const res = await api.get<{ engagements: AvailableEngagement[] }>(
      `/api/plan/${props.workspaceId}/available-engagements`,
    )
    availableEngagements.value = res.engagements || []
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not load audit workspaces', detail: String(error), life: 5000 })
  } finally {
    loadingAvailable.value = false
  }
}

async function submitLinkEngagement() {
  if (!linkTarget.value || !selectedEngId.value) return
  linkingEng.value = true
  try {
    const res = await api.post<{ dashboard: PlanDashboard }>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/plan/lines/${encodeURIComponent(linkTarget.value.lineId)}/link-engagement`,
      {
        workspace_id: selectedEngId.value,
        occurrence_id: linkTarget.value.occurrenceId || undefined,
      },
    )
    showLinkDialog.value = false
    emit('dashboard-updated', res.dashboard)
    toast.add({ severity: 'success', summary: 'Engagement linked', life: 2500 })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not link engagement', detail: String(error), life: 5000 })
  } finally {
    linkingEng.value = false
  }
}

async function unlinkEngagement(line: PlanDashboardLine, occ?: PlanDashboardOccurrence) {
  const qs = occ ? `?occurrence_id=${encodeURIComponent(occ.id)}` : ''
  try {
    const dash = await api.del<PlanDashboard>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/plan/lines/${encodeURIComponent(line.id)}/link-engagement${qs}`,
    )
    emit('dashboard-updated', dash)
    toast.add({ severity: 'info', summary: 'Engagement unlinked', life: 2500 })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not unlink engagement', detail: String(error), life: 5000 })
  }
}

function openCompleteOutside(line: PlanDashboardLine, occ?: PlanDashboardOccurrence) {
  outsideTarget.value = {
    lineId: line.id,
    occurrenceId: occ ? occ.id : null,
    label: occ ? occ.label : line.title,
  }
  outsideOpinion.value = opinionOptions.value[0] || 'Satisfactory'
  outsideReason.value = ''
  showOutsideDialog.value = true
}

async function submitCompleteOutside() {
  if (!outsideTarget.value || !outsideOpinion.value || !outsideReason.value.trim()) return
  savingOutside.value = true
  try {
    const dash = await api.post<PlanDashboard>(
      `/api/plan/${props.workspaceId}/assessments/${props.assessment.year}/plan/lines/${encodeURIComponent(outsideTarget.value.lineId)}/complete-outside`,
      {
        opinion: outsideOpinion.value,
        reason: outsideReason.value.trim(),
        occurrence_id: outsideTarget.value.occurrenceId || undefined,
      },
    )
    showOutsideDialog.value = false
    emit('dashboard-updated', dash)
    toast.add({ severity: 'success', summary: 'Marked completed outside the app', life: 3000 })
  } catch (error) {
    toast.add({ severity: 'error', summary: 'Could not mark completed', detail: String(error), life: 5000 })
  } finally {
    savingOutside.value = false
  }
}

function lineOverdue(line: PlanDashboardLine): boolean {
  return line.overdue || line.occurrences_overdue > 0
}

// --- Ratings ---
const ratings = computed(() => props.assessment.methodology.ratings)
const ratingPalette = computed(() => ratingTones(ratings.value))

function ratingPillStyle(id: string | null | undefined) {
  return toneStyle(id ? ratingPalette.value[id] : null)
}

function ratingName(id: string | null | undefined): string {
  if (!id) return 'Not risk-rated'
  return ratings.value.find(r => r.id === id)?.label ?? id
}

// --- Status bar: one segment per state, each a filter over the lines below ---
const statusSegments = computed(() => {
  const lines = dashboardLines.value
  const count = (test: (line: PlanDashboardLine) => boolean) => lines.filter(test).length
  const segments = [
    { value: 'not_started', count: count(l => l.execution_status === 'not_started'), ...STATUS_META.not_started },
    { value: 'planning', count: count(l => l.execution_status === 'planning'), ...STATUS_META.planning },
    { value: 'fieldwork', count: count(l => l.execution_status === 'fieldwork'), ...STATUS_META.fieldwork },
    { value: 'reporting', count: count(l => l.execution_status === 'reporting'), ...STATUS_META.reporting },
    { value: 'completed_any', count: count(l => isCompleted(l.execution_status)), ...STATUS_META.completed },
    { value: 'inaccessible', count: count(l => l.execution_status === 'inaccessible'), ...STATUS_META.inaccessible },
    { value: 'cancelled', count: count(l => l.execution_status === 'cancelled'), ...STATUS_META.cancelled },
    { value: 'overdue', count: count(lineOverdue), ...OVERDUE_META },
  ]
  // The four working states are always shown, so a zero reads as a fact; the
  // exceptions appear only when there is one.
  const always = new Set(['not_started', 'planning', 'fieldwork', 'reporting', 'completed_any'])
  return segments.filter(s => always.has(s.value) || s.count > 0)
})

const progress = computed(() => {
  const live = dashboardLines.value.filter(l => l.execution_status !== 'cancelled')
  const done = live.filter(l => isCompleted(l.execution_status)).length
  return { done, total: live.length, pct: live.length ? Math.round((done / live.length) * 100) : 0 }
})

const deferredCount = computed(() => props.assessment.deferrals.length)
const deferralsSection = ref<HTMLElement | null>(null)

function showDeferrals() {
  deferralsSection.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

function setStatusFilter(value: string) {
  statusFilter.value = statusFilter.value === value ? 'all' : value
}

// --- Slim summary ---
const ratingSummary = computed(() =>
  (props.dashboard?.by_rating ?? []).map(row => ({
    key: row.rating ?? 'unrated',
    rating: row.rating,
    name: row.rating ? row.label : 'Not risk-rated',
    completed: row.completed,
    total: row.total,
    pct: row.total ? (row.completed / row.total) * 100 : 0,
  })),
)

function setRatingFilter(key: string) {
  ratingFilter.value = ratingFilter.value === key ? 'all' : key
}

const typeMix = computed(() => (props.dashboard?.by_type ?? []).filter(t => t.total > 0))
const scopedInCount = computed(
  () => props.dashboard?.by_origin.find(o => o.origin === 'scoped_in')?.total ?? 0,
)

const filtersActive = computed(
  () => statusFilter.value !== 'all' || ratingFilter.value !== 'all' || groupFilter.value !== 'all' || !!searchQuery.value.trim(),
)

function clearFilters() {
  statusFilter.value = 'all'
  ratingFilter.value = 'all'
  groupFilter.value = 'all'
  searchQuery.value = ''
}

// --- Rows ---
function unitList(line: PlanDashboardLine): string {
  const names = line.unit_names
  // A due line is usually named after its one unit; saying it twice adds nothing.
  if (names.length === 1 && names[0].trim().toLowerCase() === line.title.trim().toLowerCase()) return ''
  if (names.length <= 3) return names.join(', ')
  return `${names.slice(0, 2).join(', ')} and ${names.length - 2} more`
}

function lineReason(line: PlanDashboardLine): string {
  return line.reason && line.reason !== DEFAULT_DUE_REASON ? line.reason : ''
}

function statusOf(status: PlanExecutionStatus) {
  return STATUS_META[status] ?? { label: sentenceCase(status), icon: 'aw-icon-circle', tone: 'idle' as const }
}

const expanded = ref(new Set<string>())

function toggleExpanded(lineId: string) {
  const next = new Set(expanded.value)
  if (next.has(lineId)) next.delete(lineId)
  else next.add(lineId)
  expanded.value = next
}

function nextOccurrence(line: PlanDashboardLine): PlanDashboardOccurrence | null {
  return (
    line.occurrences.find(o => o.execution_status !== 'cancelled' && !isCompleted(o.execution_status)) ?? null
  )
}

/** `Mar 2026` from `Home Remittance Subsidy Claims – Mar 2026`: the row already names the line. */
function periodLabel(line: PlanDashboardLine, occ: PlanDashboardOccurrence): string {
  const title = line.title.trim()
  if (occ.label.startsWith(title)) {
    const rest = occ.label.slice(title.length).replace(/^[\s–—:-]+/, '').trim()
    if (rest) return rest
  }
  return occ.label
}

function occurrenceSummary(line: PlanDashboardLine): string {
  const live = line.occurrences.filter(o => o.execution_status !== 'cancelled').length
  const parts = [`${line.occurrences_completed} of ${live} done`]
  const next = nextOccurrence(line)
  if (next) parts.push(`next ${periodLabel(line, next)}${next.due_date ? `, due ${planDate(next.due_date)}` : ''}`)
  if (line.occurrences_overdue) parts.push(`${line.occurrences_overdue} overdue`)
  return parts.join(' · ')
}

function lineMenu(line: PlanDashboardLine): MenuItem[] {
  const items: MenuItem[] = [
    { label: 'Details', icon: 'aw-icon aw-icon-panel-right-open', command: () => openDetail(line) },
  ]
  const live = line.execution_status !== 'cancelled'
  if (live && line.frequency === 'one_off') {
    if (line.linked_workspace_id) {
      items.push({ label: 'Unlink audit', icon: 'aw-icon aw-icon-unlink', command: () => void unlinkEngagement(line) })
    } else if (line.execution_status !== 'completed_outside') {
      items.push(
        { label: 'Link an existing audit…', icon: 'aw-icon aw-icon-link', command: () => void openLinkEngagement(line) },
        { label: 'Mark completed outside the app…', icon: 'aw-icon aw-icon-check', command: () => openCompleteOutside(line) },
      )
    }
  }
  if (live) {
    items.push({ separator: true })
    if (line.origin === 'due') {
      items.push({ label: 'Defer to a later year…', icon: 'aw-icon aw-icon-calendar-clock', command: () => deferDueLine(line) })
    } else {
      items.push({ label: 'Cancel line…', icon: 'aw-icon aw-icon-circle-x', command: () => cancelLine(line) })
    }
  }
  return items
}

function occurrenceMenu(line: PlanDashboardLine, occ: PlanDashboardOccurrence): MenuItem[] {
  if (occ.execution_status === 'cancelled') return []
  const items: MenuItem[] = []
  if (occ.linked_workspace_id) {
    items.push({ label: 'Unlink audit', icon: 'aw-icon aw-icon-unlink', command: () => void unlinkEngagement(line, occ) })
  } else if (occ.execution_status !== 'completed_outside') {
    items.push(
      { label: 'Link an existing audit…', icon: 'aw-icon aw-icon-link', command: () => void openLinkEngagement(line, occ) },
      { label: 'Mark completed outside the app…', icon: 'aw-icon aw-icon-check', command: () => openCompleteOutside(line, occ) },
    )
  }
  if (items.length) items.push({ separator: true })
  items.push({ label: 'Cancel this period…', icon: 'aw-icon aw-icon-circle-x', command: () => cancelOccurrence(line, occ) })
  return items
}

// --- Line detail drawer ---
const detailLineId = ref<string | null>(null)
const detailLine = computed(() => dashboardLines.value.find(l => l.id === detailLineId.value) ?? null)
const detailVisible = computed({
  get: () => detailLine.value !== null,
  set: value => {
    if (!value) detailLineId.value = null
  },
})
const detailUnits = computed(() => {
  const line = detailLine.value
  if (!line) return []
  const ids = new Set(line.unit_ids)
  return props.assessment.units.filter(u => ids.has(u.id))
})

const FREQUENCY_LABELS: Record<string, string> = {
  one_off: 'Once',
  monthly: 'Monthly',
  quarterly: 'Quarterly',
  semi_annual: 'Twice a year',
  custom: 'Custom periods',
}

function frequencyLabel(value: string): string {
  return FREQUENCY_LABELS[value] ?? sentenceCase(value)
}

function openDetail(line: PlanDashboardLine) {
  detailLineId.value = line.id
}

function openAuditWorkspace(workspaceId: string) {
  void router.push(`/workspace/${workspaceId}`)
}
</script>

<template>
  <div class="plan-lines-panel">
    <!-- Status bar: where the year stands, each state a filter over the lines -->
    <section class="status-bar" aria-label="Plan progress">
      <div class="status-bar__progress">
        <div class="status-bar__headline">
          <strong class="mono">{{ progress.done }}</strong>
          <span>of {{ plural(progress.total, 'engagement') }} completed</span>
        </div>
        <div class="meter" role="img" :aria-label="`${progress.pct}% completed`">
          <div class="meter__fill" :style="{ width: `${progress.pct}%` }" />
        </div>
        <div class="status-bar__notes">
          <button v-if="deferredCount" type="button" class="link-btn" @click="showDeferrals">
            {{ deferredCount }} deferred
          </button>
          <span v-if="assessment.approved_plan_snapshot" class="muted">
            Approved baseline: {{ plural(assessment.approved_plan_snapshot.summary.planned_lines, 'line') }}
          </span>
        </div>
      </div>
      <div class="aw-segmented status-bar__segments" role="group" aria-label="Filter by status">
        <button type="button" :class="{ on: statusFilter === 'all' }" :aria-pressed="statusFilter === 'all'" @click="statusFilter = 'all'">
          All <span class="aw-figure">{{ dashboardLines.length }}</span>
        </button>
        <button
          v-for="seg in statusSegments"
          :key="seg.value"
          type="button"
          :class="[`status-seg--${seg.tone}`, { on: statusFilter === seg.value, 'status-seg--zero': !seg.count }]"
          :aria-pressed="statusFilter === seg.value"
          @click="setStatusFilter(seg.value)"
        >
          <i class="aw-icon status-seg__icon" :class="seg.icon" aria-hidden="true" />
          {{ seg.label }}
          <span class="aw-figure">{{ seg.count }}</span>
        </button>
      </div>
    </section>

    <!-- Slim summary: progress per rating, and what kind of work the year holds -->
    <section v-if="dashboard && (ratingSummary.length || typeMix.length)" class="summary-row">
      <div v-if="ratingSummary.length" class="summary-row__group">
        <span class="aw-label">Progress by risk rating</span>
        <div class="rating-meters">
          <button
            v-for="row in ratingSummary"
            :key="row.key"
            type="button"
            class="rating-meter"
            :class="{ 'rating-meter--on': ratingFilter === row.key }"
            :title="`${row.name}: ${row.completed} of ${row.total} completed`"
            :aria-pressed="ratingFilter === row.key"
            @click="setRatingFilter(row.key)"
          >
            <span v-if="row.rating" class="rating-pill" :style="ratingPillStyle(row.rating)">{{ row.rating }}</span>
            <span v-else class="rating-pill rating-pill--none">Not risk-rated</span>
            <span class="mono">{{ row.completed }}/{{ row.total }}</span>
            <span class="mini-meter"><span class="mini-meter__fill" :style="{ width: `${row.pct}%` }" /></span>
          </button>
        </div>
      </div>
      <div v-if="typeMix.length" class="summary-row__group">
        <span class="aw-label">Mix</span>
        <p class="type-mix">
          <span v-for="(t, idx) in typeMix" :key="t.type">
            <template v-if="idx">·</template>
            <span class="mono">{{ t.total }}</span> {{ t.type }}
          </span>
          <span v-if="scopedInCount" class="muted">
            · <span class="mono">{{ scopedInCount }}</span> scoped in from the universe
          </span>
        </p>
      </div>
    </section>

    <!-- Coverage scenarios comparison -->
    <section v-if="scenarios.length > 1" class="plan-card">
      <h3>Coverage scenarios</h3>
      <div class="scenario-row">
        <button
          v-for="sc in scenarios"
          :key="sc.id"
          type="button"
          class="scenario-chip"
          :class="{ 'scenario-chip--active': sc.active }"
          :disabled="assessment.locked"
          :aria-pressed="sc.active"
          @click="activateScenario(sc.id)"
        >
          <div class="scenario-chip__head">
            <strong>{{ sc.name }}</strong>
            <span v-if="sc.active" class="scenario-chip__active">
              <i class="aw-icon aw-icon-circle-check" aria-hidden="true" /> Active
            </span>
          </div>
          <div class="scenario-chip__meta">
            {{ plural(sc.planned_lines, 'planned line') }} · {{ plural(sc.due_units, 'due unit') }}
          </div>
        </button>
      </div>
    </section>

    <!-- Plan lines -->
    <section class="plan-card plan-card--flush">
      <div class="card-head">
        <h3>
          Engagements
          <span class="muted count-note">
            {{ filtersActive ? `${filteredLines.length} of ${dashboardLines.length}` : dashboardLines.length }}
          </span>
        </h3>
        <div class="filter-bar">
          <InputText v-model="searchQuery" placeholder="Search engagements or units" size="small" class="line-search" />
          <Select v-model="ratingFilter" :options="ratingFilterOptions" option-label="label" option-value="value" size="small" />
          <Select
            v-if="groupFilterOptions.length > 2"
            v-model="groupFilter"
            :options="groupFilterOptions"
            option-label="label"
            option-value="value"
            size="small"
          />
          <Button v-if="filtersActive" label="Clear filters" size="small" text severity="secondary" @click="clearFilters" />
          <Button label="Add to plan" icon="aw-icon aw-icon-plus" size="small" outlined severity="secondary" @click="openAddLine" />
        </div>
      </div>

      <table v-if="filteredLines.length" class="plan-table lines-table">
        <thead>
          <tr>
            <th>Engagement</th>
            <th class="col-rating">Rating</th>
            <th>Type</th>
            <th class="col-year">Last audit</th>
            <th>Status</th>
            <th class="actions-col"><span class="sr-only">Actions</span></th>
          </tr>
        </thead>
        <tbody>
          <template v-for="line in filteredLines" :key="line.id">
            <tr :class="{ 'row--gone': line.execution_status === 'cancelled' }">
              <td>
                <button type="button" class="line-title" @click="openDetail(line)">{{ line.title }}</button>
                <div v-if="line.unit_names.length && unitList(line)" class="sub-note">{{ unitList(line) }}</div>
                <div v-else-if="!line.unit_names.length" class="sub-note">
                  Outside the universe · {{ plural(line.entities ?? 1, 'entity', 'entities') }}
                </div>
                <div v-if="lineReason(line)" class="sub-note sub-note--reason">{{ lineReason(line) }}</div>
                <div v-if="line.deleted_note" class="sub-note sub-note--warn">{{ line.deleted_note }}</div>
              </td>
              <td class="col-rating">
                <span
                  v-if="line.rating"
                  class="rating-pill"
                  :style="ratingPillStyle(line.rating)"
                  :title="ratingName(line.rating)"
                >{{ line.rating }}</span>
                <span v-else class="muted" title="Not risk-rated">—</span>
              </td>
              <td class="nowrap">
                {{ line.type }}
                <div v-if="line.origin === 'scoped_in'" class="sub-note">Scoped in</div>
              </td>
              <td class="col-year mono">{{ line.last_audit_year ?? '—' }}</td>
              <td>
                <template v-if="line.frequency === 'one_off' || !line.occurrences.length">
                  <span class="status" :class="`status--${statusOf(line.execution_status).tone}`">
                    <i class="aw-icon" :class="statusOf(line.execution_status).icon" aria-hidden="true" />
                    {{ statusOf(line.execution_status).label }}
                  </span>
                  <span v-if="line.overdue" class="status status--warn status--inline">
                    <i class="aw-icon aw-icon-triangle-alert" aria-hidden="true" /> Overdue
                  </span>
                  <div v-if="line.linked_workspace_name" class="sub-note">{{ line.linked_workspace_name }}</div>
                  <div v-if="line.audit_rating || line.outside_opinion" class="sub-note">
                    Opinion: {{ line.audit_rating || line.outside_opinion }}
                  </div>
                  <div v-if="line.progress_summary" class="sub-note">{{ line.progress_summary }}</div>
                  <div v-if="line.execution_status === 'inaccessible' && line.status_note" class="sub-note sub-note--warn">
                    {{ line.status_note }}
                  </div>
                </template>
                <template v-else>
                  <button
                    type="button"
                    class="occ-toggle"
                    :aria-expanded="expanded.has(line.id)"
                    @click="toggleExpanded(line.id)"
                  >
                    <i
                      class="aw-icon"
                      :class="expanded.has(line.id) ? 'aw-icon-chevron-down' : 'aw-icon-chevron-right'"
                      aria-hidden="true"
                    />
                    {{ frequencyLabel(line.frequency) }}
                  </button>
                  <div class="sub-note" :class="{ 'sub-note--warn': line.occurrences_overdue }">
                    {{ occurrenceSummary(line) }}
                  </div>
                </template>
              </td>
              <td class="actions-cell">
                <template v-if="line.frequency === 'one_off' && line.execution_status !== 'cancelled'">
                  <Button
                    v-if="line.linked_workspace_id"
                    label="Open"
                    icon="aw-icon aw-icon-arrow-up-right"
                    size="small"
                    text
                    @click="openAuditWorkspace(line.linked_workspace_id)"
                  />
                  <Button
                    v-else-if="line.execution_status !== 'completed_outside'"
                    label="Start"
                    icon="aw-icon aw-icon-play"
                    size="small"
                    text
                    severity="secondary"
                    @click="openStartEngagement(line)"
                  />
                </template>
                <UiOverflowMenu :items="lineMenu(line)" :tooltip="`Actions for ${line.title}`" />
              </td>
            </tr>

            <!-- Periods of a recurring line, folded until asked for -->
            <tr v-if="line.occurrences.length && expanded.has(line.id)" class="occ-row">
              <td colspan="6">
                <table class="occ-table">
                  <tbody>
                    <tr
                      v-for="occ in line.occurrences"
                      :key="occ.id"
                      :class="{ 'row--gone': occ.execution_status === 'cancelled' }"
                    >
                      <td class="occ-label" :title="occ.label">{{ periodLabel(line, occ) }}</td>
                      <td class="muted">{{ occ.due_date ? `Due ${planDate(occ.due_date)}` : '' }}</td>
                      <td>
                        <span v-if="occ.overdue" class="status status--warn">
                          <i class="aw-icon aw-icon-triangle-alert" aria-hidden="true" /> Overdue
                        </span>
                        <span v-else class="status" :class="`status--${statusOf(occ.execution_status).tone}`">
                          <i class="aw-icon" :class="statusOf(occ.execution_status).icon" aria-hidden="true" />
                          {{ statusOf(occ.execution_status).label }}
                        </span>
                        <span v-if="occ.audit_rating || occ.outside_opinion" class="muted">
                          · {{ occ.audit_rating || occ.outside_opinion }}
                        </span>
                        <div v-if="occ.deleted_note" class="sub-note sub-note--warn">{{ occ.deleted_note }}</div>
                      </td>
                      <td class="actions-cell">
                        <template v-if="occ.execution_status !== 'cancelled'">
                          <Button
                            v-if="occ.linked_workspace_id"
                            label="Open"
                            icon="aw-icon aw-icon-arrow-up-right"
                            size="small"
                            text
                            @click="openAuditWorkspace(occ.linked_workspace_id)"
                          />
                          <Button
                            v-else-if="occ.execution_status !== 'completed_outside'"
                            label="Start"
                            icon="aw-icon aw-icon-play"
                            size="small"
                            text
                            severity="secondary"
                            @click="openStartEngagement(line, occ)"
                          />
                          <UiOverflowMenu :items="occurrenceMenu(line, occ)" :tooltip="`Actions for ${occ.label}`" />
                        </template>
                      </td>
                    </tr>
                  </tbody>
                </table>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
      <p v-else-if="dashboardLines.length" class="empty">
        No engagements match these filters.
        <button type="button" class="link-btn" @click="clearFilters">Clear filters</button>
      </p>
      <p v-else class="empty">
        Nothing is planned yet. Units fall due from the risk assessment; add regulatory or special work with Add to plan.
      </p>
    </section>

    <!-- Coverage & Heat list by business group -->
    <section v-if="dashboard && dashboard.heat_list.length" class="plan-card">
      <div class="card-head">
        <h3>Universe coverage &amp; heat list</h3>
        <div class="cov-legend">
          <span><span class="cov-dot cov-dot--planned" /> Planned {{ assessment.year }} <span class="mono">{{ dashboard.coverage.planned ?? 0 }}</span></span>
          <span><span class="cov-dot cov-dot--covered" /> Covered {{ assessment.year - 1 }} <span class="mono">{{ dashboard.coverage.covered_last_year ?? 0 }}</span></span>
          <span><span class="cov-dot cov-dot--later" /> Later years <span class="mono">{{ dashboard.coverage.subsequent ?? 0 }}</span></span>
        </div>
      </div>
      <table class="plan-table">
        <thead>
          <tr>
            <th>Business group</th>
            <th class="num">Units</th>
            <th v-for="r in ratings" :key="r.id" class="num" :title="r.label">{{ r.id }}</th>
            <th class="num">Planned</th>
            <th class="num">Completed</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in dashboard.heat_list" :key="row.business_group">
            <td><strong>{{ row.business_group }}</strong></td>
            <td class="num mono">{{ row.total }}</td>
            <td v-for="r in ratings" :key="r.id" class="num">
              <span
                v-if="row.rating_counts[r.id]"
                class="rating-pill rating-pill--count mono"
                :style="ratingPillStyle(r.id)"
              >{{ row.rating_counts[r.id] }}</span>
              <span v-else class="muted mono">0</span>
            </td>
            <td class="num mono">{{ row.planned }}</td>
            <td class="num mono">{{ row.completed_units }}</td>
          </tr>
        </tbody>
      </table>
    </section>

    <!-- Completed ratings beside risk ratings -->
    <section v-if="dashboard && dashboard.completed_vs_risk.length" class="plan-card">
      <h3>Audit opinions beside risk ratings</h3>
      <table class="plan-table">
        <thead>
          <tr>
            <th>Unit</th>
            <th>Business group</th>
            <th>Engagement</th>
            <th class="col-rating">Risk rating</th>
            <th>Audit opinion</th>
            <th>Note</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in dashboard.completed_vs_risk" :key="`${row.line_id}-${row.unit_id}`">
            <td><strong>{{ row.unit_name }}</strong></td>
            <td>{{ row.business_group }}</td>
            <td>{{ row.engagement }}</td>
            <td class="col-rating">
              <span v-if="row.risk_rating" class="rating-pill" :style="ratingPillStyle(row.risk_rating)">{{ row.risk_rating }}</span>
              <span v-else class="muted">—</span>
            </td>
            <td>{{ row.audit_opinion }}</td>
            <td>
              <span v-if="row.contrast === 'high_risk_satisfactory'" class="status status--active">
                <i class="aw-icon aw-icon-info" aria-hidden="true" /> High risk, satisfactory opinion
              </span>
              <span v-else-if="row.contrast === 'low_risk_unsatisfactory'" class="status status--warn">
                <i class="aw-icon aw-icon-triangle-alert" aria-hidden="true" /> Low risk, unsatisfactory opinion
              </span>
              <span v-else class="muted">—</span>
            </td>
          </tr>
        </tbody>
      </table>
    </section>

    <!-- Deferred due lines -->
    <section v-if="assessment.deferrals.length" ref="deferralsSection" class="plan-card">
      <h3>Deferred to a later year <span class="muted count-note">{{ assessment.deferrals.length }}</span></h3>
      <table class="plan-table">
        <thead>
          <tr>
            <th>Engagement or unit</th>
            <th class="col-rating">Rating</th>
            <th>Reason</th>
            <th>By</th>
            <th class="actions-col"><span class="sr-only">Actions</span></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="def in assessment.deferrals" :key="def.id">
            <td><strong>{{ def.engagement || def.unit_names.join(', ') || def.unit_id }}</strong></td>
            <td class="col-rating">
              <span v-if="def.rating" class="rating-pill" :style="ratingPillStyle(def.rating)">{{ def.rating }}</span>
              <span v-else class="muted">—</span>
            </td>
            <td>{{ def.reason }}</td>
            <td>{{ def.created_by || '—' }}</td>
            <td class="actions-cell">
              <Button label="Restore" icon="aw-icon aw-icon-undo-2" size="small" text severity="secondary" @click="removeDeferral(def.id)" />
            </td>
          </tr>
        </tbody>
      </table>
    </section>

    <!-- Post-approval amendments -->
    <section v-if="assessment.amendments.length" class="plan-card">
      <h3>Changes since approval <span class="muted count-note">{{ assessment.amendments.length }}</span></h3>
      <table class="plan-table">
        <thead>
          <tr>
            <th>Date</th>
            <th>Change</th>
            <th>Engagement</th>
            <th>Reason</th>
            <th>By</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="am in assessment.amendments" :key="am.id">
            <td class="nowrap">{{ planDate(am.at) }}</td>
            <td>{{ sentenceCase(am.action) }}</td>
            <td>{{ am.target_title || am.target_id }}</td>
            <td>{{ am.reason }}</td>
            <td>{{ am.actor }}</td>
          </tr>
        </tbody>
      </table>
    </section>

    <!-- Line detail -->
    <Drawer
      v-model:visible="detailVisible"
      position="right"
      :header="detailLine?.title || 'Engagement'"
      :style="{ width: 'min(36rem, 96vw)' }"
    >
      <div v-if="detailLine" class="detail">
        <dl class="detail-facts">
          <dt>Status</dt>
          <dd>
            <span class="status" :class="`status--${statusOf(detailLine.execution_status).tone}`">
              <i class="aw-icon" :class="statusOf(detailLine.execution_status).icon" aria-hidden="true" />
              {{ statusOf(detailLine.execution_status).label }}
            </span>
            <span v-if="lineOverdue(detailLine)" class="status status--warn status--inline">
              <i class="aw-icon aw-icon-triangle-alert" aria-hidden="true" /> Overdue
            </span>
          </dd>
          <dt>Rating</dt>
          <dd>
            <span v-if="detailLine.rating" class="rating-pill" :style="ratingPillStyle(detailLine.rating)">{{ detailLine.rating }}</span>
            {{ ratingName(detailLine.rating) }}
          </dd>
          <dt>Type</dt>
          <dd>{{ detailLine.type }}<template v-if="detailLine.origin === 'scoped_in'"> · scoped in</template></dd>
          <dt>Frequency</dt>
          <dd>
            {{ frequencyLabel(detailLine.frequency) }}
            <template v-if="detailLine.occurrences.length"> · {{ occurrenceSummary(detailLine) }}</template>
          </dd>
          <dt>Last audit</dt>
          <dd class="mono">{{ detailLine.last_audit_year ?? '—' }}</dd>
          <template v-if="detailLine.reason">
            <dt>Reason</dt>
            <dd>{{ detailLine.reason }}</dd>
          </template>
          <template v-if="detailLine.notes">
            <dt>Notes</dt>
            <dd>{{ detailLine.notes }}</dd>
          </template>
          <template v-if="detailLine.linked_workspace_id">
            <dt>Audit</dt>
            <dd>
              <button type="button" class="link-btn" @click="openAuditWorkspace(detailLine.linked_workspace_id)">
                {{ detailLine.linked_workspace_name || 'Open audit workspace' }}
              </button>
              <template v-if="detailLine.audit_rating"> · {{ detailLine.audit_rating }}</template>
            </dd>
          </template>
          <template v-if="detailLine.outside_reason">
            <dt>Completed outside</dt>
            <dd>{{ detailLine.outside_opinion }} — {{ detailLine.outside_reason }}</dd>
          </template>
          <template v-if="detailLine.status_note">
            <dt>Note</dt>
            <dd>{{ detailLine.status_note }}</dd>
          </template>
        </dl>

        <h4 class="detail-head">
          {{ detailUnits.length ? `Covered units (${detailUnits.length})` : 'Covered units' }}
        </h4>
        <p v-if="!detailUnits.length" class="muted">
          No units from the universe. This engagement covers {{ plural(detailLine.entities ?? 1, 'entity', 'entities') }} outside it.
        </p>
        <ul v-else class="detail-units">
          <li v-for="u in detailUnits" :key="u.id">
            <div class="detail-unit__head">
              <span
                v-if="u.final_rating"
                class="rating-pill"
                :style="ratingPillStyle(u.final_rating)"
              >{{ u.final_rating }}</span>
              <strong>{{ u.name }}</strong>
              <span class="muted">{{ u.business_group || 'Unassigned' }}</span>
              <span v-if="u.score !== null" class="mono muted detail-unit__score">{{ Number.isInteger(u.score) ? u.score : u.score.toFixed(2) }}</span>
            </div>
            <div class="sub-note">
              Last audited {{ u.last_audit_year ?? 'never' }}<template v-if="u.last_audit_opinion"> · {{ u.last_audit_opinion }}</template>
              <template v-if="u.override"> · rating overridden</template>
            </div>
            <p v-if="u.rationale" class="detail-unit__rationale">{{ u.rationale }}</p>
          </li>
        </ul>
      </div>
    </Drawer>

    <!-- Add plan line dialog -->
    <Dialog v-model:visible="showAddLine" header="Add to plan" modal :style="{ width: '32rem' }">
      <div class="dialog-form">
        <label class="field-label">
          <span>Origin</span>
          <Select v-model="lineForm.origin" :options="ORIGIN_OPTIONS" option-label="label" option-value="value" />
        </label>
        <label class="field-label">
          <span>Engagement title</span>
          <InputText v-model="lineForm.title" placeholder="e.g. Outsourcing Review" />
        </label>
        <label class="field-label">
          <span>Line type</span>
          <Select v-model="lineForm.type" :options="lineTypeOptions" />
        </label>
        <label class="field-label">
          <span>{{ lineForm.origin === 'scoped_in' ? 'Units to scope in (required)' : 'Covered units (optional)' }}</span>
          <MultiSelect
            v-model="lineForm.unit_ids"
            :options="unitOptions"
            option-label="label"
            option-value="value"
            filter
            placeholder="Select units"
          />
        </label>
        <label class="field-label">
          <span>Reason</span>
          <Textarea v-model="lineForm.reason" rows="2" placeholder="Why is this engagement in the plan?" />
        </label>
        <div class="form-row">
          <label class="field-label">
            <span>Frequency</span>
            <Select v-model="lineForm.frequency" :options="FREQ_OPTIONS" option-label="label" option-value="value" />
          </label>
          <label v-if="lineForm.frequency === 'custom'" class="field-label">
            <span>Occurrences</span>
            <InputNumber v-model="lineForm.occurrence_count" :min="1" :max="52" />
          </label>
          <label v-if="lineForm.frequency !== 'one_off'" class="field-label">
            <span>Due days after period</span>
            <InputNumber v-model="lineForm.due_days_after_period" :min="0" :max="365" />
          </label>
          <label v-if="lineForm.frequency === 'one_off' && lineForm.unit_ids.length === 0" class="field-label">
            <span>Entities count</span>
            <InputNumber v-model="lineForm.entities" :min="1" />
          </label>
        </div>
        <label class="check-label">
          <Checkbox v-model="lineForm.recurring" binary />
          <span>Recurring (carry forward into next year)</span>
        </label>
      </div>
      <template #footer>
        <Button label="Cancel" severity="secondary" outlined @click="showAddLine = false" />
        <Button label="Add line" icon="aw-icon aw-icon-plus" :loading="savingLine" @click="submitPlanLine" />
      </template>
    </Dialog>

    <!-- Start engagement dialog -->
    <Dialog v-model:visible="showStartDialog" header="Start engagement" modal :style="{ width: '28rem' }">
      <div class="dialog-form">
        <p class="dialog-hint">
          Creates a new audit workspace and files a read-only snapshot of the covered units, scores, and top-down drivers.
        </p>
        <label class="field-label">
          <span>Audit workspace name</span>
          <InputText v-model="startName" autofocus />
        </label>
        <label class="field-label">
          <span>Description (optional)</span>
          <Textarea v-model="startDesc" rows="2" placeholder="Leave blank to use default plan reference" />
        </label>
      </div>
      <template #footer>
        <Button label="Cancel" severity="secondary" outlined @click="showStartDialog = false" />
        <Button
          label="Start engagement"
          icon="aw-icon aw-icon-play"
          :loading="startingEng"
          :disabled="!startName.trim()"
          @click="submitStartEngagement"
        />
      </template>
    </Dialog>

    <!-- Link existing engagement dialog -->
    <Dialog
      v-model:visible="showLinkDialog"
      :header="`Link existing engagement — ${linkTarget?.label || ''}`"
      modal
      :style="{ width: '28rem' }"
    >
      <div class="dialog-form">
        <p class="dialog-hint">
          Links an existing audit workspace to this plan item and files the read-only risk assessment extract in it.
        </p>
        <label class="field-label">
          <span>Audit workspace</span>
          <Select
            v-model="selectedEngId"
            :options="availableEngagements"
            option-label="name"
            option-value="id"
            filter
            :loading="loadingAvailable"
            placeholder="Select an audit workspace"
          />
        </label>
      </div>
      <template #footer>
        <Button label="Cancel" severity="secondary" outlined @click="showLinkDialog = false" />
        <Button
          label="Link"
          icon="aw-icon aw-icon-link"
          :loading="linkingEng"
          :disabled="!selectedEngId"
          @click="submitLinkEngagement"
        />
      </template>
    </Dialog>

    <!-- Complete outside app dialog -->
    <Dialog
      v-model:visible="showOutsideDialog"
      :header="`Mark completed outside app — ${outsideTarget?.label || ''}`"
      modal
      :style="{ width: '28rem' }"
    >
      <div class="dialog-form">
        <p class="dialog-hint">
          Records completion for an engagement performed outside this app and writes the opinion into each covered unit's audit history.
        </p>
        <label class="field-label">
          <span>Audit opinion</span>
          <Select v-model="outsideOpinion" :options="opinionOptions" />
        </label>
        <label class="field-label">
          <span>Reason / reference</span>
          <Textarea v-model="outsideReason" rows="3" placeholder="e.g. Co-sourced review report issued 2026-08-14" />
        </label>
      </div>
      <template #footer>
        <Button label="Cancel" severity="secondary" outlined @click="showOutsideDialog = false" />
        <Button
          label="Record completion"
          icon="aw-icon aw-icon-check"
          :loading="savingOutside"
          :disabled="!outsideOpinion || !outsideReason.trim()"
          @click="submitCompleteOutside"
        />
      </template>
    </Dialog>

    <!-- Reason dialog (defer / cancel) -->
    <Dialog v-model:visible="showReasonDialog" :header="reasonDialogTitle" modal :style="{ width: '26rem' }">
      <div class="dialog-form">
        <label class="field-label">
          <span>Reason (required)</span>
          <Textarea v-model="reasonText" rows="3" placeholder="State the reason for the Audit Committee record" autofocus />
        </label>
      </div>
      <template #footer>
        <Button label="Cancel" severity="secondary" outlined @click="showReasonDialog = false" />
        <Button
          label="Confirm"
          :loading="runningAction"
          :disabled="!reasonText.trim()"
          @click="confirmReasonAction"
        />
      </template>
    </Dialog>
  </div>
</template>


<style scoped>
.plan-lines-panel {
  display: flex;
  flex-direction: column;
  gap: var(--aw-space-4);
}
.plan-card,
.status-bar,
.summary-row {
  background: var(--aw-panel);
  border-radius: var(--aw-radius-surface);
  padding: var(--aw-space-3) var(--aw-space-4);
}
.plan-card h3 {
  margin: 0 0 var(--aw-space-3);
  font-size: var(--aw-text-base);
  font-weight: 650;
  color: var(--aw-ink-strong);
}
.count-note {
  font-weight: 500;
  margin-left: 0.25rem;
}
.card-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--aw-space-3);
  margin-bottom: var(--aw-space-3);
}
.card-head h3 {
  margin: 0;
}
.filter-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--aw-space-2);
}
.line-search {
  min-width: 14rem;
}

/* Status bar */
.status-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--aw-space-3) var(--aw-space-5);
}
.status-bar__progress {
  display: grid;
  gap: 0.35rem;
  min-width: 15rem;
}
.status-bar__headline {
  display: flex;
  align-items: baseline;
  gap: 0.4rem;
  color: var(--aw-ink-soft);
  font-size: var(--aw-text-sm);
}
.status-bar__headline strong {
  font-size: var(--aw-text-xl);
  color: var(--aw-ink-strong);
}
.status-bar__notes {
  display: flex;
  gap: var(--aw-space-3);
  font-size: var(--aw-text-xs);
}
.meter {
  height: 6px;
  border-radius: 999px;
  background: var(--aw-raised);
  overflow: hidden;
}
.meter__fill {
  height: 100%;
  background: var(--aw-ok);
  transition: width 0.2s ease;
}
.status-seg__icon {
  font-size: 0.85em;
}
.status-seg--done .status-seg__icon { color: var(--aw-ok); }
.status-seg--active .status-seg__icon { color: var(--aw-teal); }
.status-seg--warn .status-seg__icon { color: var(--aw-warn); }
.status-seg--idle .status-seg__icon,
.status-seg--gone .status-seg__icon { color: var(--aw-muted); }
.status-seg--zero:not(.on) {
  color: var(--aw-muted);
}

/* Slim summary */
.summary-row {
  display: flex;
  flex-wrap: wrap;
  gap: var(--aw-space-3) var(--aw-space-5);
  align-items: flex-start;
}
.summary-row__group {
  display: grid;
  gap: 0.35rem;
}
.rating-meters {
  display: flex;
  flex-wrap: wrap;
  gap: var(--aw-space-2);
}
.rating-meter {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  padding: 0.2rem 0.45rem 0.2rem 0.25rem;
  border: 1px solid transparent;
  border-radius: var(--aw-radius-control);
  background: transparent;
  color: var(--aw-ink-soft);
  font: inherit;
  font-size: var(--aw-text-sm);
  cursor: pointer;
}
.rating-meter:hover {
  background: var(--aw-raised);
}
.rating-meter--on {
  border-color: var(--aw-teal-line);
  background: var(--aw-teal-soft);
}
.mini-meter {
  width: 2.5rem;
  height: 4px;
  border-radius: 999px;
  background: var(--aw-raised);
  overflow: hidden;
}
.mini-meter__fill {
  display: block;
  height: 100%;
  background: var(--aw-ok);
}
.type-mix {
  margin: 0;
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem;
  font-size: var(--aw-text-sm);
  color: var(--aw-ink-soft);
}
.type-mix > span {
  display: inline-flex;
  gap: 0.35rem;
}

/* Rating pills */
.rating-pill {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 1.6rem;
  padding: 0.05rem 0.4rem;
  border: 1px solid;
  border-radius: 999px;
  font-size: var(--aw-text-xs);
  font-weight: 650;
  line-height: 1.4;
}
.rating-pill--none {
  border-color: var(--aw-border);
  background: var(--aw-raised);
  color: var(--aw-ink-soft);
  font-weight: 500;
}
.rating-pill--count {
  min-width: 1.75rem;
}

/* Scenarios */
.scenario-row {
  display: flex;
  flex-wrap: wrap;
  gap: var(--aw-space-3);
}
.scenario-chip {
  text-align: left;
  background: var(--aw-raised);
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-radius-control);
  padding: 0.55rem 0.75rem;
  color: var(--aw-ink);
  font: inherit;
  cursor: pointer;
}
.scenario-chip:disabled {
  cursor: default;
}
.scenario-chip--active {
  border-color: var(--aw-teal-line);
  background: var(--aw-teal-soft);
}
.scenario-chip__head {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}
.scenario-chip__active {
  display: inline-flex;
  align-items: center;
  gap: 0.25rem;
  color: var(--aw-teal);
  font-size: var(--aw-text-xs);
  font-weight: 600;
}
.scenario-chip__meta {
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
  margin-top: 0.2rem;
}

/* Tables */
.plan-table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--aw-text-sm);
}
.plan-table th,
.plan-table td {
  text-align: left;
  padding: 0.5rem 0.55rem;
  border-bottom: 1px solid var(--aw-border);
  vertical-align: top;
}
.plan-table th {
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.02em;
}
.plan-table tbody tr:last-child > td {
  border-bottom: none;
}
.lines-table > tbody > tr:not(.occ-row):hover > td {
  background: var(--aw-raised);
}
.num {
  text-align: right !important;
}
.col-rating {
  width: 4.5rem;
}
.col-year {
  width: 6rem;
}
.nowrap {
  white-space: nowrap;
}
.row--gone {
  opacity: 0.55;
}
.line-title {
  padding: 0;
  border: 0;
  background: none;
  color: var(--aw-ink-strong);
  font: inherit;
  font-weight: 600;
  text-align: left;
  cursor: pointer;
}
.line-title:hover {
  color: var(--aw-teal);
  text-decoration: underline;
}
.sub-note {
  margin-top: 0.15rem;
  font-size: var(--aw-text-xs);
  color: var(--aw-muted);
}
.sub-note--reason {
  color: var(--aw-ink-soft);
}
.sub-note--warn {
  color: var(--aw-warn-ink);
}
.status {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  font-weight: 500;
  color: var(--aw-ink);
}
.status .aw-icon {
  font-size: 0.9em;
}
.status--inline {
  margin-left: 0.6rem;
}
.status--done .aw-icon { color: var(--aw-ok); }
.status--active .aw-icon { color: var(--aw-teal); }
.status--warn { color: var(--aw-warn-ink); }
.status--warn .aw-icon { color: var(--aw-warn); }
.status--idle,
.status--gone { color: var(--aw-ink-soft); }
.status--idle .aw-icon,
.status--gone .aw-icon { color: var(--aw-muted); }
.actions-col,
.actions-cell {
  white-space: nowrap;
  text-align: right !important;
  width: 1%;
}
.actions-cell {
  padding-top: 0.3rem !important;
  padding-bottom: 0.3rem !important;
}
.occ-toggle {
  display: inline-flex;
  align-items: center;
  gap: 0.3rem;
  padding: 0;
  border: 0;
  background: none;
  color: var(--aw-ink);
  font: inherit;
  font-weight: 500;
  cursor: pointer;
}
.occ-toggle:hover {
  color: var(--aw-teal);
}
.occ-row > td {
  padding: 0 0 0.5rem 1.5rem !important;
}
.occ-table {
  width: 100%;
  border-collapse: collapse;
  border-left: 2px solid var(--aw-border);
}
.occ-table td {
  padding: 0.25rem 0.55rem;
  font-size: var(--aw-text-sm);
  border-bottom: 1px solid var(--aw-border);
  vertical-align: middle;
}
.occ-table tr:last-child td {
  border-bottom: none;
}
.occ-label {
  font-weight: 500;
  width: 10rem;
}

/* Coverage legend */
.cov-legend {
  display: flex;
  flex-wrap: wrap;
  gap: var(--aw-space-4);
  font-size: var(--aw-text-sm);
  color: var(--aw-ink-soft);
}
.cov-legend > span {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
}
.cov-dot {
  width: 0.6rem;
  height: 0.6rem;
  border-radius: 2px;
  display: inline-block;
}
.cov-dot--planned { background: var(--aw-info); }
.cov-dot--covered { background: var(--aw-ok); }
.cov-dot--later { background: var(--aw-border-strong); }

/* Drawer */
.detail {
  display: grid;
  gap: var(--aw-space-4);
}
.detail-facts {
  display: grid;
  grid-template-columns: 8rem minmax(0, 1fr);
  gap: 0.5rem var(--aw-space-3);
  margin: 0;
  font-size: var(--aw-text-sm);
}
.detail-facts dt {
  color: var(--aw-muted);
  font-weight: 600;
}
.detail-facts dd {
  margin: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.35rem;
}
.detail-head {
  margin: 0;
  font-size: var(--aw-text-base);
  font-weight: 650;
}
.detail-units {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 0;
}
.detail-units li {
  padding: 0.6rem 0;
  border-bottom: 1px solid var(--aw-border);
}
.detail-units li:last-child {
  border-bottom: none;
}
.detail-unit__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.45rem;
  font-size: var(--aw-text-sm);
}
.detail-unit__score {
  margin-left: auto;
}
.detail-unit__rationale {
  margin: 0.3rem 0 0;
  font-size: var(--aw-text-sm);
  color: var(--aw-ink-soft);
  max-width: var(--aw-measure);
}

/* Shared bits */
.link-btn {
  padding: 0;
  border: 0;
  background: none;
  color: var(--aw-teal);
  font: inherit;
  cursor: pointer;
}
.link-btn:hover {
  text-decoration: underline;
}
.muted {
  color: var(--aw-muted);
}
.mono {
  font-family: var(--aw-font-mono);
  font-variant-numeric: tabular-nums;
}
.empty {
  color: var(--aw-muted);
  font-size: var(--aw-text-sm);
  margin: var(--aw-space-2) 0;
}
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
  white-space: nowrap;
}
.dialog-form {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
}
.dialog-hint {
  margin: 0;
  font-size: var(--aw-text-sm);
  color: var(--aw-muted);
}
.field-label {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  font-size: var(--aw-text-sm);
}
.form-row {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(10rem, 1fr));
  gap: 0.65rem;
}
.check-label {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  font-size: var(--aw-text-sm);
}
</style>
